import re

import pytest
from sqlalchemy import select

from beanosort.material import MaterialActions
from beanosort.models import Assignment, Container
from beanosort.weighing_history import last_container_weights
from test_material_actions import adjust_data
from test_receiving import receive, setup_loads
from test_web import client_for


@pytest.mark.parametrize("world", ["real", "simulation"])
def test_reconciliation_shows_history_per_vessel_without_filling_inputs(factory, world):
    x = factory(world)
    pid, source, *_ = x.receive("3", gross_mass="3.5", tare_mass="0.5")
    actions = MaterialActions(x.db)
    actions.reconcile(x.uid, "actual-gross", adjust_data(x, source, weighing_basis="gross", weight="3.41025"))
    actions.reconcile(x.uid, "only-net", adjust_data(x, source, weighing_basis="net", weight="2.8"))
    op, config = x.prepare(pid, "1")
    x.start(op, count=1)
    x.finish(op)
    client = client_for(x)
    page = client.get(f"/jobs/{op}/weigh")
    assert page.status_code == 200
    sections = re.findall(r'<section[^>]*data-weigh-row>(.*?)</section>', page.text, re.S)
    assert len(sections) == 3
    for section in sections:
        reference = re.search(r'<p data-previous-gross>(.*?)</p>', section, re.S)[1]
        if 'name="gross_remainder"' in section:
            assert "Last recorded gross" in reference and "3.41025 kg" in reference
            assert "Weight adjustment" in reference and ("Simulation" in reference) == (world == "simulation")
        else:
            assert "No previous gross weighing" in reference
        assert re.search(r'name="gross_[^"]+" value=""', section)

    with x.db.read() as s:
        assert config["selected_id"] not in last_container_weights(s, [config["selected_id"]])


def test_zeroed_receipt_uses_original_tare_and_only_as_fallback(system):
    x = system
    _, loads = setup_loads(x, ("3.125", "2.000"))
    receive(x, loads)
    first, second = [load["container_id"] for load in loads]
    with x.db.write() as s:
        s.get(Container, first).tare_mg = 800000
    with x.db.read() as s:
        history = last_container_weights(s, [first, second])
        assert history[first].calculated and history[first].gross_mg == 3625000
        assert history[second].calculated and history[second].gross_mg == 2500000
        pid = s.scalar(select(Assignment.portion_id).filter_by(container_id=first, active=True))
    op, _ = x.prepare(pid, "1")
    x.start(op, count=1)
    x.finish(op)
    page = client_for(x).get(f"/jobs/{op}/weigh")
    assert "Calculated gross at receiving" in page.text and "3.625 kg" in page.text


def test_packaging_gross_supersedes_receipt_and_net_only_packaging(system):
    x = system
    _, cid, *_ = x.receive("3", gross_mass="3.5", tare_mass="0.5")
    with x.db.read() as s:
        reference = last_container_weights(s, [cid])[cid]
        assert reference.gross_mg == 3500000 and reference.source == "Receiving"
    actions = MaterialActions(x.db)
    actions.package_product(x.uid, "remaining-gross", adjust_data(x, cid, weighing_basis="gross", weight="2.456"))
    actions.package_product(x.uid, "removed-net", adjust_data(x, cid, weighing_basis="removed", weight="0.250"))
    with x.db.read() as s:
        reference = last_container_weights(s, [cid])[cid]
        assert reference.gross_mg == 2456000 and reference.source == "Packaging"
