"""SQLite WAL corpus registry, job state machine, and provider circuit breaker.

Designed for 1,000-50,000+ paper extraction runs with safe concurrent access across
workers, stable hash-based sharding, OpenAI Batch API wave tracking, idempotent
transactional cost accounting, and automatic pause on credit exhaustion or auth failure.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .preflight import PreflightRecord

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA busy_timeout = 30000;
PRAGMA synchronous = NORMAL;

CREATE TABLE IF NOT EXISTS papers (
    paper_id TEXT PRIMARY KEY,
    doi TEXT,
    main_pdf TEXT NOT NULL,
    main_sha256 TEXT NOT NULL,
    supplement_pdf TEXT,
    supplement_sha256 TEXT,
    si_match_status TEXT NOT NULL,
    si_match_score REAL NOT NULL DEFAULT 0.0,
    title_fingerprint TEXT,
    publisher TEXT NOT NULL DEFAULT 'Other',
    status TEXT NOT NULL,
    tier TEXT NOT NULL DEFAULT 'primary',
    attempt_count INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    validation_issues INTEGER,
    physics_max_err_pp REAL,
    error_class TEXT,
    last_error TEXT,
    run_dir TEXT,
    duplicate_of TEXT,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_papers_status ON papers(status);
CREATE INDEX IF NOT EXISTS idx_papers_doi ON papers(doi);
CREATE INDEX IF NOT EXISTS idx_papers_sha ON papers(main_sha256);

CREATE TABLE IF NOT EXISTS batches (
    batch_id TEXT PRIMARY KEY,
    wave INTEGER NOT NULL,
    tier TEXT NOT NULL,
    shard_index INTEGER NOT NULL DEFAULT 0,
    shard_count INTEGER NOT NULL DEFAULT 1,
    model TEXT NOT NULL,
    jsonl_path TEXT NOT NULL,
    input_file_id TEXT,
    output_file_id TEXT,
    error_file_id TEXT,
    status TEXT NOT NULL,
    request_count INTEGER NOT NULL DEFAULT 0,
    completed_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS batch_items (
    batch_id TEXT NOT NULL,
    custom_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    cache_key TEXT NOT NULL,
    cache_path TEXT NOT NULL,
    slug TEXT NOT NULL,
    stage TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    error TEXT,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    cost_recorded INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (batch_id, custom_id)
);

CREATE INDEX IF NOT EXISTS idx_batch_items_paper ON batch_items(paper_id);
"""

_PRESERVED_PREFLIGHT_STATUSES = frozenset(
    {"verified", "escalated", "parsed", "needs_escalation"}
)


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def paper_shard(paper_id: str, shard_count: int) -> int:
    """Stable hash-based shard assignment invariant to corpus additions or completions."""
    if shard_count <= 1:
        return 0
    digest = hashlib.sha256(paper_id.encode("utf-8")).hexdigest()[:16]
    return int(digest, 16) % shard_count


def classify_error(exc: BaseException | str) -> str:
    """Classify provider or pipeline errors into actionable retry/circuit-breaker buckets."""
    msg = str(exc).lower()
    if any(
        k in msg
        for k in (
            "insufficient_quota",
            "insufficient credits",
            "more credits",
            "payment required",
            "status_code=402",
            "error code: 402",
            "http 402",
            "exceeded your current quota",
        )
    ):
        return "circuit_breaker_credit"
    if any(
        k in msg
        for k in (
            "invalid_api_key",
            "authenticationerror",
            "incorrect api key",
            "status_code=401",
            "error code: 401",
            "http 401",
            "unauthorized",
            "missing credential environment variable",
        )
    ):
        return "circuit_breaker_auth"
    if any(k in msg for k in ("ratelimit", "rate limit", "too many requests", "429")):
        return "retryable_rate_limit"
    if any(
        k in msg
        for k in (
            "timeout",
            "timed out",
            "connection lost",
            "apiconnectionerror",
            "serviceunavailable",
            "internalservererror",
            "502",
            "503",
            "504",
        )
    ):
        return "retryable_infra"
    if any(k in msg for k in ("pymupdf", "invalid pdf", "zero pages", "quarantined")):
        return "permanent_pdf_error"
    return "pipeline_error"


class CorpusCircuitBreaker:
    """Thread-safe breaker that halts dispatch on credit/auth outages or sustained 429s."""

    def __init__(self, *, max_consecutive_rate_limits: int = 8) -> None:
        self._lock = threading.Lock()
        self._tripped_reason: str | None = None
        self._consecutive_rate_limits = 0
        self._max_consecutive_rate_limits = max_consecutive_rate_limits

    @property
    def tripped(self) -> bool:
        with self._lock:
            return self._tripped_reason is not None

    @property
    def reason(self) -> str | None:
        with self._lock:
            return self._tripped_reason

    def record_success(self) -> None:
        with self._lock:
            self._consecutive_rate_limits = 0

    def record_error(self, exc: BaseException | str) -> str:
        err_class = classify_error(exc)
        with self._lock:
            if err_class in {"circuit_breaker_credit", "circuit_breaker_auth"}:
                self._tripped_reason = f"{err_class}: {str(exc)[:240]}"
            elif err_class == "retryable_rate_limit":
                self._consecutive_rate_limits += 1
                if self._consecutive_rate_limits >= self._max_consecutive_rate_limits:
                    self._tripped_reason = f"sustained rate limiting ({self._consecutive_rate_limits} consecutive 429s)"
            else:
                self._consecutive_rate_limits = 0
        return err_class


@dataclass(frozen=True)
class PaperRow:
    paper_id: str
    doi: str | None
    main_pdf: Path
    main_sha256: str
    supplement_pdf: Path | None
    supplement_sha256: str | None
    si_match_status: str
    publisher: str
    status: str
    tier: str
    attempt_count: int
    cost_usd: float
    validation_issues: int | None
    physics_max_err_pp: float | None
    run_dir: Path | None


class CorpusStore:
    """Thread-safe SQLite store managing corpus papers, OpenAI batches, and cost accounting."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connection() as conn:
            conn.executescript(SCHEMA_SQL)
            self._migrate_schema(conn)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 30000")
            conn.execute("PRAGMA synchronous = NORMAL")
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def _migrate_schema(conn: sqlite3.Connection) -> None:
        batch_cols = {
            r["name"] for r in conn.execute("PRAGMA table_info(batches)").fetchall()
        }
        if "shard_index" not in batch_cols:
            conn.execute(
                "ALTER TABLE batches ADD COLUMN shard_index INTEGER NOT NULL DEFAULT 0"
            )
        if "shard_count" not in batch_cols:
            conn.execute(
                "ALTER TABLE batches ADD COLUMN shard_count INTEGER NOT NULL DEFAULT 1"
            )
        item_cols = {
            r["name"] for r in conn.execute("PRAGMA table_info(batch_items)").fetchall()
        }
        if "cost_usd" not in item_cols:
            conn.execute(
                "ALTER TABLE batch_items ADD COLUMN cost_usd REAL NOT NULL DEFAULT 0.0"
            )
        if "cost_recorded" not in item_cols:
            conn.execute(
                "ALTER TABLE batch_items ADD COLUMN cost_recorded INTEGER NOT NULL DEFAULT 0"
            )

    def upsert_preflight(self, records: list[PreflightRecord]) -> dict[str, int]:
        """Insert or update pre-flight records without clobbering progressed papers."""
        now = _utcnow()
        counts: Counter[str] = Counter()
        with self._lock, self._connection() as conn:
            for rec in records:
                existing = conn.execute(
                    "SELECT status FROM papers WHERE paper_id = ?", (rec.paper_id,)
                ).fetchone()
                if existing:
                    if existing["status"] in _PRESERVED_PREFLIGHT_STATUSES:
                        counts["preserved_existing"] += 1
                        continue
                    # Never let a duplicate_skipped record overwrite a pending/non-duplicate row
                    if (
                        rec.status == "duplicate_skipped"
                        and existing["status"] != "duplicate_skipped"
                    ):
                        counts["preserved_existing"] += 1
                        continue
                status = "pending" if rec.status == "preflight_ok" else rec.status
                conn.execute(
                    """
                    INSERT INTO papers (
                        paper_id, doi, main_pdf, main_sha256, supplement_pdf, supplement_sha256,
                        si_match_status, si_match_score, title_fingerprint, publisher, status,
                        tier, last_error, duplicate_of, warnings_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'primary', ?, ?, ?, ?)
                    ON CONFLICT(paper_id) DO UPDATE SET
                        doi=excluded.doi,
                        main_pdf=excluded.main_pdf,
                        main_sha256=excluded.main_sha256,
                        supplement_pdf=excluded.supplement_pdf,
                        supplement_sha256=excluded.supplement_sha256,
                        si_match_status=excluded.si_match_status,
                        si_match_score=excluded.si_match_score,
                        title_fingerprint=excluded.title_fingerprint,
                        publisher=excluded.publisher,
                        status=excluded.status,
                        tier='primary',
                        last_error=excluded.last_error,
                        duplicate_of=excluded.duplicate_of,
                        warnings_json=excluded.warnings_json,
                        updated_at=excluded.updated_at
                    """,
                    (
                        rec.paper_id,
                        rec.doi,
                        str(rec.main_pdf),
                        rec.main_sha256,
                        str(rec.merged_supplement_pdf)
                        if rec.merged_supplement_pdf
                        else None,
                        rec.supplement_sha256,
                        rec.si_match_status,
                        rec.si_match_score,
                        rec.title_fingerprint,
                        rec.publisher,
                        status,
                        rec.quarantine_reason,
                        rec.duplicate_of,
                        json.dumps(list(rec.warnings)),
                        now,
                    ),
                )
                counts[status] += 1
        return dict(counts)

    def select_papers(
        self,
        statuses: tuple[str, ...],
        *,
        tier: str | None = None,
        shard_index: int = 0,
        shard_count: int = 1,
        limit: int | None = None,
    ) -> list[PaperRow]:
        if shard_count < 1 or not (0 <= shard_index < shard_count):
            raise ValueError(
                f"Invalid shard configuration: shard_index={shard_index}, shard_count={shard_count}"
            )
        placeholders = ",".join("?" for _ in statuses)
        params: list[Any] = list(statuses)
        sql = f"SELECT * FROM papers WHERE status IN ({placeholders})"
        if tier is not None:
            sql += " AND tier = ?"
            params.append(tier)
        sql += " ORDER BY paper_id"
        with self._lock, self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        selected = [
            r
            for r in rows
            if paper_shard(str(r["paper_id"]), shard_count) == shard_index
        ]
        if limit is not None:
            selected = selected[:limit]
        return [
            PaperRow(
                paper_id=r["paper_id"],
                doi=r["doi"],
                main_pdf=Path(r["main_pdf"]),
                main_sha256=r["main_sha256"],
                supplement_pdf=Path(r["supplement_pdf"])
                if r["supplement_pdf"]
                else None,
                supplement_sha256=r["supplement_sha256"],
                si_match_status=r["si_match_status"],
                publisher=r["publisher"],
                status=r["status"],
                tier=r["tier"],
                attempt_count=int(r["attempt_count"]),
                cost_usd=float(r["cost_usd"]),
                validation_issues=r["validation_issues"],
                physics_max_err_pp=r["physics_max_err_pp"],
                run_dir=Path(r["run_dir"]) if r["run_dir"] else None,
            )
            for r in selected
        ]

    def update_paper(
        self,
        paper_id: str,
        *,
        status: str | None = None,
        tier: str | None = None,
        add_cost_usd: float = 0.0,
        increment_attempt: bool = False,
        validation_issues: int | None = None,
        physics_max_err_pp: float | None = None,
        error_class: str | None = None,
        last_error: str | None = None,
        run_dir: Path | None = None,
        clear_error: bool = False,
    ) -> None:
        now = _utcnow()
        set_error = clear_error or error_class is not None or last_error is not None
        with self._lock, self._connection() as conn:
            if set_error:
                conn.execute(
                    """
                    UPDATE papers SET
                        status = COALESCE(?, status),
                        tier = COALESCE(?, tier),
                        cost_usd = cost_usd + ?,
                        attempt_count = attempt_count + ?,
                        validation_issues = COALESCE(?, validation_issues),
                        physics_max_err_pp = COALESCE(?, physics_max_err_pp),
                        error_class = ?,
                        last_error = ?,
                        run_dir = COALESCE(?, run_dir),
                        updated_at = ?
                    WHERE paper_id = ?
                    """,
                    (
                        status,
                        tier,
                        float(add_cost_usd),
                        1 if increment_attempt else 0,
                        validation_issues,
                        physics_max_err_pp,
                        error_class,
                        last_error,
                        str(run_dir) if run_dir else None,
                        now,
                        paper_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE papers SET
                        status = COALESCE(?, status),
                        tier = COALESCE(?, tier),
                        cost_usd = cost_usd + ?,
                        attempt_count = attempt_count + ?,
                        validation_issues = COALESCE(?, validation_issues),
                        physics_max_err_pp = COALESCE(?, physics_max_err_pp),
                        run_dir = COALESCE(?, run_dir),
                        updated_at = ?
                    WHERE paper_id = ?
                    """,
                    (
                        status,
                        tier,
                        float(add_cost_usd),
                        1 if increment_attempt else 0,
                        validation_issues,
                        physics_max_err_pp,
                        str(run_dir) if run_dir else None,
                        now,
                        paper_id,
                    ),
                )

    def next_wave(
        self,
        *,
        tier: str,
        shard_index: int = 0,
        shard_count: int = 1,
    ) -> int:
        with self._lock, self._connection() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(MAX(wave), 0) AS max_wave
                FROM batches
                WHERE tier = ? AND shard_index = ? AND shard_count = ?
                """,
                (tier, shard_index, shard_count),
            ).fetchone()
        return int(row["max_wave"]) + 1 if row else 1

    def register_batch(
        self,
        *,
        batch_id: str,
        wave: int,
        tier: str,
        model: str,
        jsonl_path: Path,
        input_file_id: str | None,
        items: list[dict[str, str]],
        shard_index: int = 0,
        shard_count: int = 1,
    ) -> None:
        now = _utcnow()
        with self._lock, self._connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO batches (
                    batch_id, wave, tier, shard_index, shard_count, model,
                    jsonl_path, input_file_id, status, request_count,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'submitted', ?, ?, ?)
                """,
                (
                    batch_id,
                    wave,
                    tier,
                    shard_index,
                    shard_count,
                    model,
                    str(jsonl_path),
                    input_file_id,
                    len(items),
                    now,
                    now,
                ),
            )
            conn.executemany(
                """
                INSERT OR REPLACE INTO batch_items (
                    batch_id, custom_id, paper_id, cache_key, cache_path,
                    slug, stage, status, cost_usd, cost_recorded
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', 0.0, 0)
                """,
                [
                    (
                        batch_id,
                        it["custom_id"],
                        it["paper_id"],
                        it["cache_key"],
                        it["cache_path"],
                        it["slug"],
                        it["stage"],
                    )
                    for it in items
                ],
            )

    def update_batch_status(
        self,
        batch_id: str,
        *,
        status: str,
        output_file_id: str | None = None,
        error_file_id: str | None = None,
        completed_count: int = 0,
        failed_count: int = 0,
    ) -> None:
        with self._lock, self._connection() as conn:
            conn.execute(
                """
                UPDATE batches SET
                    status = ?,
                    output_file_id = COALESCE(?, output_file_id),
                    error_file_id = COALESCE(?, error_file_id),
                    completed_count = ?,
                    failed_count = ?,
                    updated_at = ?
                WHERE batch_id = ?
                """,
                (
                    status,
                    output_file_id,
                    error_file_id,
                    completed_count,
                    failed_count,
                    _utcnow(),
                    batch_id,
                ),
            )

    def record_batch_hydration(
        self,
        batch_id: str,
        *,
        item_updates: list[tuple[str, str, str | None, float]],
        batch_status: str,
        output_file_id: str | None,
        error_file_id: str | None,
        completed_count: int,
        failed_count: int,
    ) -> float:
        """Atomically record batch item statuses and idempotent per-paper spend.

        Never mutates ``papers.status`` or ``papers.tier``, preserving escalation state.
        """
        now = _utcnow()
        added_cost_total = 0.0
        with self._lock, self._connection() as conn:
            cost_by_paper: dict[str, float] = {}
            for custom_id, item_status, item_error, item_cost in item_updates:
                existing = conn.execute(
                    "SELECT paper_id, cost_recorded FROM batch_items WHERE batch_id = ? AND custom_id = ?",
                    (batch_id, custom_id),
                ).fetchone()
                if existing is None:
                    continue
                should_add_cost = (
                    int(existing["cost_recorded"]) == 0 and item_cost > 0.0
                )
                conn.execute(
                    """
                    UPDATE batch_items
                    SET status = ?,
                        error = ?,
                        cost_usd = CASE WHEN cost_recorded = 0 THEN ? ELSE cost_usd END,
                        cost_recorded = CASE WHEN ? THEN 1 ELSE cost_recorded END
                    WHERE batch_id = ? AND custom_id = ?
                    """,
                    (
                        item_status,
                        item_error,
                        float(item_cost),
                        1 if should_add_cost else 0,
                        batch_id,
                        custom_id,
                    ),
                )
                if should_add_cost:
                    pid = str(existing["paper_id"])
                    cost_by_paper[pid] = cost_by_paper.get(pid, 0.0) + float(item_cost)
                    added_cost_total += float(item_cost)

            for pid, delta in cost_by_paper.items():
                conn.execute(
                    "UPDATE papers SET cost_usd = cost_usd + ?, updated_at = ? WHERE paper_id = ?",
                    (delta, now, pid),
                )

            conn.execute(
                """
                UPDATE batches SET
                    status = ?,
                    output_file_id = COALESCE(?, output_file_id),
                    error_file_id = COALESCE(?, error_file_id),
                    completed_count = ?,
                    failed_count = ?,
                    updated_at = ?
                WHERE batch_id = ?
                """,
                (
                    batch_status,
                    output_file_id,
                    error_file_id,
                    completed_count,
                    failed_count,
                    now,
                    batch_id,
                ),
            )
        return added_cost_total

    def active_batches(
        self,
        *,
        tier: str | None = None,
        shard_index: int | None = None,
        shard_count: int | None = None,
    ) -> list[dict[str, Any]]:
        sql = (
            "SELECT * FROM batches "
            "WHERE status NOT IN ('hydrated', 'failed', 'expired', 'cancelled')"
        )
        params: list[Any] = []
        if tier is not None:
            sql += " AND tier = ?"
            params.append(tier)
        if shard_index is not None:
            sql += " AND shard_index = ?"
            params.append(shard_index)
        if shard_count is not None:
            sql += " AND shard_count = ?"
            params.append(shard_count)
        sql += " ORDER BY created_at"
        with self._lock, self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def batch_items(self, batch_id: str) -> dict[str, dict[str, Any]]:
        with self._lock, self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM batch_items WHERE batch_id = ?", (batch_id,)
            ).fetchall()
        return {r["custom_id"]: dict(r) for r in rows}

    def mark_batch_item(
        self, batch_id: str, custom_id: str, status: str, error: str | None = None
    ) -> None:
        with self._lock, self._connection() as conn:
            conn.execute(
                "UPDATE batch_items SET status = ?, error = ? WHERE batch_id = ? AND custom_id = ?",
                (status, error, batch_id, custom_id),
            )

    def total_cost_usd(self) -> float:
        with self._lock, self._connection() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) AS tot FROM papers"
            ).fetchone()
        return float(row["tot"]) if row else 0.0

    def fetch_all_papers(self) -> list[dict[str, Any]]:
        """Return a snapshot of all rows in ``papers`` ordered by ``paper_id``."""
        with self._lock, self._connection() as conn:
            rows = conn.execute("SELECT * FROM papers ORDER BY paper_id").fetchall()
        return [dict(r) for r in rows]

    def fetch_all_batches(self) -> list[dict[str, Any]]:
        """Return a snapshot of all rows in ``batches`` ordered by ``created_at``."""
        with self._lock, self._connection() as conn:
            rows = conn.execute("SELECT * FROM batches ORDER BY created_at").fetchall()
        return [dict(r) for r in rows]

    def summary(self) -> dict[str, Any]:
        with self._lock, self._connection() as conn:
            by_status = {
                r["status"]: int(r["cnt"])
                for r in conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM papers GROUP BY status"
                ).fetchall()
            }
            by_si = {
                r["si_match_status"]: int(r["cnt"])
                for r in conn.execute(
                    "SELECT si_match_status, COUNT(*) AS cnt FROM papers GROUP BY si_match_status"
                ).fetchall()
            }
            totals = conn.execute(
                """
                SELECT COUNT(*) AS n_total,
                       COALESCE(SUM(cost_usd), 0.0) AS total_cost,
                       SUM(CASE WHEN validation_issues = 0 THEN 1 ELSE 0 END) AS zero_issue,
                       SUM(CASE WHEN physics_max_err_pp IS NOT NULL AND physics_max_err_pp <= 0.5 THEN 1 ELSE 0 END) AS physics_ok
                FROM papers
                """
            ).fetchone()
            batches = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM batches GROUP BY status"
            ).fetchall()
        return {
            "total_papers": int(totals["n_total"]),
            "total_cost_usd": round(float(totals["total_cost"]), 4),
            "zero_issue_papers": int(totals["zero_issue"] or 0),
            "physics_consistent_papers": int(totals["physics_ok"] or 0),
            "by_status": by_status,
            "by_si_match": by_si,
            "batches_by_status": {r["status"]: int(r["cnt"]) for r in batches},
        }
