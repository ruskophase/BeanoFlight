"""Strict live cutoffs and calibrated, acknowledged plans for the wired sorter."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import asdict
from decimal import Decimal
import math
import queue
import re
import threading
import time

from ..actuation_transport import DEFAULT_ACTUATION_ENDPOINT, ZeroMQActuationPlanPublisher
from ..registry import BeanRegistry
from ..registry_models import GateWindow, SortingDecision
from ..registry_service import DEFAULT_COMMAND_ENDPOINT, DEFAULT_EVENT_ENDPOINT, RegistryInstanceGuard
from ..registry_sqlite import SQLiteBeanRepository
from ..registry_zmq import ZeroMQRegistryServer
from ..sorter import _select_gate_indices
from ..actuation_transport import ActuationPlan, ActuationPulse
from ..valve_channels import NOZZLE_MAP_CHANNELS

from . import LIVE_CUTOFF, SELECT_ALL, VALVE_RECIPES
RULES = {
    'dark': ('lab_l', 'below', 'L*'),
    'light': ('lab_l', 'above', 'L*'),
    'large': ('area_mm2', 'above', 'mm²'),
    'small': ('area_mm2', 'below', 'mm²'),
}
NOTICE_NS = 4_000_000


def validate_cutoff(request):
    rule = request.get('cutoff')
    if not isinstance(rule, dict) or rule.get('rule') not in RULES or request.get('source') != 'live':
        raise ValueError('Live cutoff sorting requires a live camera source and a known rule')
    if tuple(rule.get(k) for k in ('feature','relation','unit')) != RULES[rule['rule']]:
        raise ValueError('Cutoff property, unit or comparison differs from the rule')
    raw = rule.get('value')
    if not isinstance(raw,str) or len(raw)>32 or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?',raw):
        raise ValueError('Invalid cutoff')
    boundary = Decimal(raw)
    if (rule['feature'] == 'lab_l' and boundary > 100) or (rule['feature'] == 'area_mm2' and boundary >= 1000000):
        raise ValueError('Cutoff is outside the feature range')

def validate(request):
    recipe = request.get('recipe')
    if recipe not in VALVE_RECIPES or request.get('source') != 'live':
        raise ValueError('Valve sorting requires a live camera source and a known recipe')
    if recipe == LIVE_CUTOFF:
        validate_cutoff(request)
    elif 'cutoff' in request:
        raise ValueError('Select All has no measurement cutoff')
    valves = request['settings'].get('valves',{})
    if not valves.get('nozzle_map_sha256') or valves['nozzle_map_sha256'] != request['configuration'].get('nozzle_map_sha256'):
        raise ValueError('Valve settings require the pinned wired nozzle map')
    for name,minimum in [('lead_ms',1),('lag_ms',0)]:
        v=valves.get(name)
        if type(v) not in (int,float) or not math.isfinite(v) or not minimum<=v<=50:
            raise ValueError('Invalid pulse timing in pinned machine settings')


def decision_value(rule, row):
    if rule['feature']=='lab_l':
        views=[row.get(k+'_lab_l_mean') for k in ('caml','camr')]
        if any(v is None or not 0 <= v <= 100 for v in views):
            return None
        value=sum(views)/2
    else:
        value=row.get('projected_area_geomean_mm2')
        if value is None or not 0 <= value < 1000000:
            return None
    number,boundary=Decimal(str(value)),Decimal(rule['value'])
    return value, 'selected' if (number<boundary if rule['relation']=='below' else number>boundary) else 'pass'


def plan_for(prediction, neighbours, timestamp, clock, valves, now, end_ns, *, recipe=LIVE_CUTOFF):
    gates,_ = _select_gate_indices(prediction.gates,.35,allow_adjacent_pair=True)
    if prediction.nozzle_map_sha256 != valves['nozzle_map_sha256']:
        raise RuntimeError('Prediction uses a different nozzle map')
    if not gates:return None,'outside_or_uncertain'
    windows=[]
    for item in prediction.gates:
        if item.gate.index not in gates:continue
        at=item.crossing_timestamp_ns
        if at is None or item.gate.valve_channel not in NOZZLE_MAP_CHANNELS:
            raise RuntimeError('Incomplete calibrated valve mapping')
        windows.append(GateWindow(item.gate.index,at,at-round(valves['lead_ms']*1e6),
                                  at+round(valves['lag_ms']*1e6),item.gate.valve_channel))
    for other in neighbours:
        if other.bean_ref==prediction.bean_ref:continue
        for g in other.gates:
            if g.crossing_timestamp_ns is not None and g.probability>=.05 and any(
                    w.gate_index==g.gate.index and w.open_timestamp_ns-10_000_000 <= g.crossing_timestamp_ns
                    <= w.close_timestamp_ns+10_000_000 for w in windows):
                return None,'neighbour_in_jet_window'
    host=clock.source_to_monotonic_ns
    start=min(w.open_timestamp_ns for w in windows)
    end=max(w.close_timestamp_ns for w in windows)
    crossing=min(w.crossing_timestamp_ns for w in windows)
    if host(start)-now<NOTICE_NS or start<timestamp:return None,'late'
    if host(end)>=end_ns:return None,'beyond_run_end'
    ref=prediction.bean_ref
    prefix, label = ('select-all', 'all confirmed tracks') if recipe == SELECT_ALL else ('cutoff', 'live operator cutoff')
    decision=SortingDecision(f'{prefix}:{ref.run_id}:{ref.sequence}',label,timestamp,start,gates,
                             policy_version=recipe,close_timestamp_ns=end,crossing_timestamp_ns=crossing,
                             gate_windows=tuple(windows),nozzle_map_sha256=prediction.nozzle_map_sha256)
    pulses=tuple(ActuationPulse(w.valve_channel-10,w.gate_index,host(w.open_timestamp_ns),host(w.close_timestamp_ns),
                               host(w.crossing_timestamp_ns),w.open_timestamp_ns,w.close_timestamp_ns,
                               w.crossing_timestamp_ns) for w in windows)
    plan=ActuationPlan(decision.decision_id,ref,tuple(p.gate_index for p in pulses),host(start),host(end),host(crossing),
                       start,end,crossing,clock.source_ns,clock.monotonic_ns,clock.source_rate_ppb,pulses,prediction.nozzle_map_sha256)
    plan.validate()
    return (decision,plan),'eligible'


class ValveDispatch:
    """One non-queued dispatch at a time. Registry, receipts and board audits stay off the frame thread."""
    def __init__(self,root,allowed,emit,*,commands=DEFAULT_COMMAND_ENDPOINT,events=DEFAULT_EVENT_ENDPOINT,
                 publisher_factory=ZeroMQActuationPlanPublisher,endpoint=DEFAULT_ACTUATION_ENDPOINT,lock=None):
        self.lock=lock or threading.Lock()
        self.allowed=allowed
        self.emit=emit
        self.results=queue.SimpleQueue()
        self.future=None
        self.worker=ThreadPoolExecutor(1,thread_name_prefix='valve-plan')
        self.stack=ExitStack()
        self.stack.callback(self.worker.shutdown)
        try:
            path=root/'valve-audit.sqlite'
            self.stack.enter_context(RegistryInstanceGuard(path,command_endpoint=commands,event_endpoint=events))
            self.registry=BeanRegistry(self.stack.enter_context(SQLiteBeanRepository(path)))
            stop,ready=threading.Event(),threading.Event()
            server=ZeroMQRegistryServer(self.registry,command_endpoint=commands,event_endpoint=events,event_observer=self._observe)
            self.server=threading.Thread(target=server.serve_forever,args=(stop,),kwargs={'ready':ready},daemon=True)
            self.server.start()
            self.stack.callback(self.server.join)
            self.stack.callback(stop.set)
            if not ready.wait(3):raise RuntimeError('Valve audit registry did not start')
            self.publisher=self.worker.submit(publisher_factory,endpoint).result()
        except BaseException:
            self.stack.close()
            raise

    def _observe(self,event):
        if event.kind in {'sorting.actuated','sorting.failed'}:
            result=self.registry.get(event.bean_ref).actuation
            self.record('gate_cycle',event.bean_ref.sequence,asdict(result))

    def record(self,kind,seq,data):
        payload={'bean_sequence':seq,**data}
        self.emit(kind,payload)
        self.results.put((kind,payload))

    def busy(self):
        if not self.server.is_alive():raise RuntimeError('Valve audit registry disconnected')
        if self.future and self.future.done():self.future.result();self.future=None
        return self.future is not None

    def submit(self,track,prediction,decision,plan):
        if self.busy():return False
        self.future=self.worker.submit(self._send,track,prediction,decision,plan)
        return True

    def _send(self,track,prediction,decision,plan):
        seq=track.bean_ref.sequence
        self.emit('valve_plan',{'bean_sequence':seq,'plan':asdict(plan)})
        with self.lock:
            if not self.allowed() or plan.open_monotonic_ns-time.monotonic_ns()<NOTICE_NS:
                self.record('valve_receipt',seq,{'status':'withheld','reason':'inhibited_or_late'})
                return
            receipt=self.publisher.submit(plan)
        status='admitted' if receipt.accepted else 'rejected' if receipt.received_monotonic_ns else 'unknown'
        self.record('valve_receipt',seq,{'status':status,'plan':asdict(plan),'receipt':asdict(receipt)})
        # The actuator reports completed cycles to the normal registry. Its audit
        # path supports the decision arriving shortly after plan admission.
        self.registry.update_track(track,prediction)
        self.registry.set_sorting_decision(track.bean_ref,decision)
        if status=='unknown' or (status=='rejected' and 'notice' not in receipt.detail):
            raise RuntimeError('Valve plan delivery: '+receipt.detail)

    def close(self):
        try:
            if self.future:self.future.result()
        finally:
            try:self.worker.submit(self.publisher.close).result()
            finally:self.stack.close()
