"""A successful submit or recovered booking must match the reopened portal records."""
import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from rescue.service import CONTROL, build_app
from rescue.store import Store
from rescue.worker import Review, _verify, run_worker


EVENT = {"incident_id": "1", "event_id": "EVT-0001", "room": "CDR", "original_room": "ORC",
         "name": "Materials Lab",
         "closure_verified": True, "capacity_required": 30, "equipment": ["projector"],
         "requires_step_free": True, "failed_lift": "North Lift", "start": "09:00", "end": "10:00"}
ROOM = {"id": "CDR", "name": "Cedar Studio", "route": "East entrance", "available": False,
        "capacity": 36, "equipment": ["projector"], "step_free": True, "route_verified": True,
        "route_dependency": None}
RECEIPT = {"id": "RR-00001", "incident_id": "1", "room_id": "CDR", "room_name": "Cedar Studio",
           "event_name": "Materials Lab",
           "start": "09:00", "end": "10:00", "route": "East entrance"}


@pytest.mark.parametrize("change", [
    {"route": "An unverified entrance"}, {"end": "11:00"}, {"incident_id": "9"},
    {"room_id": "MPL"}, {"room_name": "Another room"}, {"event_name": "Another lab"},
])
@pytest.mark.parametrize("selected", [ROOM, None])
def test_fresh_and_recovered_receipts_must_match_authorized_move(change, selected):
    with pytest.raises(Review):
        _verify([RECEIPT | change], EVENT, EVENT, [ROOM], selected)


def test_recovery_accepts_own_occupancy_but_checks_route_evidence():
    assert _verify([RECEIPT], EVENT, EVENT, [ROOM]) == RECEIPT
    for rooms in ([], [ROOM, ROOM], [ROOM | {"route_verified": False}],
                  [ROOM | {"route_dependency": "North Lift"}]):
        with pytest.raises(Review):
            _verify([RECEIPT], EVENT, EVENT, rooms)


async def test_worker_declines_unexpected_portal_redirect(tmp_path):
    store = Store(tmp_path / "bookings.sqlite")
    incident = store.create_incident()
    _, epoch = store.claim()
    received = []

    async def moved(request):
        received.append((request.path, bool(request.cookies.get("rescue_worker"))))
        if request.path == f"/portal/{incident}":
            raise web.HTTPFound("/archived-record")
        return web.Response(text="Record moved")

    app = web.Application()
    app.router.add_get("/{path:.*}", moved)
    async with TestServer(app, host="127.0.0.1") as server:
        await run_worker(incident, epoch, str(server.make_url("/")), "test-only", store, "rules")
    assert received == [(f"/portal/{incident}", True)]
    assert store.detail(incident)["status"] == "needs_review"
    assert store.snapshot()["receipt_count"] == 0


async def test_worker_credential_is_attached_only_to_current_portal_requests(tmp_path, unused_tcp_port):
    app = build_app(tmp_path / "bookings.sqlite", "rules", unused_tcp_port)
    control = app[CONTROL]
    seen = []

    async def observe(request, response):
        cookie = request.headers.getall("Cookie", [])
        expected = [f"rescue_worker={control.worker_token}"] if request.path.startswith("/portal/") else []
        seen.append((request.method, request.path, cookie == expected, "Set-Cookie" in response.headers))

    app.on_response_prepare.append(observe)
    async with TestClient(TestServer(app, host="127.0.0.1", port=unused_tcp_port)) as client:
        response = await client.post("/api/incidents", json={"scenario": "normal"},
                                     headers={"X-Operator-Token": control.operator_token})
        assert response.status == 201
        incident = (await response.json())["id"]
        async with asyncio.timeout(25):
            while control.store.detail(incident)["status"] in {"queued", "running"}:
                await asyncio.sleep(.05)
        assert control.store.detail(incident)["status"] == "confirmed"
        paths = {(method, path) for method, path, _, _ in seen}
        assert {("GET", f"/portal/{incident}"), ("POST", f"/portal/{incident}/book"),
                ("GET", "/static/console.css")} <= paths
        assert all(matches and not sets_cookie for _, _, matches, sets_cookie in seen)
