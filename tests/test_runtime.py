import asyncio
import os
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


def test_model_receives_only_its_own_credential_and_os_settings(monkeypatch):
    for name in ("ROOM_RESCUE_OPERATOR_TOKEN", "LLAMA_API_KEY", "LLAMA_ARG_MCP_SERVERS_JSON", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "parent-only")
    key = "ephemeral-model-test-key"
    with runtime.model_credentials(key) as (args, stdin, env):
        assert "parent-only" not in env.values()
        assert key not in args
        if os.name == "nt":
            assert args == [] and stdin == runtime.subprocess.DEVNULL
            assert env["LLAMA_API_KEY"] == key
        else:
            assert key not in env.values()
            assert args == ["--api-key-file", "/dev/stdin"]
            assert stdin.read() == (key + "\n").encode("ascii")


async def test_stop_during_model_loading_cancels_pending_starts(tmp_path, monkeypatch):
    binary = tmp_path / "b12845" / runtime.SERVER_BINARY
    binary.parent.mkdir()
    binary.touch()
    (tmp_path / "qwen2.5-1.5b-instruct-q4_k_m.gguf").touch()
    launched = []

    def spawn(*args, **kwargs):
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
            for _ in range(2):
                port = await model.start()
                process = model._process
                assert await model.start() == port
                assert process.pid == model.pid and process.poll() is None
                async with client.post(f"http://127.0.0.1:{port}/v1/chat/completions", json={}) as response:
                    assert response.status == 401
                await model.stop()
                assert process.poll() is not None and model.pid is None
                with pytest.raises(aiohttp.ClientConnectionError):
                    await client.get(f"http://127.0.0.1:{port}/health")
        finally:
            await model.stop()
