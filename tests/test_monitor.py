"""Exercise the operator's live view through its normal browser controls."""
import asyncio
from contextlib import closing
import sqlite3

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect
import pytest

from tools.local_run import LocalRun


@pytest.mark.parametrize(("failure", "connection"), [(429, "Monitoring paused"), (503, "Connection lost")])
async def test_new_operator_can_stop_when_monitor_reads_fail(tmp_path, failure, connection):
    with LocalRun(tmp_path) as service:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                reads = []

                async def limit_first_read(route):
                    if route.request.method == "GET":
                        reads.append(asyncio.get_running_loop().time())
                        if len(reads) == 1:
                            await route.fulfill(status=failure, headers={"Retry-After": "3"})
                            return
                    await route.continue_()

                await page.route("**/api/state", limit_first_read)
                await page.goto(service.login_url)
                await expect(page.locator("#connection")).to_have_text(connection)
                await expect(page.get_by_role("button", name="Publish closure notice")).to_be_disabled()
                await page.get_by_role("button", name="Stop agent").click()
                await expect(page.locator("#system-status")).to_have_text("Agent stopped")
                await expect(page.locator("#stop-evidence")).to_contain_text("Stop engaged")
                assert len(reads) == 1 and service.api("/api/state")["operator_stopped"]
                await expect(page.locator("#connection")).to_have_text("Connected", timeout=8000)
                assert reads[1] - reads[0] >= 2.9
            finally:
                await browser.close()


async def test_stop_during_inference_and_case_usage(tmp_path, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()

    async def model(request):
        payload = await request.json()
        assert "EVT-" in payload["messages"][-1]["content"]
        assert ", Design Workshop, Orchid Hall\n" in payload["messages"][-1]["content"]
        assert payload["logprobs"] is True
        if not entered.is_set():
            entered.set()
            await release.wait()
        return web.json_response({
            "choices": [{"finish_reason": "stop", "message": {"content": "Yes"},
                         "logprobs": {"content": [{"token": "Yes", "bytes": [89, 101, 115], "logprob": -0.01}]}}],
            "usage": {"prompt_tokens": 17, "completion_tokens": 6},
        })

    backend = web.Application()
    backend.router.add_post("/v1/chat/completions", model)
    async with TestServer(backend, host="127.0.0.1") as model_server:
        monkeypatch.setenv("ROOM_RESCUE_MODEL_PORT", str(model_server.port))
        with LocalRun(tmp_path, model="local") as service:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                page = await browser.new_page()
                try:
                    await page.goto(service.login_url)
                    await page.get_by_role("button", name="Publish closure notice").click()
                    await asyncio.wait_for(entered.wait(), timeout=15)
                    await expect(page.locator("#incident-reason")).to_have_text("Waiting for local model")
                    await expect(page.locator("#case-usage")).to_have_text("Case API cost $0.00 · 0 tokens reported")
                    await page.get_by_role("button", name="Stop agent").click()
                    await expect(page.locator("#audit-list")).to_contain_text("Inference request cancelled")
                    cancelled = service.api("/api/incidents/1")
                    steps = [entry["step"] for entry in cancelled["logs"]]
                    assert steps.index("model.requested") < steps.index("model.cancelled")
                    assert "model" not in steps and cancelled["receipt"] is None

                    release.set()
                    await page.get_by_role("button", name="Re-arm agent").click()
                    await page.get_by_role("button", name="Publish closure notice").click()
                    await expect(page.locator("#case-usage")).to_have_text("Case API cost $0.00 · 23 tokens reported")
                    await expect(page.locator("#receipt-value")).to_have_text("RR-00002")
                finally:
                    release.set()
                    await browser.close()


async def test_locked_stop_shows_retry_then_durable_disarm(tmp_path):
    with LocalRun(tmp_path) as service:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                await page.goto(service.login_url)
                await expect(page.locator("#system-status")).to_have_text("Agent armed")
                with closing(sqlite3.connect(service.database)) as lock:
                    lock.execute("BEGIN IMMEDIATE")
                    await page.get_by_role("button", name="Stop agent").click()
                    await expect(page.locator("#system-status")).to_have_text("Stop pending")
                    await expect(page.locator("#stop-evidence")).to_contain_text("Retry Stop")
                    await expect(page.get_by_role("button", name="Re-arm agent")).to_be_hidden()
                    await expect(page.get_by_role("button", name="Publish closure notice")).to_be_disabled()
                    await page.route("**/api/state", lambda route: route.fulfill(
                        status=429, headers={"Retry-After": "1"}))
                    await expect(page.locator("#connection")).to_have_text("Monitoring paused")
                    await expect(page.locator("#system-status")).to_have_text("Stop pending (last known)")
                    await expect(page.locator("#stop-evidence")).to_contain_text("Retry Stop")
                    await expect(page.get_by_role("button", name="Retry Stop")).to_be_enabled()
                    await page.unroute("**/api/state")
                await page.get_by_role("button", name="Retry Stop").click()
                await expect(page.locator("#system-status")).to_have_text("Agent stopped")
                await expect(page.get_by_role("button", name="Re-arm agent")).to_be_enabled()
            finally:
                await browser.close()


async def test_console_identifies_unverified_prior_stop_after_restart(tmp_path):
    (tmp_path / "bookings.sqlite.stop-pending").touch()
    with LocalRun(tmp_path) as service:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                await page.goto(service.login_url)
                await expect(page.locator("#system-status")).to_have_text("Agent stopped")
                await expect(page.locator("#stop-evidence")).to_have_text(
                    "Recovered Stop after restart. Original Stop timing and prior inference process exit are unverified."
                )
            finally:
                await browser.close()
