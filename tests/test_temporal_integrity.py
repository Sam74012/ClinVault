from __future__ import annotations

from pathlib import Path
from main import run_pipeline
from tests.conftest import (
    make_condition,
    make_med,
    make_obs,
    make_patient,
    make_test_config,
    write_synthetic_dataset,
)


def test_stop_before_start_quarantined_and_flagged_in_scorecard(tmp_path: Path) -> None:
    data_dir = write_synthetic_dataset(
        tmp_path / "raw",
        patients=[make_patient("P01", "1980-01-01")],
        conditions=[make_condition("P01", "2019-01-01")],
        medications=[
            make_med("P01", "2020-05-10T08:00:00Z", stop="2020-05-01T08:00:00Z"),
            make_med("P01", "2020-06-10T08:00:00Z", stop="2020-07-01T08:00:00Z"),
        ],
        observations=[make_obs("P01", "2020-06-15T08:00:00Z", "6.5")],
    )
    out = run_pipeline(data_dir, make_test_config(tmp_path))
    assert out["audit"]["rejection_reasons_by_file"]["medications.csv"]["IMPOSSIBLE_DATE_ORDER"] == 1
    assert out["audit"]["invalid_date_counts"]["medications.csv"] == 1
    assert out["temporal"]["total_hard_violations"] == 0
    assert out["temporal"]["date_shift_invariant"] is True