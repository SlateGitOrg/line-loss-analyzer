"""The full synthetic plant: everything the generator planted must be recovered from SQL."""

from __future__ import annotations

import csv
from datetime import datetime

import duckdb
import pytest

from line_loss_analyzer import pipeline, report
from line_loss_analyzer.oracle import compare_with_sql
from line_loss_analyzer.synth import ANOMALY_SKU, CATEGORIES, LINES

CATEGORY_COLUMNS = {
    "planned": "planned_s",
    "breakdown": "breakdown_s",
    "changeover": "changeover_s",
    "adjustment": "adjustment_s",
    "starved": "starved_s",
    "blocked": "blocked_s",
    "idle_unplanned": "idle_unplanned_s",
    "minor_stop": "minor_stop_s",
    "running": "running_s",
}


def test_every_assertion_passes_on_the_plant(plant):
    results = pipeline.run_assertions(plant)
    assert [(r.name, r.violations[:3]) for r in results if not r.passed] == []


def test_dataset_has_the_documented_size(plant_dir, plant):
    assert 55_000 <= plant.execute("SELECT COUNT(*) FROM state_events").fetchone()[0] <= 75_000
    assert plant.execute("SELECT COUNT(*) FROM counter_reads").fetchone()[0] == 4 * (42 * 1440 + 1)
    assert plant.execute("SELECT COUNT(DISTINCT sku) FROM skus").fetchone()[0] == 12
    rates = [r for (r,) in plant.execute("SELECT ideal_rate_per_min FROM skus").fetchall()]
    assert min(rates) == 80 and max(rates) == 400
    assert sum(f.stat().st_size for f in plant_dir.glob("*.csv")) < 15_000_000


def test_recovered_category_seconds_equal_truth_for_every_line_shift(plant, truth):
    rows = plant.execute("SELECT * FROM loss_tree WHERE grain = 'shift'").fetchall()
    names = [c[0] for c in plant.description]
    assert len(rows) == 4 * 42 * 3
    for values in rows:
        row = dict(zip(names, values, strict=True))
        expected = truth["shifts"][row["line_id"]][row["shift_id"]]
        recovered = {cat: row[col] for cat, col in CATEGORY_COLUMNS.items()}
        assert recovered == {cat: expected[cat] for cat in CATEGORIES}, row["group_key"]
        assert (row["total_count"], row["reject_count"]) == (
            expected["total_count"],
            expected["reject_count"],
        )


def test_loss_tree_identity_and_oee_product_hold_for_every_row(plant):
    total, bad = plant.execute(
        """
        SELECT COUNT(*),
               COUNT(*) FILTER (WHERE
                   CAST(ppt_s AS DECIMAL(18, 6)) <>
                       availability_loss_s + performance_loss_s + quality_loss_s
                       + fully_productive_s
                   OR abs(oee - availability * performance * quality) >= 1e-12)
        FROM loss_tree WHERE line_id IN ('L1', 'L2', 'L3', 'L4')
        """
    ).fetchone()
    assert (
        total
        == 4 * (126 + 42)
        + plant.execute("SELECT COUNT(*) FROM loss_tree WHERE grain = 'order'").fetchone()[0]
    )
    assert bad == 0


def test_every_second_of_the_window_is_accounted_for(plant):
    for line in LINES:
        seconds = plant.execute(
            "SELECT SUM(duration_s) FROM elementary WHERE line_id = ?", [line]
        ).fetchone()[0]
        assert seconds == 42 * 86400


def test_oracle_agrees_with_sql_on_l2_third_day(plant):
    start, end = datetime(2025, 1, 8, 6), datetime(2025, 1, 9, 6)
    assert compare_with_sql(plant, "L2", start, end) == []


def test_oracle_agrees_with_sql_across_a_sunday_with_no_orders(plant):
    # Day 7 (Sunday 2025-01-12) holds maintenance and, on L4, a shift without orders.
    start, end = datetime(2025, 1, 12, 6), datetime(2025, 1, 13, 6)
    assert compare_with_sql(plant, "L4", start, end) == []


def test_l3_largest_availability_loss_is_changeover(plant):
    row = plant.execute(
        """
        SELECT SUM(breakdown_s), SUM(changeover_s), SUM(adjustment_s), SUM(starved_s),
               SUM(blocked_s), SUM(idle_unplanned_s)
        FROM loss_tree WHERE grain = 'shift' AND line_id = 'L3'
        """
    ).fetchone()
    assert max(range(6), key=lambda i: row[i]) == 1
    assert row[1] > 1.5 * max(row[0], *row[2:])


def test_l3_monday_changeovers_run_twelve_minutes_longer(plant):
    monday, others = plant.execute(
        """
        SELECT AVG(i.duration_s) FILTER (WHERE isodow(CAST(sh.start_ts AS DATE)) = 1) / 60.0,
               AVG(i.duration_s) FILTER (WHERE isodow(CAST(sh.start_ts AS DATE)) <> 1) / 60.0
        FROM state_intervals AS i
        JOIN shifts AS sh ON i.start_ts >= sh.start_ts AND i.start_ts < sh.end_ts
        WHERE i.line_id = 'L3' AND i.reason_category = 'changeover'
        """
    ).fetchone()
    assert 10 <= monday - others <= 14
    found = report.changeover_overruns(plant)
    assert [(o.line_id, o.weekday) for o in found] == [("L3", "Monday")]


def test_l2_largest_loss_is_performance_and_mostly_minor_stops(plant):
    row = plant.execute(
        """
        SELECT SUM(performance_loss_s), SUM(minor_stop_s), SUM(breakdown_s), SUM(changeover_s),
               SUM(adjustment_s), SUM(starved_s), SUM(blocked_s), SUM(idle_unplanned_s),
               SUM(availability_loss_s)
        FROM loss_tree WHERE grain = 'shift' AND line_id = 'L2'
        """
    ).fetchone()
    performance, minor, largest_availability = row[0], row[1], max(row[2:8])
    assert performance > largest_availability
    assert performance > row[8]  # also larger than all availability losses together
    assert minor > performance / 2


def test_pareto_ranks_l2_minor_stops_first(plant):
    first, last, ppt, items = report.pareto_items(plant, "L2", 4)
    assert (str(first), str(last)) == ("2025-01-20", "2025-02-16")
    assert items[0].loss == "minor stops"
    assert [i.seconds for i in items] == sorted((i.seconds for i in items), reverse=True)
    assert ppt > 0


def test_exactly_the_planted_sku_is_flagged_for_performance_above_one(plant):
    flagged = plant.execute(
        "SELECT sku FROM sku_ideal_rate_check WHERE flagged ORDER BY sku"
    ).fetchall()
    assert flagged == [(ANOMALY_SKU,)]
    unflagged_max = plant.execute(
        "SELECT MAX(performance) FROM sku_ideal_rate_check WHERE NOT flagged"
    ).fetchone()[0]
    assert unflagged_max < 1


def test_performance_above_one_only_on_flagged_rows(plant):
    over = plant.execute(
        "SELECT COUNT(*), COUNT(*) FILTER (WHERE ideal_rate_anomaly) "
        "FROM loss_tree WHERE performance > 1"
    ).fetchone()
    assert over[0] > 0 and over[0] == over[1]
    order_rows = plant.execute(
        "SELECT DISTINCT sku FROM loss_tree WHERE grain = 'order' AND performance > 1"
    ).fetchall()
    assert order_rows == [(ANOMALY_SKU,)]


def test_counter_reset_is_reported_where_it_was_planted(plant, truth):
    planted = truth["planted"]["counter_reset"]
    rows = plant.execute(
        "SELECT line_id, ts, counter FROM counter_resets ORDER BY counter"
    ).fetchall()
    assert [(line, str(ts), c) for line, ts, c in rows] == [
        (planted["line_id"], planted["ts"], "reject"),
        (planted["line_id"], planted["ts"], "total"),
    ]
    assert planted["ts"] == "2025-01-22 10:42:00"


def test_thirty_breakdowns_overlap_planned_breaks(plant, truth):
    overlapping = plant.execute(
        """
        SELECT COUNT(DISTINCT (s.line_id, s.start_ts))
        FROM state_intervals s
        JOIN planned_downtime p ON p.line_id = s.line_id AND p.kind = 'break'
             AND s.start_ts < p.end_ts AND s.end_ts > p.start_ts
        WHERE s.reason_category = 'breakdown'
        """
    ).fetchone()[0]
    assert overlapping == 30 == truth["planted"]["breakdowns_overlapping_breaks"]


def test_sku_master_has_the_wrong_ideal_rate(plant_dir):
    with (plant_dir / "skus.csv").open() as f:
        master = {r["sku"]: int(r["ideal_rate_per_min"]) for r in csv.DictReader(f)}
    assert master[ANOMALY_SKU] == 240


def test_micro_stop_sensitivity_on_l2(plant, plant_db):
    rows = report.microstop_sensitivity(plant_db, "L2")
    assert [r.threshold for r in rows] == [60, 120, 300]
    avail = [r.availability_loss_s for r in rows]
    perf = [r.performance_loss_s for r in rows]
    assert avail == sorted(avail, reverse=True) and avail[0] > avail[2]
    assert perf == sorted(perf) and perf[0] < perf[2]
    assert max(abs(r.oee - rows[0].oee) for r in rows) < 1e-12
    whole = plant.execute(
        "SELECT SUM(fully_productive_s) / SUM(ppt_s) FROM loss_tree "
        "WHERE grain = 'shift' AND line_id = 'L2'"
    ).fetchone()[0]
    assert rows[1].oee == pytest.approx(float(whole), abs=1e-12)


def test_rerun_on_the_same_inputs_is_identical(plant_dir, tmp_path):
    db = tmp_path / "again.duckdb"
    assert all(r.passed for r in pipeline.build(plant_dir, db))
    query = "SELECT * FROM loss_tree ORDER BY grain, line_id, group_key"
    with duckdb.connect(str(db), read_only=True) as again:
        second = again.execute(query).fetchall()
    with duckdb.connect(str(plant_dir / "line-loss-analyzer.duckdb"), read_only=True) as first:
        assert first.execute(query).fetchall() == second
