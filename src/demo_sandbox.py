from __future__ import annotations

import csv
import tempfile
from pathlib import Path

from main import run_pipeline
from src.config import ClinVaultConfig

_PAT_HDR = [
    "Id", "BIRTHDATE", "DEATHDATE", "SSN", "DRIVERS", "PASSPORT", "PREFIX",
    "FIRST", "LAST", "SUFFIX", "MAIDEN", "MARITAL", "RACE", "ETHNICITY",
    "GENDER", "BIRTHPLACE", "ADDRESS", "CITY", "STATE", "COUNTY", "ZIP",
    "LAT", "LON", "HEALTHCARE_EXPENSES", "HEALTHCARE_COVERAGE",
]
_COND_HDR = ["START", "STOP", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION"]
_MED_HDR = [
    "START", "STOP", "PATIENT", "PAYER", "ENCOUNTER", "CODE", "DESCRIPTION",
    "BASE_COST", "PAYER_COVERAGE", "DISPENSES", "TOTALCOST", "REASONCODE",
    "REASONDESCRIPTION",
]
_OBS_HDR = ["DATE", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION", "VALUE", "UNITS", "TYPE"]


def build_synthetic_sandbox() -> ClinVaultConfig:
    """Build an isolated fake-data ClinVault warehouse for cloud demo mode."""
    tmp = Path(tempfile.mkdtemp(prefix="clinvault_sandbox_"))
    raw = tmp / "raw"
    raw.mkdir(parents=True, exist_ok=True)

    patients, conditions, meds, obs = [], [], [], []
    # 60 synthetic patients:
    # - 30 qualify (Diabetes + Metformin + HbA1c > 5.7 after start: 26 have > 7.0, 4 have 6.1)
    # - 3 on rare drug liraglutide (< 10 => triggers SMALL_CELL_SUPPRESSION)
    for i in range(60):
        pid = f"SYN-{i:04d}"
        patients.append({
            "Id": pid, "BIRTHDATE": "1980-05-10", "DEATHDATE": "",
            "SSN": f"999-00-{i:04d}", "DRIVERS": f"D{i:05d}", "PASSPORT": f"P{i:05d}",
            "PREFIX": "", "FIRST": "Demo", "LAST": f"User{i}", "SUFFIX": "",
            "MAIDEN": "", "MARITAL": "M", "RACE": "other", "ETHNICITY": "nonhispanic",
            "GENDER": "F" if i % 2 else "M", "BIRTHPLACE": "Demo",
            "ADDRESS": "1 Demo Way", "CITY": "Demo", "STATE": "XX", "COUNTY": "Demo",
            "ZIP": "00000", "LAT": "0", "LON": "0",
            "HEALTHCARE_EXPENSES": "100", "HEALTHCARE_COVERAGE": "50",
        })
        if i < 40:
            conditions.append({
                "START": "2019-01-01", "STOP": "", "PATIENT": pid,
                "ENCOUNTER": f"E{i}", "CODE": "44054006", "DESCRIPTION": "Diabetes",
            })
        if i < 30:
            meds.append({
                "START": "2020-01-01T09:00:00Z", "STOP": "", "PATIENT": pid,
                "PAYER": "PAY1", "ENCOUNTER": f"E{i}", "CODE": "860975",
                "DESCRIPTION": "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet",
                "BASE_COST": "10", "PAYER_COVERAGE": "5", "DISPENSES": "1",
                "TOTALCOST": "10", "REASONCODE": "44054006", "REASONDESCRIPTION": "Diabetes",
            })
            val = "7.4" if i < 26 else "6.1"
            obs.append({
                "DATE": "2020-06-01T10:00:00Z", "PATIENT": pid, "ENCOUNTER": f"E{i}",
                "CODE": "4548-4", "DESCRIPTION": "Hemoglobin A1c/Hemoglobin.total in Blood",
                "VALUE": val, "UNITS": "%", "TYPE": "numeric",
            })
        if i < 3:
            meds.append({
                "START": "2020-03-01T09:00:00Z", "STOP": "", "PATIENT": pid,
                "PAYER": "PAY1", "ENCOUNTER": f"E{i}", "CODE": "897122",
                "DESCRIPTION": "3 ML liraglutide 6 MG/ML Pen Injector",
                "BASE_COST": "20", "PAYER_COVERAGE": "10", "DISPENSES": "1",
                "TOTALCOST": "20", "REASONCODE": "44054006", "REASONDESCRIPTION": "Diabetes",
            })

    for fname, headers, rows in [
        ("patients.csv", _PAT_HDR, patients),
        ("conditions.csv", _COND_HDR, conditions),
        ("medications.csv", _MED_HDR, meds),
        ("observations.csv", _OBS_HDR, obs),
    ]:
        with (raw / fname).open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=headers)
            w.writeheader()
            w.writerows(rows)

    cfg = ClinVaultConfig(
        db_path=tmp / "processed" / "clinvault.duckdb",
        guard_db_path=tmp / "internal" / "query_guard.db",
        reports_dir=tmp / "reports",
    )
    run_pipeline(raw, cfg)
    return cfg