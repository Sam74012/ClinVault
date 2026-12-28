from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LabSpec:
    loinc_code: str
    canonical_unit: str
    min_plausible: float
    max_plausible: float


# NGSP (%) = 0.09148 * IFCC (mmol/mol) + 2.152
HBA1C_IFCC_SLOPE = 0.09148
HBA1C_IFCC_INTERCEPT = 2.152

LAB_SPECS: dict[str, LabSpec] = {
    "4548-4": LabSpec(
        loinc_code="4548-4",
        canonical_unit="%",
        min_plausible=2.0,
        max_plausible=25.0,
    ),
}


def convert_hba1c_to_percent(value: float, unit: str) -> tuple[float, bool]:
    """Python helper mirroring SQL conversion for unit testing."""
    norm_unit = unit.strip().lower()
    if norm_unit == "%":
        return value, False
    if norm_unit == "mmol/mol":
        return HBA1C_IFCC_SLOPE * value + HBA1C_IFCC_INTERCEPT, True
    raise ValueError(f"Unsupported HbA1c unit: {unit!r}")


def hba1c_canonical_value_sql(value_expr: str, unit_expr: str) -> str:
    return (
        f"CASE "
        f"WHEN LOWER(TRIM({unit_expr})) = '%' THEN TRY_CAST(TRIM({value_expr}) AS DOUBLE) "
        f"WHEN LOWER(TRIM({unit_expr})) = 'mmol/mol' "
        f"THEN ({HBA1C_IFCC_SLOPE} * TRY_CAST(TRIM({value_expr}) AS DOUBLE) + {HBA1C_IFCC_INTERCEPT}) "
        f"ELSE NULL END"
    )