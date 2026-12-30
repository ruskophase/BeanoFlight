"""BeanoSort to virtual S3 through both real HTTP route sets, in the multi-repo checkout."""
from pathlib import Path
import subprocess
import time
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select

from beanosort.models import Ledger
from test_sorter_controls import controls, post


def test_pi_trial_uses_station_controls_and_native_regulator(system, tmp_path, monkeypatch):
    workspace = Path(__file__).resolve().parents[3]
    station_root = workspace/"ESP_Web_controller"
    firmware = workspace/"beano_esp/s3_controller"
    if not (station_root/"tools/preview_speaker.py").exists() or not (firmware/"tests/speaker_virtual.c").exists():
        pytest.skip("Requires sibling speaker firmware and waveform controller checkouts")
    monkeypatch.syspath_prepend(str(station_root))
    from tools.preview_speaker import VirtualSpeaker
    from app.speaker import Trials, register_speaker
    from app.safety import ControlLease

    library = tmp_path/"virtual.so"
    subprocess.run(["cc","-shared","-fPIC",str(firmware/"main/speaker_control.c"),
                    str(firmware/"tests/speaker_virtual.c"),"-lm","-o",str(library)],check=True)
    journal = Trials(tmp_path/"sim.sqlite3")
    device = VirtualSpeaker(library, journal)
    lease = ControlLease(device, stop_auxiliary=lambda: pytest.fail("Unrelated machine output requested"))
    station_app = FastAPI()
    register_speaker(station_app, device, lease, journal, station_root/"app/static")
    station = TestClient(station_app)
    client, _, headers = controls(system)
    def forward(connection, action, body=None):
        assert action.startswith("speaker/")
        route = "/api/"+action
        response = station.post(route,json=body) if body is not None else station.get(route)
        return response.status_code,response.json()
    client.app.state.sorter_transport = Mock(request=forward)
    def state():
        return client.get("/sorter-controls/api/speaker/state",headers=headers).json()
    def action(name, **body):
        response = post(client,headers,"speaker/"+name,**body)
        assert response.status_code==200, response.text

    journal.start()
    device.thread.start()
    try:
        action("acquire")
        assert state()["lease"]["client_id"]==headers["X-Sorter-Client"]
        config = dict(state()["defaults"],interval_s=1)
        action("apply",settings=config)
        run = "a5"*16
        action("start",run_id=run,settings=config,duration_s=2)
        action("start",run_id=run,settings=config,duration_s=2)
        assert config["duty_percent"]==8
        change=dict(run_id=run, revision=1, settings=dict(config,frequency_hz=38.4,duty_percent=7.5))
        action("apply",**change)
        action("apply",**change)
        deadline = time.monotonic()+5
        while state()["live"]["enabled"] and time.monotonic()<deadline:
            action("heartbeat")
            time.sleep(.2)
        assert state()["live"]["reason"]=="completed"
        action("note",run_id=run,text="Fixture trial")
        action("release")
        journal.events.join()
        evidence = client.get("/sorter-controls/api/speaker/trials/"+run,headers=headers).json()
        assert evidence["duration_s"]==2 and evidence["settings"]==config
        assert evidence["summary"]["valid_windows"]>=1
        assert evidence["notes"][0]["operator"]=="admin"
        assert all(row["evidence"]=="simulation" for row in evidence["observations"])
        changes=[r for r in evidence["observations"] if r["reason"]=="settings_applied"]
        assert len(changes)==1 and changes[0]["duty_percent"]==7.5 and changes[0]["interval_s"]==1
        assert evidence["observations"][-1]["run_id"]==run and evidence["observations"][-1]["reason"]=="completed"
        assert any(row["frequency_hz"]==38.5 for row in evidence["observations"])
        assert state()["defaults"]["duty_percent"]==7.5 and not state()["lease"]["active"]
        with system.db.read() as session:
            assert session.scalar(select(func.count()).select_from(Ledger))==0
    finally:
        device.end.set()
        device.thread.join()
        lease.stop()
        journal.close()
