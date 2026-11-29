import pytest

from rescue.store import PolicyError, Store
from rescue.worker import Review, _verify
from tools.local_run import LocalRun


CLOSURE = "Orchid Hall is closed for repairs during the workshop."


@pytest.mark.parametrize(("bulletin", "room_id"), [
    (CLOSURE + " North Lift is unavailable during the workshop.", "CDR"),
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


def test_commit_rechecks_bulletin_dependency_with_unicode_spelling(tmp_path):
    store = Store(tmp_path / "bookings.sqlite")
    bulletin = CLOSURE + " ＮｏＲＴＨ\u00a0\u00a0ＬｉＦＴ is out of service."
    incident = store.create_incident(scenario="normal", notice=bulletin)
    _, epoch = store.claim()
    with pytest.raises(PolicyError, match="North Lift"):
        store.commit(incident, "LND", epoch)
    assert store.detail(incident)["room"] == "ORC"
    assert store.snapshot()["receipt_count"] == 0
    assert store.commit(incident, "CDR", epoch)["room_id"] == "CDR"


def test_similarly_named_asset_leaves_linden_available(tmp_path):
    store = Store(tmp_path / "bookings.sqlite")
    incident = store.create_incident(scenario="normal", notice=CLOSURE + " North Liftway is unavailable.")
    _, epoch = store.claim()
    assert store.commit(incident, "LND", epoch)["room_id"] == "LND"


@pytest.mark.parametrize("fresh_submit", [False, True])
def test_saved_receipt_needs_independent_clearance_for_named_lift(tmp_path, fresh_submit):
    store = Store(tmp_path / "bookings.sqlite")
    incident = store.create_incident(scenario="normal", notice=CLOSURE)
    _, epoch = store.claim()
    store.commit(incident, "LND", epoch)
    data = store.detail(incident)
    receipt = data["receipt"] | {"incident_id": str(incident)}
    event = data | {"incident_id": str(incident), "name": data["event"]}
    rooms = data["rooms"]
    selected = next(room for room in rooms if room["id"] == "LND") if fresh_submit else None
    assert _verify([receipt], event, event, rooms, selected) == receipt

    reopened = event | {"notice": CLOSURE + " North Lift is operating normally again."}
    original = reopened | {"room": "ORC"} if fresh_submit else reopened
    with pytest.raises(Review):
        _verify([receipt], reopened, original, rooms, selected)
