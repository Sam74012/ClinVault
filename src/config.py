from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(override=False)
logger = logging.getLogger(__name__)


def _load_master_key() -> tuple[bytes, bool]:
    """Load hex/UTF-8 master secret from env, or generate an ephemeral CSPRNG key."""
    raw = os.getenv("CLINVAULT_SECRET_KEY", "").strip()
    if not raw or raw == "replace_with_64_hex_char_secret":
        logger.warning(
            "CLINVAULT_SECRET_KEY not set; using ephemeral random key for this run."
        )
        return secrets.token_bytes(32), True
    try:
        key = bytes.fromhex(raw)
        if len(key) >= 16:
            return key, False
    except ValueError:
        pass
    return hashlib.sha256(raw.encode("utf-8")).digest(), False


def derive_subkey(master_key: bytes, purpose: str) -> bytes:
    """Domain-separate independent HMAC subkeys from a single master secret."""
    return hmac.new(
        master_key,
        f"clinvault:{purpose}:v1".encode("utf-8"),
        hashlib.sha256,
    ).digest()


@dataclass(frozen=True)
class ClinVaultConfig:
    db_path: Path = Path("data/processed/clinvault.duckdb")
    guard_db_path: Path = Path("data/internal/query_guard.db")
    reports_dir: Path = Path("reports")
    k_threshold: int = int(os.getenv("CLINVAULT_K_THRESHOLD", "10"))
    shift_range_days: int = int(os.getenv("CLINVAULT_SHIFT_DAYS", "365"))
    quarantine_post_death: bool = (
        os.getenv("CLINVAULT_QUARANTINE_POST_DEATH", "false").lower() == "true"
    )
    quarantine_blank_unit_numeric: bool = (
        os.getenv("CLINVAULT_QUARANTINE_BLANK_UNIT_NUMERIC", "false").lower() == "true"
    )
    hba1c_min: float = 2.0
    hba1c_max: float = 25.0
    max_unique_queries: int = int(os.getenv("CLINVAULT_MAX_UNIQUE_QUERIES", "200"))
    rate_limit_max: int = int(os.getenv("CLINVAULT_RATE_LIMIT_MAX", "30"))
    rate_limit_window_sec: int = int(os.getenv("CLINVAULT_RATE_LIMIT_WINDOW_SEC", "60"))
    strict_venn: bool = os.getenv("CLINVAULT_STRICT_VENN", "true").lower() == "true"

    def resolve_keys(self) -> tuple[bytes, bytes, bool]:
        master, ephemeral = _load_master_key()
        return (
            derive_subkey(master, "id_pseudonymization"),
            derive_subkey(master, "date_shifting"),
            ephemeral,
        )