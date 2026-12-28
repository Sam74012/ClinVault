from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import duckdb


def query_records(con: duckdb.DuckDBPyConnection, sql: str) -> list[dict]:
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    return [dict(zip(cols, r)) for r in rows]


def format_table(rows: list[dict]) -> str:
    if not rows:
        return "  (no rows)"
    cols = list(rows[0].keys())
    widths = {c: max(len(c), *(len(str(r[c])) for r in rows)) for c in cols}
    header = "  " + " | ".join(c.ljust(widths[c]) for c in cols)
    sep = "  " + "-+-".join("-" * widths[c] for c in cols)
    body = ["  " + " | ".join(str(r[c]).ljust(widths[c]) for c in cols) for r in rows]
    return "\n".join([header, sep, *body])


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect raw clinical anomalies and save reports")
    parser.add_argument("--data-dir", type=Path, default=Path("data/raw"))
    parser.add_argument("--reports-dir", type=Path, default=Path("reports"))
    args = parser.parse_args()

    con = duckdb.connect(":memory:")
    try:
        for name in ("patients", "conditions", "medications", "observations"):
            csv_path = args.data_dir / f"{name}.csv"
            if not csv_path.is_file():
                raise FileNotFoundError(f"Missing required file: {csv_path}")
            p = csv_path.as_posix().replace("'", "''")
            con.execute(
                f"CREATE TABLE {name} AS SELECT * FROM read_csv('{p}', all_varchar=true, header=true)"
            )

        sections: list[tuple[str, str]] = [
            (
                "blank_units_by_type",
                """
                SELECT TYPE, COUNT(*) AS n,
                       COUNT(*) FILTER (WHERE NULLIF(TRIM(UNITS), '') IS NULL) AS blank_units
                FROM observations GROUP BY 1 ORDER BY 2 DESC
                """,
            ),
            (
                "blank_unit_numeric_observations",
                """
                SELECT CODE, DESCRIPTION, COUNT(*) AS n
                FROM observations
                WHERE LOWER(TRIM(TYPE)) = 'numeric' AND NULLIF(TRIM(UNITS), '') IS NULL
                GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 10
                """,
            ),
            (
                "duplicate_observations_by_code",
                """
                WITH d AS (
                    SELECT *, ROW_NUMBER() OVER (
                        PARTITION BY DATE, PATIENT, ENCOUNTER, CODE, DESCRIPTION, VALUE, UNITS, TYPE
                    ) AS rn
                    FROM observations
                )
                SELECT CODE, DESCRIPTION, COUNT(*) AS dup_rows
                FROM d WHERE rn > 1
                GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 10
                """,
            ),
            (
                "medications_stop_before_start",
                """
                SELECT CODE, DESCRIPTION, COUNT(*) AS n
                FROM medications
                WHERE NULLIF(TRIM(STOP), '') IS NOT NULL
                  AND LEFT(STOP, 10)::DATE < LEFT(START, 10)::DATE
                GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 10
                """,
            ),
            (
                "post_death_medications",
                """
                SELECT m.CODE, m.DESCRIPTION, COUNT(*) AS n,
                       MAX(date_diff('day', p.DEATHDATE::DATE, LEFT(m.START, 10)::DATE)) AS max_days_after
                FROM medications m
                JOIN patients p ON m.PATIENT = p.Id
                WHERE NULLIF(TRIM(p.DEATHDATE), '') IS NOT NULL
                  AND LEFT(m.START, 10)::DATE > p.DEATHDATE::DATE
                GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 10
                """,
            ),
            (
                "post_death_observations",
                """
                SELECT o.CODE, o.DESCRIPTION, COUNT(*) AS n,
                       MAX(date_diff('day', p.DEATHDATE::DATE, LEFT(o.DATE, 10)::DATE)) AS max_days_after
                FROM observations o
                JOIN patients p ON o.PATIENT = p.Id
                WHERE NULLIF(TRIM(p.DEATHDATE), '') IS NOT NULL
                  AND LEFT(o.DATE, 10)::DATE > p.DEATHDATE::DATE
                GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 10
                """,
            ),
            (
                "other_diabetes_medications",
                """
                SELECT CODE, DESCRIPTION, COUNT(*) AS n, COUNT(DISTINCT PATIENT) AS patients
                FROM medications WHERE REASONCODE = '44054006'
                GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 15
                """,
            ),
            (
                "research_answer_impact_check",
                """
                WITH met_clean AS (
                    SELECT m.PATIENT, LEFT(m.START, 10)::DATE AS sd,
                           (NULLIF(TRIM(m.STOP), '') IS NOT NULL AND LEFT(m.STOP, 10)::DATE < LEFT(m.START, 10)::DATE) AS bad_order,
                           (NULLIF(TRIM(p.DEATHDATE), '') IS NOT NULL AND LEFT(m.START, 10)::DATE > p.DEATHDATE::DATE) AS post_death
                    FROM medications m
                    JOIN patients p ON m.PATIENT = p.Id
                    WHERE m.CODE = '860975'
                ),
                hb_clean AS (
                    SELECT o.PATIENT, LEFT(o.DATE, 10)::DATE AS od, TRY_CAST(o.VALUE AS DOUBLE) AS val,
                           (NULLIF(TRIM(p.DEATHDATE), '') IS NOT NULL AND LEFT(o.DATE, 10)::DATE > p.DEATHDATE::DATE) AS post_death
                    FROM observations o
                    JOIN patients p ON o.PATIENT = p.Id
                    WHERE o.CODE = '4548-4'
                )
                SELECT
                    (SELECT COUNT(*) FROM met_clean WHERE bad_order) AS met_bad_order_rows,
                    (SELECT COUNT(*) FROM met_clean WHERE post_death) AS met_post_death_rows,
                    (SELECT COUNT(*) FROM hb_clean WHERE post_death) AS hba1c_post_death_rows,
                    (SELECT COUNT(DISTINCT PATIENT) FROM hb_clean
                     WHERE od > (SELECT MIN(sd) FROM met_clean mc WHERE mc.PATIENT = hb_clean.PATIENT)
                       AND val > 5.7
                       AND NOT post_death) AS answer_excluding_post_death_hb
                """,
            ),
        ]

        payload: dict[str, object] = {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "data_dir": str(args.data_dir),
            "sections": {},
        }
        lines = ["=== CLINVAULT ANOMALY INSPECTION ===", f"Generated: {payload['generated_at_utc']}"]

        for key, sql in sections:
            records = query_records(con, sql)
            payload["sections"][key] = records  # type: ignore[index]
            lines.append(f"\n--- {key} ---")
            lines.append(format_table(records))

        args.reports_dir.mkdir(parents=True, exist_ok=True)
        txt_path = args.reports_dir / "anomaly_inspection.txt"
        json_path = args.reports_dir / "anomaly_inspection.json"

        txt_content = "\n".join(lines)
        txt_path.write_text(txt_content, encoding="utf-8")
        json_path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")

        print(txt_content)
        print(f"\n[Saved {txt_path} and {json_path}]")
    finally:
        con.close()


if __name__ == "__main__":
    main()