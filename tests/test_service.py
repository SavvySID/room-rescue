import json
import tempfile
import unittest
from datetime import datetime, timedelta
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tools.local_run import LocalRun


class ServiceAcceptance(unittest.TestCase):
    """Exercise the real browser worker against a fresh portal for each test."""

    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.service = self.enterContext(LocalRun(directory))

    def publish(self, scenario):
        self.service.api("/api/incidents", {"scenario": scenario})
        return self.service.api("/api/state")["incidents"][0]["id"]

    def wait_status(self, incident, status):
        return self.service.wait_state(
            lambda state: any(row["id"] == incident and row["status"] == status
                              for row in state["incidents"])
        )

    def test_verified_relocation_and_lost_confirmation(self):
        for scenario in ("lift", "lost_ack"):
            with self.subTest(scenario=scenario):
                before = self.service.api("/api/state")["receipt_count"]
                incident = self.publish(scenario)
                state = self.wait_status(incident, "confirmed")
                self.assertEqual(before + 1, state["receipt_count"])
                detail = self.service.api(f"/api/incidents/{incident}")
                self.assertTrue(detail["logs"])
                self.assertEqual("confirmed", detail["status"])

    def test_overlapping_staged_events_keep_distinct_rooms_and_receipts_on_replay(self):
        sessions = (
            ("Robotics Studio", "2026-12-09T13:30:00+05:30", "2026-12-09T14:30:00+05:30"),
            ("Ceramics Lab", "2026-12-09T09:45:00+01:00", "2026-12-09T10:45:00+01:00"),
        )
        rooms = []
        for index, (name, start, end) in enumerate(sessions):
            stage = Request(self.service.url + "/api/events", data=json.dumps({
                "scenario": "normal", "event_name": name, "start": start, "end": end,
            }).encode(), headers={"Content-Type": "application/json", "X-Operator-Token": self.service.token,
                                  "Idempotency-Key": f"registrar-{index}"})
            with self.service.client.open(stage, timeout=10) as response:
                case = json.load(response)
            detail_path = f"/api/incidents/{case['id']}"
            event = self.service.api(detail_path)
            self.assertEqual((name, "awaiting_notice"), (event["event"], event["status"]))
            notice = f"Facilities bulletin for {event['event_id']}: Orchid Hall is closed for repairs during {name}."
            self.service.deliver(case, notice)
            self.wait_status(case["id"], "confirmed")
            receipt = self.service.api(detail_path)["receipt"]
            self.assertEqual(name, receipt["event_name"])
            rooms.append(receipt["room_id"])
            for raw, saved in ((start, receipt["start"]), (end, receipt["end"])):
                normalized = datetime.fromisoformat(saved)
                self.assertEqual(normalized.utcoffset(), timedelta(0))
                self.assertEqual(normalized, datetime.fromisoformat(raw))
            with self.service.client.open(stage, timeout=10) as response:
                self.assertEqual(case["id"], json.load(response)["id"])
            self.service.deliver(case, notice)
            self.assertEqual(receipt, self.service.api(detail_path)["receipt"])
            self.assertEqual(index + 1, self.service.api("/api/state")["receipt_count"])
        self.assertEqual(["LND", "CDR"], rooms)

    def test_stop_pending_booking_blocks_commit_and_survives_restart(self):
        incident = self.publish("delayed")
        self.service.wait_state(lambda state: any(
            row["incident_id"] == incident and row["step"] == "submit_pending"
            for row in state["logs"]
        ))
        self.service.api("/api/stop", {})
        stopped = self.wait_status(incident, "stopped")
        self.assertFalse(stopped["armed"])
        self.assertEqual(0, stopped["receipt_count"])
        self.service.stop()
        self.service.start()
        recovered = self.service.api("/api/state")
        self.assertFalse(recovered["armed"])
        self.assertEqual(0, recovered["receipt_count"])
        self.service.api("/api/arm", {})
        next_incident = self.publish("lift")
        self.assertEqual(1, self.wait_status(next_incident, "confirmed")["receipt_count"])

    def test_stop_after_verified_commit_preserves_receipt(self):
        incident = self.publish("lift")
        self.wait_status(incident, "confirmed")
        self.service.api("/api/stop", {})
        state = self.service.api("/api/state")
        self.assertFalse(state["armed"])
        self.assertEqual(1, state["receipt_count"])
        self.assertEqual("confirmed", state["incidents"][0]["status"])

    def test_operator_and_worker_routes_require_their_own_authority(self):
        for path in ("/api/state", "/portal/1"):
            with self.subTest(path=path), self.assertRaises(HTTPError) as denied:
                urlopen(self.service.url + path, timeout=5)
            self.assertIn(denied.exception.code, (401, 403, 404))


if __name__ == "__main__":
    unittest.main()
