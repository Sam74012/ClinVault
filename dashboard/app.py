from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import duckdb
import httpx
import pandas as pd
import streamlit as st

from src.analytics.research_query import CohortSpec, execute_cohort_query
from src.config import ClinVaultConfig
from src.privacy.query_protection import QueryPrivacyGuard

st.set_page_config(page_title="ClinVault Dashboard", layout="wide")


def load_json(path: Path) -> dict | None:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


@st.cache_resource
def init_sandbox_cfg() -> ClinVaultConfig:
    from src.demo_sandbox import build_synthetic_sandbox

    return build_synthetic_sandbox()


def get_local_guard(cfg: ClinVaultConfig) -> QueryPrivacyGuard:
    con = duckdb.connect(str(cfg.db_path), read_only=True)
    try:
        meta = dict(con.execute("SELECT key, value FROM pipeline_metadata").fetchall())
    finally:
        con.close()
    return QueryPrivacyGuard(
        db_path=cfg.guard_db_path,
        total_patients=int(meta["total_patients"]),
        dataset_fingerprint=meta["dataset_fingerprint"],
        k=cfg.k_threshold,
        strict_venn=cfg.strict_venn,
        max_unique_queries=cfg.max_unique_queries,
        rate_limit_max=cfg.rate_limit_max,
        rate_limit_window_sec=cfg.rate_limit_window_sec,
    )


base_cfg = ClinVaultConfig()
sandbox_mode = not base_cfg.db_path.is_file()
query_cfg = init_sandbox_cfg() if sandbox_mode else base_cfg

# Keep all pipeline reports tied to ONE dataset source so counts never mix.
has_committed_reports = (base_cfg.reports_dir / "audit_summary.json").is_file()
report_cfg = base_cfg if (not sandbox_mode or has_committed_reports) else query_cfg
using_sandbox_reports = sandbox_mode and not has_committed_reports

audit = load_json(report_cfg.reports_dir / "audit_summary.json")
scorecard = load_json(report_cfg.reports_dir / "quality_scorecard.json")
temporal = load_json(report_cfg.reports_dir / "temporal_integrity.json")
pii_check = load_json(report_cfg.reports_dir / "pii_leak_check.json")
research_res = load_json(report_cfg.reports_dir / "research_result.json")
test_results = load_json(base_cfg.reports_dir / "test_results.json")

st.title("ClinVault — Privacy-Preserving Clinical Research Platform")
st.caption(
    "Aggregate-only analytics • Pseudonymized HMAC-SHA256 IDs • "
    "Deterministic date shifting • Heuristic differencing guard"
)

if sandbox_mode:
    if using_sandbox_reports:
        st.warning(
            "Cloud Demo Mode (Sandbox Only): No processed DuckDB or committed `reports/` found, "
            "so all tabs currently reflect the 60-patient synthetic sandbox (`30` qualifying)."
        )
    else:
        st.warning(
            "Cloud Demo Mode: Coherent data is not uploaded per hackathon rules. "
            "Overview, Data Quality, and Security & Audit tabs show verified aggregate reports "
            "from the real 1.89M-row dataset (`66` qualifying). Interactive queries in the "
            "Research Query tab run on an isolated 60-patient synthetic sandbox (`30` qualifying)."
        )

with st.sidebar:
    st.header("Query Engine")
    if sandbox_mode:
        use_api = False
        api_url = "http://127.0.0.1:8000"
        st.info("Running in Cloud Sandbox Mode (direct read-only DuckDB). Local FastAPI toggle disabled.")
    else:
        use_api = st.toggle("Route queries via FastAPI", value=False)
        api_url = st.text_input("FastAPI Base URL", value="http://127.0.0.1:8000", disabled=not use_api)

    st.divider()
    st.markdown("**Privacy Settings**")
    st.write(f"Small-cell threshold (`k`): **{query_cfg.k_threshold}**")
    st.write(f"Date-shift window: **±{query_cfg.shift_range_days} days**")
    st.write(f"4-region Venn guard: **{query_cfg.strict_venn}**")
    st.divider()
    st.caption(
        "To run against the full dataset locally:\n"
        "`python main.py --data-dir ./data/raw`"
    )

tab_overview, tab_quality, tab_query, tab_security = st.tabs(
    ["Overview", "Data Quality", "Research Query", "Security & Audit"]
)

# ---------------- TAB 1: OVERVIEW ----------------
with tab_overview:
    if audit is None:
        st.info(
            "No audit summary found yet. Run `python main.py --data-dir ./data/raw` "
            "to populate pipeline overview metrics."
        )
    else:
        raw_total = sum(audit["raw_counts"].values())
        acc_total = sum(audit["accepted_counts"].values())
        rej_total = sum(audit["rejected_counts"].values())
        dup_total = sum(audit["duplicate_counts"].values())

        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("Input Records", f"{raw_total:,}")
        c2.metric("Accepted Records", f"{acc_total:,}")
        c3.metric("Rejected Records", f"{rej_total:,}")
        c4.metric("Exact Duplicates", f"{dup_total:,}")
        c5.metric("Pseudonymized Patients", f"{audit['accepted_counts']['patients.csv']:,}")

        st.divider()
        col_l, col_r = st.columns([2, 1])
        with col_l:
            st.subheader("Primary Research Question Result")
            if research_res:
                st.info(research_res["question"])
                m1, m2, m3 = st.columns(3)
                m1.metric("Qualifying Patients", research_res["count_after_shift"])
                m2.metric(
                    "Before vs After Shift",
                    f"{research_res['count_before_shift']} = {research_res['count_after_shift']}",
                )
                m3.metric("Query Time", f"{research_res['elapsed_ms']} ms")
            else:
                st.info("Run the pipeline to generate `research_result.json`.")
        with col_r:
            st.subheader("Pipeline Status")
            if audit.get("reconciliation_ok"):
                st.success("Reconciliation Passed")
            else:
                st.error("Reconciliation Failed")

            if temporal:
                if temporal.get("date_shift_invariant"):
                    st.success("Date-Shift Invariant")
                else:
                    st.error("Shift Check Failed")

            if pii_check:
                if pii_check.get("passed"):
                    st.success("PII Leak Check Passed")
                else:
                    st.error("PII Check Failed")
        st.subheader("Per-File Record Summary")
        rows = []
        for fname in ("patients.csv", "conditions.csv", "medications.csv", "observations.csv"):
            rows.append(
                {
                    "File": fname,
                    "Raw": audit["raw_counts"][fname],
                    "Accepted": audit["accepted_counts"][fname],
                    "Rejected": audit["rejected_counts"][fname],
                    "Duplicates": audit["duplicate_counts"][fname],
                    "Invalid/Order Date Issues": audit["invalid_date_counts"][fname],
                    "Unknown Patient Refs": audit["unknown_patient_counts"][fname],
                }
            )
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

# ---------------- TAB 2: DATA QUALITY ----------------
with tab_quality:
    st.subheader("Data Quality Scorecard")
    if scorecard is None:
        st.info("No `quality_scorecard.json` found yet. Run the pipeline to generate it.")
    else:
        ds_rows = []
        for fname, info in scorecard["datasets"].items():
            ds_rows.append(
                {
                    "Dataset": fname,
                    "Composite (/100)": info["composite_score_100"],
                    "Completeness": f"{info['completeness_ratio'] * 100:.3f}%",
                    "Duplicate Rate": f"{info['duplicate_rate'] * 100:.4f}%",
                    "Date Issues": info["invalid_date_count"],
                    "Unknown Patients": info["unknown_patient_count"],
                    "Unit Issues": info["unit_issue_count"],
                    "Accepted": info["accepted_rows"],
                    "Rejected": info["rejected_rows"],
                }
            )
        df_sc = pd.DataFrame(ds_rows)
        st.dataframe(df_sc, use_container_width=True, hide_index=True)
        st.bar_chart(df_sc.set_index("Dataset")["Composite (/100)"])

        with st.expander("Scoring Methodology & Weights"):
            st.json(scorecard["methodology"])

    st.subheader("Raw Missing / Blank Counts by Column")
    if audit is None:
        st.info("No `audit_summary.json` found yet.")
    else:
        miss_rows = []
        for fname, cols in audit["missing_counts_raw"].items():
            total = max(audit["raw_counts"][fname], 1)
            for col, cnt in cols.items():
                miss_rows.append(
                    {
                        "File": fname,
                        "Column": col,
                        "Blank Count": cnt,
                        "Blank %": round(cnt / total * 100, 2),
                    }
                )
        if miss_rows:
            st.dataframe(pd.DataFrame(miss_rows), use_container_width=True, hide_index=True)
        else:
            st.write("No missing values detected.")

# ---------------- TAB 3: RESEARCH QUERY ----------------
with tab_query:
    st.subheader("Aggregate-Only Cohort Query")
    if sandbox_mode:
        st.caption(
            "Running against the **60-patient synthetic sandbox** (not the Coherent dataset). "
            "Try: baseline (`threshold=5.7` → 30), then `threshold=7.0` (differencing block), "
            "or `drug='liraglutide'` with blank lab code (small-cell suppression)."
        )
    else:
        st.caption("Returns distinct patient counts only. Cohorts < 10 and risky overlapping queries are blocked.")

    with st.form("cohort_form"):
        fc1, fc2, fc3 = st.columns(3)
        diagnosis_code = fc1.text_input("SNOMED Diagnosis Code (blank = any)", value="44054006")
        drug = fc2.text_input("Generic Drug Name (blank = any)", value="metformin")
        lab_code = fc3.text_input("LOINC Lab Code (blank = any)", value="4548-4")

        fc4, fc5, fc6, fc7 = st.columns(4)
        lab_op = fc4.selectbox("Comparator", [">", ">=", "<", "<=", "="], index=0)
        threshold = fc5.number_input("Lab Threshold", value=5.7, step=0.1)
        age_min = fc6.number_input("Min Age", min_value=0, max_value=130, value=18)
        age_max_raw = fc7.text_input("Max Age (optional)", value="")

        strict_after = st.checkbox("Lab strictly after first drug START calendar date", value=True)
        submitted = st.form_submit_button("Run Aggregate Query", type="primary")

    if submitted:
        payload = {
            "diagnosis_code": diagnosis_code.strip() or None,
            "drug": drug.strip() or None,
            "lab_code": lab_code.strip() or None,
            "lab_unit": "%" if lab_code.strip() == "4548-4" else None,
            "lab_op": lab_op,
            "threshold": float(threshold) if lab_code.strip() else None,
            "age_min": int(age_min),
            "age_max": int(age_max_raw.strip()) if age_max_raw.strip() else None,
            "strictly_after_index_date": strict_after,
        }

        if payload["age_max"] is not None and payload["age_min"] > payload["age_max"]:
            st.error("Min Age cannot exceed Max Age.")
            data = None
        elif use_api:
            try:
                resp = httpx.post(f"{api_url.rstrip('/')}/query/research", json=payload, timeout=15.0)
                data = resp.json()
            except Exception as exc:
                st.error(f"Could not reach FastAPI at {api_url}: {exc}")
                data = None
        else:
            spec = CohortSpec(**payload)
            con = duckdb.connect(str(query_cfg.db_path), read_only=True)
            try:
                res = execute_cohort_query(con, spec)
            finally:
                con.close()
            guard = get_local_guard(query_cfg)
            dec = guard.evaluate_and_record(
                res.cohort_mask,
                res.query_signature,
                client_id="streamlit-ui",
            )
            if dec.allowed:
                data = {
                    "status": "allowed",
                    "qualifying_patients": dec.count,
                    "cached_repeat": dec.cached,
                    "elapsed_ms": res.elapsed_ms,
                    "privacy_check": "passed",
                    "source": "synthetic_sandbox" if sandbox_mode else "local_warehouse",
                }
            else:
                ext_reason = (
                    "SMALL_CELL_SUPPRESSION"
                    if dec.reason == "SMALL_CELL_SUPPRESSION"
                    else dec.reason
                )
                data = {
                    "status": "blocked",
                    "reason": ext_reason,
                    "message": dec.message,
                    "elapsed_ms": res.elapsed_ms,
                    "source": "synthetic_sandbox" if sandbox_mode else "local_warehouse",
                }

        if data:
            if data.get("status") == "allowed":
                r1, r2, r3 = st.columns(3)
                r1.metric("Qualifying Patients", data["qualifying_patients"])
                r2.metric("Privacy Status", "PASSED (Cached)" if data.get("cached_repeat") else "PASSED")
                r3.metric("Execution Time", f"{data['elapsed_ms']} ms")
            else:
                st.warning(f"BLOCKED — `{data.get('reason')}`: {data.get('message')}")
            st.json(data)

# ---------------- TAB 4: SECURITY & AUDIT ----------------
with tab_security:
    col_a, col_b = st.columns(2)
    with col_a:
        st.subheader("Query Privacy Guard Telemetry (Active Engine)")
        guard = get_local_guard(query_cfg)
        st.json(guard.get_privacy_stats())

        st.subheader("PII Leak Verification")
        if pii_check:
            st.json(pii_check)
        else:
            st.info("No `pii_leak_check.json` found yet.")

    with col_b:
        st.subheader("Temporal Integrity Guardian")
        if temporal:
            st.json(temporal)
        else:
            st.info("No `temporal_integrity.json` found yet.")

        st.subheader("Automated Pytest Results")
        if test_results:
            t1, t2, t3 = st.columns(3)
            t1.metric("Passed", test_results.get("passed", 0))
            t2.metric("Failed", test_results.get("failed", 0))
            t3.metric("Recorded", test_results.get("total_recorded", 0))
            with st.expander("View test run details"):
                st.dataframe(
                    pd.DataFrame(test_results.get("results", [])),
                    use_container_width=True,
                    hide_index=True,
                )
        else:
            st.info("Run `pytest -v` to generate `reports/test_results.json`.")

    st.subheader("Rejection Reasons Summary (No PII)")
    if audit is None:
        st.info("No `audit_summary.json` found yet.")
    else:
        rej_rows = []
        for fname, reasons in audit["rejection_reasons_by_file"].items():
            for code, count in reasons.items():
                rej_rows.append(
                    {"Source File": fname, "Rejection Code": code, "Rows Affected": count}
                )
        if rej_rows:
            st.dataframe(pd.DataFrame(rej_rows), use_container_width=True, hide_index=True)
        else:
            st.write("No rejected records in this dataset.")

    rej_path = report_cfg.reports_dir / "rejected_records.csv"
    if rej_path.is_file():
        df_rej = pd.read_csv(rej_path, nrows=25)
        with st.expander("Preview first 25 audited rejection log entries (row numbers & codes only)"):
            if df_rej.empty:
                st.write("`rejected_records.csv` has 0 rejected rows.")
            else:
                st.dataframe(df_rej, use_container_width=True, hide_index=True)
    else:
        st.info("No `rejected_records.csv` found yet.")