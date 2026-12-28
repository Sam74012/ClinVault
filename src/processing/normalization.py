from __future__ import annotations

from dataclasses import dataclass
import duckdb

from src.processing.unit_conversion import hba1c_canonical_value_sql

# Documented RxNorm mapping verified directly from Phase 1 dataset exploration.
# Unlisted formulations fall back to an explicit word-boundary generic ingredient rule
# (NOT unrestricted fuzzy matching).
RXNORM_GENERIC_MAP: dict[str, str] = {
    "860975": "metformin",       # 24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet (215 pts)
    "106892": "insulin",         # Insulin human isophane 70 / regular 30 [Humulin] (232 pts)
    "865098": "insulin lispro",  # Insulin Lispro 100 UNT/ML [Humalog] (1 pt)
    "897122": "liraglutide",     # 3 ML liraglutide 6 MG/ML Pen Injector (2 pts)
    "1373463": "canagliflozin",  # canagliflozin 100 MG Oral Tablet (1 pt)
}

EXPLICIT_BRAND_MAP: dict[str, str] = {
    "glucophage": "metformin",
}


@dataclass
class NormalizationStats:
    rxnorm_mapped_rows: int
    explicit_name_mapped_rows: int
    hba1c_converted_from_ifcc: int
    hba1c_total_percent_rows: int
    metformin_distinct_patients: int


def normalize_clinical_tables(con: duckdb.DuckDBPyConnection) -> NormalizationStats:
    """
    Create normalized staging tables (norm_medications, norm_observations) with
    canonical generic drug names and canonical HbA1c (%) units.
    """
    rx_cases = " ".join(
        f"WHEN code = '{rx}' THEN '{gen}'" for rx, gen in RXNORM_GENERIC_MAP.items()
    )
    brand_cases = " OR ".join(
        f"regexp_matches(LOWER(COALESCE(description, '')), '\\b{brand}\\b')"
        for brand in EXPLICIT_BRAND_MAP
    )

    con.execute("DROP TABLE IF EXISTS norm_medications")
    con.execute(
        f"""
        CREATE TEMP TABLE norm_medications AS
        SELECT
            raw_patient_id,
            raw_encounter_id,
            raw_payer_id,
            start_date,
            start_time_suffix,
            stop_date,
            stop_time_suffix,
            code,
            description,
            CASE
                {rx_cases}
                WHEN regexp_matches(LOWER(COALESCE(description, '')), '\\bmetformin\\b')
                     OR ({brand_cases}) THEN 'metformin'
                ELSE LOWER(TRIM(COALESCE(description, '')))
            END AS generic_name,
            CASE
                WHEN code IN ({', '.join(f"'{k}'" for k in RXNORM_GENERIC_MAP)}) THEN 'rxnorm_map'
                WHEN regexp_matches(LOWER(COALESCE(description, '')), '\\bmetformin\\b')
                     OR ({brand_cases}) THEN 'explicit_name_map'
                ELSE 'lowercase_passthrough'
            END AS normalization_method,
            base_cost,
            payer_coverage,
            dispenses,
            total_cost,
            reason_code,
            reason_description
        FROM stg_medications
        """
    )

    hb_canon_sql = hba1c_canonical_value_sql("value_raw", "units_raw")
    con.execute("DROP TABLE IF EXISTS norm_observations")
    con.execute(
        f"""
        CREATE TEMP TABLE norm_observations AS
        SELECT
            raw_patient_id,
            raw_encounter_id,
            obs_date,
            obs_time_suffix,
            code,
            description,
            value_raw,
            value_numeric,
            units_raw,
            CASE
                WHEN code = '4548-4' THEN '%'
                ELSE units_raw
            END AS canonical_unit,
            CASE
                WHEN code = '4548-4' THEN {hb_canon_sql}
                ELSE value_numeric
            END AS canonical_value,
            CASE
                WHEN code = '4548-4' AND LOWER(TRIM(COALESCE(units_raw, ''))) = 'mmol/mol' THEN TRUE
                ELSE FALSE
            END AS unit_converted,
            obs_type
        FROM stg_observations
        """
    )

    rx_n = con.execute(
        "SELECT COUNT(*) FROM norm_medications WHERE normalization_method = 'rxnorm_map'"
    ).fetchone()[0]
    name_n = con.execute(
        "SELECT COUNT(*) FROM norm_medications WHERE normalization_method = 'explicit_name_map'"
    ).fetchone()[0]
    ifcc_n = con.execute(
        "SELECT COUNT(*) FROM norm_observations WHERE code = '4548-4' AND unit_converted"
    ).fetchone()[0]
    hb_n = con.execute(
        "SELECT COUNT(*) FROM norm_observations WHERE code = '4548-4' AND canonical_unit = '%'"
    ).fetchone()[0]
    met_pats = con.execute(
        "SELECT COUNT(DISTINCT raw_patient_id) FROM norm_medications WHERE generic_name = 'metformin'"
    ).fetchone()[0]

    return NormalizationStats(
        rxnorm_mapped_rows=int(rx_n),
        explicit_name_mapped_rows=int(name_n),
        hba1c_converted_from_ifcc=int(ifcc_n),
        hba1c_total_percent_rows=int(hb_n),
        metformin_distinct_patients=int(met_pats),
    )