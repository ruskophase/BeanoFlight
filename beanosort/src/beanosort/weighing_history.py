"""Read the most recent gross weighing by permanent vessel identity."""
from sqlalchemy import BigInteger, case, cast, func, literal, select, union_all

from .models import Assignment, CollectionWeighing, HandlingPlan, Measurement, Operation, SortingCollection


def last_container_weights(session, container_ids):
    ids = set(container_ids)
    evidence = Measurement.provenance
    vessel = evidence["container_id"].as_string()
    gross = cast(evidence["gross_mg"].as_string(), BigInteger)
    kind = evidence["kind"].as_string()
    measured = kind.in_(("direct_measurement", "simulation"))
    stamp = Measurement.created_at.label("recorded_at")

    final = select(
        vessel.label("container_id"), gross.label("gross_mg"), stamp,
        kind.label("kind"), literal("Reconciliation").label("source"), Measurement.id,
    ).where(vessel.in_(ids), measured, evidence["weighed_confirmation"].as_boolean().is_(True), gross.is_not(None))

    # Single-container receipts used the original assignment to identify the vessel.
    receipt = select(Assignment.container_id, gross, stamp, kind, literal("Receiving"), Measurement.id)
    receipt = receipt.join_from(Measurement, Operation).join(Assignment, Assignment.operation_id == Operation.id).where(
        Operation.kind == "receiving", Measurement.role == "input", Assignment.container_id.in_(ids),
        measured, gross.is_not(None))

    removed = select(
        SortingCollection.container_id, CollectionWeighing.gross_mg, CollectionWeighing.created_at,
        CollectionWeighing.evidence["kind"].as_string(), literal("Removed collection"), CollectionWeighing.id,
    ).join_from(CollectionWeighing, SortingCollection).where(SortingCollection.container_id.in_(ids))

    handled_vessel = HandlingPlan.data["destination_id"].as_string()
    handled = select(
        handled_vessel, Measurement.mass_mg, stamp, kind,
        case((Measurement.role == "gross", "Weight adjustment"), else_="Packaging"), Measurement.id,
    ).join_from(Measurement, HandlingPlan, HandlingPlan.operation_id == Measurement.operation_id).where(
        handled_vessel.in_(ids), measured, Measurement.role.in_(("gross", "remaining_gross")))

    # The zeroed-scale receiving workflow captured net mass and the tare at that time.
    tare = cast(evidence["registered_tare_mg"].as_string(), BigInteger)
    calculated_source = "Receiving (net plus tare)"
    calculated = select(vessel, Measurement.mass_mg + tare, stamp, kind, literal(calculated_source), Measurement.id).where(
        vessel.in_(ids), measured, evidence["scale_zeroed_confirmation"].as_boolean().is_(True), tare.is_not(None))

    history = union_all(final, receipt, removed, handled, calculated).subquery()
    fallback = (history.c.source == calculated_source).label("calculated")
    rank = func.row_number().over(partition_by=history.c.container_id,
                                  order_by=(fallback.asc(), history.c.recorded_at.desc(), history.c.id.desc()))
    ranked = select(history, fallback, rank.label("position")).subquery()
    rows = session.execute(select(ranked).where(ranked.c.position == 1)).mappings()
    return {row.container_id: row for row in rows}
