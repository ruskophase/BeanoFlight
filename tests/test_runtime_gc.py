import gc
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from beanoflight.machine_jobs import runtime_gc
from beanoflight.machine_jobs.shadow import enabled


def fake_gc(monkeypatch, *, already_frozen=0):
    calls = []
    state = {'frozen': already_frozen}
    def freeze():
        calls.append('freeze'); state['frozen'] = 100
    def thaw():
        calls.append('unfreeze'); state['frozen'] = 0
    value = SimpleNamespace(get_freeze_count=lambda:state['frozen'],
        collect=lambda generation:calls.append(('collect',generation)) or 3,
        freeze=freeze,unfreeze=thaw,isenabled=lambda:True,get_threshold=lambda:(700,10,10))
    monkeypatch.setattr(runtime_gc,'gc',value)
    return calls, state


def test_restores_after_exception_without_changing_gc_policy(monkeypatch):
    calls,state=fake_gc(monkeypatch);events=[]
    guard=runtime_gc.RuntimeGC(lambda *row:events.append(row))
    try:
        guard.prepare();guard.prepare()
        raise ValueError('job failed')
    except ValueError:
        pass
    finally:
        guard.close();guard.close()
    assert calls==[('collect',2),'freeze','unfreeze',('collect',2)]
    assert not state['frozen']
    assert [r[1]['phase'] for r in events]==['prepared','restored']


def test_existing_frozen_heap_is_not_owned_or_thawed(monkeypatch):
    calls,state=fake_gc(monkeypatch,already_frozen=17);events=[]
    guard=runtime_gc.RuntimeGC(lambda *row:events.append(row))
    guard.prepare();guard.close()
    assert calls==[] and state['frozen']==17
    assert events[0][1]['reason']=='existing_frozen_heap'


def test_failed_event_emission_still_allows_thaw(monkeypatch):
    calls,state=fake_gc(monkeypatch)
    def broken(*_):raise RuntimeError('journal failed')
    guard=runtime_gc.RuntimeGC(broken)
    with pytest.raises(RuntimeError):guard.prepare()
    with pytest.raises(RuntimeError):guard.close()
    assert not state['frozen']


def test_real_gc_collects_new_cycles_and_thaws_startup_cycles_in_subprocess():
    source = '''
import gc, weakref
from beanoflight.machine_jobs.runtime_gc import RuntimeGC
class Node: pass
before_enabled=gc.isenabled();before_threshold=gc.get_threshold()
node=Node();node.link=node;old=weakref.ref(node)
guard=RuntimeGC(lambda *args:None)
try:
    guard.prepare();del node
    new=Node();new.link=new;young=weakref.ref(new);del new
    gc.collect(2)
    assert old() is not None and young() is None
finally:guard.close()
assert old() is None and gc.get_freeze_count()==0
assert gc.isenabled()==before_enabled and gc.get_threshold()==before_threshold
'''
    env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'src'))
    subprocess.run([sys.executable,'-c',source],env=env,check=True,timeout=10)


def test_freeze_requires_explicit_pipeline_profile_and_boolean():
    request={'recipe':'all_pass_through','image_mode':'none','source':'live',
        'measurement_profile':'stereo_pipeline_v2'}
    for value in [True,False]:assert enabled(dict(request,runtime_gc_freeze=value)) is False
    for value in [0,1,None,'true']:
        with pytest.raises(ValueError):enabled(dict(request,runtime_gc_freeze=value))
    with pytest.raises(ValueError):enabled({'runtime_gc_freeze':True})


def test_retired_experimental_settings_cannot_be_silently_ignored():
    request={'recipe':'all_pass_through','image_mode':'none','source':'live',
        'measurement_profile':'stereo_pipeline_v2'}
    for key,value in [('mock_inference_batching',False),('pipeline_cpu_partition',False),('measurement_worker_nice',0)]:
        with pytest.raises(ValueError,match='not supported'):enabled(dict(request,**{key:value}))
