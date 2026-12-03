import sqlite3
from datetime import datetime, timedelta, timezone

from app.store import IdempotencyStore


def _backdate(store: IdempotencyStore, key: str, seconds: int) -> None:
    created_at = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )
    conn = sqlite3.connect(store.path)
    try:
        conn.execute(
            "UPDATE idempotency_keys SET created_at = ? WHERE key = ?",
            (created_at, key),
        )
        conn.commit()
    finally:
        conn.close()


def test_claim_replay_conflict_and_release(tmp_path):
    store = IdempotencyStore(tmp_path / "jobs.sqlite3", ttl_hours=24)
    assert store.claim("k", "lx-ayu", "abc").kind == "claimed"
    assert store.claim("k", "lx-ayu", "abc").kind == "in_progress"
    assert store.claim("k", "lx-ayu", "other").kind == "conflict"
    assert store.claim("k", "LQ-Minar", "abc").kind == "conflict"

    store.complete("k", "lx-ayu-42")
    replay = store.claim("k", "lx-ayu", "abc")
    assert replay.kind == "replay"
    assert replay.job_id == "lx-ayu-42"

    store.release("k")
    assert store.claim("k", "lx-ayu", "abc").kind == "replay"


def test_stale_pending_and_expired_keys_can_be_claimed_again(tmp_path):
    store = IdempotencyStore(tmp_path / "jobs.sqlite3", ttl_hours=1)
    assert store.claim("pending", "lx-ayu", "abc").kind == "claimed"
    _backdate(store, "pending", 180)
    assert store.claim("pending", "lx-ayu", "abc").kind == "claimed"

    store.complete("pending", "lx-ayu-7")
    _backdate(store, "pending", 60 * 60 * 2)
    assert store.claim("pending", "lx-ayu", "abc").kind == "claimed"
