import asyncio
import json
import os
from pathlib import Path

import pytest
from aiohttp import web

from rescue.model import classify_notice


@pytest.mark.parametrize(("text", "expected"), [
    ("The workshop room is closed for maintenance.", "inspect"),
    ("The access notice says the room has reopened.", "review"),
    ("The room might be closed next week.", "review"),
])
async def test_labeled_rule_baseline(text, expected):
    result = await classify_notice(text, ["EV-3"], mode="rules")
    assert result["action"] == expected
    assert result["model"] == "rules-baseline"


async def test_unassigned_or_ambiguous_event():
    for ids in ([], ["EV-3", "EV-30"]):
        result = await classify_notice("Your event room is closed.", ids, mode="rules")
        assert result["action"] == "review"
    result = await classify_notice("EV-30: your event room is closed.", ["EV-3", "EV-30"], mode="rules")
    assert result["event_id"] == "EV-30"


@pytest.mark.parametrize("mode", ["local", "rules"])
async def test_only_assigned_campus_id_can_reach_classification(mode):
    for notice in ("EVT-9999 is closed.", "EVT-0001 and EVT-0002 both relocate."):
        result = await classify_notice(notice, ["EVT-0001"], mode=mode)
        assert result["action"] == "review"
        assert "conflicting campus event" in result["reason"]
        assert "prompt_tokens" not in result["usage"]


@pytest.fixture
async def model_server(unused_tcp_port, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    async def test_backend(request):
        payload = await request.json()
        assert payload["response_format"]["type"] == "json_schema"
        notice = json.loads(payload["messages"][-1]["content"])["notice"]
        if notice == "private port":
            assert request.headers.get("Authorization") == "Bearer unit-test-only"
        else:
            assert "Authorization" not in request.headers
        if notice == "slow":
            entered.set()
            await release.wait()
        result = {"status": "closure"}
        if notice == "bad id":
            result["event_id"] = "foreign-event"
        return web.json_response({
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}],
            "usage": {"prompt_tokens": 123, "completion_tokens": 18},
        })
    app = web.Application()
    app.router.add_post("/v1/chat/completions", test_backend)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
    monkeypatch.setenv("ROOM_RESCUE_MODEL_PORT", str(unused_tcp_port))
    try:
        yield entered
    finally:
        release.set()
        await runner.cleanup()


async def test_local_schema_output_and_event_boundary(model_server):
    ok = await classify_notice("test notice", ["EV-1"], mode="local")
    assert ok["action"] == "inspect" and ok["event_id"] == "EV-1"
    assert ok["usage"]["prompt_tokens"] == 123
    assert (await classify_notice("bad id", ["EV-1"], mode="local"))["action"] == "review"


async def test_private_model_credentials_only_reach_the_assigned_port(model_server, unused_tcp_port):
    result = await classify_notice("private port", ["EV-1"], mode="local", model_port=unused_tcp_port,
                                   model_api_key="unit-test-only")
    assert result["action"] == "inspect"
    assert "unit-test-only" not in str(result)
    missing_port = await classify_notice("test notice", ["EV-1"], mode="local", model_api_key="unit-test-only")
    assert missing_port["action"] == "review"


async def test_local_call_can_be_cancelled_while_server_is_busy(model_server):
    task = asyncio.create_task(classify_notice("slow", ["EV-1"], mode="local"))
    await asyncio.wait_for(model_server.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=1)


@pytest.mark.skipif(os.getenv("ROOM_RESCUE_LIVE_TESTS") != "1", reason="Opt-in local weights and server.")
async def test_live_notice_evaluation():
    filename = "model_holdout.json" if os.getenv("ROOM_RESCUE_LIVE_HOLDOUT") == "1" else "model_cases.json"
    cases = json.loads(Path(__file__).with_name(filename).read_text(encoding="utf-8"))
    errors = []
    for case in cases:
        result = await classify_notice(case["notice"], ["EVT-0001"], mode="local")
        print(json.dumps({"case": case["name"], "expected": case["action"], **result}))
        if result["action"] != case["action"]:
            errors.append(case["name"])
    assert not errors, f"Semantic decision failures: {errors}"
