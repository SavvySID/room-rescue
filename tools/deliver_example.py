"""Publish a facilities bulletin to an event that already exists in the sandbox."""

import getpass
import json
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener


def request_json(client, url, headers, data=None):
    body = None if data is None else json.dumps(data).encode()
    request = Request(url, data=body, headers={**headers, "Content-Type": "application/json"})
    with client.open(request, timeout=10) as response:
        return json.load(response)


def parse_operator_link(url):
    match = re.fullmatch(r"(http://127\.0\.0\.1:([0-9]{1,5}))/(?:#operator=|open/)([a-zA-Z0-9_-]+)", url)
    if not match or not 1 <= int(match[2]) <= 65535:
        raise ValueError("Expected the local operator link printed at startup.")
    return match[1], match[3]


def main():
    try:
        base_url, token = parse_operator_link(getpass.getpass("Paste the private Room Rescue operator link: ").strip())
    except ValueError as exc:
        sys.exit(str(exc))
    operator = {"X-Operator-Token": token}
    client = build_opener(ProxyHandler({}))
    # A coordinator stages the authoritative records before the bulletin arrives.
    case = request_json(client, base_url + "/api/events", operator,
                        {"event_name": "Accessible Design Studio", "scenario": "normal", "attendance": 30})
    incident_id = case["id"]
    detail_url = f"{base_url}/api/incidents/{incident_id}"
    event = request_json(client, detail_url, operator)
    print(f"{event['event_id']} {event['event']} staged in {event['original_room_name']}. "
          f"Initial state: {event['status']}.")

    # The notice sender has only this event's delivery capability.
    delivery = {"Authorization": "Bearer " + case["delivery_token"]}
    notice = {"notice": f"Facilities bulletin for {event['event_id']}: Orchid Hall is closed for repairs "
                        "during the studio session. North Lift is out of service throughout the session."}
    notice_url = f"{base_url}/notices/{incident_id}"
    request_json(client, notice_url, delivery, notice)
    request_json(client, notice_url, delivery, notice)
    print("Delivered the same bulletin twice. Waiting for the booking receipt.")
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        result = request_json(client, detail_url, operator)
        if result["status"] in {"confirmed", "stopped", "needs_review"}:
            print(result["status"], result["reason"])
            if result["receipt"]:
                receipt = result["receipt"]
                print(f"{receipt['id']} | {receipt['room_name']} | {receipt['route']}")
            return 0 if result["status"] == "confirmed" else 1
        time.sleep(0.3)
    sys.exit("Timed out. Inspect the operator console before resending.")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except HTTPError as exc:
        sys.exit(f"Portal rejected the request (HTTP {exc.code}).")
    except URLError:
        sys.exit("The local Room Rescue service is unreachable.")
