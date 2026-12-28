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


def test_all_research_query_boundary_cases(tmp_path: Path) -> None:
    patients = [
        # 1. Turns 18 ON exact metformin date -> INCLUDE
        make_patient("P01", "2002-05-10"),
        # 2. Turns 18 ONE DAY AFTER metformin date -> EXCLUDE
        make_patient("P02", "2002-05-11"),
        # 3. HbA1c EXACTLY 5.7% after metformin -> EXCLUDE
        make_patient("P03", "1980-01-01"),
        # 4. HbA1c 5.71% (> 5.7%) after metformin -> INCLUDE
        make_patient("P04", "1980-01-01"),
        # 5. HbA1c 7.2% ONLY on same calendar day (later timestamp!) -> EXCLUDE
        make_patient("P05", "1980-01-01"),
        # 6. Multiple metformin rows (earliest START governs, STOP ignored) -> INCLUDE
        make_patient("P06", "1980-01-01"),
        # 7. Multiple qualifying HbA1c rows -> COUNTED ONCE
        make_patient("P07", "1980-01-01"),
        # 8. Diabetes diagnosis AFTER first metformin date -> INCLUDE
        make_patient("P08", "1980-01-01"),
        # 9. No SNOMED 44054006 diabetes diagnosis -> EXCLUDE
        make_patient("P09", "1980-01-01"),
        # 10. Feb 29 leap-day birthday: 2018-02-28 age=17 -> EXCLUDE
        make_patient("P10", "2000-02-29"),
        # 11. Feb 29 leap-day birthday: 2018-03-01 age=18 -> INCLUDE
        make_patient("P11", "2000-02-29"),
    ]
    conditions = [
        make_condition("P01", "2019-01-01"),
        make_condition("P02", "2019-01-01"),
        make_condition("P03", "2019-01-01"),
        make_condition("P04", "2019-01-01"),
        make_condition("P05", "2019-01-01"),
        make_condition("P06", "2019-01-01"),
        make_condition("P07", "2019-01-01"),
        make_condition("P08", "2022-01-01"),  # diagnosed AFTER metformin!
        make_condition("P09", "2019-01-01", code="15777000", desc="Prediabetes"),
        make_condition("P10", "2015-01-01"),
        make_condition("P11", "2015-01-01"),
    ]
    meds = [
        make_med("P01", "2020-05-10T08:00:00Z"),
        make_med("P02", "2020-05-10T08:00:00Z"),
        make_med("P03", "2020-05-10T08:00:00Z"),
        make_med("P04", "2020-05-10T08:00:00Z"),
        make_med("P05", "2020-05-10T08:00:00Z"),
        # P06 earliest start is 2020-01-01 (even though second row is 2021-01-01)
        make_med("P06", "2021-01-01T08:00:00Z", stop="2021-06-01T08:00:00Z"),
        make_med("P06", "2020-01-01T08:00:00Z", stop="2020-02-01T08:00:00Z"),
        make_med("P07", "2020-05-10T08:00:00Z"),
        make_med("P08", "2020-05-10T08:00:00Z"),
        make_med("P09", "2020-05-10T08:00:00Z"),
        make_med("P10", "2018-02-28T08:00:00Z"),
        make_med("P11", "2018-03-01T08:00:00Z"),
    ]
    obs = [
        make_obs("P01", "2020-05-11T00:00:01Z", "6.0"),
        make_obs("P02", "2020-05-11T00:00:01Z", "6.0"),
        make_obs("P03", "2020-05-11T08:00:00Z", "5.7"),
        make_obs("P04", "2020-05-11T08:00:00Z", "5.71"),
        make_obs("P05", "2020-05-10T23:59:59Z", "7.2"),  # same day as start!
        # P06 HbA1c between first (2020-01-01) and second (2021-01-01) metformin
        make_obs("P06", "2020-06-01T08:00:00Z", "6.5"),
        # P07 three qualifying HbA1c tests -> count ONCE
        make_obs("P07", "2020-05-11T08:00:00Z", "6.1"),
        make_obs("P07", "2020-06-11T08:00:00Z", "6.3"),
        make_obs("P07", "2020-07-11T08:00:00Z", "6.8"),
        make_obs("P08", "2020-05-11T08:00:00Z", "6.2"),
        make_obs("P09", "2020-05-11T08:00:00Z", "6.2"),
        make_obs("P10", "2019-01-01T08:00:00Z", "6.2"),
        make_obs("P11", "2019-01-01T08:00:00Z", "6.2"),
    ]

    data_dir = write_synthetic_dataset(tmp_path / "raw", patients, conditions, meds, obs)
    # Use shift_range_days=0 only for deterministic Feb-29 birthday unit test
    out = run_pipeline(data_dir, make_test_config(tmp_path, shift_range_days=0))
    # Expected included: P01, P04, P06, P07, P08, P11 => 6 distinct patients
    assert out["research_count"] == 6
    assert out["temporal"]["date_shift_invariant"] is True