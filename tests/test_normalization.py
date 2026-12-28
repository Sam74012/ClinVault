from __future__ import annotations

from pathlib import Path
import duckdb
import pytest

from main import run_pipeline
from src.processing.unit_conversion import convert_hba1c_to_percent
from tests.conftest import (
    make_condition,
    make_med,
    make_obs,
    make_patient,
    make_test_config,
    write_synthetic_dataset,
)


def test_ifcc_hba1c_conversion_formula() -> None:
    val, converted = convert_hba1c_to_percent(48.0, "mmol/mol")
    assert converted is True
    assert val == pytest.approx(0.09148 * 48.0 + 2.152, rel=1e-9)

    pct, converted_pct = convert_hba1c_to_percent(5.8, "%")
    assert converted_pct is False
    assert pct == pytest.approx(5.8)

    with pytest.raises(ValueError):
        convert_hba1c_to_percent(5.8, "mg/dL")


def test_drug_normalization_and_ifcc_in_pipeline(tmp_path: Path) -> None:
    data_dir = write_synthetic_dataset(
        tmp_path / "raw",
        patients=[
            make_patient("P0001", "1980-01-01"),
            make_patient("P0002", "1980-01-01"),
        ],
        conditions=[
            make_condition("P0001", "2019-01-01"),
            make_condition("P0002", "2019-01-01"),
        ],
        medications=[
            make_med("P0001", "2020-01-01T10:00:00Z", code="860975"),
            make_med("P0002", "2020-01-01T10:00:00Z", code="999999", desc="Metformin HCl 850 MG Tablet"),
        ],
        observations=[
            # 48 mmol/mol => 6.54304% (> 5.7%)
            make_obs("P0001", "2020-02-01T08:00:00Z", value="48", units="mmol/mol"),
            make_obs("P0002", "2020-02-01T08:00:00Z", value="5.9", units="%"),
        ],
    )
    cfg = make_test_config(tmp_path)
    result = run_pipeline(data_dir, cfg)
    assert result["research_count"] == 2
    assert result["audit"]["normalization"]["hba1c_converted_from_ifcc"] == 1
    assert result["audit"]["normalization"]["rxnorm_mapped_rows"] == 1
    assert result["audit"]["normalization"]["explicit_name_mapped_rows"] == 1

    con = duckdb.connect(str(cfg.db_path), read_only=True)
    try:
        names = {r[0] for r in con.execute("SELECT generic_name FROM medications").fetchall()}
        assert names == {"metformin"}
    finally:
        con.close()