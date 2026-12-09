"""Exact answers on hand-built shifts."""

from __future__ import annotations

import pytest

from line_loss_analyzer import pipeline
from line_loss_analyzer.oracle import compare_with_sql

from .helpers import at, hand_shift, make_plant, tree_row

SHIFT = "2025-01-06-A"


@pytest.fixture(scope="module")
def hand():
    return hand_shift()


def test_worked_example_minutes(hand):
    r = tree_row(hand, "shift", SHIFT)
    assert r["calendar_s"] == 480 * 60
    assert r["planned_s"] == 30 * 60
    assert r["ppt_s"] == 450 * 60
    assert r["availability_loss_s"] == 35 * 60  # the breakdown counts only 10 of its 30 minutes
    assert r["breakdown_s"] == 10 * 60
    assert r["changeover_s"] == 25 * 60
    assert r["run_s"] == 415 * 60
    assert r["performance_loss_s"] == 25 * 60
    assert r["minor_stop_s"] == 3 * 60
    assert r["speed_loss_s"] == 22 * 60
    assert r["quality_loss_s"] == 5 * 60
    assert r["fully_productive_s"] == 385 * 60
    assert (r["total_count"], r["reject_count"]) == (23_400, 300)


def test_worked_example_ratios(hand):
    r = tree_row(hand, "shift", SHIFT)
    assert round(r["availability"], 4) == 0.9222
    assert round(r["performance"], 4) == 0.9398
    assert round(r["quality"], 4) == 0.9872
    assert round(r["oee"], 4) == 0.8556
    assert abs(r["oee"] - r["availability"] * r["performance"] * r["quality"]) < 1e-12


def test_worked_example_passes_every_assertion(hand):
    results = pipeline.run_assertions(hand)
    assert [r.name for r in results if not r.passed] == []
    assert len(results) == 6


def test_oracle_agrees_on_worked_example(hand):
    assert compare_with_sql(hand, "L1", at(6), at(14)) == []


def test_day_grain_matches_single_shift(hand):
    day = tree_row(hand, "day", "2025-01-06")
    shift = tree_row(hand, "shift", SHIFT)
    for column in ("ppt_s", "run_s", "total_count", "fully_productive_s", "oee"):
        assert day[column] == shift[column]


def test_order_grain_matches_single_shift(hand):
    order = tree_row(hand, "order", "PO-1")
    assert order["sku"] == "T-60"
    assert order["fully_productive_s"] == 385 * 60


def test_breakdown_across_shift_change_is_split():
    con = make_plant(
        shifts=[("2025-01-06-A", at(6), at(14)), ("2025-01-06-B", at(14), at(22))],
        events=[
            ("L1", at(6), "RUNNING", None),
            ("L1", at(13, 50), "STOPPED", "BRK-MECH"),
            ("L1", at(14, 20), "RUNNING", None),
        ],
        orders=[("L1", "PO-1", "T-60", at(6), at(22))],
    )
    assert tree_row(con, "shift", "2025-01-06-A")["breakdown_s"] == 10 * 60
    assert tree_row(con, "shift", "2025-01-06-B")["breakdown_s"] == 20 * 60
    assert compare_with_sql(con, "L1", at(6), at(22)) == []


def test_event_spanning_order_change_is_split_by_order():
    con = make_plant(
        shifts=[("2025-01-06-A", at(6), at(14))],
        events=[
            ("L1", at(6), "RUNNING", None),
            ("L1", at(9, 50), "STOPPED", "CHG-FORMAT"),
            ("L1", at(10, 20), "RUNNING", None),
        ],
        orders=[("L1", "PO-1", "T-60", at(6), at(10)), ("L1", "PO-2", "T-60", at(10), at(14))],
    )
    assert tree_row(con, "order", "PO-1")["changeover_s"] == 10 * 60
    assert tree_row(con, "order", "PO-2")["changeover_s"] == 20 * 60


def test_counter_reset_adds_the_new_reading():
    reads = [
        ("L1", at(6, 0), 1000, 0),
        ("L1", at(6, 1), 1300, 0),
        ("L1", at(6, 2), 50, 0),
        ("L1", at(6, 3), 350, 0),
    ]
    con = make_plant(
        shifts=[("2025-01-06-A", at(6), at(6, 3))],
        events=[("L1", at(6), "RUNNING", None)],
        orders=[("L1", "PO-1", "T-60", at(6), at(6, 3))],
        reads=reads,
    )
    deltas = con.execute("SELECT ts, total_delta FROM counter_deltas ORDER BY ts").fetchall()
    assert [d for _, d in deltas] == [300, 50, 300]
    assert sum(d for _, d in deltas) == 650
    assert con.execute(
        "SELECT SUM(total_count) FROM loss_tree WHERE grain = 'shift'"
    ).fetchone() == (650,)
    assert con.execute(
        "SELECT line_id, ts, counter, previous_reading, reading FROM counter_resets"
    ).fetchall() == [("L1", at(6, 2), "total", 1300, 50)]


def test_delta_is_attributed_to_the_interval_holding_t_minus_one_second():
    # A stop starts at 06:00:30. The read at 06:01:00 covers 06:00:00-06:01:00 and is attributed
    # to the interval containing 06:00:59, which is inside the stop.
    con = make_plant(
        shifts=[("2025-01-06-A", at(6), at(6, 5))],
        events=[
            ("L1", at(6), "RUNNING", None),
            ("L1", at(6, 0, 30), "STOPPED", "BRK-MECH"),
            ("L1", at(6, 3), "RUNNING", None),
        ],
        orders=[("L1", "PO-1", "T-60", at(6), at(6, 5))],
        reads=[("L1", at(6, m), 100 * m, 0) for m in range(6)],
    )
    rows = con.execute(
        """
        SELECT e.category, SUM(c.total_delta)
        FROM interval_counts c JOIN elementary e USING (line_id, start_ts)
        GROUP BY e.category ORDER BY e.category
        """
    ).fetchall()
    assert rows == [("breakdown", 300), ("running", 200)]


def test_planned_kinds_overlap_counts_time_once_with_stated_precedence():
    con = make_plant(
        shifts=[("2025-01-06-A", at(6), at(14))],
        events=[("L1", at(6), "RUNNING", None)],
        planned=[
            ("L1", at(10), at(10, 30), "break"),
            ("L1", at(10, 15), at(11), "planned_maintenance"),
        ],
        orders=[("L1", "PO-1", "T-60", at(6), at(14))],
    )
    kinds = con.execute(
        "SELECT planned_kind, SUM(duration_s) FROM elementary WHERE planned_kind IS NOT NULL "
        "GROUP BY 1 ORDER BY 1"
    ).fetchall()
    assert kinds == [("break", 30 * 60), ("planned_maintenance", 30 * 60)]
    assert tree_row(con, "shift", SHIFT)["planned_s"] == 60 * 60


def test_micro_stop_boundary_is_strict():
    events = [
        ("L1", at(6), "RUNNING", None),
        ("L1", at(7), "STOPPED", "ADJ-JAM"),
        ("L1", at(7, 1, 59), "RUNNING", None),  # 119 s: minor stop
        ("L1", at(8), "STOPPED", "ADJ-JAM"),
        ("L1", at(8, 2), "RUNNING", None),  # 120 s: an adjustment
    ]
    con = make_plant(
        shifts=[("2025-01-06-A", at(6), at(14))],
        events=events,
        orders=[("L1", "PO-1", "T-60", at(6), at(14))],
    )
    r = tree_row(con, "shift", SHIFT)
    assert (r["minor_stop_s"], r["adjustment_s"]) == (119, 120)


def test_stop_cut_by_a_break_is_judged_by_its_full_event():
    # A 60 s stop starting 30 s before a break: 30 s are planned, 30 s are a minor stop.
    # A 600 s stop starting 30 s before a break stays a breakdown for its unplanned part.
    events = [
        ("L1", at(6), "RUNNING", None),
        ("L1", at(9, 59, 30), "STOPPED", "ADJ-JAM"),
        ("L1", at(10, 0, 30), "RUNNING", None),
        ("L1", at(11, 59, 30), "STOPPED", "BRK-MECH"),
        ("L1", at(12, 9, 30), "RUNNING", None),
    ]
    con = make_plant(
        shifts=[("2025-01-06-A", at(6), at(14))],
        events=events,
        planned=[("L1", at(10), at(10, 30), "break"), ("L1", at(12), at(12, 30), "break")],
        orders=[("L1", "PO-1", "T-60", at(6), at(14))],
    )
    r = tree_row(con, "shift", SHIFT)
    assert r["minor_stop_s"] == 30
    assert r["breakdown_s"] == 30
    assert r["planned_s"] == 60 * 60
    assert compare_with_sql(con, "L1", at(6), at(14)) == []


def test_short_stop_over_a_shift_edge_is_a_minor_stop_on_both_sides():
    events = [
        ("L1", at(6), "RUNNING", None),
        ("L1", at(13, 59, 30), "STOPPED", "ADJ-JAM"),
        ("L1", at(14, 0, 30), "RUNNING", None),
    ]
    shifts = [("2025-01-06-A", at(6), at(14)), ("2025-01-06-B", at(14), at(22))]
    con = make_plant(shifts=shifts, events=events, orders=[("L1", "PO-1", "T-60", at(6), at(22))])
    assert tree_row(con, "shift", "2025-01-06-A")["minor_stop_s"] == 30
    assert tree_row(con, "shift", "2025-01-06-B")["minor_stop_s"] == 30
    wide = make_plant(
        shifts=shifts,
        events=events,
        orders=[("L1", "PO-1", "T-60", at(6), at(22))],
        micro_stop_seconds=30,
    )
    assert tree_row(wide, "shift", "2025-01-06-A")["adjustment_s"] == 30


def test_idle_is_unplanned_only_outside_planned_downtime():
    events = [
        ("L1", at(6), "RUNNING", None),
        ("L1", at(8), "IDLE", None),
        ("L1", at(8, 30), "RUNNING", None),
        ("L1", at(10), "IDLE", None),
        ("L1", at(10, 30), "RUNNING", None),
    ]
    con = make_plant(
        shifts=[("2025-01-06-A", at(6), at(14))],
        events=events,
        planned=[("L1", at(10), at(10, 30), "break")],
        orders=[("L1", "PO-1", "T-60", at(6), at(14))],
    )
    r = tree_row(con, "shift", SHIFT)
    assert r["idle_unplanned_s"] == 30 * 60
    assert r["planned_s"] == 30 * 60


def test_micro_stop_threshold_moves_time_but_not_oee():
    low, mid, high = (hand_shift(t) for t in (60, 120, 300))
    rows = [tree_row(c, "shift", SHIFT) for c in (low, mid, high)]
    assert rows[0]["minor_stop_s"] == 0  # 60 s stops are not shorter than 60 s
    assert rows[1]["minor_stop_s"] == 180
    avail = [r["availability_loss_s"] for r in rows]
    perf = [r["performance_loss_s"] for r in rows]
    assert avail == sorted(avail, reverse=True)
    assert perf == sorted(perf)
    assert max(abs(r["oee"] - rows[0]["oee"]) for r in rows) < 1e-12
