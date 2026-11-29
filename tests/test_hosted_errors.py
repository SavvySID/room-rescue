from contextlib import closing
import secrets
import sqlite3

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer

from rescue.hosted import build_hosted_app
from rescue.service import CONTROL
from tools.build_site import build_site


@pytest.fixture
async def desk(tmp_path, unused_tcp_port):
    site = tmp_path / "site"
    build_site(site)
    app = build_hosted_app("https://desk.example.test", secrets.token_urlsafe(32), tmp_path / "db.sqlite",
                           unused_tcp_port, "rules", None, site)
    async with TestClient(TestServer(app), headers={"Host": "desk.example.test"}) as client:
        yield client, app[CONTROL]


@pytest.mark.parametrize("failure", [RuntimeError, web.HTTPInternalServerError, web.HTTPServiceUnavailable])
async def test_unexpected_hosted_failures_have_safe_operator_guidance(desk, monkeypatch, caplog, failure):
    client, control = desk
    auth = {"X-Operator-Token": control.operator_token}
    diagnostic = "private storage error " + secrets.token_hex(12)

    def fail(*args, **kwargs):
        if issubclass(failure, web.HTTPException):
            raise failure(text=diagnostic)
        raise failure(diagnostic)

    monkeypatch.setattr(control.store, "snapshot", fail)
    assert (await client.get("/api/state")).status == 403
    for method, path, guidance in [("GET", "/api/state", "Refresh"),
                                   ("POST", "/api/arm", "Check its status"),
                                   ("POST", "/api/stop", "Retry Stop")]:
        with monkeypatch.context() as interrupted:
            if path == "/api/stop":
                interrupted.setattr(control.store, "stop", fail)
            response = await client.request(method, path, headers=auth)
        assert response.status == getattr(failure, "status_code", 500)
        text = await response.text()
        assert guidance in text and diagnostic not in text and failure.__name__ not in text
    retried = await client.post("/api/stop", headers=auth)
    saved = await retried.json()
    assert retried.status == 200 and saved["operator_stopped"] and not saved["stop_pending"]
    assert saved["receipt_count"] is None
    assert f"Hosted request failed on /api/state ({failure.__name__})" in caplog.text
    assert diagnostic not in caplog.text and control.operator_token not in caplog.text


async def test_hosted_stop_preserves_its_pending_status_and_retry(desk):
    client, control = desk
    auth = {"X-Operator-Token": control.operator_token}
    with closing(sqlite3.connect(control.store.path)) as holder:
        holder.execute("BEGIN IMMEDIATE")
        busy = await client.post("/api/events", json={}, headers=auth)
        assert busy.status == 503 and "Retry the request" in await busy.text()
        response = await client.post("/api/stop", headers=auth)
        result = await response.json()
        assert response.status == 202 and result["stop_pending"] and not result["armed"]
        assert "Retry Stop" in result["stop_error"]
        conflict = await client.post("/api/arm", headers=auth)
        assert conflict.status == 409 and "Retry Stop" in await conflict.text()
    retried = await client.post("/api/stop", headers=auth)
    assert retried.status == 200 and not (await retried.json())["stop_pending"]


async def test_preview_coordinates_do_not_authorize_a_private_frame(desk):
    client, control = desk
    auth = {"X-Operator-Token": control.operator_token}
    assert (await (await client.get("/api/state", headers=auth)).json())["preview_nonce"] is None
    control.incident = 7
    await control.accept_preview(b"private frame")
    path = "/api/preview?v=1&incident=7"
    state = await (await client.get("/api/state", headers=auth)).json()
    nonce = state["preview_nonce"]
    frame_auth = {**auth, "X-Preview-Nonce": nonce}
    denied = await client.get(path, headers={"X-Preview-Nonce": nonce})
    assert denied.status == 403 and b"private frame" not in await denied.read()
    async with ClientSession(headers={"Host": "desk.example.test", **auth}) as second_tab:
        async with second_tab.get(client.make_url("/api/state")) as state_reply:
            assert (await state_reply.json())["preview_nonce"] == nonce
        async with second_tab.get(client.make_url(path), headers={"X-Preview-Nonce": nonce}) as same_frame:
            assert same_frame.status == 200 and await same_frame.read() == b"private frame"
    for url, headers in ((path, auth), (path, {**auth, "X-Preview-Nonce": "unissued"}),
                         ("/api/preview", frame_auth), ("/api/preview?v=0&incident=7", frame_auth),
                         ("/api/preview?v=1&incident=8", frame_auth), (path + "&v=2", frame_auth)):
        refused = await client.get(url, headers=headers)
        assert refused.status == 409 and await refused.read() == b""
    frame = await client.get(path, headers=frame_auth)
    assert frame.status == 200 and await frame.read() == b"private frame"
    assert frame.headers["Cache-Control"] == "no-store" and "Set-Cookie" not in frame.headers
    await control.accept_preview(b"second private frame")
    new_path = "/api/preview?v=2&incident=7"
    stale = await client.get(new_path, headers=frame_auth)
    assert stale.status == 409 and await stale.read() == b""
    new_state = await (await client.get("/api/state", headers=auth)).json()
    assert new_state["preview_seq"] == 2 and new_state["preview_nonce"] != nonce
    current = await client.get(new_path, headers={**auth, "X-Preview-Nonce": new_state["preview_nonce"]})
    assert current.status == 200 and await current.read() == b"second private frame"
