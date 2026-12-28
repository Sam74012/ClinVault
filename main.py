from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

import duckdb

from src.analytics.research_query import CohortSpec, execute_cohort_query
from src.analytics.temporal_integrity import run_temporal_integrity_checks
from src.config import ClinVaultConfig
from src.database.storage import materialize_clean_tables, save_clean_warehouse
from src.ingestion.loader import ingest_raw_csvs
from src.privacy.date_shifting import build_shift_map
from src.privacy.pseudonymization import build_id_maps, scan_for_pii_leaks
from src.processing.cleaning import clean_and_validate_all
from src.processing.normalization import normalize_clinical_tables
from src.reporting.audit import write_audit_reports
from src.reporting.quality_scorecard import generate_quality_scorecard

logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
logger = logging.getLogger("clinvault")


def run_pipeline(data_dir: Path, config: ClinVaultConfig | None = None) -> dict:
    cfg = config or ClinVaultConfig()
    id_key, shift_key, ephemeral_key = cfg.resolve_keys()

    con = duckdb.connect(":memory:")
    try:
        logger.info("1/7 Ingesting raw CSVs from %s", data_dir)
        raw_counts, missing_counts = ingest_raw_csvs(con, data_dir)

        logger.info("2/7 Validating, deduplicating, and cleaning records")
        cleaning = clean_and_validate_all(con, cfg)

        logger.info("3/7 Normalizing drug names and lab units")
        norm_stats = normalize_clinical_tables(con)

        logger.info("4/7 Pseudonymizing identifiers and generating patient date shifts")
        total_patients, fingerprint = build_id_maps(con, id_key)
        shift_stats = build_shift_map(con, shift_key, cfg.shift_range_days)

        # Build pre-shift view strictly in memory for invariance validation
        materialize_clean_tables(con, apply_date_shift=False, target_prefix="pre_")
        primary_spec = CohortSpec()
        res_before = execute_cohort_query(con, primary_spec, table_prefix="pre_")

        # Build final clean date-shifted tables
        materialize_clean_tables(con, apply_date_shift=True, target_prefix="clean_")
        res_after = execute_cohort_query(con, primary_spec, table_prefix="clean_")

        logger.info("5/7 Running Temporal Integrity Guardian & saving DuckDB warehouse")
        temporal = run_temporal_integrity_checks(con, res_before.count, res_after.count)
        cfg.reports_dir.mkdir(parents=True, exist_ok=True)
        (cfg.reports_dir / "temporal_integrity.json").write_text(
            json.dumps(temporal, indent=2), encoding="utf-8"
        )

        save_clean_warehouse(
            con,
            cfg.db_path,
            metadata={
                "dataset_fingerprint": fingerprint,
                "total_patients": str(total_patients),
                "k_threshold": str(cfg.k_threshold),
                "shift_range_days": str(cfg.shift_range_days),
                "quarantine_post_death": str(cfg.quarantine_post_death),
            },
        )

        logger.info("6/7 Generating audit reports & Data Quality Scorecard")
        audit = write_audit_reports(
            con=con,
            reports_dir=cfg.reports_dir,
            raw_counts=raw_counts,
            missing_counts=missing_counts,
            cleaning=cleaning,
            normalization=norm_stats,
            shift_stats=shift_stats,
            research_count=res_after.count,
            research_elapsed_ms=res_after.elapsed_ms,
            ephemeral_key_used=ephemeral_key,
        )
        generate_quality_scorecard(cfg.reports_dir, raw_counts, missing_counts, cleaning)

        logger.info("7/7 Running automated PII leak verification")
        clean_ro = duckdb.connect(str(cfg.db_path), read_only=True)
        try:
            pii_check = scan_for_pii_leaks(clean_ro, con, cfg.reports_dir)
        finally:
            clean_ro.close()
        (cfg.reports_dir / "pii_leak_check.json").write_text(
            json.dumps(pii_check, indent=2), encoding="utf-8"
        )
        if not pii_check["passed"]:
            raise RuntimeError(f"PII leak check FAILED: {pii_check}")

        (cfg.reports_dir / "research_result.json").write_text(
            json.dumps(
                {
                    "question": (
                        "How many patients aged 18 or over when they started metformin, "
                        "with type 2 diabetes (SNOMED 44054006), had at least one HbA1c "
                        "(LOINC 4548-4) > 5.7% after their first metformin calendar date?"
                    ),
                    "count_before_shift": res_before.count,
                    "count_after_shift": res_after.count,
                    "date_shift_invariant": res_before.count == res_after.count,
                    "elapsed_ms": res_after.elapsed_ms,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        logger.info(
            "Done! Qualifying patients=%d (before shift=%d, after shift=%d, invariant=%s, PII check=%s, reconcile=%s)",
            res_after.count,
            res_before.count,
            res_after.count,
            temporal["date_shift_invariant"],
            pii_check["passed"],
            audit["reconciliation_ok"],
        )
        return {
            "research_count": res_after.count,
            "temporal": temporal,
            "pii_check": pii_check,
            "audit": audit,
        }
    finally:
        con.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="ClinVault Privacy-Preserving Pipeline")
    parser.add_argument(
        "--data-dir",
        type=Path,
        required=True,
        help="Path to directory containing the 4 raw clinical CSV files",
    )
    args = parser.parse_args()
    run_pipeline(args.data_dir)


if __name__ == "__main__":
    main()