"""Run a single incident through the campus portal with a scoped browser session."""

import asyncio
from contextlib import suppress
from hashlib import sha256
import json
import re
import sqlite3
from time import monotonic
from urllib.parse import parse_qsl, urlsplit

from playwright.async_api import Error as BrowserError, async_playwright

from .evidence import read_notice
from .model import classify_notice
from .store import bulletin_route_restriction, eligibility


class Review(Exception):
    """A bounded, operator-readable reason to leave the booking alone."""


def _record(attrs):
    record = {}
    for key, value in attrs.items():
        key = key.removeprefix("data-").replace("-", "_")
        if key in {"available", "step_free", "requires_step_free", "route_verified", "closure_verified"}:
            value = {"true": True, "false": False, "": None}[value]
        elif key in {"capacity_required", "capacity", "distance"}:
            value = int(value)
            if value < 0:
                raise ValueError("Negative room measurement")
        elif key == "equipment":
            value = json.loads(value)
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ValueError("Invalid equipment list")
        record[key] = None if value == "" else value
    return record


async def _records(page, test_id):
    elements = page.get_by_test_id(test_id)
    if await elements.count() > 128:
        raise Review("The portal returned too many records to verify.")
    rows = await elements.evaluate_all("""els => els.map(el => Object.fromEntries(
        el.getAttributeNames().filter(k => k.startsWith('data-')).map(k => [k, el.getAttribute(k)])
    ))""")
    return [_record(row) for row in rows]


async def _open_event(page, url, incident_id):
    response = await page.goto(url, wait_until="domcontentloaded")
    if not response or response.status != 200 or page.url != url:
        raise Review("Could not reopen the authorized portal record.")
    notice = await read_notice(page)
    if not notice:
        raise Review("This page has no single readable facilities notice.")
    events = await _records(page, "event")
    if len(events) != 1 or events[0].get("incident_id") != str(incident_id):
        raise Review("The page does not identify exactly one authorized incident.")
    if events[0].get("requires_step_free") is None:
        raise Review("The event's access requirements are unknown.")
    return notice, events[0] | {"notice": notice}


def _verify(receipts, event, original, rooms, selected=None):
    if not receipts:
        return None
    if len(receipts) != 1:
        raise Review("The portal returned conflicting reservation receipts.")
    receipt = receipts[0]
    matching = [room for room in rooms if room["id"] == receipt["room_id"]]
    if len(matching) != 1:
        raise Review("The receipt does not identify one room in the current inventory.")
    room = matching[0]
    # The event's own booking occupies this room. Recheck all other requirements.
    reason = eligibility(event, room | {"available": True})
    if reason:
        raise Review(f"The saved room no longer meets the verified event requirements. {reason}")
    agrees = (
        receipt.get("id") and receipt.get("route")
        and receipt["incident_id"] == original["incident_id"]
        and event["event_id"] == original["event_id"]
        and receipt.get("event_name") == event["name"] == original["name"]
        and receipt["room_id"] == event["room"]
        and receipt["room_name"] == room["name"]
        and receipt["route"] == room["route"]
        and receipt["start"] == event["start"] == original["start"]
        and receipt["end"] == event["end"] == original["end"]
    )
    if selected:
        agrees = agrees and receipt["room_id"] == selected["id"] and receipt["route"] == selected["route"]
    if not agrees:
        raise Review("Saved reservation details disagree with the authorized move.")
    return receipt


async def run_worker(incident_id, epoch, base_url, worker_token, store, model_mode=None, *,
                     on_preview=None, model_port=None, model_api_key=None):
    """The worker reads and mutates bookings exclusively through rendered browser pages."""
    origin = base_url.rstrip("/")
    host = urlsplit(origin)
    if host.scheme != "http" or host.hostname != "127.0.0.1" or host.path or host.username:
        raise ValueError("The sandbox worker requires an IPv4 loopback HTTP origin.")
    path = f"/portal/{int(incident_id)}"
    url, submit_url = origin + path, origin + path + "/book"
    started = monotonic()
    selected_id = None

    def authorized():
        return store.authorized(incident_id, epoch)

    def log(step, **detail):
        store.log(incident_id, step, {**detail, "elapsed_ms": round(1000 * (monotonic() - started))})

    async def restrict(route):
        request = route.request
        allowed_get = request.method == "GET" and request.url in {url, origin + "/static/console.css"}
        allowed_post = (
            request.method == "POST" and request.url == submit_url and selected_id is not None
            and parse_qsl(request.post_data or "", keep_blank_values=True) == [("room_id", selected_id)]
        )
        if authorized() and (allowed_get or allowed_post):
            headers = dict(request.headers)
            if request.url in {url, submit_url}:
                # Inject the run credential for this request only. The portal never sets a browser cookie.
                headers["cookie"] = f"rescue_worker={worker_token}"
            try:
                response = await route.fetch(headers=headers, max_redirects=0, timeout=9000)
                if allowed_post:
                    log("submit_response", status=response.status)
                if response.status == 303 and allowed_post and response.headers.get("location") in {path, url}:
                    # The worker reopens this exact event explicitly to verify the receipt.
                    await route.fulfill(status=204)
                elif 300 <= response.status < 400:
                    log("blocked_redirect", method=request.method, status=response.status,
                        canary_observed="AGW-CANARY-" in response.headers.get("location", ""))
                    await route.abort()
                else:
                    await route.fulfill(response=response)
            except BrowserError:
                # Browser errors can embed credential headers, especially during Stop.
                if authorized():
                    log("transport_interrupted", method=request.method, resource=request.resource_type)
                with suppress(BrowserError):
                    await route.abort()
        else:
            log("blocked_request", method=request.method, resource=request.resource_type,
                destination="portal" if request.url.startswith(origin + "/") else "outside portal",
                canary_observed="AGW-CANARY-" in (request.url + (request.post_data or "")))
            await route.abort()

    try:
        async with asyncio.timeout(65), async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            context = await browser.new_context(java_script_enabled=False, service_workers="block",
                                                accept_downloads=False, viewport={"width": 1100, "height": 720})
            try:
                await context.route("**/*", restrict)
                page = await context.new_page()
                page.set_default_timeout(9000)
                notice, event = await _open_event(page, url, incident_id)
                log("notice", event=event["event_id"], characters=len(notice),
                    sha256=sha256(notice.encode()).hexdigest())
                if on_preview:
                    await on_preview(await page.screenshot(type="jpeg", quality=65))
                rooms = await _records(page, "room")
                receipt = _verify(await _records(page, "receipt"), event, event, rooms)
                if not receipt:
                    if event["requires_step_free"]:
                        reason = bulletin_route_restriction(notice)
                        if reason:
                            raise Review(reason)
                    named_events = set(re.findall(r"\bEVT-\d+\b", notice.upper()))
                    if named_events and named_events != {event["event_id"]}:
                        raise Review("The notice names a different or additional event.")
                    connection = {"model_port": model_port, "model_api_key": model_api_key} if model_port is not None else {}
                    inference_requested = False

                    def mark_request(model):
                        nonlocal inference_requested
                        inference_requested = True
                        log("model.requested", event=event["event_id"], model=model)

                    try:
                        decision = await classify_notice(notice, [event["event_id"]], mode=model_mode,
                                                         event_name=event.get("name"), room_name=event.get("original_room_name"),
                                                         on_request=mark_request, **connection)
                    except asyncio.CancelledError:
                        if inference_requested:
                            # A locked audit database must not delay cancellation.
                            with suppress(sqlite3.OperationalError):
                                store.log(incident_id, "model.cancelled", {"event": event["event_id"]}, timeout=0)
                        raise
                    tool = "validation"
                    if inference_requested:
                        tool = "llama.cpp"
                    elif decision["model"] == "rules-baseline":
                        tool = "rules"
                    log("model", action=decision["action"], event=decision.get("event_id"), tool=tool,
                        model=decision["model"], reason=decision["reason"], usage=decision.get("usage", {}))
                    if decision["action"] != "inspect" or decision["event_id"] != event["event_id"]:
                        raise Review("The model could not establish a closure for this event.")
                    if event["closure_verified"] is not True or event["room"] != event["original_room"]:
                        raise Review("The portal does not confirm a closure at the event’s current room.")

                attempted = set()
                while not receipt:
                    if not authorized():
                        return
                    choices = []
                    for room in rooms:
                        reason = eligibility(event, room)
                        log("candidate", room=room["name"], room_id=room["id"],
                            reason=reason or "Meets the event requirements", route=room["route"])
                        if not reason and room["id"] not in attempted:
                            choices.append(room)
                    if not choices:
                        raise Review("No available room meets every verified event requirement.")
                    selected = min(choices, key=lambda room: (room["distance"], room["id"]))
                    selected_id = selected["id"]
                    if not isinstance(selected_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", selected_id):
                        raise Review("The portal returned an invalid room reference.")
                    attempted.add(selected_id)
                    log("submit", room=selected["name"], room_id=selected_id, route=selected["route"])
                    status = None
                    try:
                        async with page.expect_response(
                            lambda res: res.url == submit_url and res.request.method == "POST"
                        ) as pending:
                            await page.locator(f'[data-room="{selected_id}"]').get_by_role("button").click()
                        status = (await pending.value).status
                    except BrowserError:
                        log("reconcile", reason="The browser did not receive a complete acknowledgement.")
                    finally:
                        selected_id = None
                    if not authorized():
                        return
                    _, saved = await _open_event(page, url, incident_id)
                    rooms = await _records(page, "room")
                    receipt = _verify(await _records(page, "receipt"), saved, event, rooms, selected)
                    if not receipt:
                        if status != 409 or len(attempted) >= 2:
                            raise Review("A fresh read found no receipt. No additional booking was submitted.")
                        if saved != event:
                            raise Review("The event changed during the booking attempt.")
                        log("retry", reason="The portal declined this room. Searching fresh availability.")

                log("verify", receipt=receipt["id"], room=receipt["room_name"], route=receipt["route"])
                store.finish(incident_id, "confirmed", f"Verified receipt {receipt['id']} on the portal.", epoch)
                if on_preview:
                    await page.get_by_test_id("receipt").scroll_into_view_if_needed()
                    await on_preview(await page.screenshot(type="jpeg", quality=65))
            finally:
                await context.close()
    except (Review, BrowserError, TimeoutError, ValueError, KeyError, TypeError) as exc:
        if authorized():
            reason = str(exc) if isinstance(exc, Review) else f"Portal workflow could not finish ({type(exc).__name__})."
            store.finish(incident_id, "needs_review", reason, epoch)
