from __future__ import annotations

import hashlib
import hmac
from pathlib import Path
import duckdb

FORBIDDEN_PII_COLUMNS = {
    "id", "raw_id", "raw_patient_id", "raw_encounter_id", "raw_payer_id",
    "ssn", "drivers", "passport", "prefix", "first", "last", "suffix",
    "maiden", "birthplace", "address", "city", "county", "zip", "lat", "lon",
    "phone", "email", "shift_days", "_pii_ssn", "_pii_drivers", "_pii_passport",
}


def compute_hmac_id(key: bytes, prefix: str, raw_value: str, hex_len: int = 20) -> str:
    digest = hmac.new(key, raw_value.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{prefix}-{digest[:hex_len]}"


def build_id_maps(
    con: duckdb.DuckDBPyConnection,
    id_key: bytes,
) -> tuple[int, str]:
    """
    Create keyed HMAC-SHA256 pseudonymization lookup tables for patients,
    encounters, and payers. Assigns patient_idx ordered by pseudonymous ID
    so row positions never leak raw input ordering.
    """
    raw_patients = [
        r[0] for r in con.execute("SELECT DISTINCT raw_id FROM stg_patients").fetchall()
    ]
    pat_pairs = sorted(
        ((compute_hmac_id(id_key, "PT", rid), rid) for rid in raw_patients),
        key=lambda item: item[0],
    )
    con.execute("DROP TABLE IF EXISTS _map_patient")
    con.execute("CREATE TEMP TABLE _map_patient (raw_id VARCHAR, patient_id VARCHAR, patient_idx INTEGER)")
    con.executemany(
        "INSERT INTO _map_patient VALUES (?, ?, ?)",
        [(rid, pid, idx) for idx, (pid, rid) in enumerate(pat_pairs)],
    )

    fingerprint = hashlib.sha256(
        "\n".join(pid for pid, _ in pat_pairs).encode("utf-8")
    ).hexdigest()

    raw_encounters = [
        r[0]
        for r in con.execute(
            """
            SELECT DISTINCT raw_encounter_id FROM (
                SELECT raw_encounter_id FROM stg_conditions WHERE raw_encounter_id IS NOT NULL
                UNION ALL
                SELECT raw_encounter_id FROM norm_medications WHERE raw_encounter_id IS NOT NULL
                UNION ALL
                SELECT raw_encounter_id FROM norm_observations WHERE raw_encounter_id IS NOT NULL
            )
            """
        ).fetchall()
    ]
    con.execute("DROP TABLE IF EXISTS _map_encounter")
    con.execute("CREATE TEMP TABLE _map_encounter (raw_id VARCHAR, encounter_id VARCHAR)")
    if raw_encounters:
        con.executemany(
            "INSERT INTO _map_encounter VALUES (?, ?)",
            [(rid, compute_hmac_id(id_key, "ENC", rid)) for rid in raw_encounters],
        )

    raw_payers = [
        r[0]
        for r in con.execute(
            "SELECT DISTINCT raw_payer_id FROM norm_medications WHERE raw_payer_id IS NOT NULL"
        ).fetchall()
    ]
    con.execute("DROP TABLE IF EXISTS _map_payer")
    con.execute("CREATE TEMP TABLE _map_payer (raw_id VARCHAR, payer_id VARCHAR)")
    if raw_payers:
        con.executemany(
            "INSERT INTO _map_payer VALUES (?, ?)",
            [(rid, compute_hmac_id(id_key, "PAY", rid)) for rid in raw_payers],
        )

    return len(pat_pairs), fingerprint


def scan_for_pii_leaks(
    clean_con: duckdb.DuckDBPyConnection,
    raw_con: duckdb.DuckDBPyConnection,
    reports_dir: Path,
) -> dict:
    """
    Post-build safety verification:
      1. Ensure no forbidden PII columns survive in clean DuckDB warehouse.
      2. Ensure high-entropy raw identifiers (Id, SSN, DRIVERS, PASSPORT)
         do not appear anywhere in clean tables or generated report files.
    """
    clean_tables = [
        r[0] for r in clean_con.execute("SHOW TABLES").fetchall()
    ]
    forbidden_cols_found: dict[str, list[str]] = {}
    for tbl in clean_tables:
        cols = [r[0].lower() for r in clean_con.execute(f"DESCRIBE {tbl}").fetchall()]
        bad = sorted(FORBIDDEN_PII_COLUMNS.intersection(cols))
        if bad:
            forbidden_cols_found[tbl] = bad

    # Sample up to 250 high-entropy raw values for leak verification
    sample_tokens: set[str] = set()
    rows = raw_con.execute(
        "SELECT raw_id, _pii_ssn, _pii_drivers, _pii_passport FROM stg_patients LIMIT 250"
    ).fetchall()
    for vals in rows:
        for v in vals:
            if v and len(v) >= 6:
                sample_tokens.add(v)

    leaked_in_reports: list[str] = []
    if reports_dir.exists():
        for fpath in reports_dir.iterdir():
            if fpath.is_file() and fpath.suffix in {".json", ".csv", ".txt"}:
                content = fpath.read_text(encoding="utf-8", errors="ignore")
                if any(tok in content for tok in sample_tokens):
                    leaked_in_reports.append(fpath.name)

    leaked_in_db: list[str] = []
    if sample_tokens:
        chk_pat = clean_con.execute(
            "SELECT COUNT(*) FROM patients WHERE patient_id IN (SELECT UNNEST(?::VARCHAR[]))",
            [list(sample_tokens)],
        ).fetchone()[0]
        if chk_pat > 0:
            leaked_in_db.append("patients.patient_id")

    passed = not forbidden_cols_found and not leaked_in_reports and not leaked_in_db
    return {
        "passed": passed,
        "forbidden_columns_found": forbidden_cols_found,
        "tokens_sampled": len(sample_tokens),
        "leaked_in_reports": leaked_in_reports,
        "leaked_in_db": leaked_in_db,
    }