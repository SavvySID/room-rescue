"""Stress and load tests for Room Rescue.

Covers: concurrent incident creation, concurrent booking, database lock
contention, rapid stop/arm cycling, large notice payloads, repeated staged
delivery, and sustained worker churn. These tests exercise the real service
process (rules model, no browser model dependency) and assert the store
remains consistent under load.
"""

import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import pytest

from rescue.store import Store, PolicyError
from tools.local_run import LocalRun


# ---------------------------------------------------------------------------
# Concurrent incident creation
# ---------------------------------------------------------------------------

def test_concurrent_publish_creates_distinct_incidents(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        def publish(_):
            return service.api("/api/incidents", {"scenario": "normal"})["id"]
        with ThreadPoolExecutor(max_workers=20) as pool:
            ids = list(pool.map(publish, range(40)))
        assert len(set(ids)) == 40
        state = service.api("/api/state")
        assert {row["id"] for row in state["incidents"]} == set(ids)


def test_concurrent_staged_delivery_same_key_is_idempotent(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        event = service.api("/api/events", {"scenario": "lift"})
        notice = "Facilities confirms Orchid Hall is closed for repairs."
        def deliver(_):
            return service.deliver(event, notice)["id"]
        with ThreadPoolExecutor(max_workers=10) as pool:
            ids = list(pool.map(deliver, range(20)))
        assert len(set(ids)) == 1
        assert ids[0] == event["id"]
        state = service.wait_state(lambda s: s["incidents"][0]["status"] in {"confirmed", "needs_review", "stopped"})
        detail = service.api(f"/api/incidents/{event['id']}")
        assert detail["status"] == "confirmed" and detail["receipt"]["room_id"] == "CDR"
        assert state["receipt_count"] == 1
        assert sum(entry["step"] == "booking.committed" for entry in detail["logs"]) == 1


def test_concurrent_claim_only_one_worker_per_incident(tmp_path):
    store = Store(tmp_path / "contention.sqlite3")
    for _ in range(5):
        store.create_incident(scenario="normal")
    results = []
    def claim(_):
        return store.claim()
    with ThreadPoolExecutor(max_workers=10) as pool:
        outcomes = list(pool.map(claim, range(20)))
    claims = [o for o in outcomes if o is not None]
    assert len(claims) == 5, f"expected 5 successful claims, got {len(claims)}"


# ---------------------------------------------------------------------------
# Concurrent booking / overlap
# ---------------------------------------------------------------------------

def test_concurrent_booking_same_room_one_wins(tmp_path):
    store = Store(tmp_path / "booking.sqlite3")
    first = store.create_incident(scenario="normal")
    second = store.create_incident(scenario="normal")
    data = store.detail(first)
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE incident SET start=?,end=? WHERE id=?", (data["start"], data["end"], second))
        db.execute("UPDATE candidate SET valid_from=?,valid_until=? WHERE incident_id=?", (data["start"], data["end"], second))
    e1 = store.claim()[1]
    e2 = store.claim()[1]
    def book(incident, epoch):
        try:
            return store.commit(incident, "LND", epoch)
        except PolicyError:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(book, (first, second), (e1, e2)))
    committed = [r for r in results if r is not None]
    assert len(committed) == 1
    assert store.snapshot()["receipt_count"] == 1


# ---------------------------------------------------------------------------
# Database lock contention + stop
# ---------------------------------------------------------------------------

def test_stop_during_database_lock_saves_marker_and_recovers(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        service.api("/api/incidents", {"scenario": "delayed"})
        service.wait_state(lambda s: any(
            row["step"] == "submit_pending" for row in s["logs"]
        ))
        # Hold a write lock on the database.
        holder = sqlite3.connect(service.database)
        holder.execute("BEGIN IMMEDIATE")
        # Stop while the lock is held -> 202, marker saved.
        result = service.api("/api/stop", {})
        assert result["stop_pending"] is True
        assert result["armed"] is False
        assert "Retry Stop" in result["stop_error"] and "SQLite" not in result["stop_error"]
        # New publishes are rejected while stopped.
        with pytest.raises(Exception):
            service.api("/api/incidents", {"scenario": "normal"})
        holder.rollback()
        holder.close()
        # Retry Stop now that the lock is free.
        result = service.api("/api/stop", {})
        assert result["stop_pending"] is False
        state = service.api("/api/state")
        assert state["armed"] is False
        assert state["receipt_count"] == 0
        # Re-arm allows fresh work.
        service.api("/api/arm", {})
        new = service.api("/api/incidents", {"scenario": "lift"})["id"]
        state = service.wait_state(lambda s: any(
            i["id"] == new and i["status"] == "confirmed" for i in s["incidents"]
        ))
        assert state["receipt_count"] == 1


# ---------------------------------------------------------------------------
# Rapid stop / arm cycling
# ---------------------------------------------------------------------------

def test_rapid_stop_arm_cycle_maintains_state(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        for i in range(50):
            service.api("/api/stop", {})
            service.api("/api/arm", {})
        state = service.api("/api/state")
        assert state["armed"] is True
        assert state["stop_pending"] is False
        # Epoch should have advanced.
        assert state["epoch"] > 1


# ---------------------------------------------------------------------------
# Large payload stress
# ---------------------------------------------------------------------------

from urllib.request import Request


def test_max_size_notice_is_accepted_and_processed(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        event = service.api("/api/events", {"scenario": "normal"})
        max_notice = "x" * 2000  # MAX_NOTICE = 2000
        req = Request(
            event["notice_url"], data=max_notice.encode("utf-8"),
            headers={"Content-Type": "text/plain", "Authorization": "Bearer " + event["delivery_token"]},
        )
        with service.client.open(req, timeout=10) as response:
            assert response.status == 202


def test_oversized_notice_is_rejected(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        event = service.api("/api/events", {"scenario": "normal"})
        req = Request(
            event["notice_url"], data=b"x" * 2001,
            headers={"Content-Type": "text/plain", "Authorization": "Bearer " + event["delivery_token"]},
        )
        from urllib.error import HTTPError
        with pytest.raises(HTTPError) as denied:
            service.client.open(req, timeout=10)
        # The app-level MAX_NOTICE check (2000 chars) returns 400 before the
        # HTTP client_max_size (16KB) limit is reached.
        assert denied.value.code == 400


# ---------------------------------------------------------------------------
# Repeated staged delivery replay
# ---------------------------------------------------------------------------

def test_repeated_delivery_of_same_notice_after_booking_is_idempotent(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        event = service.api("/api/events", {"scenario": "lift"})
        service.deliver(event, "Orchid Hall is closed for repairs.")
        service.wait_state(lambda s: s["receipt_count"] == 1)
        # Re-delivering the same notice must not create a second receipt.
        service.deliver(event, "Orchid Hall is closed for repairs.")
        state = service.api("/api/state")
        assert state["receipt_count"] == 1


# ---------------------------------------------------------------------------
# Sustained worker churn (many incidents through full lifecycle)
# ---------------------------------------------------------------------------

def test_sustained_incident_lifecycle_under_load(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        for i in range(25):
            incident = service.api("/api/incidents", {"scenario": "normal"})["id"]
            service.wait_state(lambda s, inc=incident: any(
                r["id"] == inc and r["status"] in ("confirmed", "needs_review", "stopped")
                for r in s["incidents"]
            ))
        state = service.api("/api/state")
        # Every incident should be terminal.
        for inc in state["incidents"]:
            assert inc["status"] in ("confirmed", "needs_review", "stopped")


# ---------------------------------------------------------------------------
# Store-level stress: many incidents, repeated commits
# ---------------------------------------------------------------------------

def test_store_handles_many_incidents_and_commits(tmp_path):
    store = Store(tmp_path / "stress.sqlite3")
    incidents = []
    for i in range(100):
        incidents.append(store.create_incident(scenario="normal"))
    committed = 0
    for incident in incidents:
        _, epoch = store.claim()
        if epoch is None:
            continue
        try:
            store.commit(incident, "CDR", epoch)
            store.finish(incident, "confirmed", "Stress test receipt.", epoch)
            committed += 1
        except PolicyError:
            continue
    assert committed > 0
    assert store.snapshot()["receipt_count"] == committed


# ---------------------------------------------------------------------------
# Concurrent staged + direct events with distinct keys
# ---------------------------------------------------------------------------

def test_concurrent_staged_and_direct_events_do_not_collide(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        def staged(_):
            return service.api("/api/events", {"scenario": "normal"})["id"]
        def direct(_):
            return service.api("/api/incidents", {"scenario": "normal"})["id"]
        with ThreadPoolExecutor(max_workers=10) as pool:
            staged_ids = list(pool.map(staged, range(10)))
            direct_ids = list(pool.map(direct, range(10)))
        assert len(set(staged_ids)) == 10
        assert len(set(direct_ids)) == 10
        assert not set(staged_ids) & set(direct_ids)


# ---------------------------------------------------------------------------
# Timing: stop must complete quickly even under load
# ---------------------------------------------------------------------------

def test_stop_completes_with_queued_incidents(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        # Queue several delayed incidents so some remain pending at stop time.
        for _ in range(5):
            service.api("/api/incidents", {"scenario": "delayed"})
        start = time.perf_counter()
        result = service.api("/api/stop", {})
        elapsed = (time.perf_counter() - start) * 1000
        assert result["armed"] is False
        assert elapsed < 5000, f"Stop took {elapsed:.0f} ms"
        state = service.api("/api/state")
        # Every incident that was still pending/queued/running is now stopped.
        for inc in state["incidents"]:
            assert inc["status"] in ("stopped", "confirmed")
