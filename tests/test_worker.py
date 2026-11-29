"""A successful submit can only be confirmed against the reopened portal record."""
import pytest

from rescue.worker import Review, _verify


@pytest.mark.parametrize("change", [
    {"route": "An unverified entrance"},
    {"end": "11:00"},
    {"incident_id": "9"},
    {"room_id": "MPL"},
])
def test_receipt_must_match_authorized_move(change):
    original = {"incident_id": "1", "event_id": "EVT-0001", "room": "ORC",
                "start": "09:00", "end": "10:00"}
    selected = {"id": "CDR", "route": "East entrance"}
    receipt = {"id": "RR-00001", "incident_id": "1", "room_id": "CDR",
               "start": "09:00", "end": "10:00", "route": "East entrance"}
    with pytest.raises(Review):
        _verify([receipt | change], original | {"room": "CDR"}, original, selected)
