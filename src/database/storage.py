from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import duckdb


def materialize_clean_tables(
    con: duckdb.DuckDBPyConnection,
    apply_date_shift: bool,
    target_prefix: str = "clean_",
) -> None:
    """
    Build pseudonymized (and optionally date-shifted) clinical tables
    containing ZERO original PII columns or shift offsets.
    """
    shift_expr = "s.shift_days" if apply_date_shift else "0"

    con.execute(f"DROP TABLE IF EXISTS {target_prefix}patients")
    con.execute(
        f"""
        CREATE TEMP TABLE {target_prefix}patients AS
        SELECT
            mp.patient_idx,
            mp.patient_id,
            (p.birth_date + ({shift_expr})::INTEGER)::DATE AS birth_date,
            CASE WHEN p.death_date IS NOT NULL
                 THEN (p.death_date + ({shift_expr})::INTEGER)::DATE
                 ELSE NULL END AS death_date,
            p.marital,
            p.race,
            p.ethnicity,
            p.gender,
            p.state,
            p.healthcare_expenses,
            p.healthcare_coverage
        FROM stg_patients p
        JOIN _map_patient mp ON p.raw_id = mp.raw_id
        JOIN _shift_map s ON p.raw_id = s.raw_id
        """
    )

    con.execute(f"DROP TABLE IF EXISTS {target_prefix}conditions")
    con.execute(
        f"""
        CREATE TEMP TABLE {target_prefix}conditions AS
        SELECT
            mp.patient_id,
            me.encounter_id,
            (c.start_date + ({shift_expr})::INTEGER)::DATE AS start_date,
            CASE WHEN c.stop_date IS NOT NULL
                 THEN (c.stop_date + ({shift_expr})::INTEGER)::DATE
                 ELSE NULL END AS stop_date,
            c.code,
            c.description
        FROM stg_conditions c
        JOIN _map_patient mp ON c.raw_patient_id = mp.raw_id
        JOIN _shift_map s ON c.raw_patient_id = s.raw_id
        LEFT JOIN _map_encounter me ON c.raw_encounter_id = me.raw_id
        """
    )

    con.execute(f"DROP TABLE IF EXISTS {target_prefix}medications")
    con.execute(
        f"""
        CREATE TEMP TABLE {target_prefix}medications AS
        SELECT
            mp.patient_id,
            me.encounter_id,
            my.payer_id,
            (m.start_date + ({shift_expr})::INTEGER)::DATE AS start_date,
            STRFTIME((m.start_date + ({shift_expr})::INTEGER)::DATE, '%Y-%m-%d') || m.start_time_suffix AS start_ts,
            CASE WHEN m.stop_date IS NOT NULL
                 THEN (m.stop_date + ({shift_expr})::INTEGER)::DATE
                 ELSE NULL END AS stop_date,
            CASE WHEN m.stop_date IS NOT NULL
                 THEN STRFTIME((m.stop_date + ({shift_expr})::INTEGER)::DATE, '%Y-%m-%d') || m.stop_time_suffix
                 ELSE NULL END AS stop_ts,
            m.code,
            m.description,
            m.generic_name,
            m.normalization_method,
            m.base_cost,
            m.payer_coverage,
            m.dispenses,
            m.total_cost,
            m.reason_code,
            m.reason_description
        FROM norm_medications m
        JOIN _map_patient mp ON m.raw_patient_id = mp.raw_id
        JOIN _shift_map s ON m.raw_patient_id = s.raw_id
        LEFT JOIN _map_encounter me ON m.raw_encounter_id = me.raw_id
        LEFT JOIN _map_payer my ON m.raw_payer_id = my.raw_id
        """
    )

    con.execute(f"DROP TABLE IF EXISTS {target_prefix}observations")
    con.execute(
        f"""
        CREATE TEMP TABLE {target_prefix}observations AS
        SELECT
            mp.patient_id,
            me.encounter_id,
            (o.obs_date + ({shift_expr})::INTEGER)::DATE AS obs_date,
            STRFTIME((o.obs_date + ({shift_expr})::INTEGER)::DATE, '%Y-%m-%d') || o.obs_time_suffix AS obs_ts,
            o.code,
            o.description,
            o.value_raw,
            o.value_numeric,
            o.units_raw,
            o.canonical_unit,
            o.canonical_value,
            o.unit_converted,
            o.obs_type
        FROM norm_observations o
        JOIN _map_patient mp ON o.raw_patient_id = mp.raw_id
        JOIN _shift_map s ON o.raw_patient_id = s.raw_id
        LEFT JOIN _map_encounter me ON o.raw_encounter_id = me.raw_id
        """
    )


def save_clean_warehouse(
    mem_con: duckdb.DuckDBPyConnection,
    db_path: Path,
    metadata: dict[str, str],
) -> None:
    """Persist ONLY clean, pseudonymized, date-shifted tables to DuckDB."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    wal = db_path.with_suffix(db_path.suffix + ".wal")
    if wal.exists():
        wal.unlink()

    out_path_sql = db_path.as_posix().replace("'", "''")
    mem_con.execute(f"ATTACH '{out_path_sql}' AS warehouse")
    try:
        for tbl in ("patients", "conditions", "medications", "observations"):
            mem_con.execute(f"CREATE TABLE warehouse.{tbl} AS SELECT * FROM clean_{tbl}")
        mem_con.execute("CREATE TABLE warehouse.pipeline_metadata (key VARCHAR PRIMARY KEY, value VARCHAR)")
        meta_rows = list(metadata.items()) + [
            ("run_timestamp_utc", datetime.now(timezone.utc).isoformat())
        ]
        mem_con.executemany("INSERT INTO warehouse.pipeline_metadata VALUES (?, ?)", meta_rows)
    finally:
        mem_con.execute("DETACH warehouse")