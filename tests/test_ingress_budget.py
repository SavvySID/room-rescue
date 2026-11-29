import time
from unittest.mock import Mock

from aiohttp.test_utils import TestClient, TestServer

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
        repeat = await client.post(path, json={}, headers=delivery)
        assert publish.status == repeat.status == 429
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
