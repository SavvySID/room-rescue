import json
import subprocess
import sys
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from tools.local_run import LocalRun


def test_second_coordinator_cannot_recover_live_database(tmp_path):
    with LocalRun(tmp_path) as service:
        epoch = service.api("/api/state")["epoch"]
        result = subprocess.run(
            [sys.executable, "-m", "rescue", "--db", str(service.database), "--port", str(service.port)],
            capture_output=True, timeout=15,
        )
        assert result.returncode != 0
        assert b"sole ownership" in result.stderr
        assert service.api("/api/state")["epoch"] == epoch


def test_staged_event_can_receive_after_restart_without_original_key(tmp_path):
    with LocalRun(tmp_path) as service:
        case = service.api("/api/events", {"scenario": "lift"})
        service.stop()
        service.start()
        issued = service.api(f"/api/events/{case['id']}/delivery", {})
        assert case["id"] == issued["id"]
        assert case["delivery_token"] != issued["delivery_token"]
        body = json.dumps({"notice": "Facilities confirmed Orchid Hall is closed."}).encode()
        client = build_opener(ProxyHandler({}))
        for key in (case["delivery_token"], issued["delivery_token"]):
            req = Request(issued["notice_url"], data=body, headers={
                "Content-Type": "application/json", "Authorization": "Bearer " + key,
            })
            if key == case["delivery_token"]:
                with pytest.raises(HTTPError) as denied:
                    client.open(req, timeout=5)
                assert denied.value.code == 403
            else:
                with client.open(req, timeout=5) as response:
                    assert response.status == 202
        service.wait_state(lambda state: state["receipt_count"] == 1)


def test_sender_only_delivers_to_preexisting_event(tmp_path):
    client = build_opener(ProxyHandler({}))
    with LocalRun(tmp_path) as service:
        def post(path, token, payload):
            req = Request(service.url + path, data=json.dumps(payload).encode(), headers={
                "Authorization": "Bearer " + token, "Content-Type": "application/json",
            })
            with client.open(req, timeout=5) as response:
                return json.load(response)

        case = service.api("/api/events", {"scenario": "lift"})
        other = service.api("/api/events", {"scenario": "lift"})
        incident_id = case["id"]
        before = service.api(f"/api/incidents/{incident_id}")
        assert before["status"] == "awaiting_notice" and before["receipt"] is None
        text = {"notice": f"Facilities reports Orchid Hall is closed during {before['event_id']}."}
        with pytest.raises(HTTPError) as denied:
            post(f"/notices/{other['id']}", case["delivery_token"], text)
        assert denied.value.code == 403
        path = f"/notices/{incident_id}"
        assert post(path, case["delivery_token"], text) == {"id": incident_id}
        assert post(path, case["delivery_token"], text) == {"id": incident_id}
        with pytest.raises(HTTPError) as changed:
            post(path, case["delivery_token"], {"notice": "Different closure"})
        assert changed.value.code == 409
        done = service.wait_state(lambda state: state["receipt_count"] == 1)
        assert done["receipt_count"] == 1
        assert service.api(f"/api/incidents/{other['id']}")["status"] == "awaiting_notice"
        final = service.api(f"/api/incidents/{incident_id}")
        assert final["receipt"]["room_id"] == "CDR"
