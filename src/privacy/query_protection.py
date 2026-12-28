from __future__ import annotations

import hashlib
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class GuardDecision:
    allowed: bool
    status: str  # "allowed" | "blocked"
    reason: str
    message: str
    count: Optional[int] = None
    cached: bool = False


class QueryPrivacyGuard:
    r"""
    Heuristic disclosure-control guard for aggregate-only counting queries.

    Uses compact internal bitmasks (1 bit per patient position, never exposing IDs)
    to enforce:
      1. Small-cell suppression (count < k, including count == 0)
      2. Complement suppression (total_patients - count < k and > 0)
      3. Pairwise symmetric-difference checking (0 < |A Δ B| < k)
      4. Optional 4-region Venn checking (0 < |A\B|, |B\A|, |A∩B|, |(A∪B)^c| < k)
      5. Sliding-window rate limiting and unique-query budget cap

    IMPORTANT: This is heuristic auditing, NOT formal differential privacy.
    """

    def __init__(
        self,
        db_path: Path,
        total_patients: int,
        dataset_fingerprint: str,
        k: int = 10,
        strict_venn: bool = True,
        max_unique_queries: int = 200,
        rate_limit_max: int = 30,
        rate_limit_window_sec: int = 60,
    ) -> None:
        if total_patients <= 0:
            raise ValueError("total_patients must be positive")
        if k < 2:
            raise ValueError("k threshold must be >= 2")

        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.total_patients = total_patients
        self.dataset_fingerprint = dataset_fingerprint
        self.k = k
        self.strict_venn = strict_venn
        self.max_unique_queries = max_unique_queries
        self.rate_limit_max = rate_limit_max
        self.rate_limit_window_sec = rate_limit_window_sec
        self._n_bytes = max(1, (total_patients + 7) // 8)
        self._universe_mask = (1 << total_patients) - 1
        self._lock = threading.Lock()

        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=10.0)

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS released_cohorts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    query_sig_hash TEXT NOT NULL,
                    mask_blob BLOB NOT NULL,
                    cohort_count INTEGER NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    client_hash TEXT NOT NULL,
                    query_sig_hash TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    reason TEXT NOT NULL
                )
                """
            )
            row = conn.execute(
                "SELECT value FROM metadata WHERE key = 'dataset_fingerprint'"
            ).fetchone()
            if row is not None and row[0] != self.dataset_fingerprint:
                # Never compare bitmasks from a different patient ordering/rebuild.
                conn.execute("DELETE FROM released_cohorts")
            conn.execute(
                "INSERT OR REPLACE INTO metadata (key, value) VALUES ('dataset_fingerprint', ?)",
                (self.dataset_fingerprint,),
            )
            conn.commit()

    def _int_to_blob(self, mask: int) -> bytes:
        if mask < 0 or mask > self._universe_mask:
            raise ValueError("Cohort bitmask out of valid range")
        return mask.to_bytes(self._n_bytes, byteorder="big")

    @staticmethod
    def _blob_to_int(blob: bytes) -> int:
        return int.from_bytes(blob, byteorder="big")

    @staticmethod
    def hash_identifier(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]

    def _log_event(
        self,
        conn: sqlite3.Connection,
        ts: float,
        client_hash: str,
        query_sig_hash: str,
        decision: str,
        reason: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO audit_events (ts, client_hash, query_sig_hash, decision, reason)
            VALUES (?, ?, ?, ?, ?)
            """,
            (ts, client_hash, query_sig_hash, decision, reason),
        )

    def _block(
        self,
        conn: sqlite3.Connection,
        ts: float,
        client_hash: str,
        query_sig_hash: str,
        reason: str,
        message: str,
    ) -> GuardDecision:
        self._log_event(conn, ts, client_hash, query_sig_hash, "blocked", reason)
        conn.commit()
        return GuardDecision(
            allowed=False,
            status="blocked",
            reason=reason,
            message=message,
        )

    def evaluate_and_record(
        self,
        cohort_mask: int,
        canonical_query_sig: str,
        client_id: str = "default",
    ) -> GuardDecision:
        now = time.time()
        sig_hash = self.hash_identifier(canonical_query_sig)
        client_hash = self.hash_identifier(client_id)

        with self._lock, self._connect() as conn:
            # 1. Sliding-window rate limit
            cutoff = now - self.rate_limit_window_sec
            recent_count = conn.execute(
                "SELECT COUNT(*) FROM audit_events WHERE client_hash = ? AND ts >= ?",
                (client_hash, cutoff),
            ).fetchone()[0]
            if recent_count >= self.rate_limit_max:
                return self._block(
                    conn,
                    now,
                    client_hash,
                    sig_hash,
                    "RATE_LIMIT_EXCEEDED",
                    "Query rate limit exceeded. Please retry later.",
                )

            mask_blob = self._int_to_blob(cohort_mask)
            count = cohort_mask.bit_count()

            # 2. Small-cell suppression (blocks 0 through k-1)
            if count < self.k:
                return self._block(
                    conn,
                    now,
                    client_hash,
                    sig_hash,
                    "SMALL_CELL_SUPPRESSION",
                    f"Results containing fewer than {self.k} patients cannot be disclosed.",
                )

            # 3. Complement suppression against full population universe
            complement = self.total_patients - count
            if 0 < complement < self.k:
                return self._block(
                    conn,
                    now,
                    client_hash,
                    sig_hash,
                    "COMPLEMENT_SUPPRESSION",
                    "Query blocked by disclosure-control policy.",
                )

            # 4. Load prior released cohorts
            prior_rows = conn.execute(
                "SELECT mask_blob, cohort_count FROM released_cohorts"
            ).fetchall()

            # Allow exact repeats without consuming budget or self-blocking
            for prev_blob, prev_count in prior_rows:
                if prev_blob == mask_blob:
                    self._log_event(conn, now, client_hash, sig_hash, "allowed", "CACHED_REPEAT")
                    conn.commit()
                    return GuardDecision(
                        allowed=True,
                        status="allowed",
                        reason="CACHED_REPEAT",
                        message="Returned previously cleared aggregate count.",
                        count=prev_count,
                        cached=True,
                    )

            # 5. Unique-query budget check
            if len(prior_rows) >= self.max_unique_queries:
                return self._block(
                    conn,
                    now,
                    client_hash,
                    sig_hash,
                    "QUERY_BUDGET_EXHAUSTED",
                    "Maximum unique query budget reached for this dataset.",
                )

            # 6. Pairwise symmetric difference + optional 4-region Venn checks
            for prev_blob, _ in prior_rows:
                prev_mask = self._blob_to_int(prev_blob)
                sym_diff = (cohort_mask ^ prev_mask).bit_count()
                if 0 < sym_diff < self.k:
                    return self._block(
                        conn,
                        now,
                        client_hash,
                        sig_hash,
                        "DIFFERENCING_SYMMETRIC",
                        "Query blocked by disclosure-control policy.",
                    )

                if self.strict_venn:
                    only_new = (cohort_mask & ~prev_mask).bit_count()
                    only_prev = (prev_mask & ~cohort_mask).bit_count()
                    inter = (cohort_mask & prev_mask).bit_count()
                    neither = (self._universe_mask & ~(cohort_mask | prev_mask)).bit_count()

                    if (
                        (0 < only_new < self.k)
                        or (0 < only_prev < self.k)
                        or (0 < inter < self.k)
                        or (0 < neither < self.k)
                    ):
                        return self._block(
                            conn,
                            now,
                            client_hash,
                            sig_hash,
                            "DIFFERENCING_VENN_REGION",
                            "Query blocked by disclosure-control policy.",
                        )

            # 7. Passed all checks — persist cohort mask and return count
            conn.execute(
                """
                INSERT INTO released_cohorts (query_sig_hash, mask_blob, cohort_count, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (sig_hash, mask_blob, count, now),
            )
            self._log_event(conn, now, client_hash, sig_hash, "allowed", "PASSED")
            conn.commit()
            return GuardDecision(
                allowed=True,
                status="allowed",
                reason="PASSED",
                message="Aggregate count passed disclosure checks.",
                count=count,
            )

    def get_privacy_stats(self) -> dict:
        with self._lock, self._connect() as conn:
            total_events = conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
            released = conn.execute("SELECT COUNT(*) FROM released_cohorts").fetchone()[0]
            rows = conn.execute(
                """
                SELECT reason, COUNT(*)
                FROM audit_events
                WHERE decision = 'blocked'
                GROUP BY reason
                """
            ).fetchall()
        return {
            "k_threshold": self.k,
            "strict_venn_enabled": self.strict_venn,
            "total_query_attempts": total_events,
            "unique_released_cohorts": released,
            "remaining_query_budget": max(0, self.max_unique_queries - released),
            "suppressions_by_reason": {r: c for r, c in rows},
            "note": "Heuristic disclosure control; not formal differential privacy.",
        }