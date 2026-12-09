"""Load inputs into DuckDB, run the SQL layers in order and evaluate the assertions."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

import duckdb

SQL_DIR = Path(__file__).parent / "sql"
ASSERTION_DIR = SQL_DIR / "assertions"
INPUT_SCHEMA = SQL_DIR / "10_inputs.sql"
LAYERS = (
    "20_state_intervals.sql",
    "30_elementary.sql",
    "40_counts.sql",
    "50_loss_tree.sql",
    "60_anomalies.sql",
)
INPUT_TABLES = (
    "state_events",
    "reason_codes",
    "planned_downtime",
    "shifts",
    "counter_reads",
    "production_orders",
    "skus",
)
DEFAULT_MICRO_STOP_SECONDS = 120


@dataclass(frozen=True)
class AssertionResult:
    name: str
    violations: tuple[tuple[str, str, str], ...]

    @property
    def passed(self) -> bool:
        return not self.violations


def sql_files() -> list[Path]:
    """Every SQL file the package ships, in execution order."""
    return [
        INPUT_SCHEMA,
        *(SQL_DIR / name for name in LAYERS),
        *sorted(ASSERTION_DIR.glob("*.sql")),
    ]


def create_inputs(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(INPUT_SCHEMA.read_text())


def load_csv_dir(con: duckdb.DuckDBPyConnection, data_dir: Path) -> None:
    """Create the input tables and fill them from ``<table>.csv`` files."""
    create_inputs(con)
    for table in INPUT_TABLES:
        path = (data_dir / f"{table}.csv").resolve()
        if not path.exists():
            raise FileNotFoundError(f"missing input file {path}")
        quoted = str(path).replace("'", "''")
        con.execute(f"COPY {table} FROM '{quoted}' (FORMAT CSV, HEADER true)")


def insert_rows(
    con: duckdb.DuckDBPyConnection, table: str, rows: Iterable[Sequence[object]]
) -> None:
    """Insert rows into one input table (used for hand-built fixtures)."""
    if table not in INPUT_TABLES:
        raise ValueError(f"unknown input table {table}")
    batch = list(rows)
    if not batch:
        return
    marks = ", ".join("?" for _ in batch[0])
    con.executemany(f"INSERT INTO {table} VALUES ({marks})", batch)


def run_layers(
    con: duckdb.DuckDBPyConnection, micro_stop_seconds: int = DEFAULT_MICRO_STOP_SECONDS
) -> None:
    """Run layers 20-60 against the loaded inputs with the given micro-stop threshold."""
    if micro_stop_seconds < 0:
        raise ValueError("micro_stop_seconds must not be negative")
    con.execute("SET VARIABLE micro_stop_seconds = ?", [int(micro_stop_seconds)])
    for name in LAYERS:
        con.execute((SQL_DIR / name).read_text())


def run_assertions(con: duckdb.DuckDBPyConnection) -> list[AssertionResult]:
    """Evaluate every assertion file; each returns its violating rows."""
    results = []
    for path in sorted(ASSERTION_DIR.glob("*.sql")):
        rows = con.execute(path.read_text()).fetchall()
        violations = tuple(
            sorted((str(problem), str(line), str(detail)) for problem, line, detail in rows)
        )
        results.append(AssertionResult(path.stem, violations))
    return results


def build(
    data_dir: Path,
    db_path: Path,
    micro_stop_seconds: int = DEFAULT_MICRO_STOP_SECONDS,
) -> list[AssertionResult]:
    """Load ``data_dir`` into a fresh DuckDB file, run all layers, return assertion results."""
    for suffix in ("", ".wal"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)
    with duckdb.connect(str(db_path)) as con:
        load_csv_dir(con, data_dir)
        run_layers(con, micro_stop_seconds)
        return run_assertions(con)
