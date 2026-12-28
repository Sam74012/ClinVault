from __future__ import annotations

import hashlib
import hmac
import duckdb


def compute_shift_days(shift_key: bytes, raw_patient_id: str, max_shift_days: int) -> int:
    """
    Deterministic keyed HMAC offset in [-max_shift_days, +max_shift_days] \\ {0}.
    Uses the same offset across all 4 files for a given patient.
    """
    if max_shift_days == 0:
        return 0
    digest = hmac.new(shift_key, raw_patient_id.encode("utf-8"), hashlib.sha256).digest()
    raw_int = int.from_bytes(digest[:8], "big")
    span = 2 * max_shift_days + 1
    offset = (raw_int % span) - max_shift_days
    if offset == 0:
        offset = 1 if (digest[8] & 1) else -1
    return offset


def build_shift_map(
    con: duckdb.DuckDBPyConnection,
    shift_key: bytes,
    max_shift_days: int,
) -> dict[str, int]:
    """Create temporary patient shift table (dropped before final DB export)."""
    raw_ids = [
        r[0] for r in con.execute("SELECT DISTINCT raw_id FROM stg_patients").fetchall()
    ]
    rows = [(rid, compute_shift_days(shift_key, rid, max_shift_days)) for rid in raw_ids]
    con.execute("DROP TABLE IF EXISTS _shift_map")
    con.execute("CREATE TEMP TABLE _shift_map (raw_id VARCHAR, shift_days INTEGER)")
    con.executemany("INSERT INTO _shift_map VALUES (?, ?)", rows)
    offsets = [off for _, off in rows]
    return {
        "patients_shifted": len(rows),
        "min_offset_days": min(offsets) if offsets else 0,
        "max_offset_days": max(offsets) if offsets else 0,
        "zero_offset_count": sum(1 for o in offsets if o == 0),
    }