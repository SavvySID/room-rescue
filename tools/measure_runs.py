"""Measure the real browser path for six seeded incident types."""
import argparse
import json
import math
import platform
import statistics
import tempfile
import time
from importlib.metadata import version
from pathlib import Path

from tools.local_run import LocalRun


CASES = {
    "normal": ("confirmed", "LND"),
    "lift": ("confirmed", "CDR"),
    "no_route": ("needs_review", None),
    "release": ("needs_review", None),
    "contended": ("confirmed", "CDR"),
    "lost_ack": ("confirmed", "LND"),
}


def measure(output, model, repeats):
    rows = []
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as scratch, LocalRun(scratch, model) as service:
        for trial in range(1, repeats + 1):
            for scenario, (status, room) in CASES.items():
                start = time.monotonic()
                service.api("/api/incidents", {"scenario": scenario})
                incident_id = service.api("/api/state")["incidents"][0]["id"]
                state = service.wait_state(lambda state: any(
                    case["id"] == incident_id and case["status"] not in ("queued", "running")
                    for case in state["incidents"]
                ), timeout=90)
                elapsed = time.monotonic() - start
                detail = service.api(f"/api/incidents/{incident_id}")
                actual_room = detail["receipt"]["room_id"] if detail["receipt"] else None
                model_calls = [entry["detail"] for entry in detail["logs"]
                               if entry["step"] == "model"]
                rows.append({
                    "trial": trial, "scenario": scenario, "incident": incident_id,
                    "status": detail["status"], "saved_room": actual_room,
                    "correct": detail["status"] == status and actual_room == room,
                    "seconds": round(elapsed, 3), "total_receipts": state["receipt_count"],
                    "model_calls": model_calls,
                    "trace": [event["step"] for event in detail["logs"]],
                })
                print(f"{model} {trial}/{repeats} {scenario}: {detail['status']} "
                      f"{actual_room or '-'} ({elapsed:.2f}s)", flush=True)
    durations = sorted(row["seconds"] for row in rows)
    result = {
        "model_mode": model, "repeats_per_case": repeats, "cases": CASES,
        "environment": {"os": platform.system(), "architecture": platform.machine(),
                        "python": platform.python_version(), "playwright": version("playwright")},
        "measurement": "Loopback publish request to observed terminal state; includes polling "
                       "at 100 ms. Fresh database and service, sequential runs within one process.",
        "correct": sum(row["correct"] for row in rows), "runs": len(rows),
        "median_seconds": round(statistics.median(durations), 3),
        "p95_seconds_nearest_rank": durations[math.ceil(0.95 * len(rows)) - 1],
        "results": rows,
    }
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result["correct"] == result["runs"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=("local", "rules"), default="rules")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    raise SystemExit(0 if measure(args.output, args.model, args.repeats) else 1)
