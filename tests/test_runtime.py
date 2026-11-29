import asyncio
import os
import subprocess
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web

from rescue import runtime


class Child:
    pid = 1234
    returncode = None

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = 1

    def wait(self, timeout):
        assert self.returncode is not None
        return self.returncode


def test_model_credential_uses_a_pipe():
    key = "ephemeral-model-test-key"
    with runtime.model_credentials(key) as (args, stdin, deliver):
        assert key not in args
        if os.name == "nt":
            assert stdin == runtime.subprocess.DEVNULL and deliver is not None
            assert args[::2] == ["--api-key-file", "--api-key-file"]
            assert args[1].startswith("\\\\.\\pipe\\room-rescue-")
            assert not Path(args[3]).exists()
        else:
            assert deliver is None
            assert args == ["--api-key-file", "/dev/stdin"]
            assert stdin.read() == (key + "\n").encode("ascii")


@pytest.mark.skipif(os.name != "nt", reason="Windows named pipe")
async def test_unexpected_pipe_reader_gets_no_key_or_marker():
    different_process = Child()
    different_process.pid = os.getpid() + 1
    with runtime.model_credentials("never-send-this-key") as (args, _, deliver):
        reader = asyncio.create_task(asyncio.to_thread(Path(args[1]).read_bytes))
        with pytest.raises(RuntimeError, match="Unexpected client"):
            await asyncio.wait_for(deliver(different_process), 3)
        assert not Path(args[3]).exists()
    assert await asyncio.wait_for(reader, 3) == b""


@pytest.mark.skipif(os.name != "nt" or not os.getenv("ROOM_RESCUE_OWNED_TEST_DIR"),
                    reason="Requires the pinned Windows model runtime")
def test_pinned_server_refuses_early_eof_before_delivery_marker():
    executable = Path(os.environ["ROOM_RESCUE_OWNED_TEST_DIR"]) / "b12845" / runtime.SERVER_BINARY
    with runtime.model_credentials("never-delivered") as (args, _, _):
        # NUL provides the same immediate EOF as a connected pipe whose writer died.
        result = subprocess.run([executable, "--api-key-file", "NUL", *args[2:], "--version"],
                                capture_output=True, text=True, timeout=5)
        assert result.returncode != 0
        assert str(Path(args[3])) in result.stderr and "failed to open" in result.stderr


async def test_startup_resource_cleanup_failure_stops_ready_model(tmp_path, monkeypatch):
    child = Child()
    model = runtime.OwnedModel(tmp_path)

    def failed_cleanup():
        raise PermissionError("startup cleanup denied")

    def launch(resources):
        resources.callback(failed_cleanup)
        model._process = child
        model._startup = asyncio.create_task(asyncio.sleep(0, result=3000))
        return child

    monkeypatch.setattr(model, "_launch", launch)
    with pytest.raises(PermissionError, match="startup cleanup denied"):
        await model.start()
    assert child.returncode is not None and model.pid is None


async def test_stop_during_model_loading_cancels_pending_starts(tmp_path, monkeypatch):
    for name in ("ROOM_RESCUE_OPERATOR_TOKEN", "LLAMA_API_KEY", "LLAMA_ARG_MCP_SERVERS_JSON", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "parent-only")
    binary = tmp_path / "b12845" / runtime.SERVER_BINARY
    binary.parent.mkdir()
    binary.touch()
    (tmp_path / "qwen2.5-1.5b-instruct-q4_k_m.gguf").touch()
    launched = []

    def spawn(args, **kwargs):
        assert "parent-only" not in kwargs["env"].values()
        assert "LLAMA_API_KEY" not in kwargs["env"] and "--api-key" not in args
        child = Child()
        launched.append(child)
        return child

    entered = asyncio.Event()

    async def loading(*_):
        entered.set()
        await asyncio.Event().wait()

    model = runtime.OwnedModel(tmp_path)
    monkeypatch.setattr(runtime.subprocess, "Popen", spawn)
    monkeypatch.setattr(model, "_ready", loading)
    first = asyncio.create_task(model.start())
    second = asyncio.create_task(model.start())
    await asyncio.wait_for(entered.wait(), 2)
    await asyncio.gather(model.stop(), model.stop())
    results = await asyncio.gather(first, second, return_exceptions=True)
    assert all(isinstance(result, asyncio.CancelledError) for result in results)
    assert len(launched) == 1
    assert launched[0].returncode is not None
    assert model.port is model.pid is model.api_key is None


async def test_missing_model_files_fail_while_staying_stopped(tmp_path):
    model = runtime.OwnedModel(tmp_path)
    with pytest.raises(RuntimeError, match="cache is incomplete"):
        await model.start()
    await model.stop()
    assert model.pid is None


async def test_foreign_process_with_the_same_alias_is_rejected(tmp_path, unused_tcp_port):
    app = web.Application()

    async def health(request):
        return web.json_response({"status": "ok"})

    async def models(request):
        return web.json_response({"data": [{"id": runtime.LOCAL_MODEL, "tags": ["another-owner"]}]})

    app.router.add_get("/health", health)
    app.router.add_get("/v1/models", models)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
        model = runtime.OwnedModel(tmp_path)
        with pytest.raises(RuntimeError, match="identity differs"):
            await model._ready(Child(), unused_tcp_port, "test-key", "this-owner")
        assert model.port is model.api_key is None
    finally:
        await runner.cleanup()


@pytest.mark.skipif(not os.getenv("ROOM_RESCUE_OWNED_TEST_DIR"), reason="Requires a verified local model cache")
async def test_real_owned_server_reaps_and_restarts():
    model = runtime.OwnedModel(Path(os.environ["ROOM_RESCUE_OWNED_TEST_DIR"]))
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3), trust_env=False) as client:
        try:
            previous_key = "invalid"
            for _ in range(2):
                port = await model.start()
                process = model._process
                assert await model.start() == port
                assert process.pid == model.pid and process.poll() is None
                url = f"http://127.0.0.1:{port}/v1/chat/completions"
                async with client.post(url, json={}) as response:
                    assert response.status == 401
                async with client.post(url, json={}, headers={"Authorization": "Bearer " + previous_key}) as response:
                    assert response.status == 401
                completion = {"model": runtime.LOCAL_MODEL, "messages": [{"role": "user", "content": "Say hello."}],
                              "max_tokens": 4}
                headers = {"Authorization": "Bearer " + model.api_key}
                async with client.post(url, json=completion, headers=headers, timeout=30) as response:
                    assert response.status == 200 and (await response.json())["choices"]
                previous_key = model.api_key
                await model.stop()
                assert process.poll() is not None and model.pid is None
                with pytest.raises(aiohttp.ClientConnectionError):
                    await client.get(f"http://127.0.0.1:{port}/health")
        finally:
            await model.stop()
