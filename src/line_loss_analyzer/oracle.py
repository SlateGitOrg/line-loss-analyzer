"""A per-second brute-force labeller used to check the SQL layers second by second.

It reads the same input tables as the SQL pipeline but shares none of its code: for every second
it looks up the state event in force, any planned downtime covering the second, the shift and the
order, and applies the documented precedence directly. It is slow on purpose; use it on fixtures
and on a sampled line-day.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime

import duckdb

_EPOCH = datetime(1970, 1, 1)

Label = tuple[str, str | None, str | None]  # category, shift_id, order_id


def to_seconds(moment: datetime) -> int:
    """Plant-local timestamp as whole seconds since 1970-01-01 (no time zone involved)."""
    return int((moment - _EPOCH).total_seconds())


@dataclass(frozen=True)
class LineInputs:
    """One line's inputs as integer seconds."""

    line_id: str
    event_times: list[int]
    event_states: list[str]
    event_reasons: list[str | None]
    window_end: int
    planned: list[tuple[int, int, str]]
    shifts: list[tuple[int, int, str]]
    orders: list[tuple[int, int, str]]
    reason_category: dict[str, str]


def fetch_inputs(con: duckdb.DuckDBPyConnection, line_id: str) -> LineInputs:
    events = con.execute(
        "SELECT ts, state, reason_code FROM state_events WHERE line_id = ? ORDER BY ts", [line_id]
    ).fetchall()
    planned = con.execute(
        "SELECT start_ts, end_ts, kind FROM planned_downtime WHERE line_id = ?", [line_id]
    ).fetchall()
    shifts = con.execute("SELECT start_ts, end_ts, shift_id FROM shifts").fetchall()
    orders = con.execute(
        "SELECT start_ts, end_ts, order_id FROM production_orders WHERE line_id = ?", [line_id]
    ).fetchall()
    window_end = con.execute("SELECT MAX(end_ts) FROM shifts").fetchone()[0]
    reasons = dict(con.execute("SELECT code, category FROM reason_codes").fetchall())
    return LineInputs(
        line_id=line_id,
        event_times=[to_seconds(t) for t, _, _ in events],
        event_states=[s for _, s, _ in events],
        event_reasons=[r for _, _, r in events],
        window_end=to_seconds(window_end),
        planned=[(to_seconds(a), to_seconds(b), k) for a, b, k in planned],
        shifts=[(to_seconds(a), to_seconds(b), i) for a, b, i in shifts],
        orders=[(to_seconds(a), to_seconds(b), i) for a, b, i in orders],
        reason_category=reasons,
    )


def label_range(
    inputs: LineInputs, start: datetime, end: datetime, micro_stop_seconds: int = 120
) -> list[Label]:
    """Label every second in [start, end) with (category, shift_id, order_id)."""
    first, last = to_seconds(start), to_seconds(end)
    planned = [p for p in inputs.planned if p[0] < last and p[1] > first]
    shifts = [s for s in inputs.shifts if s[0] < last and s[1] > first]
    orders = [o for o in inputs.orders if o[0] < last and o[1] > first]
    labels: list[Label] = []
    for t in range(first, last):
        shift_id = next((i for a, b, i in shifts if a <= t < b), None)
        order_id = next((i for a, b, i in orders if a <= t < b), None)
        labels.append((_category(inputs, planned, t, micro_stop_seconds), shift_id, order_id))
    return labels


def _category(
    inputs: LineInputs, planned: list[tuple[int, int, str]], t: int, micro_stop_seconds: int
) -> str | None:
    if any(a <= t < b for a, b, _ in planned):
        return "planned"
    k = bisect_right(inputs.event_times, t) - 1
    if k < 0:
        return None
    state = inputs.event_states[k]
    if state == "RUNNING":
        return "running"
    if state == "IDLE":
        return "idle_unplanned"
    following = inputs.event_times[k + 1] if k + 1 < len(inputs.event_times) else inputs.window_end
    if following - inputs.event_times[k] < micro_stop_seconds:
        return "minor_stop"
    return inputs.reason_category.get(inputs.event_reasons[k] or "")


def sql_labels(
    con: duckdb.DuckDBPyConnection, line_id: str, start: datetime, end: datetime
) -> list[Label]:
    """The pipeline's elementary intervals expanded to one label per second in [start, end)."""
    first, last = to_seconds(start), to_seconds(end)
    labels: list[Label | None] = [None] * (last - first)
    rows = con.execute(
        """
        SELECT start_ts, end_ts, category, shift_id, order_id
        FROM elementary
        WHERE line_id = ? AND start_ts < ? AND end_ts > ?
        ORDER BY start_ts
        """,
        [line_id, end, start],
    ).fetchall()
    for a, b, category, shift_id, order_id in rows:
        lo, hi = max(to_seconds(a), first), min(to_seconds(b), last)
        for t in range(lo, hi):
            labels[t - first] = (category, shift_id, order_id)
    return [label if label is not None else ("<unlabelled>", None, None) for label in labels]


def compare_with_sql(
    con: duckdb.DuckDBPyConnection,
    line_id: str,
    start: datetime,
    end: datetime,
    micro_stop_seconds: int = 120,
) -> list[tuple[int, Label, Label]]:
    """Seconds where the oracle and the SQL labels disagree: (offset, oracle, sql)."""
    expected = label_range(fetch_inputs(con, line_id), start, end, micro_stop_seconds)
    actual = sql_labels(con, line_id, start, end)
    return [(i, e, a) for i, (e, a) in enumerate(zip(expected, actual, strict=True)) if e != a]
