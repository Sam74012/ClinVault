from __future__ import annotations

from pathlib import Path

REQUIRED_COLUMNS: dict[str, list[str]] = {
    "patients.csv": ["Id", "BIRTHDATE", "DEATHDATE"],
    "conditions.csv": ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
    "medications.csv": ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
    "observations.csv": ["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS", "TYPE"],
}

OPTIONAL_EXPECTED_COLUMNS: dict[str, list[str]] = {
    "patients.csv": [
        "SSN", "DRIVERS", "PASSPORT", "PREFIX", "FIRST", "LAST", "SUFFIX", "MAIDEN",
        "MARITAL", "RACE", "ETHNICITY", "GENDER", "BIRTHPLACE", "ADDRESS", "CITY",
        "STATE", "COUNTY", "ZIP", "LAT", "LON", "HEALTHCARE_EXPENSES", "HEALTHCARE_COVERAGE",
    ],
    "conditions.csv": ["ENCOUNTER"],
    "medications.csv": [
        "PAYER", "ENCOUNTER", "BASE_COST", "PAYER_COVERAGE",
        "DISPENSES", "TOTALCOST", "REASONCODE", "REASONDESCRIPTION",
    ],
    "observations.csv": ["ENCOUNTER"],
}


def validate_data_directory(data_dir: Path) -> dict[str, Path]:
    if not data_dir.exists() or not data_dir.is_dir():
        raise FileNotFoundError(f"Invalid data directory: {data_dir}")

    paths: dict[str, Path] = {}
    missing_files: list[str] = []
    for filename in REQUIRED_COLUMNS:
        p = data_dir / filename
        if not p.is_file():
            missing_files.append(filename)
        else:
            paths[filename] = p

    if missing_files:
        raise FileNotFoundError(
            f"Missing required CSV files in {data_dir}: {missing_files}"
        )
    return paths


def resolve_columns(
    filename: str, actual_columns: list[str]
) -> tuple[dict[str, str], list[str]]:
    """Map expected column names (case-insensitively) to actual header names."""
    lower_lookup = {c.lower(): c for c in actual_columns}
    missing_required = [
        req for req in REQUIRED_COLUMNS[filename] if req.lower() not in lower_lookup
    ]
    if missing_required:
        raise ValueError(
            f"{filename} missing required columns: {missing_required}"
        )

    mapping: dict[str, str] = {}
    for col in REQUIRED_COLUMNS[filename] + OPTIONAL_EXPECTED_COLUMNS[filename]:
        if col.lower() in lower_lookup:
            mapping[col.lower()] = lower_lookup[col.lower()]
    return mapping, actual_columns