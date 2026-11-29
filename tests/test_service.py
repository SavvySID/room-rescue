import tempfile
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen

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
