from __future__ import annotations

import json
from pathlib import Path
import duckdb

from src.processing.cleaning import CleaningResult
from src.processing.normalization import NormalizationStats


def write_audit_reports(
    con: duckdb.DuckDBPyConnection,
    reports_dir: Path,
    raw_counts: dict[str, int],
    missing_counts: dict[str, dict[str, int]],
    cleaning: CleaningResult,
    normalization: NormalizationStats,
    shift_stats: dict[str, int],
    research_count: int,
    research_elapsed_ms: float,
    ephemeral_key_used: bool,
) -> dict:
    reports_dir.mkdir(parents=True, exist_ok=True)
    rej_csv = (reports_dir / "rejected_records.csv").as_posix().replace("'", "''")
    con.execute(
        f"COPY rejected_records TO '{rej_csv}' (HEADER, DELIMITER ',')"
    )

    summary = {
        "raw_counts": raw_counts,
        "accepted_counts": cleaning.accepted_counts,
        "rejected_counts": cleaning.rejected_counts,
        "duplicate_counts": cleaning.duplicate_counts,
        "invalid_date_counts": cleaning.invalid_date_counts,
        "unknown_patient_counts": cleaning.unknown_patient_counts,
        "unit_issue_counts": cleaning.unit_issue_counts,
        "rejection_reasons_by_file": cleaning.rejection_reasons_by_file,
        "missing_counts_raw": missing_counts,
        "normalization": {
            "rxnorm_mapped_rows": normalization.rxnorm_mapped_rows,
            "explicit_name_mapped_rows": normalization.explicit_name_mapped_rows,
            "hba1c_converted_from_ifcc": normalization.hba1c_converted_from_ifcc,
            "hba1c_total_percent_rows": normalization.hba1c_total_percent_rows,
            "metformin_distinct_patients": normalization.metformin_distinct_patients,
        },
        "date_shifting": shift_stats,
        "ephemeral_key_used": ephemeral_key_used,
        "research_question_result": {
            "qualifying_patients": research_count,
            "elapsed_ms": research_elapsed_ms,
        },
        "reconciliation_ok": all(
            raw_counts[f] == cleaning.accepted_counts[f] + cleaning.rejected_counts[f]
            for f in raw_counts
        ),
    }

    (reports_dir / "audit_summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    return summary