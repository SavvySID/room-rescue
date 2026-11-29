import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from playwright.async_api import async_playwright, expect
import pytest

from rescue.service import CONTROL, book, local_only
from tools.deliver_example import parse_operator_link
from tools.local_run import LocalRun


async def test_operator_can_open_the_guide_and_return_to_the_same_session(tmp_path):
    with LocalRun(tmp_path) as service:
        service.api("/api/stop", {})
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page(viewport={"width": 320, "height": 800})
                launch = page.get_by_role("banner").get_by_role("link", name=re.compile("^Start AI agent$", re.I))
                home = page.get_by_role("banner").get_by_role("link", name="Room Rescue home", exact=True)
                await page.goto(service.url + "/about/")
                await expect(launch).to_be_in_viewport(ratio=1)
                await expect(launch).to_have_attribute("href", "/#sign-in")
                await launch.click()
                await expect(page.locator("#system-status")).to_have_text("Operator sign-in required")
                sign_in = page.get_by_role("banner").get_by_role("button", name=re.compile("^Operator sign in$", re.I))
                dialog = page.get_by_role("dialog", name=re.compile("sign in", re.I))
                field = dialog.get_by_label("Private operator link", exact=True)
                await expect(field).to_be_focused()
                await expect(field).to_have_attribute("type", "password")
                await expect(field).to_be_in_viewport(ratio=1)
                await page.keyboard.press("Escape")
                await expect(dialog).to_be_hidden()
                await home.click()
                assert page.url == service.url + "/about/"
                await page.goto(service.url + "/")
                await expect(sign_in).to_be_in_viewport(ratio=1)
                await expect(dialog).to_be_hidden()
                await sign_in.click()
                await dialog.get_by_role("link", name="How to sign in", exact=True).click()
                assert page.url == service.url + "/about/#operator-access"
                await expect(page.locator("#operator-access h2")).to_be_in_viewport()
                assert service.token not in await page.content()
                await launch.click()
                await expect(field).to_be_focused()
                await field.fill(service.login_url)
                await field.press("Enter")
                await expect(page.locator("#system-status")).to_have_text("Agent stopped")
                await expect(dialog).to_be_hidden()
                assert page.url == service.url + "/"
                await page.get_by_role("link", name="FAQs", exact=True).click()
                assert page.url == service.url + "/about/#faq"
                question = page.locator("#faq summary").first
                await question.focus()
                await page.keyboard.press("Enter")
                await expect(question.locator("..")).to_have_attribute("open", "")
                media = await page.request.get(service.url + "/about/assets/room-rescue.mp4",
                                               headers={"Range": "bytes=0-15"})
                assert media.status == 206 and len(await media.body()) == 16
                await launch.click()
                await expect(page.locator("#system-status")).to_have_text("Agent stopped")
                await expect(dialog).to_be_hidden()
                state = service.api("/api/state")
                assert state["operator_stopped"] and state["incidents"] == []
            finally:
                await browser.close()


async def test_new_and_legacy_operator_links_open_the_same_secret_free_dashboard(tmp_path):
    with LocalRun(tmp_path) as service:
        assert urlsplit(service.login_url).fragment == f"operator={service.token}"
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                for url in (service.login_url, f"{service.url}/open/{service.token}"):
                    assert parse_operator_link(url) == (service.url, service.token)
                    page = await browser.new_page()
                    response = await page.goto(url)
                    assert response.status == 200
                    assert service.token not in await response.text()
                    await expect(page.locator("#system-status")).to_have_text("Agent armed")
                    assert page.url == service.url + "/"
                    await page.reload()
                    await expect(page.locator("#system-status")).to_have_text("Agent armed")
                    await page.close()
            finally:
                await browser.close()


async def test_booking_requires_the_portal_origin_with_a_valid_run_credential():
    app = web.Application()
    app[CONTROL] = SimpleNamespace(base_url="http://127.0.0.1:8765", incident=1, worker_token="test-worker")
    req = make_mocked_request("POST", "/portal/1/book", app=app, match_info={"id": "1"},
                              headers={"Cookie": "rescue_worker=test-worker"})
    with pytest.raises(web.HTTPForbidden):
        await book(req)


@pytest.mark.parametrize("peer", [None, ("192.0.2.1", 12345)])
async def test_loopback_middleware_requires_a_known_loopback_peer(peer):
    app = web.Application()
    app[CONTROL] = SimpleNamespace(base_url="http://127.0.0.1:8765")
    transport = Mock()
    transport.get_extra_info.side_effect = lambda key: peer if key == "peername" else None
    req = make_mocked_request("GET", "/", app=app, transport=transport,
                              headers={"Host": "127.0.0.1:8765"})
    handler = AsyncMock()
    with pytest.raises(web.HTTPForbidden):
        await local_only(req, handler)
    handler.assert_not_awaited()
