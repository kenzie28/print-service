import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

# A pending row older than this is a crashed request. lp itself times out
# sooner, so a retry after this can submit again instead of waiting out the
# full idempotency TTL.
STALE_PENDING_SECONDS = 120


@dataclass(frozen=True)
class Claim:
    kind: str
    job_id: str | None = None


class IdempotencyStore:
    def __init__(self, path: Path, ttl_hours: int) -> None:
        self.path = path
        self.ttl = timedelta(hours=ttl_hours)
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS idempotency_keys (
                    key TEXT PRIMARY KEY,
                    printer TEXT NOT NULL,
                    content_sha256 TEXT NOT NULL,
                    job_id TEXT,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute("PRAGMA journal_mode=WAL")
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def claim(self, key: str, printer: str, content_sha256: str) -> Claim:
        now = datetime.now(timezone.utc)
        now_text = now.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        ttl_cutoff = (now - self.ttl).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        pending_cutoff = (now - timedelta(seconds=STALE_PENDING_SECONDS)).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ"
        )
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "DELETE FROM idempotency_keys WHERE created_at < ?",
                    (ttl_cutoff,),
                )
                conn.execute(
                    "DELETE FROM idempotency_keys WHERE status = 'pending' AND created_at < ?",
                    (pending_cutoff,),
                )
                row = conn.execute(
                    "SELECT printer, content_sha256, job_id, status FROM idempotency_keys WHERE key = ?",
                    (key,),
                ).fetchone()
                if row is not None:
                    conn.execute("COMMIT")
                    if row["printer"] != printer or row["content_sha256"] != content_sha256:
                        return Claim("conflict")
                    if row["status"] == "accepted" and row["job_id"]:
                        return Claim("replay", job_id=row["job_id"])
                    return Claim("in_progress")
                conn.execute(
                    """
                    INSERT INTO idempotency_keys
                        (key, printer, content_sha256, job_id, status, created_at)
                    VALUES (?, ?, ?, NULL, 'pending', ?)
                    """,
                    (key, printer, content_sha256, now_text),
                )
                conn.execute("COMMIT")
                return Claim("claimed")
            except Exception:
                _rollback(conn)
                raise
            finally:
                conn.close()

    def complete(self, key: str, job_id: str) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    UPDATE idempotency_keys
                    SET job_id = ?, status = 'accepted'
                    WHERE key = ? AND status = 'pending'
                    """,
                    (job_id, key),
                )
                conn.execute("COMMIT")
            except Exception:
                _rollback(conn)
                raise
            finally:
                conn.close()

    def release(self, key: str) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "DELETE FROM idempotency_keys WHERE key = ? AND status = 'pending'",
                    (key,),
                )
                conn.execute("COMMIT")
            except Exception:
                _rollback(conn)
                raise
            finally:
                conn.close()


def _rollback(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("ROLLBACK")
    except sqlite3.Error:
        pass
