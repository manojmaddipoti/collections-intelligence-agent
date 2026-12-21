"""Replay behavior under collisions, failed writes and human review."""
import os
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from mcp_server import server


def _save(key: str = "slot", body: str = "Body", customer: str = "CUST-0001") -> dict:
    return server.save_draft_communication(customer, "Subject", body, "direct", key)


def test_concurrent_retry(seeded_db: Path) -> None:
    """Concurrent workers must see the same durable row."""
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_save, ["slot"] * 4))
    assert len({row["draft_id"] for row in results}) == 1
    assert sum(row["replayed"] for row in results) == 3
    assert server.list_draft_communications()["count"] == 1


def test_scope_and_conflict(seeded_db: Path) -> None:
    """Only the same intent for the same customer may reuse a row."""
    first = _save()
    assert "error" in _save(body="different")
    assert "error" in _save(key="  ")
    assert first["draft_id"] != _save(key="new")["draft_id"]
    assert first["draft_id"] != _save(customer="CUST-0002")["draft_id"]
    assert server.list_draft_communications()["count"] == 3


def test_rollback(seeded_db: Path) -> None:
    """A failed draft insert cannot leave the intent reserved."""
    with sqlite3.connect(seeded_db) as conn:
        conn.execute("""CREATE TRIGGER fail_insert BEFORE INSERT ON draft_communications
                        BEGIN SELECT RAISE(ABORT, 'lost worker'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        _save()
    with sqlite3.connect(seeded_db) as conn:
        conn.execute("DROP TRIGGER fail_insert")
    assert not _save()["replayed"]


@pytest.mark.skipif(not os.getenv("TEST_DRAFT_POSTGRES"), reason="requires disposable Postgres")
def test_postgres_race(seeded_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise the PostgreSQL path against an isolated CI database."""
    uri = os.environ["TEST_DRAFT_POSTGRES"]
    assert uri.endswith("/draft_replay_test")
    monkeypatch.setenv("DRAFT_DATABASE_URL", uri)
    key = uuid.uuid4().hex
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_save, [key] * 4))
    assert len({item["draft_id"] for item in results}) == 1
    assert sum(item["replayed"] for item in results) == 3
    assert "error" in _save(key, "different")
    assert _save(key)["status"] == "pending_review"


def test_host_key_wins() -> None:
    """ADK, not generated tool arguments, controls the request key."""
    from agents.communications.agent import bind_draft_intent
    tool = SimpleNamespace(name="save_draft_communication")
    context = SimpleNamespace(session=SimpleNamespace(app_name="a", id="s"),
                              user_id="u", invocation_id="run")
    args = {"request_key": "model"}
    bind_draft_intent(tool, args, context)
    original = args["request_key"]
    assert original != "model"
    bind_draft_intent(tool, args, context)
    assert original == args["request_key"]
    context.user_id = "other"
    bind_draft_intent(tool, args, context)
    assert original != args["request_key"]
