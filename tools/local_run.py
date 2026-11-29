"""Start an isolated loopback service for browser acceptance tests and recording."""
import json
import os
import socket
import subprocess
import sys
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener


class OperatorToken(HTMLParser):
    value = None

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "meta" and attributes.get("name") == "operator-token":
            self.value = attributes.get("content")


class LocalRun:
    def __init__(self, directory, model="rules", model_dir=None):
        self.directory = Path(directory)
        self.model = model
        self.model_dir = Path(model_dir).resolve() if model_dir is not None else None
        self.database = self.directory / "bookings.sqlite"
        self.process = None
        self.token = None
        self.login_url = None
        self.client = build_opener(ProxyHandler({}))
        with socket.socket() as port:
            port.bind(("127.0.0.1", 0))
            self.port = port.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self.stop()

    def start(self):
        self.login_url = None
        self.directory.mkdir(parents=True, exist_ok=True)
        log_path = self.directory / "service.log"
        args = [sys.executable, "-m", "rescue", "--port", str(self.port),
                "--db", str(self.database), "--model", self.model]
        if self.model_dir is not None:
            args.extend(("--model-dir", str(self.model_dir)))
        with log_path.open("wb") as log:
            self.process = subprocess.Popen(
                args,
                cwd=Path(__file__).resolve().parents[1],
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
                stdout=log, stderr=subprocess.STDOUT,
            )
        try:
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise RuntimeError(f"Service exited during startup. Inspect {log_path}")
                for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
                    if line.startswith("Operator console: "):
                        self.login_url = line.removeprefix("Operator console: ").strip()
                if not self.login_url or not self.login_url.startswith(self.url + "/open/"):
                    time.sleep(0.1)
                    continue
                try:
                    with self.client.open(self.login_url, timeout=2) as response:
                        parser = OperatorToken()
                        parser.feed(response.read().decode())
                        self.token = parser.value
                        if not self.token:
                            raise RuntimeError("Operator page is missing its token")
                        return
                except URLError:
                    time.sleep(0.15)
            raise TimeoutError(f"Service startup timed out. Inspect {log_path}")
        except BaseException:
            self.stop()
            raise

    def stop(self):
        if self.process and self.process.poll() is None:
            if os.name == "nt":
                # The Windows venv launcher starts a child interpreter.
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.process.pid)],
                               capture_output=True, check=False)
            else:
                self.process.terminate()
            try:
                self.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()

    def api(self, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(self.url + path, data=data, headers={
            "X-Operator-Token": self.token, "Content-Type": "application/json",
            "Origin": self.url,
        })
        with self.client.open(request, timeout=20) as response:
            return json.load(response)

    def deliver(self, event, notice):
        path = f"/notices/{event['id']}"
        request = Request(self.url + path, data=json.dumps({"notice": notice}).encode(),
                          headers={"Content-Type": "application/json",
                                   "Authorization": "Bearer " + event["delivery_token"]})
        with self.client.open(request, timeout=10) as response:
            return json.load(response)

    def wait_state(self, predicate, timeout=60):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = self.api("/api/state")
            if predicate(state):
                return state
            time.sleep(0.1)
        raise TimeoutError(f"No matching service state after {timeout} seconds")
