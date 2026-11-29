"""Check the durable booking and stop boundaries without a browser or model."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from rescue.store import PolicyError, SourceKeyConflict, Store, eligibility


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "campus.sqlite3")


def open_run(store, scenario="lift", **kwargs):
    incident = store.create_incident(scenario=scenario, **kwargs)
    claimed, epoch = store.claim()
    assert claimed == incident
    return incident, epoch


def test_route_authority_and_idempotent_receipt(store):
    incident, epoch = open_run(store)
    data = store.detail(incident)
    rooms = {r["id"]: r for r in data["rooms"]}
    assert rooms["LND"]["step_free"]
    assert "North Lift" in eligibility(data, rooms["LND"])
    with pytest.raises(PolicyError, match="North Lift"):
        store.commit(incident, "LND", epoch)
    expected = store.commit(incident, "CDR", epoch)
    with pytest.raises(PolicyError, match="already moved"):
        store.commit(incident, "MPL", epoch)
    store.finish(incident, "confirmed", "Verified receipt.", epoch)
    assert Store(store.path).commit(incident, "CDR", epoch) == expected
    assert store.snapshot()["receipt_count"] == 1
    assert store.detail(incident)["room"] == expected["room_id"]
    assert [log["step"] for log in store.detail(incident)["logs"]].count("booking.committed") == 1


@pytest.mark.parametrize("scenario,attendance", [("no_route", 30), ("release", 30), ("lift", 99)])
def test_no_authorized_candidate(store, scenario, attendance):
    incident, epoch = open_run(store, scenario, attendance=attendance)
    data = store.detail(incident)
    assert all(eligibility(data, room) for room in data["rooms"])
    for room in data["rooms"]:
        with pytest.raises(PolicyError):
            store.commit(incident, room["id"], epoch)
    assert store.detail(incident)["room"] == "ORC"
    assert store.snapshot()["receipt_count"] == 0


def test_contention_refresh_and_second_choice(store):
    incident, epoch = open_run(store, "contended")
    with pytest.raises(PolicyError, match="another coordinator"):
        store.commit(incident, "LND", epoch)
    assert not store.detail(incident)["rooms"][0]["available"]
    assert store.commit(incident, "CDR", epoch)["room_id"] == "CDR"


def test_restart_recovers_committed_but_unacknowledged_move(store):
    incident, old_epoch = open_run(store, "lost_ack")
    receipt = store.commit(incident, "LND", old_epoch)
    restarted = Store(store.path)
    restarted.recover()
    assert restarted.detail(incident)["status"] == "queued"
    claimed, new_epoch = restarted.claim()
    assert claimed == incident and new_epoch != old_epoch
    assert not restarted.authorized(incident, old_epoch)
    assert restarted.commit(incident, "LND", new_epoch) == receipt
    assert restarted.snapshot()["receipt_count"] == 1


def test_stop_survives_restart_and_fences_old_runs_after_rearm(store):
    incident, epoch = open_run(store, "delayed")
    store.stop()
    restarted = Store(store.path)
    restarted.recover()
    assert not restarted.snapshot()["armed"]
    assert restarted.claim() is None
    restarted.arm()
    with pytest.raises(PolicyError, match="stale"):
        restarted.commit(incident, "LND", epoch)
    assert restarted.claim() is None
    assert restarted.detail(incident)["status"] == "stopped"
    assert restarted.snapshot()["receipt_count"] == 0


def test_stop_after_commit_keeps_auditable_receipt(store):
    incident, epoch = open_run(store, "normal")
    receipt = store.commit(incident, "LND", epoch)
    store.stop()
    store.finish(incident, "confirmed", "Late response", epoch)
    assert store.detail(incident)["receipt"] == receipt
    assert store.detail(incident)["status"] == "stopped"
    assert not store.authorized(incident, epoch)


def test_atomic_claim_and_duplicate_submit(store):
    incident = store.create_incident(scenario="normal")
    with ThreadPoolExecutor(max_workers=5) as pool:
        claims = [claim for claim in pool.map(lambda _: store.claim(), range(5)) if claim]
        assert len(claims) == 1
        _, epoch = claims[0]
        receipts = list(pool.map(lambda _: store.commit(incident, "LND", epoch), range(5)))
    assert all(receipt == receipts[0] for receipt in receipts)
    assert store.snapshot()["receipt_count"] == 1


def test_stop_commit_race_has_one_consistent_order(store):
    incident, epoch = open_run(store, "normal")
    barrier = Barrier(2)

    def submit():
        barrier.wait()
        try:
            return bool(store.commit(incident, "LND", epoch))
        except PolicyError:
            return False

    with ThreadPoolExecutor(max_workers=1) as pool:
        work = pool.submit(submit)
        barrier.wait()
        store.stop()
        committed = work.result()
    state = store.snapshot()
    assert state["receipt_count"] == int(committed)
    assert bool(store.detail(incident)["receipt"]) == committed
    ordered = [entry["step"] for entry in state["logs"]]
    if committed:
        assert ordered.index("booking.committed") < ordered.index("operator.stop")
    else:
        assert ordered.index("operator.stop") < ordered.index("booking.rejected")


def test_overlapping_slot_is_checked_in_booking_transaction(store):
    first, first_epoch = open_run(store, "normal")
    second, second_epoch = open_run(store, "normal")
    data = store.detail(first)
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE incident SET start=?,end=? WHERE id=?", (data["start"],data["end"],second))
        db.execute("UPDATE candidate SET valid_from=?,valid_until=? WHERE incident_id=?", (data["start"],data["end"],second))
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(store.commit, i, "LND", e) for i, e in ((first,first_epoch),(second,second_epoch))]
    assert sum(f.exception() is None for f in attempts) == 1
    assert sum(isinstance(f.exception(), PolicyError) for f in attempts) == 1
    assert store.snapshot()["receipt_count"] == 1


def test_stale_event_or_expired_route_revalidation(store):
    incident, epoch = open_run(store, "normal")
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE candidate SET valid_until=valid_from WHERE incident_id=? AND id='LND'", (incident,))
    with pytest.raises(PolicyError, match="event interval"):
        store.commit(incident, "LND", epoch)
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE incident SET version=version+1 WHERE id=?", (incident,))
    with pytest.raises(PolicyError, match="Event changed"):
        store.commit(incident, "CDR", epoch)
    assert store.snapshot()["receipt_count"] == 0


def test_redelivered_notice_returns_original_incident_through_restart(store):
    incident = store.create_incident(source_key="facilities:541")
    claimed, epoch = store.claim()
    assert claimed == incident
    receipt = store.commit(incident, "CDR", epoch)
    store.finish(incident, "confirmed", "Verified receipt.", epoch)
    before = store.snapshot()
    restarted = Store(store.path)
    assert restarted.create_incident(source_key="facilities:541") == incident
    assert restarted.snapshot() == before
    assert restarted.detail(incident)["receipt"] == receipt
    assert restarted.claim() is None


@pytest.mark.parametrize("changes", [{"notice": "Different notice"}, {"attendance": 31}, {"scenario": "release"}])
def test_delivery_key_rejects_changed_payload_without_mutation(store, changes):
    store.create_incident(source_key="north-1")
    before = store.snapshot()
    with pytest.raises(SourceKeyConflict):
        store.create_incident(source_key="north-1", **changes)
    assert store.snapshot() == before


def test_concurrent_delivery_of_one_source_notice_creates_one_incident(store):
    barrier = Barrier(5)

    def deliver(_):
        barrier.wait()
        return store.create_incident(notice="Orchid is closed", source_key="campus.A12")

    with ThreadPoolExecutor(max_workers=5) as pool:
        ids = list(pool.map(deliver, range(5)))
    assert len(set(ids)) == 1
    assert len(store.snapshot()["incidents"]) == 1
    assert len(store.detail(ids[0])["logs"]) == 1


def test_unkeyed_earlier_database_is_upgraded_without_deduplicating_existing_events(store):
    old_id = store.create_incident()
    with sqlite3.connect(store.path) as db:
        db.execute("DROP TABLE source_requests")
    restarted = Store(store.path)
    new_id = restarted.create_incident(source_key="north-lift")
    assert new_id != old_id
    assert restarted.create_incident(source_key="north-lift") == new_id
    assert len(restarted.snapshot()["incidents"]) == 2


@pytest.mark.parametrize("changes", [{"attendance": 1000}, {"notice": "x" + " " * 2000},
                                    {"source_key": ""}, {"source_key": "a\nb"}, {"source_key": "a" * 129}])
def test_invalid_input_leaves_no_incident_or_queue(store, changes):
    with pytest.raises(PolicyError):
        store.create_incident(**changes)
    assert store.snapshot()["incidents"] == []


def test_staged_record_waits_for_delivery_then_short_circuits_replays(store):
    incident = store.create_incident(staged=True, source_key="campus-2026")
    before = store.detail(incident)
    assert before["status"] == "awaiting_notice" and before["notice"] == ""
    assert before["rooms"] and before["closure_verified"]
    assert store.claim() is None
    text = f'{before["event_id"]}: Orchid Hall closed, relocate this workshop.'
    assert store.deliver_notice(incident, text) == incident
    claimed, epoch = store.claim()
    assert claimed == incident
    store.commit(incident, "CDR", epoch)
    store.finish(incident, "confirmed", "Receipt verified.", epoch)
    latest = store.snapshot()
    restarted = Store(store.path)
    assert restarted.create_incident(staged=True, source_key="campus-2026") == incident
    assert restarted.deliver_notice(incident, text) == incident
    with pytest.raises(SourceKeyConflict):
        restarted.deliver_notice(incident, "Different notice")
    assert restarted.snapshot() == latest
    assert restarted.claim() is None
    assert [log["step"] for log in restarted.detail(incident)["logs"]].count("notice.received") == 1


def test_simultaneous_staged_delivery_and_changed_payload(store):
    incident = store.create_incident(staged=True)
    barrier = Barrier(3)

    def deliver(_):
        barrier.wait()
        return store.deliver_notice(incident, "Orchid Hall is closed for repairs")

    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(deliver, range(3))) == [incident] * 3
    with pytest.raises(SourceKeyConflict):
        store.deliver_notice(incident, "A new notice")
    assert len(store.detail(incident)["logs"]) == 2
    assert store.claim()[0] == incident and store.claim() is None


def test_stop_rejects_late_first_delivery_even_after_rearm(store):
    incident = store.create_incident(staged=True)
    store.stop()
    with pytest.raises(PolicyError, match="stopped"):
        store.deliver_notice(incident, "Facilities closure")
    store.arm()
    with pytest.raises(PolicyError, match="stopped"):
        store.deliver_notice(incident, "Facilities closure")
    assert store.detail(incident)["status"] == "stopped"
    assert store.claim() is None


def test_delivery_only_targets_staged_records_and_requires_separate_input(store):
    with pytest.raises(PolicyError):
        store.create_incident(staged=True, notice="already here")
    direct = store.create_incident(source_key="west-wing")
    with pytest.raises(SourceKeyConflict):
        store.create_incident(staged=True, source_key="west-wing")
    with pytest.raises(PolicyError, match="no staged"):
        store.deliver_notice(direct, store.detail(direct)["notice"])
    with pytest.raises(KeyError):
        store.deliver_notice(direct+100, "Unknown event")


def test_canonical_staged_interval_preserves_keys_and_adjacent_room_use(store):
    stage = dict(staged=True, scenario="normal", event_name="Materials Lab",
                 start="2026-12-05T10:20:00.100000Z", end="2026-12-05T10:30:00Z")
    first = store.create_incident(**stage, source_key="lab-1")
    replay = stage | {"start": "2026-12-05T15:50:00.1+05:30", "end": "2026-12-05T16:00+05:30"}
    assert store.create_incident(**replay, source_key="lab-1") == first
    for change in ({"event_name":"Different lab"}, {"end":"2026-12-05T10:35Z"}):
        with pytest.raises(SourceKeyConflict):
            store.create_incident(**(replay | change), source_key="lab-1")
    second = store.create_incident(**(stage | {"start": stage["end"], "end": "2026-12-05T11:30Z"}))
    for incident in (first, second):
        store.deliver_notice(incident, "Facilities confirms a closure.")
        claimed, epoch = store.claim()
        assert claimed == incident
        assert store.commit(incident, "LND", epoch)["event_name"] == "Materials Lab"


@pytest.mark.parametrize("details", [
    {"event_name": ""}, {"event_name": "x" * 121}, {"event_name": "one\ntwo"},
    {"start": "2026-12-01T12:00Z"}, {"end": "2026-12-01T12:00Z"},
    {"start": "2026-12-01T12:00", "end": "2026-12-01T12:10Z"},
    {"start": "2026-12-01T12:00Z", "end": "2026-12-01T12:10+01:00"},
    {"start": "2026-12-01T12:00Z", "end": "2026-12-01T13:00+01:00"},
    {"start": "2026-12-32T11:00Z", "end": "2026-12-01T12:00Z"},
    {"start": "2026-12-01T10:00+00:60", "end": "2026-12-01T12:00Z"},
    {"start": "0" * 1000, "end": "2026-12-01T12:00Z"},
])
def test_invalid_staging_details_rejected(store, details):
    with pytest.raises(PolicyError):
        store.create_incident(staged=True, **details)
    assert store.snapshot()["incidents"] == []


def test_legacy_database_replays_staged_request_and_exposes_original_title(store):
    incident = store.create_incident(staged=True, source_key="legacy-1")
    store.deliver_notice(incident, "Orchid Hall closed for repairs.")
    _, epoch = store.claim()
    receipt = store.commit(incident, "CDR", epoch)
    with sqlite3.connect(store.path) as db:
        db.execute("ALTER TABLE incident DROP COLUMN event_name")
    reopened = Store(store.path)
    assert reopened.create_incident(staged=True, source_key="legacy-1") == incident
    assert reopened.detail(incident)["event"] == "Design Workshop"
    assert reopened.detail(incident)["receipt"] == receipt
