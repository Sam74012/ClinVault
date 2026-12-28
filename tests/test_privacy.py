from __future__ import annotations

from pathlib import Path
import duckdb

from main import run_pipeline
from src.privacy.date_shifting import compute_shift_days
from src.privacy.pseudonymization import FORBIDDEN_PII_COLUMNS, compute_hmac_id
from tests.conftest import (
    make_condition,
    make_med,
    make_obs,
    make_patient,
    make_test_config,
    write_synthetic_dataset,
)


def test_hmac_determinism_and_key_separation() -> None:
    k1 = b"a" * 32
    k2 = b"b" * 32
    assert compute_hmac_id(k1, "PT", "orig-1") == compute_hmac_id(k1, "PT", "orig-1")
    assert compute_hmac_id(k1, "PT", "orig-1") != compute_hmac_id(k2, "PT", "orig-1")
    assert compute_shift_days(k1, "orig-1", 365) != 0
    assert compute_shift_days(k1, "orig-1", 365) == compute_shift_days(k1, "orig-1", 365)


def test_no_pii_and_consistent_shift_across_tables(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CLINVAULT_SECRET_KEY", "12" * 32)
    data_dir = write_synthetic_dataset(
        tmp_path / "raw",
        patients=[make_patient("SECRET-UUID-1234", "1975-06-15")],
        conditions=[make_condition("SECRET-UUID-1234", "2018-03-10")],
        medications=[make_med("SECRET-UUID-1234", "2020-05-01T14:40:01Z")],
        observations=[make_obs("SECRET-UUID-1234", "2020-06-10T09:15:22Z", value="6.4")],
    )
    cfg = make_test_config(tmp_path)
    out = run_pipeline(data_dir, cfg)
    assert out["pii_check"]["passed"] is True
    assert out["temporal"]["inconsistent_patient_shifts"] == 0
    assert out["temporal"]["date_shift_invariant"] is True

    con = duckdb.connect(str(cfg.db_path), read_only=True)
    try:
        for tbl in ("patients", "conditions", "medications", "observations"):
            cols = {r[0].lower() for r in con.execute(f"DESCRIBE {tbl}").fetchall()}
            assert FORBIDDEN_PII_COLUMNS.isdisjoint(cols)
        obs_ts = con.execute("SELECT obs_ts FROM observations").fetchone()[0]
        med_ts = con.execute("SELECT start_ts FROM medications").fetchone()[0]
        assert obs_ts.endswith("T09:15:22Z")
        assert med_ts.endswith("T14:40:01Z")
        pid = con.execute("SELECT patient_id FROM patients").fetchone()[0]
        assert pid.startswith("PT-")
        assert "SECRET-UUID-1234" not in pid
    finally:
        con.close()