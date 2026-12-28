from __future__ import annotations

import json
from pathlib import Path
from typing import Literal, Optional

import duckdb
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.analytics.research_query import CohortSpec, execute_cohort_query
from src.config import ClinVaultConfig
from src.privacy.query_protection import QueryPrivacyGuard

# External reason strings intentionally mask internal differencing/complement causes
# to reduce oracle leakage through error messages.
EXTERNAL_REASON_MAP: dict[str, str] = {
    "SMALL_CELL_SUPPRESSION": "SMALL_CELL_SUPPRESSION",
    "COMPLEMENT_SUPPRESSION": "DISCLOSURE_CONTROL_BLOCKED",
    "DIFFERENCING_SYMMETRIC": "DISCLOSURE_CONTROL_BLOCKED",
    "DIFFERENCING_VENN_REGION": "DISCLOSURE_CONTROL_BLOCKED",
    "QUERY_BUDGET_EXHAUSTED": "QUERY_BUDGET_EXHAUSTED",
    "RATE_LIMIT_EXCEEDED": "RATE_LIMIT_EXCEEDED",
}


class CohortQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    diagnosis_code: Optional[str] = Field(default="44054006", max_length=64)
    drug: Optional[str] = Field(default="metformin", max_length=128)
    lab_code: Optional[str] = Field(default="4548-4", max_length=64)
    lab_unit: Optional[str] = Field(default="%", max_length=32)
    lab_op: Literal[">", ">=", "<", "<=", "="] = ">"
    threshold: Optional[float] = Field(default=5.7, ge=-1e6, le=1e6)
    age_min: Optional[int] = Field(default=18, ge=0, le=130)
    age_max: Optional[int] = Field(default=None, ge=0, le=130)
    strictly_after_index_date: bool = True

    @field_validator("diagnosis_code", "drug", "lab_code", "lab_unit", mode="before")
    @classmethod
    def _clean_blank_to_none(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        stripped = str(value).strip()
        return stripped if stripped else None

    def to_spec(self) -> CohortSpec:
        if self.age_min is not None and self.age_max is not None and self.age_min > self.age_max:
            raise ValueError("age_min cannot exceed age_max")
        return CohortSpec(
            diagnosis_code=self.diagnosis_code,
            drug=self.drug,
            lab_code=self.lab_code,
            lab_unit=self.lab_unit if self.lab_code is not None else None,
            lab_op=self.lab_op,
            threshold=self.threshold if self.lab_code is not None else None,
            age_min=self.age_min,
            age_max=self.age_max,
            strictly_after_index_date=self.strictly_after_index_date,
        )


def _read_metadata(db_path: Path) -> dict[str, str]:
    if not db_path.is_file():
        raise FileNotFoundError(
            f"Processed warehouse not found at {db_path}. Run: python main.py --data-dir ./data/raw"
        )
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        rows = con.execute("SELECT key, value FROM pipeline_metadata").fetchall()
        return {k: v for k, v in rows}
    finally:
        con.close()


def _load_json_report(reports_dir: Path, filename: str) -> dict:
    fpath = reports_dir / filename
    if not fpath.is_file():
        raise HTTPException(status_code=404, detail=f"Report not generated yet: {filename}")
    return json.loads(fpath.read_text(encoding="utf-8"))


def create_app(config: ClinVaultConfig | None = None) -> FastAPI:
    cfg = config or ClinVaultConfig()
    app = FastAPI(
        title="ClinVault Aggregate Research API",
        version="1.0.0",
        description=(
            "Aggregate-only clinical research API with k-anonymity suppression, "
            "complement checks, heuristic differencing protection, and rate limiting. "
            "Arbitrary SQL and patient-level access are strictly disabled."
        ),
    )

    state: dict[str, object] = {"guard": None, "fingerprint": None}

    def get_guard() -> QueryPrivacyGuard:
        meta = _read_metadata(cfg.db_path)
        fp = meta["dataset_fingerprint"]
        if state["guard"] is None or state["fingerprint"] != fp:
            state["guard"] = QueryPrivacyGuard(
                db_path=cfg.guard_db_path,
                total_patients=int(meta["total_patients"]),
                dataset_fingerprint=fp,
                k=cfg.k_threshold,
                strict_venn=cfg.strict_venn,
                max_unique_queries=cfg.max_unique_queries,
                rate_limit_max=cfg.rate_limit_max,
                rate_limit_window_sec=cfg.rate_limit_window_sec,
            )
            state["fingerprint"] = fp
        return state["guard"]  # type: ignore[return-value]

    @app.get("/health")
    def health() -> dict:
        warehouse_ready = cfg.db_path.is_file()
        return {
            "status": "ok" if warehouse_ready else "warehouse_missing",
            "warehouse_ready": warehouse_ready,
            "k_threshold": cfg.k_threshold,
            "strict_venn": cfg.strict_venn,
        }

    @app.get("/pipeline/stats")
    def pipeline_stats() -> dict:
        meta = _read_metadata(cfg.db_path)
        con = duckdb.connect(str(cfg.db_path), read_only=True)
        try:
            counts = {
                tbl: int(con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
                for tbl in ("patients", "conditions", "medications", "observations")
            }
        finally:
            con.close()
        return {
            "table_row_counts": counts,
            "run_timestamp_utc": meta.get("run_timestamp_utc"),
            "shift_range_days": int(meta.get("shift_range_days", cfg.shift_range_days)),
            "k_threshold": int(meta.get("k_threshold", cfg.k_threshold)),
        }

    @app.post("/query/research")
    def query_research(payload: CohortQueryRequest, request: Request):
        try:
            spec = payload.to_spec()
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        try:
            guard = get_guard()
        except FileNotFoundError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        con = duckdb.connect(str(cfg.db_path), read_only=True)
        try:
            result = execute_cohort_query(con, spec)
        finally:
            con.close()

        client_id = request.headers.get("X-Analyst-Id") or (
            request.client.host if request.client else "anonymous"
        )
        decision = guard.evaluate_and_record(
            cohort_mask=result.cohort_mask,
            canonical_query_sig=result.query_signature,
            client_id=client_id,
        )

        if not decision.allowed:
            ext_reason = EXTERNAL_REASON_MAP.get(decision.reason, "DISCLOSURE_CONTROL_BLOCKED")
            status_code = 429 if decision.reason == "RATE_LIMIT_EXCEEDED" else 200
            msg = (
                f"Results containing fewer than {cfg.k_threshold} patients cannot be disclosed."
                if ext_reason == "SMALL_CELL_SUPPRESSION"
                else decision.message
            )
            return JSONResponse(
                status_code=status_code,
                content={
                    "status": "blocked",
                    "reason": ext_reason,
                    "message": msg,
                    "elapsed_ms": result.elapsed_ms,
                },
            )

        return {
            "status": "allowed",
            "qualifying_patients": decision.count,
            "cached_repeat": decision.cached,
            "elapsed_ms": result.elapsed_ms,
            "privacy_check": "passed",
            "k_threshold": cfg.k_threshold,
            "query": payload.model_dump(),
        }

    @app.get("/privacy/stats")
    def privacy_stats() -> dict:
        try:
            guard = get_guard()
        except FileNotFoundError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        stats = guard.get_privacy_stats()
        pii_report = (
            json.loads((cfg.reports_dir / "pii_leak_check.json").read_text(encoding="utf-8"))
            if (cfg.reports_dir / "pii_leak_check.json").is_file()
            else None
        )
        return {"query_guard": stats, "pii_leak_check": pii_report}

    @app.get("/audit/summary")
    def audit_summary() -> dict:
        return _load_json_report(cfg.reports_dir, "audit_summary.json")

    @app.get("/quality/scorecard")
    def quality_scorecard() -> dict:
        return _load_json_report(cfg.reports_dir, "quality_scorecard.json")

    @app.get("/temporal/integrity")
    def temporal_integrity() -> dict:
        return _load_json_report(cfg.reports_dir, "temporal_integrity.json")

    return app


app = create_app()