from __future__ import annotations

from dataclasses import dataclass
import duckdb

from src.config import ClinVaultConfig
from src.processing.unit_conversion import LAB_SPECS, hba1c_canonical_value_sql


def safe_date_sql(expr: str) -> str:
    """
    Parse literal YYYY-MM-DD prefix without timezone conversion or date rollover.
    Validates full string shape (date or ISO timestamp with optional fractional sec).
    """
    trimmed = f"NULLIF(TRIM({expr}), '')"
    prefix = f"LEFT({trimmed}, 10)"
    parsed = f"TRY_STRPTIME({prefix}, '%Y-%m-%d')"
    shape_ok = (
        f"regexp_matches({trimmed}, "
        f"'^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}"
        f"(?:[T ][0-9]{{2}}:[0-9]{{2}}:[0-9]{{2}}(?:\\.[0-9]+)?(?:Z|[+-][0-9]{{2}}:[0-9]{{2}})?)?$')"
    )
    return (
        f"CASE WHEN {trimmed} IS NOT NULL "
        f"AND {shape_ok} "
        f"AND {parsed} IS NOT NULL "
        f"AND STRFTIME({parsed}, '%Y-%m-%d') = {prefix} "
        f"THEN {parsed}::DATE ELSE NULL END"
    )


def time_suffix_sql(expr: str) -> str:
    """Preserve exact time-of-day suffix (e.g. 'T14:40:01Z') with zero TZ shift."""
    trimmed = f"NULLIF(TRIM({expr}), '')"
    return (
        f"CASE WHEN {trimmed} IS NOT NULL AND LENGTH({trimmed}) > 10 "
        f"THEN SUBSTRING({trimmed}, 11) ELSE '' END"
    )


@dataclass
class CleaningResult:
    accepted_counts: dict[str, int]
    rejected_counts: dict[str, int]
    duplicate_counts: dict[str, int]
    invalid_date_counts: dict[str, int]
    unknown_patient_counts: dict[str, int]
    unit_issue_counts: dict[str, int]
    rejection_reasons_by_file: dict[str, dict[str, int]]


def _record_rejections(
    con: duckdb.DuckDBPyConnection,
    eval_table: str,
    source_file: str,
) -> None:
    """Insert rejected rows with non-identifying, human-readable reasons."""
    con.execute(
        f"""
        INSERT INTO rejected_records (source_file, source_row_num, rejection_code, rejection_detail)
        SELECT
            '{source_file}',
            source_row_num,
            _reject_code,
            CASE _reject_code
                WHEN 'DUPLICATE_ROW' THEN 'Exact duplicate of an earlier row in source file'
                WHEN 'MISSING_PATIENT_ID' THEN 'Patient identifier is blank or missing'
                WHEN 'DUPLICATE_PATIENT_ID' THEN 'Duplicate patient ID with differing row contents'
                WHEN 'UNKNOWN_PATIENT_ID' THEN 'Patient reference does not exist in patients.csv'
                WHEN 'INVALID_BIRTHDATE' THEN 'Missing or invalid calendar date in BIRTHDATE'
                WHEN 'INVALID_DEATHDATE' THEN 'Invalid calendar date in DEATHDATE'
                WHEN 'IMPOSSIBLE_LIFESPAN' THEN 'DEATHDATE precedes BIRTHDATE'
                WHEN 'INVALID_START_DATE' THEN 'Missing or invalid calendar date in START'
                WHEN 'INVALID_STOP_DATE' THEN 'Invalid calendar date in STOP'
                WHEN 'INVALID_OBS_DATE' THEN 'Missing or invalid calendar date in DATE'
                WHEN 'IMPOSSIBLE_DATE_ORDER' THEN 'STOP date precedes START date'
                WHEN 'EVENT_BEFORE_BIRTH' THEN 'Clinical event date precedes patient BIRTHDATE'
                WHEN 'EVENT_AFTER_DEATH' THEN 'Clinical event date follows patient DEATHDATE'
                WHEN 'INVALID_NUMERIC_VALUE' THEN 'Numeric observation VALUE is blank or non-numeric'
                WHEN 'MISSING_REQUIRED_UNIT' THEN 'Required measurement unit is missing'
                WHEN 'INVALID_LAB_UNIT' THEN 'Unrecognized or unsupported unit for LOINC test'
                WHEN 'IMPLAUSIBLE_HBA1C_VALUE' THEN 'HbA1c value outside configured quality-check bounds'
                ELSE 'Validation rule failed'
            END
        FROM {eval_table}
        WHERE _reject_code IS NOT NULL
        """
    )


def clean_and_validate_all(
    con: duckdb.DuckDBPyConnection,
    config: ClinVaultConfig,
) -> CleaningResult:
    """
    Apply mutually exclusive ordered validation rules to all 4 staging tables.
    Guarantees: raw_count == accepted_count + rejected_count for every CSV.
    """
    con.execute("DROP TABLE IF EXISTS rejected_records")
    con.execute(
        """
        CREATE TEMP TABLE rejected_records (
            source_file VARCHAR,
            source_row_num BIGINT,
            rejection_code VARCHAR,
            rejection_detail VARCHAR
        )
        """
    )

    q_post_death_sql = "TRUE" if config.quarantine_post_death else "FALSE"
    q_blank_unit_sql = "TRUE" if config.quarantine_blank_unit_numeric else "FALSE"

    # ---------------- 1. PATIENTS ----------------
    p_cols = [
        "id", "birthdate", "deathdate", "ssn", "drivers", "passport", "prefix",
        "first", "last", "suffix", "maiden", "marital", "race", "ethnicity",
        "gender", "birthplace", "address", "city", "state", "county", "zip",
        "lat", "lon", "healthcare_expenses", "healthcare_coverage",
    ]
    p_birth = safe_date_sql("birthdate")
    p_death = safe_date_sql("deathdate")
    con.execute(
        f"""
        CREATE TEMP TABLE eval_patients AS
        WITH dedup AS (
            SELECT *,
                   ROW_NUMBER() OVER (PARTITION BY {', '.join(p_cols)} ORDER BY source_row_num) AS _dup_rn
            FROM raw_patients
        ),
        id_rank AS (
            SELECT *,
                   CASE WHEN _dup_rn = 1 AND NULLIF(TRIM(id), '') IS NOT NULL
                        THEN ROW_NUMBER() OVER (PARTITION BY TRIM(id), _dup_rn ORDER BY source_row_num)
                        ELSE 1 END AS _id_rn
            FROM dedup
        )
        SELECT
            *,
            {p_birth} AS birth_date,
            {p_death} AS death_date,
            CASE
                WHEN _dup_rn > 1 THEN 'DUPLICATE_ROW'
                WHEN NULLIF(TRIM(id), '') IS NULL THEN 'MISSING_PATIENT_ID'
                WHEN _id_rn > 1 THEN 'DUPLICATE_PATIENT_ID'
                WHEN {p_birth} IS NULL THEN 'INVALID_BIRTHDATE'
                WHEN NULLIF(TRIM(deathdate), '') IS NOT NULL AND {p_death} IS NULL THEN 'INVALID_DEATHDATE'
                WHEN {p_death} IS NOT NULL AND {p_death} < {p_birth} THEN 'IMPOSSIBLE_LIFESPAN'
                ELSE NULL
            END AS _reject_code
        FROM id_rank
        """
    )
    _record_rejections(con, "eval_patients", "patients.csv")
    con.execute(
        """
        CREATE TEMP TABLE stg_patients AS
        SELECT
            TRIM(id) AS raw_id,
            birth_date,
            death_date,
            NULLIF(TRIM(marital), '') AS marital,
            NULLIF(TRIM(race), '') AS race,
            NULLIF(TRIM(ethnicity), '') AS ethnicity,
            NULLIF(TRIM(gender), '') AS gender,
            NULLIF(TRIM(state), '') AS state,
            TRY_CAST(NULLIF(TRIM(healthcare_expenses), '') AS DOUBLE) AS healthcare_expenses,
            TRY_CAST(NULLIF(TRIM(healthcare_coverage), '') AS DOUBLE) AS healthcare_coverage,
            -- Keep temporary hash samples only for in-memory PII leak scan
            NULLIF(TRIM(ssn), '') AS _pii_ssn,
            NULLIF(TRIM(drivers), '') AS _pii_drivers,
            NULLIF(TRIM(passport), '') AS _pii_passport
        FROM eval_patients
        WHERE _reject_code IS NULL
        """
    )
    con.execute("DROP TABLE eval_patients")

    # ---------------- 2. CONDITIONS ----------------
    c_cols = ["start", "stop", "patient", "encounter", "code", "description"]
    c_start = safe_date_sql("d.start")
    c_stop = safe_date_sql("d.stop")
    con.execute(
        f"""
        CREATE TEMP TABLE eval_conditions AS
        WITH dedup AS (
            SELECT *,
                   ROW_NUMBER() OVER (PARTITION BY {', '.join(c_cols)} ORDER BY source_row_num) AS _dup_rn
            FROM raw_conditions
        )
        SELECT
            d.*,
            {c_start} AS start_date,
            {c_stop} AS stop_date,
            CASE
                WHEN d._dup_rn > 1 THEN 'DUPLICATE_ROW'
                WHEN NULLIF(TRIM(d.patient), '') IS NULL THEN 'MISSING_PATIENT_ID'
                WHEN p.raw_id IS NULL THEN 'UNKNOWN_PATIENT_ID'
                WHEN {c_start} IS NULL THEN 'INVALID_START_DATE'
                WHEN NULLIF(TRIM(d.stop), '') IS NOT NULL AND {c_stop} IS NULL THEN 'INVALID_STOP_DATE'
                WHEN {c_stop} IS NOT NULL AND {c_stop} < {c_start} THEN 'IMPOSSIBLE_DATE_ORDER'
                WHEN {c_start} < p.birth_date THEN 'EVENT_BEFORE_BIRTH'
                WHEN {q_post_death_sql} AND p.death_date IS NOT NULL AND {c_start} > p.death_date THEN 'EVENT_AFTER_DEATH'
                ELSE NULL
            END AS _reject_code
        FROM dedup d
        LEFT JOIN stg_patients p ON TRIM(d.patient) = p.raw_id
        """
    )
    _record_rejections(con, "eval_conditions", "conditions.csv")
    con.execute(
        """
        CREATE TEMP TABLE stg_conditions AS
        SELECT
            TRIM(patient) AS raw_patient_id,
            NULLIF(TRIM(encounter), '') AS raw_encounter_id,
            start_date,
            stop_date,
            NULLIF(TRIM(code), '') AS code,
            NULLIF(TRIM(description), '') AS description
        FROM eval_conditions
        WHERE _reject_code IS NULL
        """
    )
    con.execute("DROP TABLE eval_conditions")

    # ---------------- 3. MEDICATIONS ----------------
    m_cols = [
        "start", "stop", "patient", "payer", "encounter", "code", "description",
        "base_cost", "payer_coverage", "dispenses", "totalcost", "reasoncode",
        "reasondescription",
    ]
    m_start = safe_date_sql("d.start")
    m_stop = safe_date_sql("d.stop")
    m_start_sfx = time_suffix_sql("d.start")
    m_stop_sfx = time_suffix_sql("d.stop")
    con.execute(
        f"""
        CREATE TEMP TABLE eval_medications AS
        WITH dedup AS (
            SELECT *,
                   ROW_NUMBER() OVER (PARTITION BY {', '.join(m_cols)} ORDER BY source_row_num) AS _dup_rn
            FROM raw_medications
        )
        SELECT
            d.*,
            {m_start} AS start_date,
            {m_stop} AS stop_date,
            {m_start_sfx} AS start_time_suffix,
            {m_stop_sfx} AS stop_time_suffix,
            CASE
                WHEN d._dup_rn > 1 THEN 'DUPLICATE_ROW'
                WHEN NULLIF(TRIM(d.patient), '') IS NULL THEN 'MISSING_PATIENT_ID'
                WHEN p.raw_id IS NULL THEN 'UNKNOWN_PATIENT_ID'
                WHEN {m_start} IS NULL THEN 'INVALID_START_DATE'
                WHEN NULLIF(TRIM(d.stop), '') IS NOT NULL AND {m_stop} IS NULL THEN 'INVALID_STOP_DATE'
                WHEN {m_stop} IS NOT NULL AND {m_stop} < {m_start} THEN 'IMPOSSIBLE_DATE_ORDER'
                WHEN {m_start} < p.birth_date THEN 'EVENT_BEFORE_BIRTH'
                WHEN {q_post_death_sql} AND p.death_date IS NOT NULL AND {m_start} > p.death_date THEN 'EVENT_AFTER_DEATH'
                ELSE NULL
            END AS _reject_code
        FROM dedup d
        LEFT JOIN stg_patients p ON TRIM(d.patient) = p.raw_id
        """
    )
    _record_rejections(con, "eval_medications", "medications.csv")
    con.execute(
        """
        CREATE TEMP TABLE stg_medications AS
        SELECT
            TRIM(patient) AS raw_patient_id,
            NULLIF(TRIM(encounter), '') AS raw_encounter_id,
            NULLIF(TRIM(payer), '') AS raw_payer_id,
            start_date,
            start_time_suffix,
            stop_date,
            stop_time_suffix,
            NULLIF(TRIM(code), '') AS code,
            NULLIF(TRIM(description), '') AS description,
            TRY_CAST(NULLIF(TRIM(base_cost), '') AS DOUBLE) AS base_cost,
            TRY_CAST(NULLIF(TRIM(payer_coverage), '') AS DOUBLE) AS payer_coverage,
            TRY_CAST(NULLIF(TRIM(dispenses), '') AS INTEGER) AS dispenses,
            TRY_CAST(NULLIF(TRIM(totalcost), '') AS DOUBLE) AS total_cost,
            NULLIF(TRIM(reasoncode), '') AS reason_code,
            NULLIF(TRIM(reasondescription), '') AS reason_description
        FROM eval_medications
        WHERE _reject_code IS NULL
        """
    )
    con.execute("DROP TABLE eval_medications")

    # ---------------- 4. OBSERVATIONS ----------------
    o_cols = ["date", "patient", "encounter", "code", "description", "value", "units", "type"]
    o_date = safe_date_sql("d.date")
    o_sfx = time_suffix_sql("d.date")
    hba1c_spec = LAB_SPECS["4548-4"]
    hb_min = config.hba1c_min if config.hba1c_min is not None else hba1c_spec.min_plausible
    hb_max = config.hba1c_max if config.hba1c_max is not None else hba1c_spec.max_plausible
    hb_canon_sql = hba1c_canonical_value_sql("d.value", "d.units")

    con.execute(
        f"""
        CREATE TEMP TABLE eval_observations AS
        WITH dedup AS (
            SELECT *,
                   ROW_NUMBER() OVER (PARTITION BY {', '.join(o_cols)} ORDER BY source_row_num) AS _dup_rn
            FROM raw_observations
        )
        SELECT
            d.*,
            {o_date} AS obs_date,
            {o_sfx} AS obs_time_suffix,
            TRY_CAST(NULLIF(TRIM(d.value), '') AS DOUBLE) AS value_numeric,
            CASE
                WHEN d._dup_rn > 1 THEN 'DUPLICATE_ROW'
                WHEN NULLIF(TRIM(d.patient), '') IS NULL THEN 'MISSING_PATIENT_ID'
                WHEN p.raw_id IS NULL THEN 'UNKNOWN_PATIENT_ID'
                WHEN {o_date} IS NULL THEN 'INVALID_OBS_DATE'
                WHEN {o_date} < p.birth_date THEN 'EVENT_BEFORE_BIRTH'
                WHEN {q_post_death_sql} AND p.death_date IS NOT NULL AND {o_date} > p.death_date THEN 'EVENT_AFTER_DEATH'
                WHEN TRIM(d.code) = '4548-4' AND TRY_CAST(NULLIF(TRIM(d.value), '') AS DOUBLE) IS NULL
                    THEN 'INVALID_NUMERIC_VALUE'
                WHEN TRIM(d.code) = '4548-4' AND NULLIF(TRIM(d.units), '') IS NULL
                    THEN 'MISSING_REQUIRED_UNIT'
                WHEN TRIM(d.code) = '4548-4' AND LOWER(TRIM(d.units)) NOT IN ('%', 'mmol/mol')
                    THEN 'INVALID_LAB_UNIT'
                WHEN TRIM(d.code) = '4548-4' AND ({hb_canon_sql} < {hb_min} OR {hb_canon_sql} > {hb_max})
                    THEN 'IMPLAUSIBLE_HBA1C_VALUE'
                WHEN LOWER(TRIM(d.type)) = 'numeric' AND TRY_CAST(NULLIF(TRIM(d.value), '') AS DOUBLE) IS NULL
                    THEN 'INVALID_NUMERIC_VALUE'
                WHEN {q_blank_unit_sql} AND LOWER(TRIM(d.type)) = 'numeric' AND NULLIF(TRIM(d.units), '') IS NULL
                    THEN 'MISSING_REQUIRED_UNIT'
                ELSE NULL
            END AS _reject_code
        FROM dedup d
        LEFT JOIN stg_patients p ON TRIM(d.patient) = p.raw_id
        """
    )
    _record_rejections(con, "eval_observations", "observations.csv")
    con.execute(
        """
        CREATE TEMP TABLE stg_observations AS
        SELECT
            TRIM(patient) AS raw_patient_id,
            NULLIF(TRIM(encounter), '') AS raw_encounter_id,
            obs_date,
            obs_time_suffix,
            NULLIF(TRIM(code), '') AS code,
            NULLIF(TRIM(description), '') AS description,
            NULLIF(TRIM(value), '') AS value_raw,
            value_numeric,
            NULLIF(TRIM(units), '') AS units_raw,
            LOWER(NULLIF(TRIM(type), '')) AS obs_type
        FROM eval_observations
        WHERE _reject_code IS NULL
        """
    )
    con.execute("DROP TABLE eval_observations")

    # ---------------- Aggregate Audit Statistics ----------------
    files = ["patients.csv", "conditions.csv", "medications.csv", "observations.csv"]
    accepted_counts: dict[str, int] = {}
    rejected_counts: dict[str, int] = {}
    duplicate_counts: dict[str, int] = {}
    invalid_date_counts: dict[str, int] = {}
    unknown_patient_counts: dict[str, int] = {}
    unit_issue_counts: dict[str, int] = {}
    reasons_by_file: dict[str, dict[str, int]] = {}

    for fname in files:
        stg = "stg_" + fname.replace(".csv", "")
        accepted_counts[fname] = int(con.execute(f"SELECT COUNT(*) FROM {stg}").fetchone()[0])
        rows = con.execute(
            """
            SELECT rejection_code, COUNT(*)
            FROM rejected_records
            WHERE source_file = ?
            GROUP BY 1 ORDER BY 2 DESC
            """,
            [fname],
        ).fetchall()
        reason_map = {code: int(cnt) for code, cnt in rows}
        reasons_by_file[fname] = reason_map
        rejected_counts[fname] = sum(reason_map.values())
        duplicate_counts[fname] = reason_map.get("DUPLICATE_ROW", 0) + reason_map.get("DUPLICATE_PATIENT_ID", 0)
        invalid_date_counts[fname] = sum(
            reason_map.get(k, 0)
            for k in (
                "INVALID_BIRTHDATE",
                "INVALID_DEATHDATE",
                "INVALID_START_DATE",
                "INVALID_STOP_DATE",
                "INVALID_OBS_DATE",
                "IMPOSSIBLE_LIFESPAN",
                "IMPOSSIBLE_DATE_ORDER",
                "EVENT_BEFORE_BIRTH",
            )
        )
        unknown_patient_counts[fname] = reason_map.get("UNKNOWN_PATIENT_ID", 0)
        unit_issue_counts[fname] = reason_map.get("INVALID_LAB_UNIT", 0) + reason_map.get("MISSING_REQUIRED_UNIT", 0)

    return CleaningResult(
        accepted_counts=accepted_counts,
        rejected_counts=rejected_counts,
        duplicate_counts=duplicate_counts,
        invalid_date_counts=invalid_date_counts,
        unknown_patient_counts=unknown_patient_counts,
        unit_issue_counts=unit_issue_counts,
        rejection_reasons_by_file=reasons_by_file,
    )