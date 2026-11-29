"""Measure cancellation of the real model client on an isolated CPU-only server."""
import argparse
import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import time

import aiohttp

from rescue.model import classify_notice


async def trial(session, url, number):
    notice = (f"EVT-100. The workshop venue is closed tomorrow. Notice number {number}. "
              + f"Audit note {number} has been reviewed. " * 100)
    task = asyncio.create_task(classify_notice(notice, ["EVT-100"], mode="local"))
    try:
        async with asyncio.timeout(45):
            while not task.done():
                async with session.get(f"{url}/slots") as response:
                    response.raise_for_status()
                    slot, = await response.json()
                if slot["is_processing"]:
                    break
                await asyncio.sleep(.01)
            if task.done():
                raise RuntimeError("Completion finished before an active slot could be observed")
            start = time.perf_counter()
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            client_ms = (time.perf_counter() - start) * 1000
            while True:
                async with session.get(f"{url}/slots") as response:
                    response.raise_for_status()
                    state, = await response.json()
                if not state["is_processing"]:
                    return {
                        "task": slot["id_task"], "client_cancelled": task.cancelled(),
                        "client_cleanup_ms": round(client_ms, 2),
                        "observed_slot_idle_ms": round((time.perf_counter() - start) * 1000, 2),
                    }
                await asyncio.sleep(.01)
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def measure(cache, directory):
    binary = cache / "b12845" / "llama-server.exe"
    weights = cache / "qwen2.5-1.5b-instruct-q4_k_m.gguf"
    version = subprocess.check_output([binary, "--version"], stderr=subprocess.STDOUT, text=True)
    if "build 12845," not in version or not weights.is_file():
        raise RuntimeError("Expected b12845 and the cached Q4_K_M weights from start-model.ps1")
    with socket.socket() as available:
        available.bind(("127.0.0.1", 0))
        port = available.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    os.environ["ROOM_RESCUE_MODEL_PORT"] = str(port)
    args = [binary, "-m", weights, "--alias", "room-rescue-qwen", "--host", "127.0.0.1",
            "--port", str(port), "-c", "4096", "-np", "1", "-ngl", "0", "--threads", "2",
            "--threads-batch", "2", "--offline", "--no-ui", "--no-agent", "--no-warmup"]
    log = directory / "server.log"
    with log.open("wb") as stream:
        server = subprocess.Popen(args, stdout=stream, stderr=subprocess.STDOUT,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        async with aiohttp.ClientSession(trust_env=False) as session:
            async with asyncio.timeout(60):
                while server.poll() is None:
                    with suppress(aiohttp.ClientConnectionError):
                        async with session.get(f"{url}/health") as response:
                            if response.status == 200:
                                break
                    await asyncio.sleep(.1)
                else:
                    raise RuntimeError("Private inference server exited during startup")
            rows = [await trial(session, url, number) for number in range(1, 4)]
    finally:
        server.terminate()
        server.wait(timeout=10)
    messages = log.read_text(encoding="utf-8", errors="replace")
    for row in rows:
        task_id = row["task"]
        row["server_logged_cancel"] = bool(re.search(rf"cancel task, id_task = {task_id}\b", messages))
        decoded = re.search(rf"task\s+{task_id} \|\s+eval time =[^\n]+/\s+(\d+) tokens", messages)
        row["completion_tokens_in_final_timing"] = int(decoded[1]) if decoded else None
    return {
        "build": version.splitlines()[0], "weights": weights.name, "backend": "CPU, two threads",
        "method": "Cancel real nonstreaming classify_notice task after /slots reports active. "
                  "Poll /slots at 10 ms intervals for observed idle. Three sequential requests. "
                  "Final timing records indicate inference reached the completion path; "
                  "a cancel log records the server accepting cancellation for the matching task.",
        "trials": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        result = asyncio.run(measure(args.cache_dir.resolve(), Path(directory)))
    report = json.dumps(result, indent=2) + "\n"
    print(report, end="")
    if args.output:
        args.output.write_text(report, encoding="utf-8")
    if not all(row["client_cancelled"] for row in result["trials"]):
        raise SystemExit("Client cancellation was not observed in every trial")
