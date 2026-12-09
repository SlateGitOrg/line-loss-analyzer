"""Generator determinism and the command line."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from line_loss_analyzer import pipeline, synth
from line_loss_analyzer.cli import app
from line_loss_analyzer.oracle import fetch_inputs, label_range

runner = CliRunner()


def clean(text: str) -> str:
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    return "\n".join(" ".join(line.split()) for line in text.splitlines())


def test_generate_is_deterministic(small_dir, tmp_path):
    synth.generate(tmp_path, days=7)
    for name in sorted(p.name for p in small_dir.iterdir()):
        assert (tmp_path / name).read_bytes() == (small_dir / name).read_bytes(), name


def test_a_different_seed_changes_the_data(small_dir, tmp_path):
    synth.generate(tmp_path, seed=5, days=7)
    assert (tmp_path / "state_events.csv").read_bytes() != (
        small_dir / "state_events.csv"
    ).read_bytes()


def test_generate_rejects_a_window_shorter_than_a_week(tmp_path):
    with pytest.raises(ValueError, match="at least 7"):
        synth.generate(tmp_path, days=3)


def test_shift_calendar_names_and_edges():
    rows = synth.shift_calendar(2)
    assert [r[0] for r in rows] == [
        "2025-01-06-A", "2025-01-06-B", "2025-01-06-C",
        "2025-01-07-A", "2025-01-07-B", "2025-01-07-C",
    ]  # fmt: skip
    assert rows[0][1:] == (0, 28_800) and rows[-1][2] == 2 * 86_400


def test_truth_lists_every_line_shift_and_the_planted_facts(small_dir):
    truth = json.loads((small_dir / "truth.json").read_text())
    assert sorted(truth["shifts"]) == ["L1", "L2", "L3", "L4"]
    assert all(len(v) == 21 for v in truth["shifts"].values())
    assert truth["planted"]["counter_reset"] is None  # a 7-day window ends before day 17
    first = truth["shifts"]["L1"]["2025-01-06-A"]
    assert sum(first[c] for c in synth.CATEGORIES) == 28_800


def test_weekly_patterns_exist_on_the_small_plant(small_dir):
    planned = (small_dir / "planned_downtime.csv").read_text()
    assert "L4,2025-01-12 14:00:00,2025-01-12 22:00:00,no_orders" in planned
    assert planned.count("planned_maintenance") == 4


def test_oracle_labels_a_tiny_plant_by_hand(small_dir):
    import duckdb

    db = small_dir / "small.duckdb"
    pipeline.build(small_dir, db)
    with duckdb.connect(str(db), read_only=True) as con:
        labels = label_range(
            fetch_inputs(con, "L1"), datetime(2025, 1, 6, 6), datetime(2025, 1, 6, 7)
        )
    assert len(labels) == 3600
    assert {shift for _, shift, _ in labels} == {"2025-01-06-A"}
    assert {order for _, _, order in labels} == {"L1-PO-0001"}


@pytest.fixture(scope="module")
def built(small_dir) -> Path:
    db = small_dir / "cli.duckdb"
    result = runner.invoke(app, ["run", "--data", str(small_dir), "--db", str(db)])
    assert result.exit_code == 0, result.output
    return db


def test_run_prints_one_row_per_line_and_all_assertions(small_dir, built):
    out = clean(runner.invoke(app, ["run", "--data", str(small_dir), "--db", str(built)]).output)
    assert re.search(r"^L1 0\.\d{4} 0\.\d{4} 0\.\d{4} 0\.\d{4}$", out, re.M)
    assert "assertions: 6/6 passed" in out


def test_tree_for_a_day_and_for_one_shift(built):
    day = clean(
        runner.invoke(
            app, ["tree", "--line", "L3", "--date", "2025-01-06", "--db", str(built)]
        ).output
    )
    assert "L3 2025-01-06 all shifts" in day
    assert re.search(r"^Calendar time 86,400 100\.0%$", day, re.M)
    assert re.search(
        r"^Availability 0\.\d{4} Performance 0\.\d{4} Quality 0\.\d{4} OEE 0\.\d{4}$", day, re.M
    )
    shift = clean(
        runner.invoke(
            app,
            ["tree", "--line", "L3", "--date", "2025-01-06", "--shift", "A", "--db", str(built)],
        ).output
    )
    assert "shift A" in shift and re.search(r"^Calendar time 28,800 100\.0%$", shift, re.M)


def test_tree_indents_the_hierarchy(built):
    out = runner.invoke(
        app, ["tree", "--line", "L1", "--date", "2025-01-07", "--db", str(built)]
    ).output
    out = re.sub(r"\x1b\[[0-9;]*m", "", out)  # keep the leading spaces, which clean() collapses

    def indent(label: str) -> int:
        match = re.search(
            rf"^( *){re.escape(label)}(?: \(.*\))?\s+-?[\d,]+\s+-?[\d.]+%$", out, re.M
        )
        assert match, f"no row for {label!r} in:\n{out}"
        return len(match.group(1))

    assert indent("Calendar time") < indent("Planned production time") < indent("Run time")
    assert indent("Run time") < indent("Performance loss") < indent("minor stops")


def test_tree_help_says_a_day_is_a_production_day():
    text = clean(runner.invoke(app, ["tree", "--help"]).output)
    assert "Production day" in text and "06:00" in text


def test_tree_rejects_bad_date_unknown_line_and_missing_db(built, tmp_path):
    bad = runner.invoke(app, ["tree", "--line", "L1", "--date", "06/01/2025", "--db", str(built)])
    assert bad.exit_code == 2 and "YYYY-MM-DD" in clean(bad.output)
    unknown = runner.invoke(
        app, ["tree", "--line", "L9", "--date", "2025-01-06", "--db", str(built)]
    )
    assert unknown.exit_code == 1 and "no data for line L9" in clean(unknown.output)
    missing = runner.invoke(app, ["pareto", "--line", "L2", "--db", str(tmp_path / "none.duckdb")])
    assert missing.exit_code == 2 and "database not found" in clean(missing.output)


def test_pareto_lists_nine_losses_largest_first(built):
    out = clean(
        runner.invoke(app, ["pareto", "--line", "L2", "--weeks", "1", "--db", str(built)]).output
    )
    ranks = re.findall(r"^\s?(\d) (.+?) (-?[\d.]+) ", out, re.M)
    assert [r[0] for r in ranks] == [str(i) for i in range(1, 10)]
    assert ranks[0][1] == "minor stops"
    hours = [float(r[2]) for r in ranks]
    assert hours == sorted(hours, reverse=True)


def test_anomalies_reports_none_on_a_short_window(built):
    out = clean(runner.invoke(app, ["anomalies", "--db", str(built)]).output)
    assert "Counter resets" in out and "CAN-355-SPK performance" in out
    assert re.search(r"Counter resets .*\nnone", out)


def test_microstop_sensitivity_prints_three_thresholds(built):
    out = clean(
        runner.invoke(app, ["microstop-sensitivity", "--line", "L2", "--db", str(built)]).output
    )
    assert [m for m in re.findall(r"^(60|120|300) s ", out, re.M)] == ["60", "120", "300"]
    oee = re.findall(r"^\d+ s .* (0\.\d{4})$", out, re.M)
    assert len(set(oee)) == 1


def test_generate_command_writes_the_inputs(tmp_path):
    out = tmp_path / "gen"
    result = runner.invoke(app, ["generate", "--out", str(out), "--days", "7"])
    assert result.exit_code == 0
    assert "state_events:" in clean(result.output)
    assert (out / "truth.json").exists()
    bad = runner.invoke(app, ["generate", "--out", str(out), "--days", "2"])
    assert bad.exit_code == 2


def test_run_without_inputs_explains_what_to_do(tmp_path):
    result = runner.invoke(
        app, ["run", "--data", str(tmp_path / "nothing"), "--db", str(tmp_path / "x.duckdb")]
    )
    assert result.exit_code == 2 and "line-loss-analyzer generate" in clean(result.output)
