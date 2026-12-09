"""Hand-built plants for exact-answer tests."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta

import duckdb

from line_loss_analyzer import pipeline

DAY = datetime(2025, 1, 6)

REASONS = (
    ("BRK-MECH", "breakdown"),
    ("CHG-FORMAT", "changeover"),
    ("ADJ-JAM", "adjustment"),
    ("STV-UPSTREAM", "starved"),
    ("BLK-PALLET", "blocked"),
)


def at(hour: int, minute: int = 0, second: int = 0, day: int = 0) -> datetime:
    return DAY + timedelta(days=day, hours=hour, minutes=minute, seconds=second)


def make_plant(
    *,
    shifts: Sequence[tuple[str, datetime, datetime]],
    events: Iterable[tuple[str, datetime, str, str | None]],
    planned: Iterable[tuple[str, datetime, datetime, str]] = (),
    orders: Iterable[tuple[str, str, str, datetime, datetime]] = (),
    reads: Iterable[tuple[str, datetime, int, int]] = (),
    skus: Iterable[tuple[str, int]] = (("T-60", 60),),
    reasons: Iterable[tuple[str, str]] = REASONS,
    micro_stop_seconds: int = 120,
    run: bool = True,
) -> duckdb.DuckDBPyConnection:
    """An in-memory DuckDB with the inputs loaded and (by default) all layers run."""
    con = duckdb.connect()
    pipeline.create_inputs(con)
    pipeline.insert_rows(con, "shifts", shifts)
    pipeline.insert_rows(con, "state_events", events)
    pipeline.insert_rows(con, "planned_downtime", planned)
    pipeline.insert_rows(con, "production_orders", orders)
    pipeline.insert_rows(con, "counter_reads", reads)
    pipeline.insert_rows(con, "skus", skus)
    pipeline.insert_rows(con, "reason_codes", reasons)
    if run:
        pipeline.run_layers(con, micro_stop_seconds)
    return con


def hand_shift(micro_stop_seconds: int = 120) -> duckdb.DuckDBPyConnection:
    """Shift 06:00-14:00 with every loss of the worked example.

    Break 10:00-10:30, breakdown 09:50-10:20, changeover 12:00-12:25, three 60 s micro-stops,
    ideal rate 60 units per minute, 23,400 units counted and 300 rejected.
    """
    stops = [
        (at(8), at(8, 1), "ADJ-JAM"),
        (at(9), at(9, 1), "ADJ-JAM"),
        (at(11), at(11, 1), "STV-UPSTREAM"),
        (at(9, 50), at(10, 20), "BRK-MECH"),
        (at(12), at(12, 25), "CHG-FORMAT"),
    ]
    events: list[tuple[str, datetime, str, str | None]] = [("L1", at(6), "RUNNING", None)]
    for start, end, reason in sorted(stops):
        events.append(("L1", start, "STOPPED", reason))
        # The breakdown ends inside the break; the line then sits idle until the break ends.
        if reason == "BRK-MECH":
            events.append(("L1", end, "IDLE", None))
            events.append(("L1", at(10, 30), "RUNNING", None))
        else:
            events.append(("L1", end, "RUNNING", None))

    def producing(minute_start: datetime) -> bool:
        if at(9, 50) <= minute_start < at(10, 30) or at(12) <= minute_start < at(12, 25):
            return False
        return minute_start not in {at(8), at(9), at(11)}

    minutes = [at(6) + timedelta(minutes=m) for m in range(480)]
    live = [m for m in minutes if producing(m)]
    assert len(live) == 412
    units = {m: 56 + (1 if i < 328 else 0) for i, m in enumerate(live)}
    rejects = {m: 1 if i < 300 else 0 for i, m in enumerate(live)}
    assert sum(units.values()) == 23_400 and sum(rejects.values()) == 300
    total, reject = 5_000, 100
    reads = [("L1", at(6), total, reject)]
    for m in minutes:
        total += units.get(m, 0)
        reject += rejects.get(m, 0)
        reads.append(("L1", m + timedelta(minutes=1), total, reject))
    return make_plant(
        shifts=[("2025-01-06-A", at(6), at(14))],
        events=events,
        planned=[("L1", at(10), at(10, 30), "break")],
        orders=[("L1", "PO-1", "T-60", at(6), at(14))],
        reads=reads,
        micro_stop_seconds=micro_stop_seconds,
    )


def tree_row(con: duckdb.DuckDBPyConnection, grain: str, key: str) -> dict:
    cursor = con.execute(
        "SELECT * FROM loss_tree WHERE grain = ? AND group_key = ? AND line_id = 'L1'",
        [grain, key],
    )
    names = [c[0] for c in cursor.description]
    return dict(zip(names, cursor.fetchone(), strict=True))
