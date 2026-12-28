from __future__ import annotations

from pathlib import Path
import duckdb
import pytest

from src.ingestion.loader import ingest_raw_csvs
from tests.conftest import make_patient, write_synthetic_dataset


def test_missing_directory_fails_gracefully(tmp_path: Path) -> None:
    con = duckdb.connect(":memory:")
    with pytest.raises(FileNotFoundError):
        ingest_raw_csvs(con, tmp_path / "does_not_exist")
    con.close()


def test_missing_csv_file_detected(tmp_path: Path) -> None:
    (tmp_path / "patients.csv").write_text("Id,BIRTHDATE,DEATHDATE\n", encoding="utf-8")
    con = duckdb.connect(":memory:")
    with pytest.raises(FileNotFoundError, match="conditions.csv"):
        ingest_raw_csvs(con, tmp_path)
    con.close()


def test_missing_required_column_detected(tmp_path: Path) -> None:
    data_dir = write_synthetic_dataset(
        tmp_path / "raw",
        patients=[make_patient("P001", "1980-01-01")],
        conditions=[],
        medications=[],
        observations=[],
    )
    # Overwrite observations.csv without VALUE column
    (data_dir / "observations.csv").write_text(
        "DATE,PATIENT,CODE,DESCRIPTION,UNITS,TYPE\n", encoding="utf-8"
    )
    con = duckdb.connect(":memory:")
    with pytest.raises(ValueError, match="VALUE"):
        ingest_raw_csvs(con, data_dir)
    con.close()