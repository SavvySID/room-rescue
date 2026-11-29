import re
from urllib.parse import urlsplit

import pytest
from playwright.async_api import async_playwright, expect

from rescue.store import Store
from tools.local_run import LocalRun


@pytest.fixture
async def console(tmp_path):
    with LocalRun(tmp_path) as service:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                yield service, await browser.new_page()
            finally:
                await browser.close()


async def test_console_reflows_and_shows_only_the_selected_cases_receipt(console):
    service, page = console
    errors, hosts = [], set()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda request: hosts.add(urlsplit(request.url).netloc))
    await page.add_init_script("""document.addEventListener("securitypolicyviolation", event => {
        (window.blockedDirectives ||= []).push(event.violatedDirective);
    })""")
    event_name = "Materials" * 12
    staged = service.api("/api/events", {"scenario": "lift", "event_name": event_name})
    await page.goto(service.login_url)
    await expect(page.locator("#incident-title")).to_have_text(event_name)
    await expect(page.locator("#receipt-value")).not_to_contain_text("RR-")
    await expect(page.locator("#route-value")).not_to_contain_text("East Walk")
    await expect(page.locator("#verification-label")).to_have_text("No saved reservation")

    for width in (1440, 320):
        await page.set_viewport_size({"width": width, "height": 800})
        stop = page.get_by_role("button", name="Stop agent")
        await expect(stop).to_be_in_viewport()
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert await page.locator("#incident-title").evaluate("title => title.scrollWidth <= title.clientWidth")
        await page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
        await expect(stop).to_be_in_viewport()
        await page.evaluate("scrollTo(0, 0)")

    for _ in range(12):
        await page.keyboard.press("Tab")
        if await stop.evaluate("button => button === document.activeElement"):
            break
    await expect(stop).to_be_focused()

    service.deliver(staged, "Facilities confirms Orchid Hall is closed for today's workshop.")
    await expect(page.locator("#incident-status")).to_have_text("Confirmed", timeout=20000)
    saved = service.api(f"/api/incidents/{staged['id']}")["receipt"]
    await expect(page.locator("#receipt-value")).to_have_text(saved["id"])
    await expect(page.locator("#route-value")).to_contain_text(saved["route"])
    await expect(page.locator("#incident-reason")).to_contain_text(saved["room_name"])
    await expect(page.locator("#incident-reason")).to_contain_text(saved["route"])
    await expect(page.locator("#verification-label")).to_have_text("Independently verified")
    await expect(page.locator("#phase-verify")).to_have_attribute("data-state", "done")
    async with page.expect_response(lambda r: urlsplit(r.url).path == "/api/preview" and r.status == 200) as loaded:
        await page.locator("#worker-preview summary").click()
    frame = await loaded.value
    assert frame.headers["content-type"] == "image/jpeg"
    assert re.fullmatch(r"v=\d+&incident=\d+", urlsplit(frame.url).query)
    image = page.locator("#worker-frame")
    await expect(image).to_have_attribute("src", re.compile("^blob:"))
    await expect(image).to_have_js_property("complete", True)
    assert await image.evaluate("img => img.naturalWidth") > 0

    service.api("/api/incidents", {"scenario": "no_route"})
    await expect(page.locator("#incident-status")).to_have_text("Needs review", timeout=20000)
    await expect(page.locator("#receipt-value")).not_to_contain_text(saved["id"])
    await expect(page.locator("#route-value")).not_to_contain_text(saved["route"])
    assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors
    assert hosts - {""} == {urlsplit(service.url).netloc}
    assert not await page.evaluate("window.blockedDirectives || []")


async def test_saved_receipt_does_not_imply_independent_verification(console):
    service, page = console
    store = Store(service.database)
    case = store.create_incident(scenario="lift")
    claimed, epoch = store.claim()
    assert claimed == case
    receipt = store.commit(case, "CDR", epoch)
    await page.goto(service.login_url)
    await expect(page.locator("#receipt-value")).to_have_text(receipt["id"])
    await expect(page.locator("#verification-label")).to_have_text("Saved · verification pending")
    await expect(page.locator("#phase-verify")).not_to_have_attribute("data-state", "done")
    store.finish(case, "needs_review", "Unable to reopen the saved reservation.", epoch)
    await expect(page.locator("#verification-label")).to_have_text("Saved · verification incomplete")
    await expect(page.locator("#receipt-value")).to_have_text(receipt["id"])
    await expect(page.locator("#phase-verify")).not_to_have_attribute("data-state", "done")


async def test_history_focus_survives_a_new_event(console):
    service, page = console
    service.api("/api/events", {"scenario": "lift"})
    await page.goto(service.login_url)
    history = page.locator("#history-list").get_by_role("button")
    await expect(history).to_have_count(1)
    await history.first.focus()
    await history.first.press("Enter")
    await expect(history.first).to_be_focused()
    service.api("/api/events", {"scenario": "normal"})
    await expect(history).to_have_count(2)
    await expect(page.locator('#history-list button[aria-current="true"]')).to_be_focused()
    await expect(page.locator("#case-label")).to_have_text("Selected case")


async def test_monitor_outage_then_expired_session_limits_controls_and_clears_evidence(console):
    service, page = console
    incident = service.api("/api/incidents", {"scenario": "lift"})["id"]
    service.wait_state(lambda s: s["incidents"][0]["status"] == "confirmed")
    receipt = service.api(f"/api/incidents/{incident}")["receipt"]["id"]
    service.api("/api/stop", {})
    await page.goto(service.login_url)
    await expect(page.locator("#receipt-value")).to_have_text(receipt)
    await expect(page.locator("#arm")).to_be_enabled()

    async def outage(route):
        await route.fulfill(status=503, body="Temporarily unavailable")

    await page.route("**/api/state", outage)
    await expect(page.locator("#connection")).to_have_text("Connection lost")
    await expect(page.locator("#system-status")).to_have_text("Agent stopped (last known)")
    await expect(page.locator("#publish")).to_be_disabled()
    assert not await page.locator("#arm").is_visible() or not await page.locator("#arm").is_enabled()
    await expect(page.locator("#stop")).to_be_enabled()
    await expect(page.locator("#stop")).to_be_visible()

    service.stop()
    service.start()
    await page.unroute("**/api/state", outage)
    await expect(page.locator("#system-status")).to_have_text(re.compile("sign.in|sign.ed out|operator link", re.I))
    for control in ("#publish", "#stop", "#arm", "#export"):
        button = page.locator(control)
        assert not await button.is_visible() or not await button.is_enabled()
    await expect(page.locator("body")).not_to_contain_text(receipt)
    await expect(page.locator("#history-list").get_by_role("button")).to_have_count(0)
    assert service.api("/api/state")["receipt_count"] == 1
