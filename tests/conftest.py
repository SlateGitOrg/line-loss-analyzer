from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from line_loss_analyzer import pipeline, synth


@pytest.fixture(scope="session")
def plant_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The full 42-day synthetic plant, generated once."""
    out = tmp_path_factory.mktemp("plant")
    synth.generate(out)
    return out


@pytest.fixture(scope="session")
def plant_db(plant_dir: Path) -> Path:
    db = plant_dir / "line-loss-analyzer.duckdb"
    results = pipeline.build(plant_dir, db)
    assert all(r.passed for r in results)
    return db


@pytest.fixture(scope="session")
def plant(plant_db: Path):
    with duckdb.connect(str(plant_db), read_only=True) as con:
        yield con


@pytest.fixture(scope="session")
def truth(plant_dir: Path) -> dict:
    return json.loads((plant_dir / "truth.json").read_text())


@pytest.fixture(scope="session")
def small_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A 7-day plant for CLI and generator tests."""
    out = tmp_path_factory.mktemp("small")
    synth.generate(out, days=7)
    return out
