from __future__ import annotations

import argparse
from pathlib import Path
from typing import Optional

import duckdb

REQUIRED_FILES = [
    "patients.csv",
    "conditions.csv",
    "medications.csv",
    "observations.csv",
]


def sql_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def find_col(columns: list[str], candidates: list[str]) -> Optional[str]:
    lower_map = {c.lower(): c for c in columns}
    for cand in candidates:
        if cand.lower() in lower_map:
            return lower_map[cand.lower()]
    return None


def qcol(col: str) -> str:
    return '"' + col.replace('"', '""') + '"'


def safe_date_sql(col_sql: str) -> str:
    """Parse YYYY-MM-DD literal prefix without timezone conversion or rollover."""
    prefix = f"LEFT(NULLIF(TRIM({col_sql}), ''), 10)"
    parsed = f"TRY_STRPTIME({prefix}, '%Y-%m-%d')"
    return (
        f"CASE WHEN {prefix} IS NOT NULL "
        f"AND regexp_matches({prefix}, '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$') "
        f"AND STRFTIME({parsed}, '%Y-%m-%d') = {prefix} "
        f"THEN {parsed}::DATE ELSE NULL END"
    )


def format_breakdown(con: duckdb.DuckDBPyConnection, table: str, col: str, out: list[str]) -> None:
    qc = qcol(col)
    rows = con.execute(
        f"""
        SELECT
            CASE
                WHEN NULLIF(TRIM({qc}), '') IS NULL THEN 'NULL_OR_BLANK'
                WHEN regexp_matches(TRIM({qc}), '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$') THEN 'ISO_DATE'
                WHEN regexp_matches(TRIM({qc}), '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}T[0-9]{{2}}:[0-9]{{2}}:[0-9]{{2}}Z$') THEN 'ISO_TS_Z'
                WHEN regexp_matches(TRIM({qc}), '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}T[0-9]{{2}}:[0-9]{{2}}:[0-9]{{2}}[+-][0-9]{{2}}:[0-9]{{2}}$') THEN 'ISO_TS_OFFSET'
                WHEN regexp_matches(TRIM({qc}), '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}} [0-9]{{2}}:[0-9]{{2}}:[0-9]{{2}}') THEN 'SPACE_TS'
                ELSE 'OTHER'
            END AS fmt,
            COUNT(*) AS n,
            ANY_VALUE(TRIM({qc})) AS sample_val
        FROM {table}
        GROUP BY 1
        ORDER BY n DESC
        """
    ).fetchall()
    out.append(f"  Date format profile for {table}.{col}:")
    for fmt, n, sample in rows:
        safe_sample = sample if fmt != "OTHER" else f"{sample!r}"
        out.append(f"    - {fmt}: {n:,} (sample: {safe_sample})")


def main() -> None:
    parser = argparse.ArgumentParser(description="ClinVault Phase 1 Dataset Explorer")
    parser.add_argument("--data-dir", type=Path, required=True, help="Folder containing the 4 CSV files")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("reports/phase1_exploration.txt"),
        help="Path to write exploration report",
    )
    args = parser.parse_args()

    for fname in REQUIRED_FILES:
        p = args.data_dir / fname
        if not p.is_file():
            raise FileNotFoundError(f"Missing required file: {p}")

    con = duckdb.connect(database=":memory:")
    out: list[str] = []
    out.append("=== CLINVAULT PHASE 1 DATASET EXPLORATION ===")
    out.append(f"Data directory: {args.data_dir.resolve()}")

    table_cols: dict[str, list[str]] = {}

    for fname in REQUIRED_FILES:
        tbl = fname.replace(".csv", "")
        fpath = (args.data_dir / fname).as_posix()
        con.execute(
            f"CREATE TABLE {tbl} AS SELECT * FROM read_csv({sql_quote(fpath)}, all_varchar=true, header=true, auto_detect=true)"
        )
        desc = con.execute(f"DESCRIBE {tbl}").fetchall()
        cols = [r[0] for r in desc]
        table_cols[tbl] = cols
        row_count = con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
        dup_cols = ", ".join(qcol(c) for c in cols)
        distinct_rows = con.execute(
            f"SELECT COUNT(*) FROM (SELECT DISTINCT {dup_cols} FROM {tbl})"
        ).fetchone()[0]
        out.append(f"\n--- {fname} ---")
        out.append(f"Rows: {row_count:,} | Exact duplicates: {row_count - distinct_rows:,}")
        out.append(f"Columns ({len(cols)}): {cols}")

        # Missing / blank counts
        out.append("  Missing/blank counts:")
        for c in cols:
            qc = qcol(c)
            n_miss = con.execute(
                f"SELECT COUNT(*) FROM {tbl} WHERE NULLIF(TRIM({qc}), '') IS NULL"
            ).fetchone()[0]
            if n_miss > 0:
                out.append(f"    - {c}: {n_miss:,} ({n_miss / row_count * 100:.2f}%)")

        # Date format profiling
        for c in cols:
            if any(tok in c.upper() for tok in ("DATE", "START", "STOP", "TIME")):
                format_breakdown(con, tbl, c, out)

    # Identify key columns dynamically
    p_id = find_col(table_cols["patients"], ["Id", "PATIENT_ID", "PATIENT"])
    p_birth = find_col(table_cols["patients"], ["BIRTHDATE", "DOB"])
    p_death = find_col(table_cols["patients"], ["DEATHDATE"])

    c_pat = find_col(table_cols["conditions"], ["PATIENT", "PATIENT_ID"])
    c_code = find_col(table_cols["conditions"], ["CODE"])
    c_desc = find_col(table_cols["conditions"], ["DESCRIPTION"])
    c_start = find_col(table_cols["conditions"], ["START"])
    c_stop = find_col(table_cols["conditions"], ["STOP"])

    m_pat = find_col(table_cols["medications"], ["PATIENT", "PATIENT_ID"])
    m_code = find_col(table_cols["medications"], ["CODE"])
    m_desc = find_col(table_cols["medications"], ["DESCRIPTION"])
    m_start = find_col(table_cols["medications"], ["START"])
    m_stop = find_col(table_cols["medications"], ["STOP"])

    o_pat = find_col(table_cols["observations"], ["PATIENT", "PATIENT_ID"])
    o_code = find_col(table_cols["observations"], ["CODE"])
    o_desc = find_col(table_cols["observations"], ["DESCRIPTION"])
    o_date = find_col(table_cols["observations"], ["DATE"])
    o_val = find_col(table_cols["observations"], ["VALUE"])
    o_unit = find_col(table_cols["observations"], ["UNITS", "UNIT"])
    o_type = find_col(table_cols["observations"], ["TYPE"])

    # Referential integrity
    out.append("\n--- REFERENTIAL INTEGRITY & DUPLICATE PATIENT IDs ---")
    p_total = con.execute("SELECT COUNT(*) FROM patients").fetchone()[0]
    p_uniq = con.execute(f"SELECT COUNT(DISTINCT {qcol(p_id)}) FROM patients").fetchone()[0]
    out.append(f"patients.{p_id}: total={p_total:,}, distinct={p_uniq:,}")
    for tbl, pat_col in [("conditions", c_pat), ("medications", m_pat), ("observations", o_pat)]:
        orphans = con.execute(
            f"""
            SELECT COUNT(*) FROM {tbl} t
            LEFT JOIN patients p ON t.{qcol(pat_col)} = p.{qcol(p_id)}
            WHERE p.{qcol(p_id)} IS NULL
            """
        ).fetchone()[0]
        out.append(f"  Orphan {tbl}.{pat_col} not in patients.{p_id}: {orphans:,}")

    # Conditions inspection (Diabetes)
    out.append("\n--- CONDITIONS: DIABETES / 44054006 ---")
    rows = con.execute(
        f"""
        SELECT {qcol(c_code)}, {qcol(c_desc)}, COUNT(*), COUNT(DISTINCT {qcol(c_pat)})
        FROM conditions
        WHERE {qcol(c_code)} = '44054006'
           OR LOWER(COALESCE({qcol(c_desc)}, '')) LIKE '%diabet%'
           OR LOWER(COALESCE({qcol(c_desc)}, '')) LIKE '%prediabet%'
        GROUP BY 1, 2
        ORDER BY 3 DESC
        LIMIT 30
        """
    ).fetchall()
    for code, desc, n, n_pat in rows:
        out.append(f"  CODE={code!r} | DESC={desc!r} | rows={n:,} | distinct_patients={n_pat:,}")

    # Medications inspection (Metformin & combos)
    out.append("\n--- MEDICATIONS: METFORMIN & POSSIBLE BRANDS/COMBOS ---")
    rows = con.execute(
        f"""
        SELECT {qcol(m_code)}, {qcol(m_desc)}, COUNT(*), COUNT(DISTINCT {qcol(m_pat)})
        FROM medications
        WHERE LOWER(COALESCE({qcol(m_desc)}, '')) LIKE '%metformin%'
           OR LOWER(COALESCE({qcol(m_desc)}, '')) LIKE '%glucophage%'
           OR LOWER(COALESCE({qcol(m_desc)}, '')) LIKE '%janumet%'
           OR LOWER(COALESCE({qcol(m_desc)}, '')) LIKE '%synjardy%'
           OR LOWER(COALESCE({qcol(m_desc)}, '')) LIKE '%xigduo%'
        GROUP BY 1, 2
        ORDER BY 3 DESC
        LIMIT 50
        """
    ).fetchall()
    for code, desc, n, n_pat in rows:
        out.append(f"  CODE={code!r} | DESC={desc!r} | rows={n:,} | distinct_patients={n_pat:,}")

    # Observations inspection (HbA1c)
    out.append("\n--- OBSERVATIONS: HbA1c / 4548-4 ---")
    type_sel = qcol(o_type) if o_type else "'<NO_TYPE_COL>'"
    rows = con.execute(
        f"""
        SELECT {qcol(o_code)}, {qcol(o_desc)}, {qcol(o_unit)}, {type_sel},
               COUNT(*),
               COUNT(TRY_CAST({qcol(o_val)} AS DOUBLE)) AS numeric_n,
               MIN(TRY_CAST({qcol(o_val)} AS DOUBLE)) AS min_v,
               MAX(TRY_CAST({qcol(o_val)} AS DOUBLE)) AS max_v
        FROM observations
        WHERE {qcol(o_code)} IN ('4548-4', '17856-6', '59261-8', '4549-2')
           OR LOWER(COALESCE({qcol(o_desc)}, '')) LIKE '%a1c%'
           OR LOWER(COALESCE({qcol(o_desc)}, '')) LIKE '%glycohemoglobin%'
        GROUP BY 1, 2, 3, 4
        ORDER BY 5 DESC
        LIMIT 30
        """
    ).fetchall()
    for code, desc, unit, typ, n, num_n, min_v, max_v in rows:
        out.append(
            f"  CODE={code!r} | DESC={desc!r} | UNITS={unit!r} | TYPE={typ!r} "
            f"| rows={n:,} | numeric={num_n:,} | min={min_v} | max={max_v}"
        )

    # Non-numeric examples for 4548-4
    non_num = con.execute(
        f"""
        SELECT {qcol(o_val)}, COUNT(*)
        FROM observations
        WHERE {qcol(o_code)} = '4548-4'
          AND TRY_CAST({qcol(o_val)} AS DOUBLE) IS NULL
        GROUP BY 1
        LIMIT 10
        """
    ).fetchall()
    if non_num:
        out.append(f"  Non-numeric 4548-4 values: {non_num}")

    # Quantiles for 4548-4
    q_stats = con.execute(
        f"""
        SELECT
            quantile_cont(TRY_CAST({qcol(o_val)} AS DOUBLE), [0.0, 0.01, 0.5, 0.99, 1.0])
        FROM observations
        WHERE {qcol(o_code)} = '4548-4' AND TRY_CAST({qcol(o_val)} AS DOUBLE) IS NOT NULL
        """
    ).fetchone()[0]
    out.append(f"  4548-4 numeric quantiles [0%, 1%, 50%, 99%, 100%]: {q_stats}")

    # Temporal anomaly scan (raw)
    out.append("\n--- TEMPORAL ANOMALY SCAN (RAW PARSED CALENDAR DATES) ---")
    c_s, c_e = safe_date_sql(qcol(c_start)), safe_date_sql(qcol(c_stop)) if c_stop else "NULL"
    m_s, m_e = safe_date_sql(qcol(m_start)), safe_date_sql(qcol(m_stop)) if m_stop else "NULL"
    o_d = safe_date_sql(qcol(o_date))
    p_b = safe_date_sql(qcol(p_birth))
    p_d = safe_date_sql(qcol(p_death)) if p_death else "NULL"

    c_bad_order = con.execute(
        f"SELECT COUNT(*) FROM conditions WHERE {c_s} IS NOT NULL AND {c_e} IS NOT NULL AND {c_e} < {c_s}"
    ).fetchone()[0]
    m_bad_order = con.execute(
        f"SELECT COUNT(*) FROM medications WHERE {m_s} IS NOT NULL AND {m_e} IS NOT NULL AND {m_e} < {m_s}"
    ).fetchone()[0]
    m_before_birth = con.execute(
        f"""
        SELECT COUNT(*) FROM medications m
        JOIN patients p ON m.{qcol(m_pat)} = p.{qcol(p_id)}
        WHERE {safe_date_sql('m.' + qcol(m_start))} < {safe_date_sql('p.' + qcol(p_birth))}
        """
    ).fetchone()[0]
    o_before_birth = con.execute(
        f"""
        SELECT COUNT(*) FROM observations o
        JOIN patients p ON o.{qcol(o_pat)} = p.{qcol(p_id)}
        WHERE {safe_date_sql('o.' + qcol(o_date))} < {safe_date_sql('p.' + qcol(p_birth))}
        """
    ).fetchone()[0]
    o_after_death = con.execute(
        f"""
        SELECT COUNT(*) FROM observations o
        JOIN patients p ON o.{qcol(o_pat)} = p.{qcol(p_id)}
        WHERE {safe_date_sql('p.' + qcol(p_death)) if p_death else 'NULL'} IS NOT NULL
          AND {safe_date_sql('o.' + qcol(o_date))} > {safe_date_sql('p.' + qcol(p_death)) if p_death else 'NULL'}
        """
    ).fetchone()[0]
    m_after_death = con.execute(
        f"""
        SELECT COUNT(*) FROM medications m
        JOIN patients p ON m.{qcol(m_pat)} = p.{qcol(p_id)}
        WHERE {safe_date_sql('p.' + qcol(p_death)) if p_death else 'NULL'} IS NOT NULL
          AND {safe_date_sql('m.' + qcol(m_start))} > {safe_date_sql('p.' + qcol(p_death)) if p_death else 'NULL'}
        """
    ).fetchone()[0]
    leap_births = con.execute(
        f"SELECT COUNT(*) FROM patients WHERE STRFTIME({p_b}, '%m-%d') = '02-29'"
    ).fetchone()[0]

    out.append(f"  conditions STOP < START: {c_bad_order:,}")
    out.append(f"  medications STOP < START: {m_bad_order:,}")
    out.append(f"  medications START < BIRTHDATE: {m_before_birth:,}")
    out.append(f"  observations DATE < BIRTHDATE: {o_before_birth:,}")
    out.append(f"  medications START > DEATHDATE: {m_after_death:,}")
    out.append(f"  observations DATE > DEATHDATE: {o_after_death:,}")
    out.append(f"  patients born on Feb 29 (leap day): {leap_births:,}")

    # Raw baseline research-question diagnostic breakdown
    out.append("\n--- RESEARCH QUESTION RAW BASELINE DIAGNOSTICS ---")
    diag = con.execute(
        f"""
        WITH first_met AS (
            SELECT
                {qcol(m_pat)} AS pid,
                MIN({m_s}) AS first_met_date
            FROM medications
            WHERE LOWER(COALESCE({qcol(m_desc)}, '')) LIKE '%metformin%'
              AND {m_s} IS NOT NULL
            GROUP BY 1
        ),
        diab AS (
            SELECT
                {qcol(c_pat)} AS pid,
                MIN({c_s}) AS first_diab_date
            FROM conditions
            WHERE {qcol(c_code)} = '44054006'
            GROUP BY 1
        ),
        pat_base AS (
            SELECT
                fm.pid,
                fm.first_met_date,
                {p_b} AS birth_date,
                (d.pid IS NOT NULL) AS has_diab,
                d.first_diab_date,
                (fm.first_met_date >= ({p_b} + INTERVAL 18 YEAR)::DATE) AS age_ge_18_exact,
                (date_diff('day', {p_b}, fm.first_met_date) / 365.25 >= 18.0) AS age_ge_18_approx
            FROM first_met fm
            LEFT JOIN patients p ON fm.pid = p.{qcol(p_id)}
            LEFT JOIN diab d ON fm.pid = d.pid
        ),
        hba1c AS (
            SELECT
                {qcol(o_pat)} AS pid,
                {o_d} AS obs_date,
                TRY_CAST({qcol(o_val)} AS DOUBLE) AS val,
                {qcol(o_unit)} AS unit
            FROM observations
            WHERE {qcol(o_code)} = '4548-4'
              AND TRY_CAST({qcol(o_val)} AS DOUBLE) IS NOT NULL
              AND {o_d} IS NOT NULL
        ),
        joined AS (
            SELECT
                pb.*,
                BOOL_OR(h.obs_date > pb.first_met_date AND h.val > 5.7) AS has_post_gt_5_7,
                BOOL_OR(h.obs_date = pb.first_met_date AND h.val > 5.7) AS has_same_day_gt_5_7,
                BOOL_OR(h.obs_date > pb.first_met_date AND h.val = 5.7) AS has_post_eq_5_7
            FROM pat_base pb
            LEFT JOIN hba1c h ON pb.pid = h.pid
            GROUP BY pb.pid, pb.first_met_date, pb.birth_date, pb.has_diab,
                     pb.first_diab_date, pb.age_ge_18_exact, pb.age_ge_18_approx
        )
        SELECT
            COUNT(*) AS any_metformin,
            COUNT(*) FILTER (WHERE has_diab) AS met_and_diab,
            COUNT(*) FILTER (WHERE has_diab AND age_ge_18_exact) AS met_diab_age18_exact,
            COUNT(*) FILTER (WHERE has_diab AND age_ge_18_exact IS DISTINCT FROM age_ge_18_approx) AS age_formula_mismatch,
            COUNT(*) FILTER (WHERE has_diab AND age_ge_18_exact AND has_post_gt_5_7) AS raw_qualifying_exact,
            COUNT(*) FILTER (WHERE has_diab AND age_ge_18_exact AND has_post_gt_5_7 AND first_diab_date > first_met_date) AS diab_after_first_met,
            COUNT(*) FILTER (WHERE has_diab AND age_ge_18_exact AND NOT COALESCE(has_post_gt_5_7, false) AND has_same_day_gt_5_7) AS excluded_only_same_day,
            COUNT(*) FILTER (WHERE has_diab AND age_ge_18_exact AND NOT COALESCE(has_post_gt_5_7, false) AND has_post_eq_5_7) AS excluded_only_eq_5_7
        FROM joined
        """
    ).fetchone()

    labels = [
        "Patients with any metformin row",
        "  + SNOMED 44054006 (any date)",
        "  + age >= 18 exact at first metformin",
        "  (Age formula mismatch: exact vs days/365.25)",
        "RAW BASELINE QUALIFYING (post-day HbA1c > 5.7%)",
        "  Subset where diabetes recorded AFTER first metformin",
        "  Excluded: HbA1c > 5.7% ONLY on same day as first metformin",
        "  Excluded: post-day HbA1c == 5.7% exactly (no > 5.7%)",
    ]
    for label, val in zip(labels, diag):
        out.append(f"  {label}: {val:,}")

    # Sample count of non-standard observations.VALUE when unit != '%'
    report_text = "\n".join(out)
    print(report_text)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report_text, encoding="utf-8")
    print(f"\n[Saved report to {args.out}]")


if __name__ == "__main__":
    main()