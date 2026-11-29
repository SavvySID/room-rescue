"""Record two real incidents on the operator console; no audio or editing."""
import argparse
import json
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from tools.local_run import LocalRun


ROOT = Path(__file__).resolve().parents[1]


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def record(output, model, model_dir=None):
    output.mkdir(parents=True, exist_ok=True)
    history = []
    with tempfile.TemporaryDirectory() as scratch, LocalRun(scratch, model, model_dir) as service:
        event = service.api("/api/events", {"scenario": "lift"})
        notice = (f"Facilities notice for EVT-{event['id']:04d}: Orchid Hall is closed for repairs. "
                  "North Lift is out of service throughout the workshop. Please relocate the Design Workshop.")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            viewport = {"width": 1440, "height": 1000}
            context = browser.new_context(
                viewport=viewport, record_video_dir=scratch, record_video_size=viewport,
            )
            page = context.new_page()
            start = time.monotonic()
            try:
                page.goto(service.login_url)
                page.locator("#publish:enabled").wait_for()
                if page.url != service.url + "/" or service.token in page.locator("body").inner_text():
                    raise AssertionError("Operator login credentials are visible in the recording.")
                page.wait_for_timeout(3200)
                for scenario in ("lift", "delayed"):
                    baseline = service.api("/api/state")["receipt_count"]
                    if scenario == "lift":
                        service.deliver(event, notice)
                    else:
                        page.select_option("#scenario", scenario)
                        page.wait_for_timeout(1400)
                        page.click("#publish")
                    state = service.wait_state(
                        lambda state: state["incidents"] and
                        state["incidents"][0]["scenario"] == scenario
                    )
                    current_id = state["incidents"][0]["id"]
                    if scenario == "delayed":
                        service.wait_state(lambda state: any(
                            row["incident_id"] == current_id and row["step"] == "submit_pending"
                            for row in state["logs"]
                        ), timeout=70)
                        page.locator("#audit-list").get_by_text("Submit pending", exact=True).wait_for()
                        page.wait_for_timeout(1500)
                        page.click("#stop")
                    expected = "confirmed" if scenario == "lift" else "stopped"
                    result = service.wait_state(lambda state: any(
                        case["id"] == current_id and case["status"] in ("confirmed", "stopped", "needs_review")
                        for case in state["incidents"]
                    ), timeout=70)
                    if scenario == "delayed":
                        result = service.wait_state(lambda data: data["stop_cleanup_ms"] is not None)
                    detail = service.api(f"/api/incidents/{current_id}")
                    if detail["status"] != expected:
                        raise AssertionError(f"{scenario}: {detail['status']} ({detail['reason']})")
                    if result["receipt_count"] - baseline != int(scenario == "lift"):
                        raise AssertionError(f"Unexpected receipt count for {scenario}")
                    if scenario == "delayed" and result["armed"]:
                        raise AssertionError("Operator stop did not persist")
                    cleanup = next((entry["detail"] for entry in detail["logs"]
                                    if entry["step"] == "operator.cleanup"), {})
                    if model_dir and scenario == "delayed" and not cleanup.get("reaped_pid"):
                        raise AssertionError("Stop trace did not record the reaped inference process.")
                    tokens = sum(
                        entry["detail"]["usage"].get(name, 0)
                        for entry in detail["logs"] if entry["step"] == "model"
                        for name in ("prompt_tokens", "completion_tokens")
                    )
                    usage_label = f"Case API cost $0.00 · {tokens:,} tokens reported"
                    page.get_by_text(usage_label, exact=True).wait_for()
                    if model == "local" and not tokens:
                        raise AssertionError("The recorded run has no reported model usage.")
                    trace_name = f"{scenario}.json"
                    write_json(output / trace_name, detail)
                    history.append({
                        "scenario": scenario, "status": expected, "trace": trace_name,
                        "receipt_count_before": baseline, "receipt_count_after": result["receipt_count"],
                        "stop_write_ms": result.get("stop_write_ms"),
                        "stop_cleanup_ms": result.get("stop_cleanup_ms"),
                        "model_owner": result["model_owner"], "reaped_pid": cleanup.get("reaped_pid"),
                        "reported_model_tokens": tokens,
                    })
                    page.wait_for_timeout(4200)
                    if scenario == "lift":
                        preview = page.locator("#worker-preview")
                        preview.locator("summary").click()
                        page.wait_for_function("document.querySelector('#worker-preview img').naturalWidth > 0")
                        preview.locator("img").scroll_into_view_if_needed()
                        page.wait_for_timeout(4500)
                        preview.locator("summary").click()
                        page.locator("#audit-list").scroll_into_view_if_needed()
                        page.wait_for_timeout(3000)
                        page.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")
                    else:
                        page.locator("#stop-evidence").scroll_into_view_if_needed()
                        page.wait_for_timeout(4200)
            finally:
                context.close()
            duration = time.monotonic() - start
            if duration >= 179:
                raise RuntimeError(f"Retake required at {duration:.1f}s")
            page.video.save_as(output / "room-rescue.webm")
            browser.close()
            write_json(output / "runs.json", {
                "model": model, "capture_elapsed_seconds": round(duration, 2),
                "recording": "Continuous muted Chromium operator-console recording",
                "runs": history,
            })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "demo")
    parser.add_argument("--model", choices=("local", "rules"), default="local")
    parser.add_argument("--model-dir", type=Path, help="Verified cache for an agent-owned inference process")
    args = parser.parse_args()
    record(args.output, args.model, args.model_dir)
