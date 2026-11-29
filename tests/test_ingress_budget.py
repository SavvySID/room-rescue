import asyncio
from contextlib import closing
import sqlite3
import time
from unittest.mock import Mock

from aiohttp.test_utils import TestClient, TestServer
import pytest

from rescue import service


async def test_intake_budgets_leave_capacity_for_controls(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "INGRESS_PER_MINUTE", 1)
    clock = Mock(wraps=time)
    clock.monotonic.return_value = 100.0
    monkeypatch.setattr(service, "time", clock)
    app = service.build_app(tmp_path / "campus.sqlite", "rules", 8765)
    control = app[service.CONTROL]
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        control.base_url = str(client.make_url("/")).rstrip("/")
        operator = {"X-Operator-Token": control.operator_token}
        assert (await client.post("/api/events", json={})).status == 403
        admitted = await client.post("/api/events", json={}, headers=operator)
        assert admitted.status == 201
        event = await admitted.json()
        path = f"/notices/{event['id']}"
        delivery = {"Authorization": "Bearer " + event["delivery_token"]}
        assert (await client.post(path, json={})).status == 403
        assert (await client.post(path, json={}, headers=delivery)).status == 400

        clock.monotonic.return_value = 144.25
        publish = await client.post("/api/incidents", json={}, headers=operator)
        issuance = await client.post(f"/api/events/{event['id']}/delivery", json={}, headers=operator)
        repeat = await client.post(path, json={}, headers=delivery)
        assert publish.status == issuance.status == repeat.status == 429
        assert publish.headers["Retry-After"] == repeat.headers["Retry-After"] == "16"
        saved = control.store.detail(event["id"])
        assert [row["step"] for row in saved["logs"]].count("notice.rejected") == 1
        assert saved["status"] == "awaiting_notice"
        assert (await client.get("/api/state", headers=operator)).status == 200
        assert (await client.get("/api/preview", headers=operator)).status == 404  # No frame yet.
        assert (await client.post("/api/stop", headers=operator)).status == 200
        assert (await client.post("/api/stop", headers=operator)).status == 200
        assert (await client.post("/api/arm", headers=operator)).status == 200
        assert (await client.post("/api/events", json={}, headers=operator)).status == 429

        clock.monotonic.return_value = 160.0
        assert (await client.post("/api/events", json={}, headers=operator)).status == 201
        assert (await client.post(path, json={}, headers=delivery)).status == 400


async def test_monitor_and_rearm_budgets_cannot_block_stop_or_pending_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "MONITOR_PER_MINUTE", 3)
    monkeypatch.setattr(service, "REARM_PER_MINUTE", 1)
    monkeypatch.setattr(service, "STOP_REPLAYS_PER_MINUTE", 1)
    app = service.build_app(tmp_path / "campus.sqlite", "rules", 8765)
    control = app[service.CONTROL]
    store = control.store
    case = store.create_incident(scenario="lift")
    _, epoch = store.claim()
    receipt = store.commit(case, "CDR", epoch)
    store.finish(case, "confirmed", "Verified for this test.", epoch)
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        control.base_url = str(client.make_url("/")).rstrip("/")
        operator = {"X-Operator-Token": control.operator_token}
        assert (await client.get("/api/state")).status == 403
        assert (await client.head("/api/state")).status == 403
        assert (await client.post("/api/arm")).status == 403
        assert (await client.get("/api/state", headers=operator)).status == 200
        assert (await client.get(f"/api/incidents/{case}", headers=operator)).status == 200
        assert (await client.get("/api/preview", headers=operator)).status == 404
        for path in ("/api/state", f"/api/incidents/{case}", "/api/preview"):
            denied = await client.get(path, headers=operator)
            assert denied.status == 429 and 1 <= int(denied.headers["Retry-After"]) <= 60
        snapshot = Mock(wraps=store.snapshot)
        monkeypatch.setattr(store, "snapshot", snapshot)
        probe = await client.head("/api/state", headers=operator)
        assert probe.status == 204 and await probe.read() == b""
        snapshot.assert_not_called()
        assert (await client.post("/api/stop", headers=operator)).status == 200
        assert (await client.post("/api/stop", headers=operator)).status == 200
        assert (await client.post("/api/stop", headers=operator)).status == 429
        assert (await client.post("/api/arm", headers=operator)).status == 200
        arm_denied = await client.post("/api/arm", headers=operator)
        assert arm_denied.status == 429 and int(arm_denied.headers["Retry-After"]) > 0
        with closing(sqlite3.connect(store.path)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            pending = await client.post("/api/stop", headers=operator)
            assert pending.status == 202 and (await pending.json())["stop_pending"]
            assert (await client.post("/api/stop", headers=operator)).status == 202
            writer.rollback()
        saved = await client.post("/api/stop", headers=operator)
        result = await saved.json()
        assert saved.status == 200 and result["operator_stopped"] and not result["stop_pending"]
        assert result["receipt_count"] == 1 and store.detail(case)["receipt"] == receipt
        snapshot.reset_mock()
        repeated = await client.post("/api/stop", headers=operator)
        assert repeated.status == 429
        snapshot.assert_not_called()


async def test_recovered_stop_replay_limit_checks_auth_and_expires_without_a_db_read(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "STOP_REPLAYS_PER_MINUTE", 1)
    clock = Mock(wraps=time)
    clock.monotonic.return_value = 100.0
    monkeypatch.setattr(service, "time", clock)
    (tmp_path / "campus.sqlite.stop-pending").touch()
    app = service.build_app(tmp_path / "campus.sqlite", "rules", 8765)
    control = app[service.CONTROL]
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        control.base_url = str(client.make_url("/")).rstrip("/")
        operator = {"X-Operator-Token": control.operator_token}
        snapshot = Mock(wraps=control.store.snapshot)
        monkeypatch.setattr(control.store, "snapshot", snapshot)
        assert (await client.post("/api/stop")).status == 403
        first = await client.post("/api/stop", headers=operator)
        assert first.status == 200 and (await first.json())["operator_stopped"]
        assert (await client.post("/api/stop")).status == 403
        replay = await client.post("/api/stop", headers=operator)
        assert replay.status == 200 and await replay.read() == await first.read()
        clock.monotonic.return_value = 145.25
        limited = await client.post("/api/stop", headers=operator)
        assert limited.status == 429 and limited.headers["Retry-After"] == "15"
        assert (await client.post("/api/stop")).status == 403
        clock.monotonic.return_value = 160.0
        replay = await client.post("/api/stop", headers=operator)
        assert replay.status == 200 and await replay.read() == await first.read()
        snapshot.assert_not_called()


async def test_concurrent_stops_share_one_receipt_until_rearm(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "STOP_REPLAYS_PER_MINUTE", 1)
    app = service.build_app(tmp_path / "campus.sqlite", "rules", 8765)
    control = app[service.CONTROL]
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        control.base_url = str(client.make_url("/")).rstrip("/")
        operator = {"X-Operator-Token": control.operator_token}
        initial = await client.post("/api/stop", headers=operator)
        stopped_epoch = (await initial.json())["epoch"]
        assert (await client.post("/api/stop", headers=operator)).status == 200
        assert (await client.post("/api/stop", headers=operator)).status == 429
        assert (await client.post("/api/arm", headers=operator)).status == 200

        # Hold the real cleanup until every caller has joined the same in-flight Stop.
        all_joined = asyncio.Event()
        calls = 0
        finish, stop_receipt = control._finish_stop, control.stop_receipt

        async def wait_for_callers(tasks):
            await asyncio.wait_for(all_joined.wait(), 3)
            await finish(tasks)

        async def record_arrival(*, operator_request=False):
            nonlocal calls
            calls += 1
            if calls == 3:
                all_joined.set()
            return await stop_receipt(operator_request=operator_request)

        monkeypatch.setattr(control, "_finish_stop", wait_for_callers)
        monkeypatch.setattr(control, "stop_receipt", record_arrival)
        snapshot = Mock(wraps=control.store.snapshot)
        monkeypatch.setattr(control.store, "snapshot", snapshot)
        replies = await asyncio.gather(*(client.post("/api/stop", headers=operator) for _ in range(3)))
        bodies = [await reply.read() for reply in replies]
        assert all(reply.status == 200 for reply in replies) and len(set(bodies)) == 1
        snapshot.assert_called_once_with()
        next_result = await replies[0].json()
        assert next_result["epoch"] > stopped_epoch
        assert next_result["operator_stopped"] and not next_result["armed"]
        assert (await client.post("/api/stop", headers=operator)).status == 429


@pytest.mark.parametrize("failure", [sqlite3.OperationalError, ValueError, None],
                         ids=["storage", "invalid-snapshot", "unserializable-snapshot"])
async def test_durable_stop_survives_unreadable_monitor_and_shutdown(tmp_path, monkeypatch, caplog, failure):
    app = service.build_app(tmp_path / "campus.sqlite", "rules", 8765)
    control = app[service.CONTROL]
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        control.base_url = str(client.make_url("/")).rstrip("/")
        operator = {"X-Operator-Token": control.operator_token}
        with monkeypatch.context() as unreadable:
            if failure is None:
                bad_snapshot = Mock(return_value={**control.store.snapshot(), "logs": [object()]})
            else:
                bad_snapshot = Mock(side_effect=failure("private diagnostic from monitor"))
            unreadable.setattr(control.store, "snapshot", bad_snapshot)
            first = await client.post("/api/stop", headers=operator)
            saved = await first.json()
            bad_snapshot.assert_called_once_with()
        assert first.status == 200 and saved["operator_stopped"] and not saved["armed"] and not saved["stop_pending"]
        assert saved["receipt_count"] is None and saved["stop_cleanup_ms"] is not None
        assert "private diagnostic" not in await first.text() and "private diagnostic" not in caplog.text
        repeated = await client.post("/api/stop", headers=operator)
        assert repeated.status == 200 and await repeated.read() == await first.read()
        fresh = await (await client.get("/api/state", headers=operator)).json()
        assert fresh["operator_stopped"] and fresh["receipt_count"] == 0
        assert sum(row["step"] == "operator.cleanup" for row in fresh["logs"]) == 1


async def test_bad_monitor_cannot_confirm_a_pending_stop(tmp_path, monkeypatch):
    control = service.Control(tmp_path / "campus.sqlite", "rules", 8765)
    with closing(sqlite3.connect(control.store.path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        with monkeypatch.context() as unreadable:
            unreadable.setattr(control.store, "snapshot", Mock(side_effect=ValueError("invalid monitor data")))
            pending = await control.halt()
        assert pending["stop_pending"] and not pending["armed"] and pending["stop_write_ms"] is None
        assert pending["operator_stopped"] is None and "Retry Stop" in pending["stop_error"]
        writer.rollback()
    retried = await control.halt()
    assert retried["operator_stopped"] and not retried["stop_pending"] and retried["receipt_count"] == 0
