"""Command line interface: generate, run, tree, pareto, anomalies, microstop-sensitivity."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Annotated

import duckdb
import typer

from . import pipeline, report, synth

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Packaging-line OEE as a closed loss tree in DuckDB SQL.",
)

DataDir = Annotated[Path, typer.Option("--data", help="Directory with the input CSV files.")]
DbPath = Annotated[Path, typer.Option("--db", help="DuckDB file written by `run`.")]
DEFAULT_DATA = Path("data")
DEFAULT_DB = Path("data/line-loss-analyzer.duckdb")


def _fail(message: str, code: int = 2) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(code)


def _require_db(db: Path) -> None:
    if not db.exists():
        raise _fail(
            f"database not found: {db}\n"
            "run `line-loss-analyzer generate` and `line-loss-analyzer run` first"
        )


@app.command()
def generate(
    out: Annotated[Path, typer.Option("--out", help="Output directory.")] = DEFAULT_DATA,
    seed: Annotated[int, typer.Option(help="Random seed.")] = synth.DEFAULT_SEED,
    days: Annotated[int, typer.Option(help="Days of data (at least 7).")] = synth.DEFAULT_DAYS,
) -> None:
    """Write the synthetic plant (CSV inputs and truth.json)."""
    try:
        summary = synth.generate(out, seed=seed, days=days)
    except ValueError as exc:
        raise _fail(str(exc)) from exc
    typer.echo(f"wrote {out}/")
    for key, value in summary.items():
        typer.echo(f"  {key}: {value:,}")


@app.command()
def run(
    data: DataDir = DEFAULT_DATA,
    db: DbPath = DEFAULT_DB,
    micro_stop_seconds: Annotated[
        int, typer.Option(help="Stops shorter than this are minor stops.")
    ] = pipeline.DEFAULT_MICRO_STOP_SECONDS,
) -> None:
    """Load the inputs, run the SQL layers and check every assertion."""
    try:
        results = pipeline.build(data, db, micro_stop_seconds)
    except FileNotFoundError as exc:
        raise _fail(f"{exc}\nrun `line-loss-analyzer generate` first") from exc
    with duckdb.connect(str(db), read_only=True) as con:
        rows = con.execute(
            """
            SELECT line_id, SUM(ppt_s), SUM(run_s), SUM(net_run_s), SUM(fully_productive_s)
            FROM loss_tree WHERE grain = 'shift' GROUP BY line_id ORDER BY line_id
            """
        ).fetchall()
    typer.echo(f"{'line':<6}{'A':>8}{'P':>8}{'Q':>8}{'OEE':>8}")
    for line, ppt, run_s, net, good in rows:
        a, p, q = float(run_s) / float(ppt), float(net) / float(run_s), float(good) / float(net)
        typer.echo(f"{line:<6}{a:>8.4f}{p:>8.4f}{q:>8.4f}{float(good) / float(ppt):>8.4f}")
    failed = [r for r in results if not r.passed]
    typer.echo(f"assertions: {len(results) - len(failed)}/{len(results)} passed")
    for result in failed:
        typer.echo(f"  FAILED {result.name}: {len(result.violations)} violations", err=True)
        for problem, line, detail in result.violations[:5]:
            typer.echo(f"    {problem} {line} {detail}", err=True)
    if failed:
        raise typer.Exit(1)


@app.command()
def tree(
    line: Annotated[str, typer.Option(help="Line id, for example L3.")],
    day: Annotated[
        str,
        typer.Option(
            "--date",
            help="Production day, YYYY-MM-DD: the date its first shift starts (06:00 to 06:00).",
        ),
    ],
    shift: Annotated[str | None, typer.Option(help="Shift name (A, B or C).")] = None,
    db: DbPath = DEFAULT_DB,
) -> None:
    """Indented loss tree for a line and production day (06:00 to 06:00) or one shift."""
    try:
        when = date.fromisoformat(day)
    except ValueError as exc:
        raise _fail(f"invalid --date {day!r}; expected YYYY-MM-DD") from exc
    _require_db(db)
    with duckdb.connect(str(db), read_only=True) as con:
        try:
            typer.echo(report.tree_report(con, line, when, shift))
        except LookupError as exc:
            raise _fail(str(exc), 1) from exc


@app.command()
def pareto(
    line: Annotated[str, typer.Option(help="Line id, for example L2.")],
    weeks: Annotated[int, typer.Option(help="Weeks counted back from the last day.")] = 4,
    db: DbPath = DEFAULT_DB,
) -> None:
    """Losses ranked by size over the last weeks of the data."""
    _require_db(db)
    with duckdb.connect(str(db), read_only=True) as con:
        try:
            typer.echo(report.pareto_report(con, line, weeks))
        except (LookupError, ValueError) as exc:
            raise _fail(str(exc), 1) from exc


@app.command()
def anomalies(db: DbPath = DEFAULT_DB) -> None:
    """Counter resets, ideal-rate anomalies and changeover overruns."""
    _require_db(db)
    with duckdb.connect(str(db), read_only=True) as con:
        typer.echo(report.anomalies_report(con))


@app.command("microstop-sensitivity")
def microstop_sensitivity(
    line: Annotated[str, typer.Option(help="Line id, for example L2.")],
    db: DbPath = DEFAULT_DB,
) -> None:
    """Losses at micro-stop thresholds of 60, 120 and 300 seconds."""
    _require_db(db)
    typer.echo(report.sensitivity_report(db, line))


if __name__ == "__main__":  # pragma: no cover
    app()
