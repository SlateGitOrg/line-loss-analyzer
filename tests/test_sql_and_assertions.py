"""SQL file hygiene and proof that each assertion can actually fail."""

from __future__ import annotations

import pytest
import sqlglot
from sqlglot import exp

from line_loss_analyzer import pipeline

from .helpers import at, make_plant


@pytest.mark.parametrize("path", pipeline.sql_files(), ids=lambda p: p.name)
def test_sql_file_parses_with_sqlglot(path):
    statements = sqlglot.parse(
        path.read_text(), read="duckdb", error_level=sqlglot.ErrorLevel.RAISE
    )
    parsed = [s for s in statements if s is not None]
    assert parsed
    assert not any(isinstance(s, exp.Command) for s in parsed), f"{path.name} has an opaque command"


def test_layers_are_numbered_in_execution_order():
    names = [p.name for p in pipeline.sql_files()]
    layer_names = [n for n in names if n[:2].isdigit()]
    assert layer_names == sorted(layer_names)
    assert layer_names[0] == "10_inputs.sql"


def _plant(events, **kwargs):
    return make_plant(
        shifts=[("2025-01-06-A", at(6), at(14))],
        events=events,
        orders=kwargs.pop("orders", [("L1", "PO-1", "T-60", at(6), at(14))]),
        **kwargs,
    )


def _failed(con) -> dict[str, tuple]:
    return {r.name: r.violations for r in pipeline.run_assertions(con) if not r.passed}


def test_clean_plant_has_no_violations():
    assert _failed(_plant([("L1", at(6), "RUNNING", None)])) == {}


def test_tiling_assertion_reports_a_gap():
    con = _plant(
        [("L1", at(6), "RUNNING", None), ("L1", at(9), "STOPPED", "BRK-MECH")]
        + [("L1", at(9, 30), "RUNNING", None)]
    )
    con.execute("DELETE FROM elementary WHERE start_ts = ?", [at(9)])
    problems = {p for p, _, _ in _failed(con)["a1_tiling"]}
    assert problems == {"gap_or_overlap"}


def test_tiling_assertion_reports_an_overlap():
    con = _plant([("L1", at(6), "RUNNING", None)])
    con.execute("INSERT INTO elementary SELECT * FROM elementary")
    assert "a1_tiling" in _failed(con)


def test_unknown_reason_code_is_reported_as_unlabelled():
    con = _plant(
        [
            ("L1", at(6), "RUNNING", None),
            ("L1", at(9), "STOPPED", "NO-SUCH-CODE"),
            ("L1", at(9, 30), "RUNNING", None),
        ]
    )
    assert {p for p, _, _ in _failed(con)["a6_inputs"]} == {"missing_category"}


def test_order_gap_outside_planned_time_is_reported():
    con = _plant(
        [("L1", at(6), "RUNNING", None)],
        orders=[("L1", "PO-1", "T-60", at(6), at(12))],
    )
    assert {p for p, _, _ in _failed(con)["a6_inputs"]} == {"missing_order"}


def test_order_gap_inside_planned_time_is_fine():
    con = _plant(
        [("L1", at(6), "RUNNING", None), ("L1", at(12), "IDLE", None)],
        orders=[("L1", "PO-1", "T-60", at(6), at(12))],
        planned=[("L1", at(12), at(14), "no_orders")],
    )
    assert _failed(con) == {}


def test_duplicate_state_event_is_reported():
    con = _plant([("L1", at(6), "RUNNING", None), ("L1", at(6), "IDLE", None)])
    assert "duplicate_state_event" in {p for p, _, _ in _failed(con)["a6_inputs"]}


def _fast_plant():
    # 400 units per minute against an ideal rate of 60 per minute.
    return make_plant(
        shifts=[("2025-01-06-A", at(6), at(6, 2))],
        events=[("L1", at(6), "RUNNING", None)],
        orders=[("L1", "PO-1", "T-60", at(6), at(6, 2))],
        reads=[("L1", at(6, m), 400 * m, 0) for m in range(3)],
    )


def test_ideal_rate_anomaly_flags_the_row_and_passes_the_assertion():
    con = _fast_plant()
    assert con.execute("SELECT sku, flagged FROM sku_ideal_rate_check").fetchall() == [
        ("T-60", True)
    ]
    assert con.execute(
        "SELECT BOOL_AND(ideal_rate_anomaly) FROM loss_tree WHERE performance > 1"
    ).fetchone() == (True,)
    assert _failed(con) == {}


def test_unflagged_performance_above_one_is_reported():
    con = _fast_plant()
    con.execute("UPDATE loss_tree SET ideal_rate_anomaly = FALSE")
    problems = {p for p, _, _ in _failed(con)["a5_ideal_rate_flag"]}
    assert problems == {"performance_above_one_unflagged"}


def test_broken_closure_is_reported():
    con = _fast_plant()
    con.execute("UPDATE loss_tree SET fully_productive_s = fully_productive_s + 1")
    assert "a3_closure" in _failed(con)


def test_oee_that_is_not_the_product_is_reported():
    con = _fast_plant()
    con.execute("UPDATE loss_tree SET oee = oee * 0.99")
    assert {p for p, _, _ in _failed(con)["a4_oee_product"]} == {"oee_not_product"}


def test_negative_threshold_and_unknown_table_are_rejected():
    con = _plant([("L1", at(6), "RUNNING", None)], run=False)
    with pytest.raises(ValueError, match="micro_stop_seconds"):
        pipeline.run_layers(con, -1)
    with pytest.raises(ValueError, match="unknown input table"):
        pipeline.insert_rows(con, "elementary", [("x",)])


def test_missing_input_file_is_named(tmp_path):
    import duckdb

    with duckdb.connect() as con, pytest.raises(FileNotFoundError, match="state_events.csv"):
        pipeline.load_csv_dir(con, tmp_path)


def _problems(con, name):
    return {p for p, _, _ in _failed(con)[name]}


def test_category_sum_that_misses_calendar_time_is_reported():
    con = _fast_plant()
    con.execute("UPDATE loss_tree SET running_s = running_s - 1 WHERE grain = 'shift'")
    assert "categories_vs_calendar" in _problems(con, "a2_categories_sum")


def test_shift_calendar_mismatch_is_reported():
    con = _fast_plant()
    # Keep the row internally consistent so only the shift-calendar check can fire.
    con.execute(
        "UPDATE loss_tree SET calendar_s = calendar_s + 1, running_s = running_s + 1 "
        "WHERE grain = 'shift'"
    )
    assert _problems(con, "a2_categories_sum") == {"shift_calendar_mismatch"}


def test_interval_without_state_is_reported():
    con = _plant([("L1", at(6), "RUNNING", None)])
    con.execute("UPDATE elementary SET state = NULL")
    assert "missing_state" in _problems(con, "a6_inputs")


def test_interval_without_shift_is_reported():
    con = _plant([("L1", at(6), "RUNNING", None)])
    con.execute("UPDATE elementary SET shift_id = NULL")
    assert "missing_shift" in _problems(con, "a6_inputs")


def test_counts_in_an_interval_without_an_order_are_reported():
    con = _plant(
        [("L1", at(6), "RUNNING", None)],
        orders=[("L1", "PO-1", "T-60", at(6), at(12))],
        reads=[("L1", at(13, m), 60 * m, 0) for m in range(3)],
    )
    assert "counts_without_order" in _problems(con, "a6_inputs")


def test_order_with_unknown_sku_is_reported():
    con = _plant(
        [("L1", at(6), "RUNNING", None)],
        orders=[("L1", "PO-1", "NO-SKU", at(6), at(14))],
    )
    assert "order_without_sku_rate" in _problems(con, "a6_inputs")


def test_counted_units_lost_in_attribution_are_reported():
    con = _fast_plant()
    con.execute("DELETE FROM interval_counts WHERE total_delta > 0")
    assert "counts_lost" in _problems(con, "a6_inputs")


def test_closure_failure_names_the_broken_identity():
    con = _fast_plant()
    con.execute("UPDATE loss_tree SET fully_productive_s = fully_productive_s + 1")
    assert "ppt_not_closed" in _problems(con, "a3_closure")


def test_run_time_that_is_not_running_plus_minor_stops_is_reported():
    con = _fast_plant()
    con.execute("UPDATE loss_tree SET run_s = run_s + 1")
    assert "run_time_split" in _problems(con, "a3_closure")


def test_empty_elementary_interval_is_reported():
    con = _plant([("L1", at(6), "RUNNING", None)])
    con.execute("UPDATE elementary SET end_ts = start_ts")
    assert "empty_interval" in _problems(con, "a1_tiling")


def test_timeline_that_starts_late_or_ends_early_is_reported():
    con = _plant([("L1", at(6), "RUNNING", None)])
    con.execute("UPDATE elementary SET start_ts = start_ts + INTERVAL 60 SECOND")
    assert "window_start" in _problems(con, "a1_tiling")
    con = _plant([("L1", at(6), "RUNNING", None)])
    con.execute("UPDATE elementary SET end_ts = end_ts - INTERVAL 60 SECOND")
    assert "window_end" in _problems(con, "a1_tiling")


def test_line_without_any_interval_is_reported():
    con = _plant([("L1", at(6), "RUNNING", None)])
    con.execute("DELETE FROM elementary")
    assert "line_without_intervals" in _problems(con, "a1_tiling")


def test_negative_fully_productive_time_is_reported():
    con = _fast_plant()
    con.execute("UPDATE loss_tree SET fully_productive_s = -1 WHERE grain = 'shift'")
    assert "negative_fully_productive" in _problems(con, "a3_closure")


def test_rejects_above_counted_output_are_reported():
    con = _fast_plant()
    con.execute("UPDATE loss_tree SET quality_loss_s = net_run_s + 1 WHERE grain = 'shift'")
    assert "quality_loss_above_net_run" in _problems(con, "a3_closure")


def test_negative_speed_loss_is_only_allowed_on_flagged_rows():
    con = _fast_plant()
    assert "negative_speed_loss_unflagged" not in _failed(con).get("a3_closure", ())
    con.execute("UPDATE loss_tree SET ideal_rate_anomaly = FALSE")
    assert "negative_speed_loss_unflagged" in _problems(con, "a3_closure")


def test_overlapping_orders_on_a_line_are_reported():
    con = _plant(
        [("L1", at(6), "RUNNING", None)],
        orders=[("L1", "PO-1", "T-60", at(6), at(11)), ("L1", "PO-2", "T-60", at(10), at(14))],
    )
    assert "orders_overlap" in _problems(con, "a6_inputs")


def test_overlapping_shifts_are_reported():
    con = make_plant(
        shifts=[("2025-01-06-A", at(6), at(14)), ("2025-01-06-B", at(13), at(22))],
        events=[("L1", at(6), "RUNNING", None)],
        orders=[("L1", "PO-1", "T-60", at(6), at(22))],
    )
    assert "shifts_overlap" in _problems(con, "a6_inputs")


def test_line_with_orders_but_no_state_events_is_reported_not_dropped():
    con = _plant(
        [("L1", at(6), "RUNNING", None)],
        orders=[("L1", "PO-1", "T-60", at(6), at(14)), ("L2", "PO-2", "T-60", at(6), at(14))],
    )
    assert con.execute("SELECT line_id FROM lines ORDER BY 1").fetchall() == [("L1",), ("L2",)]
    assert "line_without_state_events" in _problems(con, "a6_inputs")
    assert "missing_state" in _problems(con, "a6_inputs")
