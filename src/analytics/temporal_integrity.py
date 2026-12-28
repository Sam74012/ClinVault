from __future__ import annotations

import duckdb


def run_temporal_integrity_checks(
    con: duckdb.DuckDBPyConnection,
    count_before_shift: int,
    count_after_shift: int,
) -> dict:
    """
    Independent Temporal Integrity Guardian layer verifying:
      - Pre-shift clinical chronology violations (including flagged post-death rows)
      - Uniform per-patient shift offsets across all 4 tables
      - Relative-duration & exact-age preservation after date shifting
      - Research query invariance: count_before_shift == count_after_shift
    """
    def scalar(sql: str) -> int:
        return int(con.execute(sql).fetchone()[0])

    total_examined = (
        scalar("SELECT COUNT(*) FROM pre_patients")
        + scalar("SELECT COUNT(*) FROM pre_conditions")
        + scalar("SELECT COUNT(*) FROM pre_medications")
        + scalar("SELECT COUNT(*) FROM pre_observations")
    )

    violations = {
        "patients_death_before_birth": scalar(
            "SELECT COUNT(*) FROM pre_patients WHERE death_date IS NOT NULL AND death_date < birth_date"
        ),
        "conditions_stop_before_start": scalar(
            "SELECT COUNT(*) FROM pre_conditions WHERE stop_date IS NOT NULL AND stop_date < start_date"
        ),
        "medications_stop_before_start": scalar(
            "SELECT COUNT(*) FROM pre_medications WHERE stop_date IS NOT NULL AND stop_date < start_date"
        ),
        "medications_start_before_birth": scalar(
            "SELECT COUNT(*) FROM pre_medications m JOIN pre_patients p USING(patient_id) WHERE m.start_date < p.birth_date"
        ),
        "observations_before_birth": scalar(
            "SELECT COUNT(*) FROM pre_observations o JOIN pre_patients p USING(patient_id) WHERE o.obs_date < p.birth_date"
        ),
        "conditions_after_death_flagged": scalar(
            "SELECT COUNT(*) FROM pre_conditions c JOIN pre_patients p USING(patient_id) WHERE p.death_date IS NOT NULL AND c.start_date > p.death_date"
        ),
        "medications_after_death_flagged": scalar(
            "SELECT COUNT(*) FROM pre_medications m JOIN pre_patients p USING(patient_id) WHERE p.death_date IS NOT NULL AND m.start_date > p.death_date"
        ),
        "observations_after_death_flagged": scalar(
            "SELECT COUNT(*) FROM pre_observations o JOIN pre_patients p USING(patient_id) WHERE p.death_date IS NOT NULL AND o.obs_date > p.death_date"
        ),
    }

    # Verify relative birth-to-first-metformin day delta is preserved identically
    shift_delta_mismatches = scalar(
        """
        WITH pre_m AS (
            SELECT patient_id, MIN(start_date) AS first_met
            FROM pre_medications WHERE generic_name = 'metformin' GROUP BY 1
        ),
        post_m AS (
            SELECT patient_id, MIN(start_date) AS first_met
            FROM clean_medications WHERE generic_name = 'metformin' GROUP BY 1
        )
        SELECT COUNT(*)
        FROM pre_m a
        JOIN post_m b USING(patient_id)
        JOIN pre_patients pa USING(patient_id)
        JOIN clean_patients pb USING(patient_id)
        WHERE date_diff('day', pa.birth_date, a.first_met) != date_diff('day', pb.birth_date, b.first_met)
        """
    )

    # Verify exact age-at-first-metformin is preserved for every patient
    age_invariance_mismatches = scalar(
        """
        WITH pre_m AS (
            SELECT patient_id, MIN(start_date) AS d FROM pre_medications WHERE generic_name = 'metformin' GROUP BY 1
        ),
        post_m AS (
            SELECT patient_id, MIN(start_date) AS d FROM clean_medications WHERE generic_name = 'metformin' GROUP BY 1
        )
        SELECT COUNT(*)
        FROM pre_m a
        JOIN post_m b USING(patient_id)
        JOIN pre_patients pa USING(patient_id)
        JOIN clean_patients pb USING(patient_id)
        WHERE ((YEAR(a.d) - YEAR(pa.birth_date)) - CASE WHEN (MONTH(a.d), DAY(a.d)) < (MONTH(pa.birth_date), DAY(pa.birth_date)) THEN 1 ELSE 0 END)
           != ((YEAR(b.d) - YEAR(pb.birth_date)) - CASE WHEN (MONTH(b.d), DAY(b.d)) < (MONTH(pb.birth_date), DAY(pb.birth_date)) THEN 1 ELSE 0 END)
        """
    )

    # Verify every patient has exactly ONE consistent shift offset across all 4 tables
    inconsistent_patient_shifts = scalar(
        """
        WITH shifts AS (
            SELECT p.patient_id, date_diff('day', pa.birth_date, p.birth_date) AS s
            FROM clean_patients p JOIN pre_patients pa USING(patient_id)
            UNION ALL
            SELECT c.patient_id, date_diff('day', ca.start_date, c.start_date) AS s
            FROM (SELECT patient_id, MIN(start_date) AS start_date FROM clean_conditions GROUP BY 1) c
            JOIN (SELECT patient_id, MIN(start_date) AS start_date FROM pre_conditions GROUP BY 1) ca USING(patient_id)
            UNION ALL
            SELECT m.patient_id, date_diff('day', ma.start_date, m.start_date) AS s
            FROM (SELECT patient_id, MIN(start_date) AS start_date FROM clean_medications GROUP BY 1) m
            JOIN (SELECT patient_id, MIN(start_date) AS start_date FROM pre_medications GROUP BY 1) ma USING(patient_id)
            UNION ALL
            SELECT o.patient_id, date_diff('day', oa.obs_date, o.obs_date) AS s
            FROM (SELECT patient_id, MIN(obs_date) AS obs_date FROM clean_observations GROUP BY 1) o
            JOIN (SELECT patient_id, MIN(obs_date) AS obs_date FROM pre_observations GROUP BY 1) oa USING(patient_id)
        )
        SELECT COUNT(*) FROM (
            SELECT patient_id FROM shifts GROUP BY patient_id HAVING COUNT(DISTINCT s) > 1
        )
        """
    )

    research_invariant = count_before_shift == count_after_shift
    return {
        "records_examined": total_examined,
        "total_hard_violations": sum(
            v for k, v in violations.items() if not k.endswith("_flagged")
        ),
        "total_flagged_post_death": sum(
            v for k, v in violations.items() if k.endswith("_flagged")
        ),
        "violations_by_type": violations,
        "shift_delta_mismatches": shift_delta_mismatches,
        "age_invariance_mismatches": age_invariance_mismatches,
        "inconsistent_patient_shifts": inconsistent_patient_shifts,
        "count_before_shift": count_before_shift,
        "count_after_shift": count_after_shift,
        "date_shift_invariant": research_invariant
        and shift_delta_mismatches == 0
        and inconsistent_patient_shifts == 0,
    }