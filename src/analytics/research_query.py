from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from typing import Literal, Optional

import duckdb

ALLOWED_OPS: dict[str, str] = {
    ">": ">",
    ">=": ">=",
    "<": "<",
    "<=": "<=",
    "=": "=",
}


@dataclass(frozen=True)
class CohortSpec:
    diagnosis_code: Optional[str] = "44054006"
    drug: Optional[str] = "metformin"
    lab_code: Optional[str] = "4548-4"
    lab_unit: Optional[str] = "%"
    lab_op: Literal[">", ">=", "<", "<=", "="] = ">"
    threshold: Optional[float] = 5.7
    age_min: Optional[int] = 18
    age_max: Optional[int] = None
    strictly_after_index_date: bool = True

    def canonical_signature(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)


@dataclass(frozen=True)
class CohortResult:
    count: int
    cohort_mask: int
    elapsed_ms: float
    query_signature: str


def _exact_age_sql(birth_col: str, event_col: str) -> str:
    """Exact calendar-anniversary age calculation (handles Feb 29 strictly)."""
    return (
        f"(YEAR({event_col}) - YEAR({birth_col})) "
        f"- CASE WHEN (MONTH({event_col}), DAY({event_col})) < (MONTH({birth_col}), DAY({birth_col})) "
        f"THEN 1 ELSE 0 END"
    )


def execute_cohort_query(
    con: duckdb.DuckDBPyConnection,
    spec: CohortSpec,
    table_prefix: str = "",
) -> CohortResult:
    """
    Execute a parameterized cohort query using strict operator whitelisting.
    NEVER allows arbitrary SQL. Returns aggregate count + compact bitmask.
    """
    if spec.lab_op not in ALLOWED_OPS:
        raise ValueError(f"Unsupported lab operator: {spec.lab_op!r}")
    op_sql = ALLOWED_OPS[spec.lab_op]

    t_pat = f"{table_prefix}patients"
    t_cond = f"{table_prefix}conditions"
    t_med = f"{table_prefix}medications"
    t_obs = f"{table_prefix}observations"

    t0 = time.perf_counter()
    params: list = []
    ctes: list[str] = []
    joins: list[str] = []
    wheres: list[str] = []

    if spec.drug is not None:
        ctes.append(
            f"""
            drug_idx AS (
                SELECT patient_id, MIN(start_date) AS index_date
                FROM {t_med}
                WHERE generic_name = ? AND start_date IS NOT NULL
                GROUP BY patient_id
            )
            """
        )
        params.append(spec.drug.strip().lower())
        joins.append("JOIN drug_idx di ON p.patient_id = di.patient_id")

    if spec.diagnosis_code is not None:
        ctes.append(
            f"""
            dx_pats AS (
                SELECT DISTINCT patient_id
                FROM {t_cond}
                WHERE code = ?
            )
            """
        )
        params.append(spec.diagnosis_code.strip())
        joins.append("JOIN dx_pats dx ON p.patient_id = dx.patient_id")

    if spec.lab_code is not None:
        lab_conds = ["o.code = ?", "o.canonical_value IS NOT NULL"]
        lab_params: list = [spec.lab_code.strip()]
        if spec.lab_unit is not None:
            lab_conds.append("o.canonical_unit = ?")
            lab_params.append(spec.lab_unit.strip())
        if spec.threshold is not None:
            lab_conds.append(f"o.canonical_value {op_sql} ?")
            lab_params.append(float(spec.threshold))

        if spec.drug is not None:
            date_cmp = ">" if spec.strictly_after_index_date else ">="
            lab_conds.append(f"o.obs_date {date_cmp} di.index_date")
            ctes.append(
                f"""
                lab_pats AS (
                    SELECT DISTINCT o.patient_id
                    FROM {t_obs} o
                    JOIN drug_idx di ON o.patient_id = di.patient_id
                    WHERE {' AND '.join(lab_conds)}
                )
                """
            )
        else:
            ctes.append(
                f"""
                lab_pats AS (
                    SELECT o.patient_id, MIN(o.obs_date) AS first_lab_date
                    FROM {t_obs} o
                    WHERE {' AND '.join(lab_conds)}
                    GROUP BY o.patient_id
                )
                """
            )
        params.extend(lab_params)
        joins.append("JOIN lab_pats lp ON p.patient_id = lp.patient_id")

    # Determine reference date for age filtering
    if spec.age_min is not None or spec.age_max is not None:
        if spec.drug is not None:
            ref_date = "di.index_date"
        elif spec.lab_code is not None:
            ref_date = "lp.first_lab_date"
        else:
            ref_date = "COALESCE(p.death_date, CURRENT_DATE)"
        age_expr = _exact_age_sql("p.birth_date", ref_date)
        if spec.age_min is not None:
            wheres.append(f"{age_expr} >= ?")
            params.append(int(spec.age_min))
        if spec.age_max is not None:
            wheres.append(f"{age_expr} <= ?")
            params.append(int(spec.age_max))

    with_sql = f"WITH {', '.join(ctes)}" if ctes else ""
    where_sql = f"WHERE {' AND '.join(wheres)}" if wheres else ""
    sql = f"""
        {with_sql}
        SELECT DISTINCT p.patient_idx
        FROM {t_pat} p
        {' '.join(joins)}
        {where_sql}
    """

    rows = con.execute(sql, params).fetchall()
    mask = 0
    for (idx,) in rows:
        mask |= 1 << int(idx)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    return CohortResult(
        count=mask.bit_count(),
        cohort_mask=mask,
        elapsed_ms=round(elapsed_ms, 2),
        query_signature=spec.canonical_signature(),
    )