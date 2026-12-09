"""Seeded synthetic plant: four packaging lines, PLC states, calendars and counters.

The generator paints every second of every line itself (state, reason, category) and writes the
PLC event stream, calendars and counter reads that a plant would export. The true seconds per
category per line-shift, and the true unit counts, go to ``truth.json``; the SQL layers must
recover them from the exported tables alone.

Planted patterns:

* L3 changeovers that start on a Monday run about 12 minutes longer.
* L2 has very frequent 30-90 s micro-stops, so performance is its largest loss.
* L1's counters restart on day 17 at 10:42.
* SKU ``CAN-355-SPK`` has an ideal rate in master data that is lower than what the line runs.
* 30 breakdowns start before a planned break and run into it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

DEFAULT_SEED = 17
DEFAULT_DAYS = 42
WINDOW_START = datetime(2025, 1, 6, 6, 0, 0)  # a Monday; day 1 begins with shift A
SHIFT_SECONDS = 8 * 3600
DAY_SECONDS = 86400
ANOMALY_SKU = "CAN-355-SPK"
RESET_DAY = 17
RESET_CLOCK = "10:42"
MICRO_STOP_DEFAULT = 120

CATEGORIES = (
    "running",
    "minor_stop",
    "breakdown",
    "changeover",
    "adjustment",
    "starved",
    "blocked",
    "idle_unplanned",
    "planned",
)
_CAT = {name: i for i, name in enumerate(CATEGORIES)}
_RUNNING, _STOPPED, _IDLE = 0, 1, 2
_STATE_NAMES = ("RUNNING", "STOPPED", "IDLE")

REASON_CODES = (
    ("BRK-MECH", "breakdown"),
    ("BRK-ELEC", "breakdown"),
    ("BRK-PNEU", "breakdown"),
    ("CHG-FORMAT", "changeover"),
    ("ADJ-JAM", "adjustment"),
    ("ADJ-SENSOR", "adjustment"),
    ("STV-UPSTREAM", "starved"),
    ("STV-CAPS", "starved"),
    ("BLK-DOWNSTREAM", "blocked"),
    ("BLK-PALLET", "blocked"),
)
_REASON_IDX = {code: i for i, (code, _) in enumerate(REASON_CODES)}
_REASONS_BY_CATEGORY: dict[str, list[str]] = {}
for _code, _category in REASON_CODES:
    _REASONS_BY_CATEGORY.setdefault(_category, []).append(_code)
_SMALL_CATEGORIES = ("adjustment", "starved", "blocked")

# (sku, ideal rate in master data, rate the line really runs at), units per minute.
SKUS = (
    ("BOT-250-STL", 180, 180),
    ("BOT-330-STL", 220, 220),
    ("BOT-500-STL", 160, 160),
    ("BOT-500-SPK", 150, 150),
    ("BOT-1L-STL", 100, 100),
    ("BOT-1L-SPK", 90, 90),
    ("BOT-1500-STL", 80, 80),
    ("CAN-250-STL", 400, 400),
    ("CAN-330-STL", 360, 360),
    (ANOMALY_SKU, 240, 312),
    ("CAN-440-STL", 320, 320),
    ("CAN-500-SPK", 280, 280),
)


@dataclass(frozen=True)
class LineProfile:
    """Behaviour of one line, in events per hour and fractions."""

    family: str
    micro_per_hour: float
    small_per_hour: float
    breakdown_per_hour: float
    idle_per_hour: float
    reject_rate: float
    break_offset_min: int
    monday_overrun: bool = False
    sunday_no_orders: bool = False
    planted_overlaps: int = 0
    counter_reset: bool = False


PROFILES = {
    "L1": LineProfile(
        "BOT", 5.5, 0.5, 0.05, 0.04, 0.012, 240, planted_overlaps=8, counter_reset=True
    ),
    "L2": LineProfile("BOT", 13.0, 0.5, 0.05, 0.04, 0.020, 255, planted_overlaps=7),
    "L3": LineProfile(
        "CAN", 5.5, 0.5, 0.05, 0.04, 0.015, 270, monday_overrun=True, planted_overlaps=8
    ),
    "L4": LineProfile(
        "CAN", 6.0, 0.5, 0.05, 0.04, 0.010, 225, sunday_no_orders=True, planted_overlaps=7
    ),
}
LINES = tuple(PROFILES)


@dataclass
class _Stop:
    start: int
    duration: int
    reason: str
    category: str


@dataclass
class _LineResult:
    events: list[tuple[int, int, str | None]]
    planned: list[tuple[int, int, str]]
    orders: list[tuple[int, int, str, str]]
    read_total: np.ndarray
    read_reject: np.ndarray
    truth_shifts: dict[str, dict[str, int]]
    overlap_breakdowns: int
    reset_read_index: int | None


def _fmt(seconds: np.ndarray) -> np.ndarray:
    base = np.datetime64(WINDOW_START, "s")
    stamps = base + np.asarray(seconds).astype("timedelta64[s]")
    text = np.datetime_as_string(stamps, unit="s")
    return np.char.replace(text, "T", " ")


def _ts(seconds: int) -> str:
    return (WINDOW_START + timedelta(seconds=int(seconds))).strftime("%Y-%m-%d %H:%M:%S")


def shift_calendar(days: int) -> list[tuple[str, int, int]]:
    """(shift_id, start second, end second) for every shift in the window."""
    rows = []
    for k in range(days * 3):
        day = (WINDOW_START + timedelta(days=k // 3)).date().isoformat()
        rows.append((f"{day}-{'ABC'[k % 3]}", k * SHIFT_SECONDS, (k + 1) * SHIFT_SECONDS))
    return rows


def _planned_windows(idx: int, profile: LineProfile, days: int) -> list[tuple[int, int, str]]:
    windows: list[tuple[int, int, str]] = []
    total = days * DAY_SECONDS
    for k in range(days * 3):
        start = k * SHIFT_SECONDS + profile.break_offset_min * 60
        windows.append((start, start + 1800, "break"))
    for day in range(days):
        if day % 7 != 6:  # window starts on a Monday, so day % 7 == 6 is a Sunday
            continue
        maint = day * DAY_SECONDS + (60 + 30 * idx) * 60
        windows.append((maint, maint + 7200, "planned_maintenance"))
        if profile.sunday_no_orders:
            gap = day * DAY_SECONDS + 8 * 3600
            windows.append((gap, gap + SHIFT_SECONDS, "no_orders"))
    return sorted((s, min(e, total), kind) for s, e, kind in windows if s < total)


def _build_orders(
    rng: np.random.Generator,
    line_id: str,
    profile: LineProfile,
    windows: list[tuple[int, int, str]],
    total: int,
) -> list[tuple[int, int, str, str]]:
    """Orders tile the timeline except where a no_orders window sits."""
    gaps = [(s, e) for s, e, kind in windows if kind == "no_orders"]
    segments, cursor = [], 0
    for gap_start, gap_end in gaps:
        segments.append((cursor, gap_start))
        cursor = gap_end
    segments.append((cursor, total))
    skus = [s for s, _, _ in SKUS if s.startswith(profile.family)]
    orders: list[tuple[int, int, str, str]] = []
    previous = ""
    for seg_start, seg_end in segments:
        t = seg_start
        while t < seg_end:
            end = min(t + int(rng.integers(4 * 60, 12 * 60 + 1)) * 60, seg_end)
            if seg_end - end < 120 * 60:
                end = seg_end
            choices = [s for s in skus if s != previous]
            sku = choices[int(rng.integers(len(choices)))]
            orders.append((t, end, f"{line_id}-PO-{len(orders) + 1:04d}", sku))
            previous = sku
            t = end
    return orders


def _reset_second() -> int:
    """Seconds from the window start to the read that first shows the restarted counter."""
    hh, mm = (int(x) for x in RESET_CLOCK.split(":"))
    return (RESET_DAY - 1) * DAY_SECONDS + (hh * 60 + mm) * 60 - 6 * 3600


def _weekday(second: int) -> int:
    """0 = Monday, by shift date. The window starts on a Monday at 06:00, the start of shift A,
    so a 02:00 Tuesday second still belongs to Monday's shift C."""
    return (second // DAY_SECONDS) % 7


def _simulate_line(idx: int, line_id: str, seed: int, days: int) -> _LineResult:
    profile = PROFILES[line_id]
    rng = np.random.default_rng([seed, idx])
    total = days * DAY_SECONDS
    hours = total / 3600

    windows = _planned_windows(idx, profile, days)
    orders = _build_orders(rng, line_id, profile, windows, total)

    plan = np.zeros(total, dtype=bool)
    for start, end, _ in windows:
        plan[start:end] = True
    occ = np.zeros(total, dtype=bool)  # changeovers and stops placed so far
    keepout = np.zeros(total, dtype=bool)  # the line runs undisturbed around the counter restart
    if profile.counter_reset and days >= RESET_DAY:
        reset_at = _reset_second()
        keepout[reset_at - 900 : reset_at + 900] = True
    stops: list[_Stop] = []

    def free(start: int, end: int, ignore_plan: bool = False) -> bool:
        lo, hi = max(start - 1, 0), min(end + 1, total)
        if occ[lo:hi].any() or keepout[lo:hi].any():
            return False
        return ignore_plan or not plan[lo:hi].any()

    def put(stop: _Stop) -> None:
        occ[stop.start : stop.start + stop.duration] = True
        stops.append(stop)

    # Changeovers sit at each order start; one that would run into planned time starts after it.
    blocked = plan | keepout
    for start, _, _, _ in orders:
        if start == 0:
            continue
        minutes = float(np.clip(rng.normal(25, 1.5), 18, 35))
        if profile.monday_overrun and _weekday(start) == 0:
            minutes += float(rng.uniform(11.5, 12.5))
        duration = int(minutes * 60)
        at = start
        while blocked[at : at + duration].any():
            at = at + int(np.flatnonzero(blocked[at : at + duration])[-1]) + 1
        put(_Stop(at, duration, "CHG-FORMAT", "changeover"))

    # Breakdowns that start before a planned break and run into it.
    breaks = [(s, e) for s, e, kind in windows if kind == "break"]
    placed = 0
    overlap_target = min(profile.planted_overlaps, len(breaks))
    for pick in rng.permutation(len(breaks)):
        if placed >= overlap_target:
            break
        b_start, _ = breaks[int(pick)]
        lead = int(rng.uniform(5, 20) * 60)
        duration = lead + int(rng.uniform(8, 40) * 60)
        start = b_start - lead
        if start > 0 and free(start, start + duration, ignore_plan=True):
            reason = _REASONS_BY_CATEGORY["breakdown"][int(rng.integers(3))]
            put(_Stop(start, duration, reason, "breakdown"))
            placed += 1

    def scatter(per_hour: float, draw) -> None:
        for _ in range(int(rng.poisson(per_hour * hours))):
            stop = draw()
            for _attempt in range(12):
                start = int(rng.integers(1, total - stop.duration - 1))
                if free(start, start + stop.duration):
                    put(_Stop(start, stop.duration, stop.reason, stop.category))
                    break

    def breakdown() -> _Stop:
        duration = int(np.clip(rng.lognormal(np.log(20 * 60), 0.5), 6 * 60, 120 * 60))
        reason = _REASONS_BY_CATEGORY["breakdown"][int(rng.integers(3))]
        return _Stop(0, duration, reason, "breakdown")

    def small(low: int, high: int):
        def draw() -> _Stop:
            category = _SMALL_CATEGORIES[int(rng.integers(3))]
            reasons = _REASONS_BY_CATEGORY[category]
            reason = reasons[int(rng.integers(len(reasons)))]
            return _Stop(0, int(rng.integers(low, high + 1)), reason, category)

        return draw

    idle: list[tuple[int, int]] = []
    for _ in range(int(rng.poisson(profile.idle_per_hour * hours))):
        duration = int(rng.integers(15 * 60, 60 * 60 + 1))
        for _attempt in range(12):
            start = int(rng.integers(1, total - duration - 1))
            if free(start, start + duration):
                occ[start : start + duration] = True
                idle.append((start, duration))
                break

    scatter(profile.breakdown_per_hour, breakdown)
    scatter(profile.small_per_hour, small(150, 600))
    scatter(profile.micro_per_hour, small(30, 90))

    # Paint the timeline. Later paints win; planned time is applied to the category last.
    state = np.zeros(total, dtype=np.int8)
    reason = np.full(total, -1, dtype=np.int8)
    segment = np.zeros(total, dtype=np.int32)
    category = np.full(total, _CAT["running"], dtype=np.int8)
    next_segment = 1

    def paint(start: int, end: int, st: int, rs: int, cat: str | None) -> None:
        nonlocal next_segment
        state[start:end] = st
        reason[start:end] = rs
        segment[start:end] = next_segment
        if cat is not None:
            category[start:end] = _CAT[cat]
        next_segment += 1

    for start, end, _ in windows:
        paint(start, end, _IDLE, -1, None)
    for stop in stops:
        cat = "minor_stop" if stop.duration < MICRO_STOP_DEFAULT else stop.category
        paint(stop.start, stop.start + stop.duration, _STOPPED, _REASON_IDX[stop.reason], cat)
    for start, duration in idle:
        paint(start, start + duration, _IDLE, -1, "idle_unplanned")
    category[plan] = _CAT["planned"]

    changes = np.flatnonzero(segment[1:] != segment[:-1]) + 1
    starts = np.concatenate(([0], changes))
    events = [
        (
            int(s),
            int(state[s]),
            REASON_CODES[int(reason[s])][0] if reason[s] >= 0 else None,
        )
        for s in starts
    ]

    # Production: units per second while RUNNING, an integer count per second.
    rate = np.zeros(total)
    true_rates = {sku: float(true_rate) for sku, _, true_rate in SKUS}
    for start, end, _, sku in orders:
        factor = float(rng.uniform(0.90, 0.97))
        rate[start:end] = true_rates[sku] * factor / 60.0
    rate[state != _RUNNING] = 0.0
    cumulative = np.floor(np.cumsum(rate)).astype(np.int64)
    minutes = total // 60
    at_reads = np.concatenate(([0], cumulative[59::60][:minutes]))
    units = np.diff(at_reads)
    rejects = rng.binomial(units, profile.reject_rate).astype(np.int64)

    base_total = int(rng.integers(50_000, 900_000))
    base_reject = int(rng.integers(500, 9_000))
    read_total = base_total + np.concatenate(([0], np.cumsum(units)))
    read_reject = base_reject + np.concatenate(([0], np.cumsum(rejects)))
    reset_index = None
    if profile.counter_reset and days >= RESET_DAY:
        reset_index = _reset_second() // 60
        # The counters restart just after read reset_index - 1, so the first read after the
        # restart shows exactly the units counted since.
        read_total[reset_index:] = np.cumsum(units[reset_index - 1 :])
        read_reject[reset_index:] = np.cumsum(rejects[reset_index - 1 :])

    truth: dict[str, dict[str, int]] = {}
    for k, (shift_id, s0, s1) in enumerate(shift_calendar(days)):
        counts = np.bincount(category[s0:s1], minlength=len(CATEGORIES))
        row = {name: int(counts[i]) for i, name in enumerate(CATEGORIES)}
        m0, m1 = k * (SHIFT_SECONDS // 60), (k + 1) * (SHIFT_SECONDS // 60)
        row["total_count"] = int(units[m0:m1].sum())
        row["reject_count"] = int(rejects[m0:m1].sum())
        truth[shift_id] = row

    overlapping = sum(1 for s in stops if s.category == "breakdown" and _hits_break(s, breaks))
    named_events = [(t, _STATE_NAMES[st], rs) for t, st, rs in events]
    return _LineResult(
        named_events, windows, orders, read_total, read_reject, truth, overlapping, reset_index
    )


def _hits_break(stop: _Stop, breaks: list[tuple[int, int]]) -> bool:
    end = stop.start + stop.duration
    return any(stop.start < b_end and end > b_start for b_start, b_end in breaks)


def generate(out_dir: Path, seed: int = DEFAULT_SEED, days: int = DEFAULT_DAYS) -> dict:
    """Write the input CSVs and ``truth.json`` to ``out_dir``; return a summary."""
    if days < 7:
        raise ValueError("days must be at least 7 so every weekly pattern appears")
    out_dir.mkdir(parents=True, exist_ok=True)
    total = days * DAY_SECONDS
    results = {line: _simulate_line(i, line, seed, days) for i, line in enumerate(LINES)}

    def write(name: str, header: str, rows) -> int:
        lines = [header, *rows]
        (out_dir / name).write_text("\n".join(lines) + "\n")
        return len(lines) - 1

    event_rows = (
        f"{line},{_ts(t)},{state},{rs or ''}"
        for line in LINES
        for t, state, rs in results[line].events
    )
    n_events = write("state_events.csv", "line_id,ts,state,reason_code", event_rows)
    write("reason_codes.csv", "code,category", (f"{c},{k}" for c, k in REASON_CODES))
    write(
        "planned_downtime.csv",
        "line_id,start_ts,end_ts,kind",
        (
            f"{line},{_ts(s)},{_ts(e)},{kind}"
            for line in LINES
            for s, e, kind in results[line].planned
        ),
    )
    write(
        "shifts.csv",
        "shift_id,start_ts,end_ts",
        (f"{sid},{_ts(s)},{_ts(e)}" for sid, s, e in shift_calendar(days)),
    )
    read_times = _fmt(np.arange(0, total + 1, 60))
    read_rows = (
        f"{line},{t},{a},{b}"
        for line in LINES
        for t, a, b in zip(
            read_times.tolist(),
            results[line].read_total.tolist(),
            results[line].read_reject.tolist(),
            strict=True,
        )
    )
    n_reads = write("counter_reads.csv", "line_id,ts,total_counter,reject_counter", read_rows)
    write(
        "production_orders.csv",
        "line_id,order_id,sku,start_ts,end_ts",
        (
            f"{line},{oid},{sku},{_ts(s)},{_ts(e)}"
            for line in LINES
            for s, e, oid, sku in results[line].orders
        ),
    )
    write("skus.csv", "sku,ideal_rate_per_min", (f"{s},{ideal}" for s, ideal, _ in SKUS))

    reset_line = next(line for line in LINES if PROFILES[line].counter_reset)
    reset_index = results[reset_line].reset_read_index
    truth = {
        "seed": seed,
        "days": days,
        "window_start": _ts(0),
        "window_end": _ts(total),
        "categories": list(CATEGORIES),
        "micro_stop_seconds": MICRO_STOP_DEFAULT,
        "shifts": {line: results[line].truth_shifts for line in LINES},
        "planted": {
            "monday_changeover_overrun": {"line_id": "L3", "minutes": 12},
            "micro_stop_heavy_line": "L2",
            "counter_reset": (
                {"line_id": reset_line, "ts": _ts(reset_index * 60)} if reset_index else None
            ),
            "ideal_rate_anomaly_sku": ANOMALY_SKU,
            "breakdowns_overlapping_breaks": sum(r.overlap_breakdowns for r in results.values()),
        },
    }
    (out_dir / "truth.json").write_text(json.dumps(truth, indent=1, sort_keys=True) + "\n")
    return {
        "lines": len(LINES),
        "days": days,
        "state_events": n_events,
        "counter_reads": n_reads,
        "orders": sum(len(r.orders) for r in results.values()),
        "skus": len(SKUS),
        "breakdowns_overlapping_breaks": truth["planted"]["breakdowns_overlapping_breaks"],
    }
