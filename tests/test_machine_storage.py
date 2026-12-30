"""External recordings keep journals local and unavailable media blocks startup."""
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from beanoflight.machine_jobs.crops import read_crop
from beanoflight.machine_jobs.runner import Runner
from beanoflight.machine_jobs.server import Manager
from beanoflight.machine_jobs.storage import artifact_root
from test_machine_crops import PNG, saved
from test_machine_jobs import config, fake_live_job


def test_unmounted_ssd_rejects_job_before_journal_or_hardware(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    mount = tmp_path/'ssd';mount.mkdir()
    cfg.update(artifact_mount=str(mount),artifact_root=str(mount/'recordings'))
    manager = Manager(cfg)
    calls = []
    monkeypatch.setattr('beanoflight.machine_jobs.server.Runner', lambda *a: calls.append(a))
    try:
        catalog = manager.catalog();preset = catalog['settings'][0]
        key = str(uuid4())
        request = dict(machine_id=cfg['machine_id'],recipe='all_pass_through',image_mode='stereo',
                       source='live',duration_seconds=60,settings=preset['values'],
                       settings_sha256=preset['id'],configuration=catalog['configuration'])
        with pytest.raises(ValueError,match='not mounted'):manager.start(key,request)
        with pytest.raises(KeyError):manager.store.job(key)
        assert calls == [] and not (mount/'recordings').exists()
    finally:manager.lockfile.close()


def test_storage_checks_mount_uuid_readonly_and_containment(tmp_path,monkeypatch):
    cfg = dict(data_root=str(tmp_path/'local'))
    assert artifact_root(cfg)==tmp_path/'local'
    mount = tmp_path/'ssd';mount.mkdir()
    cfg.update(artifact_root=str(mount/'recordings'),artifact_mount=str(mount))
    monkeypatch.setattr(Path,'is_mount',lambda p:p==mount)
    assert artifact_root(cfg)==mount/'recordings'
    cfg['artifact_device_uuid']='missing-test-device'
    with pytest.raises(ValueError,match='device UUID'):artifact_root(cfg)
    cfg.pop('artifact_device_uuid')
    monkeypatch.setattr('beanoflight.machine_jobs.storage.os.statvfs',lambda p:SimpleNamespace(f_flag=1))
    with pytest.raises(ValueError,match='read-only'):artifact_root(cfg)
    cfg['artifact_root']=str(tmp_path/'outside')
    with pytest.raises(ValueError,match='inside'):artifact_root(cfg)


def test_external_crops_are_delivered_without_moving_legacy_jobs_or_database(tmp_path):
    cfg = config(tmp_path);external=tmp_path/'ssd/recordings'
    cfg.update(artifact_root=str(external),artifact_mount=str(tmp_path/'ssd'))
    manager = Manager(cfg)
    try:
        legacy,seq,_ = saved(manager)
        assert read_crop(manager.store,manager.root,legacy,seq,'CamL',artifact_root=external)==PNG
        key=str(uuid4());request={'image_mode':'stereo','duration_seconds':60}
        manager.store.create(key,request)
        runner=Runner(manager.store,key,request,cfg)
        assert runner.root==external/key and runner.audit_root==manager.root/key
        assert manager.store.path==manager.root/'journal.sqlite'
        path=runner.root/'stereo/42/00000009-CamL.png';path.parent.mkdir(parents=True);path.write_bytes(PNG)
        seq=manager.store.append(key,'images',{'bean_sequence':42,'frame_index':9,'paths':['stereo/42/00000009-CamL.png']})
        manager.store.status(key,dict(runner.status(),state='completed'))
        assert read_crop(manager.store,manager.root,key,seq,'CamL',artifact_root=external)==PNG
        with pytest.raises(KeyError):read_crop(manager.store,manager.root,key,seq,'CamL')
        outside=tmp_path/'outside.png';outside.write_bytes(PNG);path.unlink();path.symlink_to(outside)
        with pytest.raises(KeyError):read_crop(manager.store,manager.root,key,seq,'CamL',artifact_root=external)
    finally:manager.lockfile.close()


def test_live_runner_with_fake_devices_saves_artifacts_on_external_storage(tmp_path,monkeypatch):
    job=fake_live_job(tmp_path,monkeypatch)
    mount=tmp_path/'ssd';mount.mkdir()
    root=mount/'recordings'
    job.r.config.update(artifact_root=str(root),artifact_mount=str(mount))
    job.r.root=root/job.key
    monkeypatch.setattr(Path,'is_mount',lambda p:p==mount)
    job.r.thread.start();job.r.thread.join(5)
    assert not job.r.thread.is_alive() and job.r.state=='completed',job.r.error
    assert (job.r.root/'request.json').exists() and (job.r.root/'result.json').exists()
    assert (job.r.root/'calibration/geometry/homography.json').exists()
    assert not (job.r.audit_root/'request.json').exists()
    assert job.s.job(job.key)['artifact_directory']==str(job.r.root)
    assert job.Device.instance.calls[-1]=='release' and job.Source.instance.closed
