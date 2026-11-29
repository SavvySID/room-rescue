import pytest

from rescue.store import PolicyError, Store
from rescue.worker import Review, _verify
from tools.local_run import LocalRun


CLOSURE = "Orchid Hall is closed for repairs during the workshop."


@pytest.mark.parametrize(("bulletin", "room_id"), [
    (CLOSURE + " North Lift is unavailable during the workshop.", "CDR"),
    (CLOSURE + " North Elevator is out of service.", "CDR"),
    (CLOSURE + " The lift at the north entrance is out of service.", "CDR"),
    (CLOSURE, "LND"),
])
def test_staged_bulletin_selects_room_before_submit(tmp_path, bulletin, room_id):
    with LocalRun(tmp_path, model="rules") as service:
        event = service.api("/api/events", {"scenario": "normal"})
        service.deliver(event, bulletin)
        state = service.wait_state(lambda state: state["incidents"][0]["status"] in {
            "confirmed", "needs_review", "stopped",
        })
        result = service.api(f"/api/incidents/{event['id']}")
        assert result["status"] == "confirmed", result["reason"]
        assert result["room"] == result["receipt"]["room_id"] == room_id
        assert state["receipt_count"] == 1
        assert [log["detail"]["room_id"] for log in result["logs"] if log["step"] == "submit"] == [room_id]


def test_unidentified_lift_requires_review_before_any_submit(tmp_path):
    with LocalRun(tmp_path, model="rules") as service:
        event = service.api("/api/events", {"scenario": "normal"})
        service.deliver(event, CLOSURE + " The service elevator is down for the day.")
        state = service.wait_state(lambda state: state["incidents"][0]["status"] in {
            "confirmed", "needs_review", "stopped",
        })
        result = service.api(f"/api/incidents/{event['id']}")
        assert result["status"] == "needs_review", result["reason"]
        assert any(word in result["reason"].lower() for word in ("asset", "lift", "elevator", "route"))
        assert result["room"] == "ORC" and result["receipt"] is None
        assert state["receipt_count"] == 0
        assert all(log["step"] != "submit" for log in result["logs"])


@pytest.mark.parametrize("outage", [
    "North Elevator is out of service. The service lift is also down.",
    "The step-free route is blocked.",
    "Disabled access is unavailable.",
    "Wheelchair entry is blocked.",
    "The accessible way in is closed.",
    "South and North Lift are out.",
    "North and South lifts are down.",
    "North Lift or the south one is down.",
])
def test_unresolved_outage_blocks_all_portal_commits(tmp_path, outage):
    store = Store(tmp_path / "bookings.sqlite")
    incident = store.create_incident(scenario="normal", notice=CLOSURE + " " + outage)
    _, epoch = store.claim()
    for room in store.detail(incident)["rooms"]:
        with pytest.raises(PolicyError):
            store.commit(incident, room["id"], epoch)
    assert store.detail(incident)["room"] == "ORC"
    assert store.snapshot()["receipt_count"] == 0


@pytest.mark.parametrize("asset", ["ＮｏＲＴＨ\u00a0\u00a0ＬｉＦＴ", "the lift at the north entrance"])
def test_commit_rechecks_named_bulletin_dependency(tmp_path, asset):
    store = Store(tmp_path / "bookings.sqlite")
    bulletin = f"{CLOSURE} {asset} is out of service."
    incident = store.create_incident(scenario="normal", notice=bulletin)
    _, epoch = store.claim()
    with pytest.raises(PolicyError, match="North Lift"):
        store.commit(incident, "LND", epoch)
    assert store.detail(incident)["room"] == "ORC"
    assert store.snapshot()["receipt_count"] == 0
    assert store.commit(incident, "CDR", epoch)["room_id"] == "CDR"


@pytest.mark.parametrize("unrelated", [
    "North Liftway is unavailable.",
    "The crew lifted the old carpet.",
    "Accessible Design Studio starts at ten.",
])
def test_unrelated_wording_leaves_linden_available(tmp_path, unrelated):
    store = Store(tmp_path / "bookings.sqlite")
    incident = store.create_incident(scenario="normal", notice=CLOSURE + " " + unrelated)
    _, epoch = store.claim()
    assert store.commit(incident, "LND", epoch)["room_id"] == "LND"


@pytest.mark.parametrize(("fresh_submit", "room_id", "update"), [
    (False, "LND", "North Lift is operating normally again."),
    (True, "LND", "North Lift is operating normally again."),
    (False, "LND", "The North Elevator is unavailable."),
    (True, "CDR", "The service lift is down."),
])
def test_saved_receipt_requires_resolved_route(tmp_path, fresh_submit, room_id, update):
    store = Store(tmp_path / "bookings.sqlite")
    incident = store.create_incident(scenario="normal", notice=CLOSURE)
    _, epoch = store.claim()
    store.commit(incident, room_id, epoch)
    data = store.detail(incident)
    receipt = data["receipt"] | {"incident_id": str(incident)}
    event = data | {"incident_id": str(incident), "name": data["event"]}
    rooms = data["rooms"]
    selected = next(room for room in rooms if room["id"] == room_id) if fresh_submit else None
    assert _verify([receipt], event, event, rooms, selected) == receipt

    reopened = event | {"notice": CLOSURE + " " + update}
    original = reopened | {"room": "ORC"} if fresh_submit else reopened
    with pytest.raises(Review):
        _verify([receipt], reopened, original, rooms, selected)
