"""Interrupt a real Room Rescue incident during inference and verify process exit."""
import argparse
import asyncio
import json
from pathlib import Path
import socket
import tempfile
import time

import aiohttp
from aiohttp import web

from rescue.service import CONTROL, build_app


async def exercise(cache, directory):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        app = build_app(directory / "bookings.sqlite", "local", port, model_dir=cache)
        control = app[CONTROL]
        origin = control.base_url
        runtime = control.runtime
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            await web.SockSite(runner, listener).start()
            async with aiohttp.ClientSession(trust_env=False) as session:
                async def operator(method, route, data=None):
                    headers = {"X-Operator-Token": control.operator_token, "Origin": origin}
                    async with session.request(method, origin + route, headers=headers, json=data) as response:
                        response.raise_for_status()
                        return await response.json()

                notice = ("Facilities reports Orchid Hall closed during the workshop. "
                          + "The facilities team inspected the venue. " * 36)
                incident = await operator("POST", "/api/incidents", {"scenario": "lift", "notice": notice})
                async with asyncio.timeout(90):
                    while not any(e["step"] == "model.ready" for e in control.store.detail(incident["id"])["logs"]):
                        await asyncio.sleep(.02)
                    model_url = f"http://127.0.0.1:{runtime.port}"
                    model_headers = {"Authorization": f"Bearer {runtime.api_key}"}
                    while True:
                        async with session.get(model_url + "/slots", headers=model_headers) as response:
                            response.raise_for_status()
                            slot, = await response.json()
                        if slot["is_processing"]:
                            break
                        await asyncio.sleep(.01)

                child = runtime._process  # Hold the exact OS handle even after the supervisor releases it.
                start = time.perf_counter()
                stopped = await operator("POST", "/api/stop", {})
                response_ms = round((time.perf_counter() - start) * 1000, 2)
                assert child.poll() is not None, "Stop returned while the owned process still existed"
                assert not stopped["armed"] and stopped["receipt_count"] == 0
                assert control.store.detail(incident["id"])["status"] == "stopped"
                assert control.worker_token is None and not control.pending_posts
                await operator("POST", "/api/arm", {})
                next_incident = await operator("POST", "/api/incidents", {"scenario": "lift"})
                async with asyncio.timeout(90):
                    while True:
                        detail = await operator("GET", f"/api/incidents/{next_incident['id']}")
                        if detail["status"] not in {"queued", "running"}:
                            break
                        await asyncio.sleep(.1)
                assert detail["status"] == "confirmed" and detail["receipt"]["room_id"] == "CDR"
                assert runtime.pid is not None and runtime._process is not child
                assert control.store.detail(incident["id"])["receipt"] is None
                return {
                    "method": "Real browser worker, private loopback model, /slots observed active, "
                              "then authenticated Stop. Process return code read from the same child "
                              "handle immediately after the HTTP response. One run on this machine.",
                    "model_owner": stopped["model_owner"], "active_task_id": slot["id_task"],
                    "stopped_process_pid": child.pid, "stopped_process_exit_code": child.returncode,
                    "write_barrier_ms": stopped["stop_write_ms"], "cleanup_ms": stopped["stop_cleanup_ms"],
                    "http_stop_roundtrip_ms": response_ms, "armed_after_stop": stopped["armed"],
                    "receipts_after_stop": stopped["receipt_count"], "interrupted_incident": "stopped",
                    "fresh_incident_after_rearm": detail["status"], "verified_room": detail["receipt"]["room_id"],
                }
        finally:
            await runner.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as scratch:
        output = asyncio.run(exercise(args.cache_dir.resolve(), Path(scratch)))
    report = json.dumps(output, indent=2) + "\n"
    print(report, end="")
    if args.output:
        args.output.write_text(report, encoding="utf-8")
