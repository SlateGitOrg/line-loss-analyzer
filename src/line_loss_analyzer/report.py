"""Plain-text reports over the tables the SQL layers produce."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb

from . import pipeline

_AVAILABILITY_LOSSES = (
    ("breakdown", "breakdown_s"),
    ("changeover", "changeover_s"),
    ("adjustment", "adjustment_s"),
    ("starved", "starved_s"),
    ("blocked", "blocked_s"),
    ("idle_unplanned", "idle_unplanned_s"),
)
_PARETO_LABELS = {
    "idle_unplanned": "idle unplanned",
    "minor_stop": "minor stops",
    "speed_loss": "speed loss",
    "quality_loss": "quality loss",
}
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_LINE_FILTERED_INPUTS = {"state_events", "planned_downtime", "counter_reads", "production_orders"}
SENSITIVITY_THRESHOLDS = (60, 120, 300)


def _num(value: int | Decimal | float) -> str:
    return f"{round(value):,}"


def _pct(value: int | Decimal | float, whole: int | Decimal | float) -> str:
    return f"{100 * float(value) / float(whole):.1f}%" if whole else "-"


def _ratio(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.4f}"


def tree_report(
    con: duckdb.DuckDBPyConnection, line_id: str, day: date, shift: str | None = None
) -> str:
    """The indented loss tree for one line and day, or for one shift of that day."""
    if shift is None:
        where, params = "grain = 'day' AND line_id = ? AND shift_date = ?", [line_id, day]
        scope = "all shifts"
    else:
        where = "grain = 'shift' AND line_id = ? AND shift_date = ? AND shift_name = ?"
        params = [line_id, day, shift]
        scope = f"shift {shift}"
    cursor = con.execute(f"SELECT * FROM loss_tree WHERE {where}", params)
    columns = [c[0] for c in cursor.description]
    rows = cursor.fetchall()
    if not rows:
        raise LookupError(f"no data for line {line_id} on {day} ({scope})")
    r = dict(zip(columns, rows[0], strict=True))
    whole = r["calendar_s"]

    lines = [f"{line_id}  {day}  {scope}", f"{'':42}{'seconds':>10}{'% of cal':>9}"]

    def row(depth: int, label: str, seconds: int | Decimal) -> None:
        text = f"{'  ' * depth}{label}"
        lines.append(f"{text:<42}{_num(seconds):>10}{_pct(seconds, whole):>9}")

    row(0, "Calendar time", whole)
    row(1, "Planned downtime", r["planned_s"])
    row(1, "Planned production time", r["ppt_s"])
    row(2, "Availability losses", r["availability_loss_s"])
    for label, column in _AVAILABILITY_LOSSES:
        row(3, label, r[column])
    row(2, "Run time", r["run_s"])
    row(3, "Performance loss", r["performance_loss_s"])
    row(4, "minor stops", r["minor_stop_s"])
    row(4, "speed loss", r["speed_loss_s"])
    row(3, "Net run time (count x ideal cycle)", r["net_run_s"])
    row(4, "Quality loss (rejects)", r["quality_loss_s"])
    row(4, "Fully productive time", r["fully_productive_s"])
    lines.append("")
    lines.append(
        f"Availability {_ratio(r['availability'])}  Performance {_ratio(r['performance'])}  "
        f"Quality {_ratio(r['quality'])}  OEE {_ratio(r['oee'])}"
    )
    lines.append(f"Units {r['total_count']:,} counted, {r['reject_count']:,} rejected")
    if r["ideal_rate_anomaly"]:
        lines.append("Note: this row ran a SKU whose ideal rate is flagged as too low.")
    return "\n".join(lines)


@dataclass(frozen=True)
class ParetoItem:
    loss: str
    seconds: Decimal


def pareto_items(
    con: duckdb.DuckDBPyConnection, line_id: str, weeks: int
) -> tuple[date, date, Decimal, list[ParetoItem]]:
    """Loss seconds over the last ``weeks`` weeks of the data, largest first.

    Returns (first day, last day, planned production time, items).
    """
    if weeks < 1:
        raise ValueError("weeks must be at least 1")
    last = con.execute(
        "SELECT MAX(shift_date) FROM loss_tree WHERE grain = 'day' AND line_id = ?", [line_id]
    ).fetchone()[0]
    if last is None:
        raise LookupError(f"no data for line {line_id}")
    first = last - timedelta(days=7 * weeks - 1)
    sums = ", ".join(f"SUM({col}) AS {name}" for name, col in _AVAILABILITY_LOSSES)
    cursor = con.execute(
        f"""
        SELECT {sums}, SUM(minor_stop_s) AS minor_stop, SUM(speed_loss_s) AS speed_loss,
               SUM(quality_loss_s) AS quality_loss, SUM(ppt_s) AS ppt
        FROM loss_tree
        WHERE grain = 'day' AND line_id = ? AND shift_date BETWEEN ? AND ?
        """,
        [line_id, first, last],
    )
    columns = [c[0] for c in cursor.description]
    values = dict(zip(columns, cursor.fetchone(), strict=True))
    ppt = Decimal(values.pop("ppt"))
    items = [ParetoItem(_PARETO_LABELS.get(name, name), Decimal(v)) for name, v in values.items()]
    items.sort(key=lambda item: (-item.seconds, item.loss))
    return first, last, ppt, items


def pareto_report(con: duckdb.DuckDBPyConnection, line_id: str, weeks: int) -> str:
    first, last, ppt, items = pareto_items(con, line_id, weeks)
    positive = sum((max(i.seconds, Decimal(0)) for i in items), Decimal(0))
    lines = [
        f"{line_id}  loss pareto, {first} to {last} ({weeks} weeks)",
        f"{'#':>2}  {'loss':<16}{'hours':>9}{'% of PPT':>10}{'cumulative':>12}",
    ]
    running = Decimal(0)
    for rank, item in enumerate(items, start=1):
        running += max(item.seconds, Decimal(0))
        lines.append(
            f"{rank:>2}  {item.loss:<16}{float(item.seconds) / 3600:>9.1f}"
            f"{_pct(item.seconds, ppt):>10}{_pct(running, positive):>12}"
        )
    lines.append(f"    planned production time {float(ppt) / 3600:,.1f} h")
    return "\n".join(lines)


@dataclass(frozen=True)
class Overrun:
    line_id: str
    weekday: str
    events: int
    avg_minutes: float
    others_minutes: float


def changeover_overruns(
    con: duckdb.DuckDBPyConnection, min_events: int = 5, min_extra_minutes: float = 5.0
) -> list[Overrun]:
    """Weekdays whose changeovers run well above the same line's other days."""
    rows = con.execute(
        "SELECT line_id, iso_weekday, events, avg_minutes FROM changeover_weekday "
        "ORDER BY line_id, iso_weekday"
    ).fetchall()
    found = []
    for line_id, weekday, events, avg in rows:
        rest = [(e, a) for ln, w, e, a in rows if ln == line_id and w != weekday]
        n = sum(e for e, _ in rest)
        if events < min_events or n == 0:
            continue
        others = sum(e * a for e, a in rest) / n
        if avg - others >= min_extra_minutes:
            found.append(Overrun(line_id, _WEEKDAYS[weekday - 1], events, avg, others))
    return found


def anomalies_report(con: duckdb.DuckDBPyConnection) -> str:
    lines = ["Counter resets (a read lower than the one before it)"]
    resets = con.execute(
        "SELECT line_id, ts, counter, previous_reading, reading FROM counter_resets "
        "ORDER BY line_id, ts, counter"
    ).fetchall()
    lines += [
        f"  {line}  {ts}  {counter:<6} {prev:,} -> {now:,}"
        for line, ts, counter, prev, now in resets
    ] or ["  none"]
    lines.append("")
    lines.append("Ideal-rate anomalies (count x ideal cycle above run time)")
    skus = con.execute(
        "SELECT sku, performance FROM sku_ideal_rate_check WHERE flagged ORDER BY sku"
    ).fetchall()
    lines += [f"  {sku}  performance {100 * perf:.1f}%" for sku, perf in skus] or ["  none"]
    lines.append("")
    lines.append("Changeover overruns (weekday average 5+ min above the line's other days)")
    overruns = changeover_overruns(con)
    lines += [
        f"  {o.line_id}  {o.weekday}  {o.avg_minutes:.1f} min vs {o.others_minutes:.1f} min "
        f"(+{o.avg_minutes - o.others_minutes:.1f}, {o.events} changeovers)"
        for o in overruns
    ] or ["  none"]
    return "\n".join(lines)


@dataclass(frozen=True)
class SensitivityRow:
    threshold: int
    availability_loss_s: int
    performance_loss_s: Decimal
    minor_stop_s: int
    speed_loss_s: Decimal
    availability: float
    performance: float
    oee: float


def microstop_sensitivity(
    db_path: Path, line_id: str, thresholds: tuple[int, ...] = SENSITIVITY_THRESHOLDS
) -> list[SensitivityRow]:
    """Re-run layers 20-60 for one line at each micro-stop threshold."""
    rows = []
    quoted = str(db_path).replace("'", "''")
    for threshold in thresholds:
        with duckdb.connect() as con:
            con.execute(f"ATTACH '{quoted}' AS src (READ_ONLY)")
            pipeline.create_inputs(con)
            for table in pipeline.INPUT_TABLES:
                filtered = table in _LINE_FILTERED_INPUTS
                con.execute(
                    f"INSERT INTO {table} SELECT * FROM src.{table}"
                    + (" WHERE line_id = ?" if filtered else ""),
                    [line_id] if filtered else [],
                )
            pipeline.run_layers(con, threshold)
            r = con.execute(
                """
                SELECT SUM(availability_loss_s), SUM(performance_loss_s), SUM(minor_stop_s),
                       SUM(speed_loss_s), SUM(run_s), SUM(net_run_s), SUM(fully_productive_s),
                       SUM(ppt_s)
                FROM loss_tree WHERE grain = 'shift'
                """
            ).fetchone()
        avail, perf, minor, speed, run, net, good, ppt = r
        rows.append(
            SensitivityRow(
                threshold=threshold,
                availability_loss_s=int(avail),
                performance_loss_s=Decimal(perf),
                minor_stop_s=int(minor),
                speed_loss_s=Decimal(speed),
                availability=float(run) / float(ppt),
                performance=float(net) / float(run),
                oee=float(good) / float(ppt),
            )
        )
    return rows


def sensitivity_report(db_path: Path, line_id: str) -> str:
    rows = microstop_sensitivity(db_path, line_id)
    lines = [
        f"{line_id}  micro-stop threshold sensitivity (hours over the whole window)",
        f"{'threshold':>9}{'avail loss':>12}{'perf loss':>11}{'minor':>8}{'speed':>8}"
        f"{'A':>8}{'P':>8}{'OEE':>8}",
    ]
    for r in rows:
        lines.append(
            f"{str(r.threshold) + ' s':>9}{r.availability_loss_s / 3600:>12.1f}"
            f"{float(r.performance_loss_s) / 3600:>11.1f}{r.minor_stop_s / 3600:>8.1f}"
            f"{float(r.speed_loss_s) / 3600:>8.1f}{r.availability:>8.4f}"
            f"{r.performance:>8.4f}{r.oee:>8.4f}"
        )
    lines.append("OEE is unchanged: the threshold moves time between availability and performance.")
    return "\n".join(lines)
