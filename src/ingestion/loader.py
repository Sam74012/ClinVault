from __future__ import annotations

from pathlib import Path
import duckdb

from src.ingestion.validator import (
    OPTIONAL_EXPECTED_COLUMNS,
    REQUIRED_COLUMNS,
    resolve_columns,
    validate_data_directory,
)


def sql_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def qident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def ingest_raw_csvs(
    con: duckdb.DuckDBPyConnection,
    data_dir: Path,
) -> tuple[dict[str, int], dict[str, dict[str, int]]]:
    """
    Load all four CSVs as VARCHAR to avoid silent type coercion, attach 1-based
    source_row_num, validate schemas, and return raw row & missing-value counts.
    """
    file_paths = validate_data_directory(data_dir)
    raw_counts: dict[str, int] = {}
    missing_counts: dict[str, dict[str, int]] = {}

    for filename, path in file_paths.items():
        table_base = filename.replace(".csv", "")
        staging_name = f"load_{table_base}"
        raw_name = f"raw_{table_base}"

        con.execute(f"DROP TABLE IF EXISTS {staging_name}")
        con.execute(f"DROP TABLE IF EXISTS {raw_name}")

        con.execute(
            f"""
            CREATE TEMP TABLE {staging_name} AS
            SELECT * FROM read_csv({sql_quote(path.as_posix())},
                                   all_varchar=true,
                                   header=true,
                                   auto_detect=true)
            """
        )

        actual_cols = [r[0] for r in con.execute(f"DESCRIBE {staging_name}").fetchall()]
        col_map, _ = resolve_columns(filename, actual_cols)

        expected_all = REQUIRED_COLUMNS[filename] + OPTIONAL_EXPECTED_COLUMNS[filename]
        select_exprs = ["ROW_NUMBER() OVER () AS source_row_num"]
        for col in expected_all:
            key = col.lower()
            if key in col_map:
                select_exprs.append(f"{qident(col_map[key])} AS {qident(key)}")
            else:
                select_exprs.append(f"CAST(NULL AS VARCHAR) AS {qident(key)}")

        con.execute(
            f"""
            CREATE TEMP TABLE {raw_name} AS
            SELECT {', '.join(select_exprs)}
            FROM {staging_name}
            """
        )
        con.execute(f"DROP TABLE {staging_name}")

        row_count = con.execute(f"SELECT COUNT(*) FROM {raw_name}").fetchone()[0]
        raw_counts[filename] = int(row_count)

        tbl_missing: dict[str, int] = {}
        for col in expected_all:
            key = col.lower()
            n_miss = con.execute(
                f"SELECT COUNT(*) FROM {raw_name} WHERE NULLIF(TRIM({qident(key)}), '') IS NULL"
            ).fetchone()[0]
            if n_miss > 0:
                tbl_missing[col] = int(n_miss)
        missing_counts[filename] = tbl_missing

    return raw_counts, missing_counts