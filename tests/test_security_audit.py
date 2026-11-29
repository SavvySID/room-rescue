"""Regression checks for selected access, input, concurrency and credential boundaries."""

import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from rescue.store import PolicyError, SourceKeyConflict, Store, eligibility
from tools.local_run import LocalRun


# ---------------------------------------------------------------------------
# Authentication boundaries
# ---------------------------------------------------------------------------

def test_operator_token_is_required_for_all_privileged_routes(tmp_path):
    """Operator endpoints reject requests without the operator credential."""
    with LocalRun(tmp_path, model="rules") as service:
        event = service.api("/api/events", {"scenario": "normal"})
        privileged = [
            ("GET", "/api/state", None),
            ("GET", "/api/preview", None),
            ("GET", f"/api/incidents/{event['id']}", None),
            ("POST", "/api/incidents", {"scenario": "lift"}),
            ("POST", "/api/events", {"scenario": "normal"}),
            ("POST", f"/api/events/{event['id']}/delivery", {}),
            ("POST", "/api/stop", {}),
            ("POST", "/api/arm", {}),
        ]
        for method, path, payload in privileged:
            request = Request(
                service.url + path,
                data=json.dumps(payload).encode() if payload is not None else None,
                headers={"Content-Type": "application/json", "Origin": service.url},
                method=method,
            )
            with pytest.raises(HTTPError) as denied:
                service.client.open(request, timeout=5)
            assert denied.value.code in (401, 403), f"{method} {path} returned {denied.value.code}"


def test_operator_cannot_read_the_worker_portal(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        event = service.api("/api/events", {"scenario": "normal"})
        request = Request(
            service.url + f"/portal/{event['id']}",
            headers={"X-Operator-Token": service.token},
        )
        with pytest.raises(HTTPError) as denied:
            service.client.open(request, timeout=5)
        assert denied.value.code == 403


def test_stop_during_pending_submit_blocks_new_publication(tmp_path):
    """After Stop, new work is blocked and armed is False."""
    with LocalRun(tmp_path, model="rules") as service:
        # Use delayed scenario so the incident stays pending long enough to stop.
        incident = service.api("/api/incidents", {"scenario": "delayed"})["id"]
        service.wait_state(lambda s: any(
            r["step"] == "submit_pending" for r in s["logs"]
        ))
        service.api("/api/stop", {})
        state = service.api("/api/state")
        assert state["armed"] is False
        # Publishing while stopped is rejected.
        with pytest.raises(HTTPError) as denied:
            service.api("/api/incidents", {"scenario": "normal"})
        assert denied.value.code == 409


# ---------------------------------------------------------------------------
# Input validation and injection
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("event_name", [
    "<script>alert('xss')</script>",
    "\"'><img src=x onerror=alert(1)>",
    "../../../etc/passwd",
    "x" * 121,
    "",
    "one\ntwo",
    "null\x00byte",
])
def test_event_name_is_accepted_only_on_staged_events_and_preserved(tmp_path, event_name):
    with LocalRun(tmp_path, model="rules") as service:
        # Non-staged incidents do not accept event_name (extra field -> 400).
        with pytest.raises(HTTPError) as denied:
            service.api("/api/incidents", {"scenario": "normal", "event_name": event_name})
        assert denied.value.code == 400

        # A printable name survives the JSON round trip unchanged.
        if 1 <= len(event_name) <= 120 and event_name.isprintable() and event_name.strip():
            event = service.api("/api/events", {"scenario": "normal", "event_name": event_name})
            detail = service.api(f"/api/incidents/{event['id']}")
            assert detail["event"] == event_name
        else:
            with pytest.raises(HTTPError) as denied:
                service.api("/api/events", {"scenario": "normal", "event_name": event_name})
            assert denied.value.code == 400


def test_oversized_event_name_is_rejected(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        with pytest.raises(HTTPError) as denied:
            service.api("/api/events", {"scenario": "normal", "event_name": "x" * 121})
        assert denied.value.code == 400


@pytest.mark.parametrize("attendance", [0, -5, 1000, 999.5, "30", None, True])
def test_attendance_rejects_out_of_range_and_non_int(tmp_path, attendance):
    with LocalRun(tmp_path, model="rules") as service:
        with pytest.raises(HTTPError) as denied:
            service.api("/api/incidents", {"scenario": "normal", "attendance": attendance})
        assert denied.value.code == 400


def test_notice_rejects_empty_oversized_and_non_string(tmp_path):
    from urllib.request import Request
    with LocalRun(tmp_path, model="rules") as service:
        event = service.api("/api/events", {"scenario": "normal"})
        # Empty / whitespace / oversized notices are rejected.
        for notice in ["", "   ", "x" * 2001]:
            req = Request(
                event["notice_url"], data=notice.encode("utf-8") if notice else b"",
                headers={"Content-Type": "text/plain", "Authorization": "Bearer " + event["delivery_token"]},
            )
            with pytest.raises(HTTPError) as denied:
                service.client.open(req, timeout=5)
            assert denied.value.code == 400, notice
        # Non-JSON-content-type bodies are rejected at the media-type boundary.
        req = Request(
            event["notice_url"], data=b"not json at all",
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + event["delivery_token"]},
        )
        with pytest.raises(HTTPError) as denied:
            service.client.open(req, timeout=5)
        assert denied.value.code == 400


def test_iso_timestamp_rejects_malformed_and_naive_values(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        bad_times = [
            {"start": "2026-12-01T12:00", "end": "2026-12-01T12:10Z"},  # no offset on start
            {"start": "2026-12-01T12:00Z", "end": "2026-12-01T12:10+01:00"},  # mixed offsets
            {"start": "2026-12-32T11:00Z", "end": "2026-12-01T12:00Z"},  # impossible date
            {"start": "0" * 1000, "end": "2026-12-01T12:00Z"},  # oversized
            {"start": "2026-12-01T12:00Z", "end": "2026-12-01T12:00Z"},  # end == start
            {"start": "2026-12-01T12:00Z", "end": "2026-12-01T11:00Z"},  # end before start
        ]
        for times in bad_times:
            with pytest.raises(HTTPError) as denied:
                service.api("/api/events", {"scenario": "normal", **times})
            assert denied.value.code == 400, times


def test_source_key_is_not_a_supported_stage_body_field(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        with pytest.raises(HTTPError) as denied:
            service.api("/api/events", {"scenario": "normal", "source_key": "test-publication"})
        assert denied.value.code == 400


# ---------------------------------------------------------------------------
# CSRF / cross-origin
# ---------------------------------------------------------------------------

def test_same_origin_booking_form_still_requires_worker_authorization(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        incident = service.api("/api/events", {"scenario": "normal"})["id"]
        request = Request(
            service.url + f"/portal/{incident}/book",
            data=b"room_id=CDR",
            headers={"Content-Type": "application/x-www-form-urlencoded", "Origin": service.url},
            method="POST",
        )
        with pytest.raises(HTTPError) as denied:
            service.client.open(request, timeout=5)
        assert denied.value.code == 403
        assert service.api("/api/state")["receipt_count"] == 0


def test_local_only_middleware_rejects_foreign_origin(tmp_path):
    """The Origin check should block cross-origin use of the portal."""
    with LocalRun(tmp_path, model="rules") as service:
        # The local_only middleware checks request.host and Origin header.
        # Craft a request with a foreign Origin header.
        request = Request(
            service.url + "/api/state",
            headers={"Origin": "http://evil.example.com", "X-Operator-Token": service.token},
        )
        with pytest.raises(HTTPError) as denied:
            service.client.open(request, timeout=5)
        assert denied.value.code in (403, 400)


# ---------------------------------------------------------------------------
# Authorization: delivery channel is event-bound
# ---------------------------------------------------------------------------

def test_delivery_token_is_event_bound_and_cannot_target_other_incident(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        case = service.api("/api/events", {"scenario": "lift"})
        other = service.api("/api/events", {"scenario": "lift"})
        body = json.dumps({"notice": "Orchid Hall is closed."}).encode()
        # Token for `case` must not deliver to `other`.
        req = Request(
            service.url + f"/notices/{other['id']}",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + case["delivery_token"],
            },
        )
        with pytest.raises(HTTPError) as denied:
            service.client.open(req, timeout=5)
        assert denied.value.code == 403


def test_replay_of_same_delivery_is_idempotent_different_payload_rejected(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        event = service.api("/api/events", {"scenario": "lift"})
        notice = "Orchid Hall is closed for repairs."
        service.deliver(event, notice)
        # Same notice again -> returns existing incident (idempotent).
        assert service.deliver(event, notice)["id"] == event["id"]
        # Different notice -> conflict.
        with pytest.raises(HTTPError) as denied:
            service.deliver(event, "A different closure notice.")
        assert denied.value.code == 409


def test_delivery_rejects_unsupported_media_types(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        event = service.api("/api/events", {"scenario": "normal"})
        client = build_opener(ProxyHandler({}))
        for media, body in [
            ("message/rfc822", b"From: x\n\nbody"),
            ("text/csv", b"a,b\n1,2"),
            ("text/markdown", b"# hello"),
            ("application/x-private-type", b"secret"),
        ]:
            req = Request(
                event["notice_url"], data=body,
                headers={"Content-Type": media, "Authorization": "Bearer " + event["delivery_token"]},
            )
            with pytest.raises(HTTPError) as denied:
                client.open(req, timeout=5)
            assert denied.value.code == 415, media


# ---------------------------------------------------------------------------
# Store-layer security (direct SQL store tests)
# ---------------------------------------------------------------------------

def test_source_key_reuse_with_changed_attendance_is_rejected(tmp_path):
    store = Store(tmp_path / "campus.sqlite3")
    store.create_incident(scenario="normal", source_key="test-publication")
    with pytest.raises(SourceKeyConflict):
        store.create_incident(scenario="normal", source_key="test-publication", attendance=99)
    # Only one incident exists.
    assert len(store.snapshot()["incidents"]) == 1


def test_eligibility_blocks_failed_lift_and_allows_level_entrance(tmp_path):
    store = Store(tmp_path / "campus.sqlite3")
    incident = store.create_incident(scenario="lift", attendance=30)
    _, epoch = store.claim()
    data = store.detail(incident)
    # Linden depends on North Lift which is out of service.
    with pytest.raises(PolicyError, match="North Lift"):
        store.commit(incident, "LND", epoch)
    # Cedar qualifies.
    receipt = store.commit(incident, "CDR", epoch)
    assert receipt["room_id"] == "CDR"


def test_overlapping_reservation_is_atomic(tmp_path):
    store = Store(tmp_path / "campus.sqlite3")
    first = store.create_incident(scenario="normal")
    second = store.create_incident(scenario="normal")
    data = store.detail(first)
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE incident SET start=?,end=? WHERE id=?", (data["start"], data["end"], second))
        db.execute("UPDATE candidate SET valid_from=?,valid_until=? WHERE incident_id=?", (data["start"], data["end"], second))
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(store.commit, i, "LND", e) for i, e in ((first, store.claim()[1]), (second, store.claim()[1]))]
    results = [f.exception() for f in attempts]
    assert sum(r is None for r in results) == 1
    assert sum(isinstance(r, PolicyError) for r in results) == 1


# ---------------------------------------------------------------------------
# Stop / kill switch security
# ---------------------------------------------------------------------------

def test_completed_stop_blocks_staging_publishing_and_bulletin_delivery(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        event = service.api("/api/events", {"scenario": "normal"})
        service.api("/api/stop", {})
        state = service.api("/api/state")
        assert state["armed"] is False
        assert state["stop_pending"] is False
        for path in ("/api/incidents", "/api/events"):
            with pytest.raises(HTTPError) as denied:
                service.api(path, {"scenario": "normal"})
            assert denied.value.code == 409
        with pytest.raises(HTTPError) as denied:
            service.deliver(event, "Orchid Hall is closed.")
        assert denied.value.code == 409
        assert service.api("/api/state")["receipt_count"] == 0


def test_stop_preserves_committed_receipts(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        incident = service.api("/api/incidents", {"scenario": "normal"})["id"]
        service.wait_state(lambda s: any(i["id"] == incident and i["status"] == "confirmed" for i in s["incidents"]))
        service.api("/api/stop", {})
        state = service.api("/api/state")
        assert state["receipt_count"] == 1
        detail = service.api(f"/api/incidents/{incident}")
        # A committed receipt is NOT reverted by Stop; it stays confirmed.
        assert detail["status"] == "confirmed"
        assert detail["receipt"] is not None
        # But no new work can start.
        with pytest.raises(HTTPError) as denied:
            service.api("/api/incidents", {"scenario": "normal"})
        assert denied.value.code == 409


def test_rearm_advances_epoch_and_leaves_preexisting_staged_event_stopped(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        incident = service.api("/api/events", {"scenario": "normal"})["id"]
        epoch_before = service.api("/api/state")["epoch"]
        service.api("/api/stop", {})
        service.api("/api/arm", {})
        epoch_after = service.api("/api/state")["epoch"]
        assert epoch_after != epoch_before
        # Old incident remains stopped; new work gets a fresh epoch.
        assert service.api(f"/api/incidents/{incident}")["status"] == "stopped"


# ---------------------------------------------------------------------------
# Audit trail completeness
# ---------------------------------------------------------------------------

def test_audit_records_booking_and_stop_events(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        incident = service.api("/api/incidents", {"scenario": "normal"})["id"]
        service.wait_state(lambda s: any(i["id"] == incident and i["status"] == "confirmed" for i in s["incidents"]))
        detail = service.api(f"/api/incidents/{incident}")
        steps = [log["step"] for log in detail["logs"]]
        assert steps.index("notice.received") < steps.index("booking.committed") < steps.index("verify")
        stopped = service.api("/api/stop", {})
        assert any(entry["step"] == "operator.stop" for entry in stopped["logs"])


# ---------------------------------------------------------------------------
# Secrets: no committed secrets, operator token not in logs
# ---------------------------------------------------------------------------

def test_packaged_env_example_configures_only_a_local_model_port():
    example = Path(__file__).resolve().parents[1] / ".env.example"
    assignments = [s.strip() for s in example.read_text(encoding="utf-8").splitlines()
                   if s.strip() and not s.lstrip().startswith("#")]
    if len(assignments) != 1:
        pytest.fail("Expected one port setting in the packaged .env.example", pytrace=False)
    key, _, port = assignments[0].partition("=")
    valid_port = len(port) <= 5 and port.isascii() and port.isdecimal() and 1 <= int(port) <= 65535
    if key != "ROOM_RESCUE_MODEL_PORT" or not valid_port:
        pytest.fail("Expected only a valid ROOM_RESCUE_MODEL_PORT in .env.example", pytrace=False)


def test_state_and_incident_detail_omit_issued_operator_and_delivery_credentials(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        event = service.api("/api/events", {"scenario": "normal"})
        service.deliver(event, "Sandbox check awaiting a coordinator.")
        service.wait_state(lambda s: any(i["id"] == event["id"] and i["status"] == "needs_review" for i in s["incidents"]))
        for path in ("/api/state", f"/api/incidents/{event['id']}"):
            payload = json.dumps(service.api(path))
            if service.token in payload or event["delivery_token"] in payload:
                pytest.fail(f"An issued credential was returned by {path}", pytrace=False)


# ---------------------------------------------------------------------------
# Large payload / DoS resistance
# ---------------------------------------------------------------------------

def test_oversized_notice_is_rejected(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        event = service.api("/api/events", {"scenario": "normal"})
        req = Request(
            event["notice_url"], data=b"x" * 17000,
            headers={"Content-Type": "text/plain", "Authorization": "Bearer " + event["delivery_token"]},
        )
        with pytest.raises(HTTPError) as denied:
            service.client.open(req, timeout=5)
        assert denied.value.code == 413


def test_many_concurrent_incidents_do_not_corrupt_store(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        def publish(_):
            return service.api("/api/incidents", {"scenario": "normal"})["id"]
        with ThreadPoolExecutor(max_workers=10) as pool:
            ids = list(pool.map(publish, range(20)))
        assert len(set(ids)) == 20
        state = service.api("/api/state")
        assert len(state["incidents"]) == 20


def test_rapid_stop_arm_cycle_is_safe(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        for _ in range(10):
            service.api("/api/stop", {})
            service.api("/api/arm", {})
        state = service.api("/api/state")
        assert state["armed"] is True


# ---------------------------------------------------------------------------
# Model input boundaries
# ---------------------------------------------------------------------------

async def test_model_rejects_empty_and_oversized_notice(tmp_path):
    from rescue.model import classify_notice
    result = await classify_notice("", ["EVT-0001"], mode="rules")
    assert result["action"] == "review"
    result = await classify_notice("x" * 7000, ["EVT-0001"], mode="rules")
    assert result["action"] == "review"


async def test_model_rejects_unassigned_event_ids(tmp_path):
    from rescue.model import classify_notice
    result = await classify_notice("EVT-9999 is closed.", ["EVT-0001"], mode="rules")
    assert result["action"] == "review"
    assert "conflicting" in result["reason"]


# ---------------------------------------------------------------------------
# Host header / SSRF surface
# ---------------------------------------------------------------------------

def test_loopback_service_rejects_unrecognized_host_header(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        request = Request(
            service.url + "/api/state",
            headers={"Host": "evil.example.com", "X-Operator-Token": service.token},
        )
        with pytest.raises(HTTPError) as denied:
            service.client.open(request, timeout=5)
        assert denied.value.code == 403


# ---------------------------------------------------------------------------
# Static file serving has no traversal
# ---------------------------------------------------------------------------

def test_static_route_serves_only_intended_assets(tmp_path):
    from urllib.request import Request
    with LocalRun(tmp_path, model="rules") as service:
        # /static/ is served from the package static dir; traversal attempts
        # should not escape. The aiohttp static handler normalizes paths.
        request = Request(service.url + "/static/../rescue/service.py", method="GET")
        try:
            response = service.client.open(request, timeout=5)
            response.read()
            # If it returns 200, that's a path traversal finding.
            assert response.status == 404, "Path traversal through /static/ succeeded"
        except HTTPError as denied:
            assert denied.code in (403, 404)
