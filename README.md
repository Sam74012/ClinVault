# ClinVault — Privacy-Preserving Clinical Research Data Platform

[![Live Demo](https://img.shields.io/badge/Live%20Demo-Streamlit%20Cloud-FF4B4B?logo=streamlit&logoColor=white)](https://clinvault.streamlit.app)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Tests](https://img.shields.io/badge/Pytest-12%20passed-2ea44f)](reports/test_results.json)

ClinVault is a modular, reproducible pipeline that converts raw clinical CSVs into a validated, normalized, pseudonymized, and date-shifted **DuckDB** warehouse, serving **aggregate-only** cohort counts through a hardened **FastAPI** boundary and a **Streamlit** dashboard.

> **Live Demo:** https://clinvault.streamlit.app *(free tier sleeps after 12h idle — click to wake)*  
> **Video Walkthrough:** https://drive.google.com/file/d/1owLRZJzksL7c_VaISoR7ROt4FKuddyLR/view?usp=sharing  
> **Cloud Safety Note:** Per hackathon rules, raw patient CSVs and processed DuckDB files are **not** uploaded. The live app displays verified non-identifying aggregate reports (`66` qualifying patients) on the Overview, Data Quality, and Security & Audit tabs, while interactive queries in the Research Query tab run on an isolated 60-patient synthetic sandbox (`30` qualifying).

---

## Core Research Question & Verified Result

> *How many patients aged 18 or over when they started metformin, with type 2 diabetes (`SNOMED 44054006`), had at least one HbA1c (`LOINC 4548-4`) above `5.7%` after their first metformin calendar date?*

| Metric | Verified Result |
| :--- | :--- |
| Qualifying distinct patients (pre-shift / post-shift) | **`66` = `66`** (invariant, `52.87 ms` snapshot) |
| Raw rows ingested (`patients` / `conditions` / `medications` / `observations`) | **`1,891,032`** (`3,539` / `35,874` / `371,210` / `1,480,409`) |
| Clean rows accepted | **`1,889,713`** (`100%` reconciled) |
| Rejected & audited rows (`reports/rejected_records.csv`) | **`1,319`** (`70` `IMPOSSIBLE_DATE_ORDER`, `1,249` `DUPLICATE_ROW`) |
| Key boundary exclusions caught | `4` same-day-only HbA1c `> 5.7%`; `2` post-day HbA1c `== 5.7%` |
| Post-death artifacts flagged (not dropped) | `2,222` (`141` acute meds ≤1 day; `2,081` mortality/QALY obs) |
| PII leak scan (`reports/pii_leak_check.json`) | **`passed: true`** (`0` forbidden columns, `0` leaks) |
| Automated test suite (`reports/test_results.json`) | **`12 / 12` passed** |

*Dataset finding:* All `51,831` blank `UNITS` in `observations.csv` belong to `TYPE='text'` rows (`0` blank units across `1,372,101` numeric observations). All `31,233` deduplicated `4548-4` HbA1c rows use `%` (`2.3–9.6%`).

---

## Architecture

```text
Raw CSVs (all_varchar=true)
  → Schema Validation (src/ingestion/)
  → Dedup, Date Round-Trip Check & Quarantine Logging (src/processing/cleaning.py)
  → RxNorm Drug & IFCC→NGSP HbA1c Normalization (src/processing/)
  → Domain-Separated HMAC-SHA256 Pseudonymization (src/privacy/pseudonymization.py)
  → Deterministic Per-Patient Date Shifting ±365d (src/privacy/date_shifting.py)
  → Temporal Integrity Guardian + DuckDB Warehouse (src/analytics/, src/database/)
  → QueryPrivacyGuard (SQLite Bitmasks) → FastAPI Gatekeeper / Streamlit Dashboard
```

### Design Choices
* **DuckDB-first (`all_varchar=true`)**: Prevents silent type coercion and processes ~1.89M rows in seconds with ~53 ms query latency.
* **Literal calendar-date extraction**: Slices `YYYY-MM-DD` and checks round-trip equality (`STRFTIME = prefix`) to block impossible dates (e.g., `2026-02-30`) without timezone shifts, while preserving timestamp time-of-day suffixes.
* **Exact calendar-anniversary age SQL**: Handles birthdays (including Feb 29 leap-day rules) strictly rather than approximating with `days / 365.25`.
* **Zero silent drops**: Every rejected row is logged in `reports/rejected_records.csv` with `source_file`, `source_row_num`, `rejection_code`, and non-identifying reason.
* **Domain-separated HMAC subkeys**: Derives separate pseudonymization and date-shift subkeys from `CLINVAULT_SECRET_KEY`. If unset, an ephemeral CSPRNG key is generated automatically so judges never hit a missing-`.env` crash.
* **Parameterized `CohortSpec` queries**: Whitelisted operators only — arbitrary SQL execution and patient-level endpoints are completely disabled.

---

## Repository Structure

```text
ClinVault/
├── main.py                              # One-command end-to-end pipeline orchestrator
├── explore_dataset.py                   # Phase 1 schema, code, format & boundary profiler
├── inspect_anomalies.py                 # Deep anomaly check (blank units, dupes, post-death)
├── requirements.txt                     # Python dependencies
├── .env.example                         # Optional environment variable template
├── .gitignore                           # Excludes raw data, .env, *.duckdb, *.db, .venv
├── dashboard/
│   └── app.py                           # 4-tab Streamlit UI (local DuckDB, FastAPI, or sandbox)
├── src/
│   ├── config.py                        # Config dataclass & HMAC subkey derivation
│   ├── demo_sandbox.py                  # Isolated 60-patient synthetic sandbox for cloud demo
│   ├── ingestion/
│   │   ├── loader.py                    # DuckDB CSV ingestion (all_varchar=true)
│   │   └── validator.py                 # File & required-column validation
│   ├── processing/
│   │   ├── cleaning.py                  # Deduplication, date/unit/range rules & quarantine log
│   │   ├── normalization.py             # Verified RxNorm map & explicit word-boundary fallback
│   │   └── unit_conversion.py           # HbA1c IFCC (mmol/mol) → NGSP (%) conversion
│   ├── privacy/
│   │   ├── pseudonymization.py          # HMAC-SHA256 IDs (PT-/ENC-/PAY-) & PII leak scanner
│   │   ├── date_shifting.py             # Deterministic ±365-day per-patient shift map
│   │   └── query_protection.py          # Bitmask k-anonymity & differencing guard
│   ├── analytics/
│   │   ├── research_query.py            # Parameterized CohortSpec SQL engine + bitmask return
│   │   └── temporal_integrity.py        # Independent Temporal Integrity Guardian
│   ├── database/
│   │   └── storage.py                   # Clean pseudonymized/shifted DuckDB persistence
│   ├── reporting/
│   │   ├── audit.py                     # Audit summary & rejected_records.csv export
│   │   └── quality_scorecard.py         # Transparent weighted Data Quality Scorecard
│   └── api/
│       └── main.py                      # FastAPI aggregate-only query server
├── tests/
│   ├── conftest.py                      # Synthetic CSV builders + auto test_results.json hook
│   ├── test_ingestion.py                # Missing dir/file/column failure handling
│   ├── test_normalization.py            # RxNorm/name mapping & IFCC conversion formula
│   ├── test_privacy.py                  # HMAC determinism, key separation, zero-PII checks
│   ├── test_research_query.py           # 11 clinical edge cases incl. Feb-29 birthdays
│   ├── test_temporal_integrity.py       # STOP < START quarantine & shift invariance
│   └── test_attacks.py                  # Bad inputs, small-cell, Venn, complement & SQLi
└── reports/                             # Non-identifying JSON/CSV/TXT artifacts
```

---

## Local Setup & Usage

Requires **Python 3.11+** (tested locally on Python 3.13; deployed on Python 3.12).

### 1. Clone & Create a Virtual Environment

```bash
git clone <your-repo-url>
cd ClinVault
```

Create and activate `.venv`:

| OS / Shell | Create | Activate |
| :--- | :--- | :--- |
| **Windows (PowerShell)** | `py -m venv .venv` | `.venv\Scripts\Activate.ps1` |
| **Windows (CMD)** | `py -m venv .venv` | `.venv\Scripts\activate.bat` |
| **macOS / Linux** | `python3 -m venv .venv` | `source .venv/bin/activate` |

*(If PowerShell blocks `Activate.ps1`, run `Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser` once.)*

### 2. Install Dependencies

```bash
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

*(Optional)* Configure a persistent key so pseudonymized IDs and date shifts remain identical across runs:
```bash
# Generate a 256-bit hex key
python -c "import secrets; print(secrets.token_hex(32))"
```
Copy `.env.example` to `.env` and paste the key into `CLINVAULT_SECRET_KEY`. If omitted, ClinVault uses an ephemeral random key per run.

### 3. Place Dataset & Run the Pipeline (One Command)

Unzip the four Coherent CSVs (`patients.csv`, `conditions.csv`, `medications.csv`, `observations.csv`) into `./data/raw/` (or pass **any** folder with the same four-CSV layout):

```bash
# Optional profiling scripts (zero PII printed)
python explore_dataset.py --data-dir ./data/raw
python inspect_anomalies.py --data-dir ./data/raw

# Full end-to-end pipeline
python main.py --data-dir ./data/raw
```

Outputs are saved to `data/processed/clinvault.duckdb` and `reports/`.

### 4. Start FastAPI, Streamlit & Tests

```bash
# FastAPI aggregate-only gatekeeper (Swagger UI: [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs))
uvicorn src.api.main:app --reload

# Streamlit 4-tab dashboard (direct mode works standalone; toggle sidebar to route via FastAPI)
streamlit run dashboard/app.py

# Run all automated tests (uses isolated synthetic fixtures — no raw CSVs required)
pytest -v
```

### 5. Example Aggregate API Call

```bash
curl -X POST http://127.0.0.1:8000/query/research \
  -H "Content-Type: application/json" \
  -d '{"diagnosis_code":"44054006","drug":"metformin","lab_code":"4548-4","lab_op":">","threshold":5.7,"age_min":18}'
```

**Endpoints:** `GET /health`, `GET /pipeline/stats`, `POST /query/research`, `GET /privacy/stats`, `GET /audit/summary`, `GET /quality/scorecard`, `GET /temporal/integrity`.

---

## Bonuses & Custom Features Added

1. **Deterministic Patient-Specific Date Shifting *(Official Bonus)*:** Shifts every date and timestamp for a patient across all 4 tables by the same keyed-HMAC offset in `[-365, +365] \ {0}` while keeping timestamp time-of-day intact. Verified `count_before_shift == count_after_shift == 66`.
2. **Temporal Integrity Guardian *(Custom Feature)*:** Independent validation layer auditing all `1,889,713` accepted rows pre- and post-shift — verifies `0` hard chronology violations, flags `2,222` expected post-death artifacts separately from corruption, and checks per-patient shift uniformity, birth-to-metformin day deltas, and exact-age invariance.
3. **Data Quality Scorecard *(Custom Feature)*:** Transparent weighted score (`Completeness 35%`, `Ref. Integrity 25%`, `Uniqueness 15%`, `Date Validity 15%`, `Unit Consistency 10%`) reported alongside raw underlying ratios in `reports/quality_scorecard.json` and Tab 2 of the dashboard.
4. **Query Differencing Guard + Safe Cloud Sandbox *(Custtom Feature)*:** Persistent bitmask-based `QueryPrivacyGuard`, plus a zero-data-leak synthetic cloud demo.

---

## Query Protection: What Was Implemented vs. Production-Grade Defenses

### 1. What ClinVault Implements Now (`src/privacy/query_protection.py`)

Streamlit is the human demo UI; **FastAPI is the security boundary** so researchers never touch the DuckDB file directly. Both share the same persistent SQLite ledger (`data/internal/query_guard.db`), which stores **compact 443-byte patient bitmasks** (`1` bit per anonymized patient index — zero IDs or clinical values) keyed by a `dataset_fingerprint` so rebuilds never mix incompatible orderings.

Every incoming query must clear **six sequential checks**:
1. **Small-cell suppression (`k = 10`):** Blocks counts `0` through `9` (including `0`, which leaks absence of rare subgroups).
2. **Complement suppression:** Blocks queries where $0 < N - |Q| < 10$ to stop direct subtraction from total population size $N$.
3. **Exact-repeat caching:** Re-running an identical cohort bitmask returns `CACHED_REPEAT` without spending budget or self-blocking.
4. **Pairwise symmetric difference:** Blocks when $0 < |A \triangle B| < 10$ against any previously released cohort $B$ (catches threshold-sliding and filter-exclusion attacks such as `150` vs `147`).
5. **4-region Venn check (`strict_venn=True`):** Blocks if any of $|A \setminus B|$, $|B \setminus A|$, $|A \cap B|$, or $|(A \cup B)^c|$ falls in $(0, 10)$. This stops 3-query union/intersection attacks where $|A \triangle B| \ge 10$ yet $|A \cap B| < 10$.
6. **Budget, rate limit & generic denials:** Caps unique released cohorts (`200` default) to slow reconstruction attacks, enforces a sliding-window rate limit (`30` requests / `60 s` per client), validates inputs with strict Pydantic schemas (`extra="forbid"`), and masks internal complement/differencing reasons externally behind `DISCLOSURE_CONTROL_BLOCKED`.

### 2. Why Heuristic Auditing Is *Not* Formal Privacy

* **4-query linear combination bypass:** Pairwise and 4-region Venn checks do **not** stop 4-query algebraic subtraction. Given disjoint cohorts $A, B, C$ of size `15` and target patient $p$ outside them:
  $$Q_1 = A \cup B\;(30), \quad Q_2 = A \cup C\;(30), \quad Q_3 = B \cup C \cup \{p\}\;(31), \quad Q_4 = A\;(15)$$
  Every pairwise region is $\ge 15$ (passes all checks), yet $Q_3 - (Q_1 + Q_2 - 2Q_4) = 1$ isolates $p$.
* **Denial-channel leakage:** Blocking a query *only* when a sensitive boundary is crossed reveals information about the dataset (e.g., knowing a query was denied tells an analyst the cohort difference is `< 10`).
* **Auxiliary knowledge & collusion:** External linkage (e.g., knowing a patient's rare diagnosis date) or multiple accounts bypass per-client controls.


---

## Data Source & License

Synthetic dataset: **Coherent Data Set**, created by **The MITRE Corporation** (Walonoski et al., *Electronics* 2022, 11(8):1199, `doi:10.3390/electronics11081199`), licensed under **CC BY 4.0**. Only synthetic data and synthetic test fixtures are used in this repository. Never commit real patient data, raw CSVs, `.env`, `*.duckdb`, or `*.db` files.