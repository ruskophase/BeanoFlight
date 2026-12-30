import gc
from types import SimpleNamespace

from beanoflight.models import AnalysisTimings
from beanoflight.machine_jobs.runtime_timing import RuntimeTiming


def test_gc_probe_is_bounded_and_does_not_change_policy(monkeypatch):
    before=list(gc.callbacks);threshold=gc.get_threshold();enabled=gc.isenabled();events=[]
    import beanoflight.machine_jobs.runtime_timing as module
    ticks=iter(range(0,100_000_000,3_000_000))
    monkeypatch.setattr(module.time,'monotonic_ns',lambda:next(ticks))
    profile=RuntimeTiming(lambda *e:events.append(e),capacity=1)
    try:
        for _ in range(2):
            profile._gc_event('start',{'generation':2})
            profile._gc_event('stop',{'generation':2,'collected':0,'uncollectable':0})
        assert not events  # Callback never writes to the numerical journal.
        assert len(profile.pending)==1 and profile.counts['gc_details_dropped']==1
        profile.close();profile.close()
    finally:
        if profile.callback in gc.callbacks:gc.callbacks.remove(profile.callback)
    assert gc.callbacks==before and gc.get_threshold()==threshold and gc.isenabled()==enabled
    assert [kind for kind,_ in events]==['gc_pause','runtime_timing_summary']


def test_slow_frame_details_have_cpu_and_stage_times_without_unbounded_logs():
    events=[]
    analysis=SimpleNamespace(frame_index=12,detections=(object(),),timings=AnalysisTimings(0,0,0,0,0))
    profile=RuntimeTiming(lambda *e:events.append(e),event_limit=1)
    try:
        profile.processed(analysis,0,1_000_000,.5,'running')
        profile.processed(analysis,1_000_000,21_000_000,4.,'running')
        profile.processed(analysis,21_000_000,41_000_000,4.,'running')
    finally:profile.close()
    stalls=[row for kind,row in events if kind=='reader_processing_stall']
    assert len(stalls)==1 and stalls[0]['wall_ms']==20 and stalls[0]['thread_cpu_ms']==4
    assert events[-1][1]['slow_details_dropped']==1
