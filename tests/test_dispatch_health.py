import asyncio
from contextlib import asynccontextmanager
import sqlite3

import pytest
from aiohttp.test_utils import TestClient, TestServer
from playwright.async_api import async_playwright, expect

from rescue.service import CONTROL, build_app


@asynccontextmanager
async def operator_service(database, port):
    app = build_app(database, "rules", port)
    control = app[CONTROL]
    headers = {"X-Operator-Token": control.operator_token, "Origin": control.base_url}
    async with TestClient(TestServer(app, host="127.0.0.1", port=port), headers=headers) as client:
        assert (await client.get("/api/state")).status == 200
        yield control, client


def interrupt_next_claim(monkeypatch, store, *, after_commit=False):
    claim = store.claim

    def fail_once():
        monkeypatch.setattr(store, "claim", claim)
        if after_commit:
            assert claim() is not None
        error = sqlite3.OperationalError("simulated storage interruption")
        error.sqlite_errorcode = sqlite3.SQLITE_IOERR
        raise error

    monkeypatch.setattr(store, "claim", fail_once)


async def test_dispatch_fault_shown_in_console_blocks_work_but_allows_stop(tmp_path, unused_tcp_port, monkeypatch):
    async with operator_service(tmp_path / "bookings.sqlite", unused_tcp_port) as (control, client):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                await page.goto(f"{control.base_url}/open/{control.operator_token}")
                status = page.locator("#system-status")
                await expect(status).to_have_text("Agent armed")
                interrupt_next_claim(monkeypatch, control.store)
                await page.get_by_role("button", name="Publish closure notice").click()
                await expect(status).to_have_text("Dispatcher unavailable")
                state = await (await client.get("/api/state")).json()
                assert state["dispatch_error"] and not state["armed"]
                assert state["incidents"][0]["status"] == "queued"
                assert control.worker_token is None
                await expect(page.locator("#stop-evidence")).to_contain_text("restart Room Rescue")
                with monkeypatch.context() as unreadable:
                    def fail_read():
                        raise sqlite3.OperationalError("simulated read interruption")

                    unreadable.setattr(control.store, "snapshot", fail_read)
                    response = await client.get("/api/state")
                    assert response.status == 200
                    degraded = await response.json()
                    assert degraded["dispatch_error"] and degraded["receipt_count"] is None
                await expect(page.get_by_role("button", name="Publish closure notice")).to_be_disabled()
                for path in ["/api/incidents", "/api/arm"]:
                    assert (await client.post(path, json={})).status == 503
                async with page.expect_response(lambda response: response.url.endswith("/api/stop")) as stopped:
                    await page.get_by_role("button", name="Stop agent").click()
                assert (await stopped.value).status == 200
                state = await (await client.get("/api/state")).json()
                assert state["receipt_count"] == 0 and state["incidents"][0]["status"] == "stopped"
                assert not control.store.snapshot()["armed"]
            finally:
                await browser.close()


@pytest.mark.parametrize("after_commit", [False, True], ids=["before-claim", "after-claim"])
async def test_restart_after_dispatch_failure_saves_one_receipt(tmp_path, unused_tcp_port_factory, monkeypatch, after_commit):
    database = tmp_path / "bookings.sqlite"
    async with operator_service(database, unused_tcp_port_factory()) as (control, client):
        interrupt_next_claim(monkeypatch, control.store, after_commit=after_commit)
        response = await client.post("/api/incidents", json={"scenario": "lift"})
        assert response.status == 201
        incident_id = (await response.json())["id"]
        detail = control.store.detail(incident_id)
        assert detail["status"] == ("running" if after_commit else "queued")
        assert detail["receipt"] is None
        state = await (await client.get("/api/state")).json()
        assert state["dispatch_error"] and not state["armed"]

    async with operator_service(database, unused_tcp_port_factory()) as (control, client):
        async with asyncio.timeout(30):
            while control.store.detail(incident_id)["status"] in {"queued", "running"}:
                await asyncio.sleep(.05)
        detail = control.store.detail(incident_id)
        assert detail["status"] == "confirmed" and detail["receipt"]["room_id"] == "CDR"
        steps = [entry["step"] for entry in detail["logs"]]
        assert ("worker.recovered" in steps) == after_commit
        assert steps.count("booking.committed") == 1 and "verify" in steps
        state = await (await client.get("/api/state")).json()
        assert state["receipt_count"] == 1 and state["armed"] and not state["dispatch_error"]
