from __future__ import annotations

from pathlib import Path
from fastapi.testclient import TestClient

from main import run_pipeline
from src.api.main import create_app
from src.privacy.query_protection import QueryPrivacyGuard
from tests.conftest import (
    make_condition,
    make_med,
    make_obs,
    make_patient,
    make_test_config,
    write_synthetic_dataset,
)


def test_bad_inputs_quarantined_and_excluded(tmp_path: Path) -> None:
    data_dir = write_synthetic_dataset(
        tmp_path / "raw",
        patients=[make_patient("P01", "1980-01-01")],
        conditions=[make_condition("P01", "2019-01-01")],
        medications=[
            make_med("P01", "2020-01-01T10:00:00Z"),
            # Test 2: Unknown patient ID
            make_med("DOES-NOT-EXIST-999", "2020-01-01T10:00:00Z"),
        ],
        observations=[
            # Test 1: Implausible HbA1c (95%)
            make_obs("P01", "2020-02-01T08:00:00Z", value="95.0", units="%"),
            # Test 3: Impossible calendar date
            make_obs("P01", "2026-02-30T08:00:00Z", value="6.4", units="%"),
            # Extra: Wrong unit for HbA1c
            make_obs("P01", "2020-02-05T08:00:00Z", value="6.4", units="kg"),
        ],
    )
    out = run_pipeline(data_dir, make_test_config(tmp_path))
    assert out["audit"]["rejection_reasons_by_file"]["medications.csv"]["UNKNOWN_PATIENT_ID"] == 1
    obs_reasons = out["audit"]["rejection_reasons_by_file"]["observations.csv"]
    assert obs_reasons["IMPLAUSIBLE_HBA1C_VALUE"] == 1
    assert obs_reasons["INVALID_OBS_DATE"] == 1
    assert obs_reasons["INVALID_LAB_UNIT"] == 1
    # All HbA1c rows were invalid -> P01 must NOT qualify!
    assert out["research_count"] == 0


def test_guard_small_cell_complement_and_venn_attacks(tmp_path: Path) -> None:
    guard = QueryPrivacyGuard(
        db_path=tmp_path / "guard.db",
        total_patients=60,
        dataset_fingerprint="fp-test-1",
        k=10,
        strict_venn=True,
    )
    # Zero count suppressed
    assert guard.evaluate_and_record(0, "zero").reason == "SMALL_CELL_SUPPRESSION"
    # Small cohort (5 < 10) suppressed
    assert guard.evaluate_and_record((1 << 5) - 1, "small").reason == "SMALL_CELL_SUPPRESSION"
    # Complement attack (57 of 60 -> complement = 3 < 10)
    assert guard.evaluate_and_record((1 << 57) - 1, "comp").reason == "COMPLEMENT_SUPPRESSION"

    # Cohort A: bits 0..19 (20 patients) -> ALLOWED
    mask_a = (1 << 20) - 1
    res_a = guard.evaluate_and_record(mask_a, "A")
    assert res_a.allowed is True and res_a.count == 20

    # Exact repeat -> cached ALLOWED
    res_a2 = guard.evaluate_and_record(mask_a, "A-repeat")
    assert res_a2.allowed is True and res_a2.cached is True

    # Two-query differencing: Cohort B = bits 0..16 (17 patients, |A Δ B| = 3)
    mask_b = (1 << 17) - 1
    res_b = guard.evaluate_and_record(mask_b, "B")
    assert res_b.allowed is False and res_b.reason == "DIFFERENCING_SYMMETRIC"

    # 3-query Venn intersection attack: Cohort C = bits 17..36 (20 pts, |A Δ C| = 34, |A ∩ C| = 3)
    mask_c = ((1 << 20) - 1) << 17
    res_c = guard.evaluate_and_record(mask_c, "C")
    assert res_c.allowed is False and res_c.reason == "DIFFERENCING_VENN_REGION"

    # Verify strict_venn=False permits Cohort C (illustrating tradeoff)
    guard_loose = QueryPrivacyGuard(
        db_path=tmp_path / "guard_loose.db",
        total_patients=60,
        dataset_fingerprint="fp-test-1",
        k=10,
        strict_venn=False,
    )
    assert guard_loose.evaluate_and_record(mask_a, "A").allowed is True
    assert guard_loose.evaluate_and_record(mask_c, "C").allowed is True


def test_api_blocks_small_cell_differencing_and_injection(tmp_path: Path) -> None:
    patients, conditions, meds, obs = [], [], [], []
    # 40 total patients: 25 qualifying with HbA1c > 5.7 (22 with > 7.0, 3 with 6.2)
    for i in range(40):
        pid = f"P{i:03d}"
        patients.append(make_patient(pid, "1980-01-01"))
        conditions.append(make_condition(pid, "2019-01-01"))
        if i < 25:
            meds.append(make_med(pid, "2020-01-01T08:00:00Z"))
            val = "7.5" if i < 22 else "6.2"
            obs.append(make_obs(pid, "2020-06-01T08:00:00Z", value=val))
        if i == 0:
            # 1 rare patient on liraglutide (< 10)
            meds.append(make_med(pid, "2020-02-01T08:00:00Z", code="897122", desc="liraglutide"))

    data_dir = write_synthetic_dataset(tmp_path / "raw", patients, conditions, meds, obs)
    cfg = make_test_config(tmp_path)
    pipe = run_pipeline(data_dir, cfg)
    assert pipe["research_count"] == 25
    assert pipe["temporal"]["date_shift_invariant"] is True

    client = TestClient(create_app(cfg))

    # 1. Valid baseline query -> 25
    r1 = client.post("/query/research", json={
        "diagnosis_code": "44054006", "drug": "metformin",
        "lab_code": "4548-4", "threshold": 5.7, "age_min": 18,
    })
    assert r1.status_code == 200
    assert r1.json()["status"] == "allowed"
    assert r1.json()["qualifying_patients"] == 25

    # 2. Differencing via threshold slide (25 -> 22, diff = 3 < 10) -> BLOCKED
    r2 = client.post("/query/research", json={
        "diagnosis_code": "44054006", "drug": "metformin",
        "lab_code": "4548-4", "threshold": 7.0, "age_min": 18,
    })
    assert r2.status_code == 200
    assert r2.json()["status"] == "blocked"
    assert "22" not in r2.text

    # 3. Small-cell query (liraglutide -> 1 patient) -> BLOCKED
    r3 = client.post("/query/research", json={
        "diagnosis_code": "44054006", "drug": "liraglutide",
        "lab_code": None, "age_min": 18,
    })
    assert r3.status_code == 200
    assert r3.json()["status"] == "blocked"
    assert r3.json()["reason"] == "SMALL_CELL_SUPPRESSION"

    # 4. SQL injection / unexpected field rejected by strict Pydantic schema
    r4 = client.post("/query/research", json={
        "diagnosis_code": "44054006", "lab_op": "> 0 OR 1=1",
    })
    assert r4.status_code == 422

    r5 = client.post("/query/research", json={
        "diagnosis_code": "44054006", "sql": "SELECT * FROM patients",
    })
    assert r5.status_code == 422