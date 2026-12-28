from __future__ import annotations

import csv
from pathlib import Path
from typing import Iterable
import json
from datetime import datetime, timezone

from src.config import ClinVaultConfig

PATIENT_HEADERS = [
    "Id", "BIRTHDATE", "DEATHDATE", "SSN", "DRIVERS", "PASSPORT", "PREFIX",
    "FIRST", "LAST", "SUFFIX", "MAIDEN", "MARITAL", "RACE", "ETHNICITY",
    "GENDER", "BIRTHPLACE", "ADDRESS", "CITY", "STATE", "COUNTY", "ZIP",
    "LAT", "LON", "HEALTHCARE_EXPENSES", "HEALTHCARE_COVERAGE",
]
COND_HEADERS = ["START", "STOP", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION"]
MED_HEADERS = [
    "START", "STOP", "PATIENT", "PAYER", "ENCOUNTER", "CODE", "DESCRIPTION",
    "BASE_COST", "PAYER_COVERAGE", "DISPENSES", "TOTALCOST", "REASONCODE",
    "REASONDESCRIPTION",
]
OBS_HEADERS = ["DATE", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION", "VALUE", "UNITS", "TYPE"]
_TEST_RESULTS: list[dict] = []


def make_patient(pid: str, birthdate: str, deathdate: str = "") -> dict[str, str]:
    return {
        "Id": pid,
        "BIRTHDATE": birthdate,
        "DEATHDATE": deathdate,
        "SSN": f"999-01-{pid[-4:].zfill(4)}",
        "DRIVERS": f"DRV{pid[-6:]}",
        "PASSPORT": f"PASS{pid[-6:]}",
        "PREFIX": "Mr.",
        "FIRST": "Synthetic",
        "LAST": f"Test{pid}",
        "SUFFIX": "",
        "MAIDEN": "",
        "MARITAL": "M",
        "RACE": "white",
        "ETHNICITY": "nonhispanic",
        "GENDER": "M",
        "BIRTHPLACE": "Testville",
        "ADDRESS": "123 Fake St",
        "CITY": "Testville",
        "STATE": "MA",
        "COUNTY": "Test County",
        "ZIP": "00001",
        "LAT": "42.0",
        "LON": "-71.0",
        "HEALTHCARE_EXPENSES": "1000.0",
        "HEALTHCARE_COVERAGE": "500.0",
    }


def make_condition(
    pid: str,
    start: str,
    code: str = "44054006",
    desc: str = "Diabetes",
    stop: str = "",
    enc: str = "enc-1",
) -> dict[str, str]:
    return {
        "START": start,
        "STOP": stop,
        "PATIENT": pid,
        "ENCOUNTER": enc,
        "CODE": code,
        "DESCRIPTION": desc,
    }


def make_med(
    pid: str,
    start: str,
    code: str = "860975",
    desc: str = "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet",
    stop: str = "",
    enc: str = "enc-1",
    payer: str = "pay-1",
) -> dict[str, str]:
    return {
        "START": start,
        "STOP": stop,
        "PATIENT": pid,
        "PAYER": payer,
        "ENCOUNTER": enc,
        "CODE": code,
        "DESCRIPTION": desc,
        "BASE_COST": "10.0",
        "PAYER_COVERAGE": "5.0",
        "DISPENSES": "1",
        "TOTALCOST": "10.0",
        "REASONCODE": "44054006",
        "REASONDESCRIPTION": "Diabetes",
    }


def make_obs(
    pid: str,
    date: str,
    value: str,
    code: str = "4548-4",
    desc: str = "Hemoglobin A1c/Hemoglobin.total in Blood",
    units: str = "%",
    obs_type: str = "numeric",
    enc: str = "enc-1",
) -> dict[str, str]:
    return {
        "DATE": date,
        "PATIENT": pid,
        "ENCOUNTER": enc,
        "CODE": code,
        "DESCRIPTION": desc,
        "VALUE": value,
        "UNITS": units,
        "TYPE": obs_type,
    }


def _write_csv(path: Path, headers: list[str], rows: Iterable[dict[str, str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def write_synthetic_dataset(
    base_dir: Path,
    patients: list[dict[str, str]],
    conditions: list[dict[str, str]],
    medications: list[dict[str, str]],
    observations: list[dict[str, str]],
) -> Path:
    base_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(base_dir / "patients.csv", PATIENT_HEADERS, patients)
    _write_csv(base_dir / "conditions.csv", COND_HEADERS, conditions)
    _write_csv(base_dir / "medications.csv", MED_HEADERS, medications)
    _write_csv(base_dir / "observations.csv", OBS_HEADERS, observations)
    return base_dir


def make_test_config(tmp_path: Path, **overrides) -> ClinVaultConfig:
    return ClinVaultConfig(
        db_path=tmp_path / "processed" / "clinvault.duckdb",
        guard_db_path=tmp_path / "internal" / "query_guard.db",
        reports_dir=tmp_path / "reports",
        **overrides,
    )

def pytest_sessionstart(session) -> None:
    _TEST_RESULTS.clear()


def pytest_runtest_makereport(item, call) -> None:
    if call.when == "call" or (call.when in ("setup", "teardown") and call.excinfo is not None):
        outcome = "failed" if call.excinfo is not None else "passed"
        if call.excinfo is not None and call.excinfo.typename == "Skipped":
            outcome = "skipped"
        _TEST_RESULTS.append(
            {
                "test": item.nodeid,
                "phase": call.when,
                "outcome": outcome,
                "duration_ms": round(call.duration * 1000.0, 2),
            }
        )


def pytest_sessionfinish(session, exitstatus) -> None:
    if session.config.option.collectonly or not _TEST_RESULTS:
        return
    out_path = Path("reports/test_results.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    summary = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "total_recorded": len(_TEST_RESULTS),
        "passed": sum(1 for r in _TEST_RESULTS if r["outcome"] == "passed"),
        "failed": sum(1 for r in _TEST_RESULTS if r["outcome"] == "failed"),
        "skipped": sum(1 for r in _TEST_RESULTS if r["outcome"] == "skipped"),
        "exit_status": int(exitstatus),
        "results": _TEST_RESULTS,
    }
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")