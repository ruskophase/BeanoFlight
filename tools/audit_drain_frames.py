"""Read-only comparison of camera cadence and runner frame indices at feed stop."""

import argparse
import json
import sqlite3
from pathlib import Path


def adjacent(db, job, boundary, kind, previous):
    comparison, order = ("<", "DESC") if previous else (">", "ASC")
    row = db.execute(
        f"SELECT data FROM events WHERE job_id=? AND kind=? AND sequence {comparison} ? ORDER BY sequence {order} LIMIT 1",
        (job, kind, boundary),
    ).fetchone()
    return json.loads(row[0]) if row else None


def audit(journal):
    rows = []
    with sqlite3.connect(journal.resolve().as_uri() + "?mode=ro", uri=True) as db:
        for job, request in db.execute(
            "SELECT id, request FROM jobs WHERE state='completed' ORDER BY rowid"
        ):
            request = json.loads(request)
            if request.get("source") != "live":
                continue
            boundaries = db.execute(
                "SELECT sequence FROM events WHERE job_id=? AND kind='state' AND json_extract(data,'$.state')='draining'",
                (job,),
            ).fetchall()
            for (boundary,) in boundaries:
                before, after = (
                    adjacent(db, job, boundary, "observations", previous)
                    for previous in (True, False)
                )
                result = {"job": job, "drain_event_sequence": boundary}
                rows.append(result)
                if not before or not after:
                    result["status"] = "observations unavailable on one side"
                    continue
                hz = request["settings"]["cameras"]["frame_rate_hz"]
                elapsed_ms = (after["timestamp_ns"] - before["timestamp_ns"]) / 1e6
                advances = after["frame_index"] - before["frame_index"]
                result.update(
                    status="bracketed",
                    frame_rate_hz=hz,
                    source_interval_ms=elapsed_ms,
                    runner_frames_advanced=advances,
                    inferred_skips=round(elapsed_ms * hz / 1000) - advances,
                )
                # Measurement events can be posted after exit. Choose by source frame index.
                bracket = []
                for previous, anchor in ((True, before), (False, after)):
                    comparison, order = ("<=", "DESC") if previous else (">=", "ASC")
                    row = db.execute(
                        f"""SELECT json_extract(data,'$.right_frame_index'),json_extract(data,'$.frame_index')
                            FROM events WHERE job_id=? AND kind='measurement'
                            AND json_extract(data,'$.right_frame_index') IS NOT NULL
                            AND json_extract(data,'$.frame_index') {comparison} ?
                            ORDER BY json_extract(data,'$.frame_index') {order} LIMIT 1""",
                        (job, anchor["frame_index"]),
                    ).fetchone()
                    if row and row[0] is not None:
                        bracket.append(row)
                if len(bracket) == 2:
                    (r0, f0), (r1, f1) = bracket
                    result.update(
                        right_sequence_skips_in_measurement_bracket=(r1 - r0)
                        - (f1 - f0),
                        measurement_bracket_frames=[f0, f1],
                    )
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    print(json.dumps(audit(parser.parse_args().journal), indent=2))
