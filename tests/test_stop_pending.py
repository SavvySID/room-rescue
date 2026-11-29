import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
from urllib.error import HTTPError

import pytest

from rescue.service import Control
from tools.local_run import LocalRun


@pytest.mark.parametrize("restart", [False, True])
def test_locked_database_blocks_work_before_persistence_and_recovers(tmp_path, restart):
    with LocalRun(tmp_path) as service:
        staged = service.api("/api/events", {"scenario": "normal"})
        active = service.api("/api/incidents", {"scenario": "delayed"})["id"]
        service.wait_state(lambda state: any(row["step"] == "submit_pending" for row in state["logs"]))
        queued = service.api("/api/incidents", {"scenario": "normal"})["id"]
        marker = Path(str(service.database) + ".stop-pending")
        with closing(sqlite3.connect(service.database)) as holder:
            holder.execute("BEGIN IMMEDIATE")
            with pytest.raises(HTTPError) as busy:
                service.api("/api/incidents", {"scenario": "normal"})
            assert busy.value.code == 503
            result = service.api("/api/stop", {})
            assert result["stop_pending"] and not result["armed"]
            assert "stop could not be saved" in result["stop_error"] and result["stop_write_ms"] is None
            assert marker.is_file() and result["receipt_count"] == 0
            for path, body in [("/api/arm", {}), ("/api/incidents", {"scenario": "normal"})]:
                with pytest.raises(HTTPError) as rejected:
                    service.api(path, body)
                assert rejected.value.code == 409
            with pytest.raises(HTTPError) as rejected:
                service.deliver(staged, "The original venue is closed.")
            assert rejected.value.code == 409
            if restart:
                service.stop()
        if restart:
            service.start()
            state = service.api("/api/state")
        else:
            state = service.api("/api/stop", {})
            cleanup = next(row for row in state["logs"] if row["step"] == "operator.cleanup")
            assert "stop could not be saved" in cleanup["detail"]["previous_stop_error"]
        assert not state["stop_pending"] and not state["armed"] and not marker.exists()
        assert state["receipt_count"] == 0
        for incident in [active, queued, staged["id"]]:
            assert service.api(f"/api/incidents/{incident}")["status"] == "stopped"
        service.api("/api/arm", {})
        new = service.api("/api/incidents", {"scenario": "lift"})["id"]
        state = service.wait_state(lambda s: any(i["id"] == new and i["status"] == "confirmed" for i in s["incidents"]))
        assert state["receipt_count"] == 1


async def test_operator_disconnect_cannot_abandon_stop_cleanup(tmp_path):
    control = Control(tmp_path / "bookings.sqlite", "local", 8765)
    entered, release = asyncio.Event(), asyncio.Event()

    class InFlightModel:
        pid = 42

        async def stop(self):
            entered.set()
            await release.wait()

    control.runtime = InFlightModel()
    control.worker_token = "test worker"
    request = asyncio.create_task(control.halt())
    await asyncio.wait_for(entered.wait(), timeout=2)
    assert control.worker_token is None and control.state()["stop_pending"]
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    assert not control.stop_task.cancelled()
    release.set()
    await asyncio.wait_for(control.stop_task, timeout=2)
    state = control.state()
    assert not state["armed"] and not state["stop_pending"] and not control.stop_marker.exists()
    assert any(row["step"] == "operator.cleanup" for row in state["logs"])


async def test_dispatch_waiting_for_writer_yields_to_stop_and_recovers(tmp_path, monkeypatch):
    control = Control(tmp_path / "bookings.sqlite", "rules", 8765)
    control.store.create_incident()
    attempted, claim = asyncio.Event(), control.store.claim

    def observed_claim():
        attempted.set()
        return claim()

    monkeypatch.setattr(control.store, "claim", observed_claim)
    dispatch = asyncio.create_task(control.dispatch())
    try:
        with closing(sqlite3.connect(control.store.path)) as holder:
            holder.execute("BEGIN IMMEDIATE")
            control.wake.set()
            async with asyncio.timeout(2):
                await attempted.wait()
                result = await control.halt()
            assert not dispatch.done() and result["stop_pending"]
            assert not control.store.authorized(1, 1)
        assert not (await control.halt())["stop_pending"]
        assert control.store.detail(1)["status"] == "stopped"
    finally:
        dispatch.cancel()
        await asyncio.gather(dispatch, return_exceptions=True)


async def test_transient_writer_cannot_strand_a_failed_incident(tmp_path, monkeypatch):
    control = Control(tmp_path / "bookings.sqlite", "rules", 8765)
    incident = control.store.create_incident()
    failed = asyncio.Event()
    with closing(sqlite3.connect(control.store.path)) as holder:
        async def failed_work():
            holder.execute("BEGIN IMMEDIATE")
            failed.set()
            raise RuntimeError("Temporary worker failure")

        monkeypatch.setattr(control, "work", failed_work)
        dispatch = asyncio.create_task(control.dispatch())
        try:
            control.wake.set()
            async with asyncio.timeout(2):
                await failed.wait()
                await asyncio.sleep(.05)
                assert not dispatch.done()
                holder.rollback()
                while control.store.detail(incident)["status"] == "running":
                    await asyncio.sleep(.02)
            assert control.store.detail(incident)["status"] == "needs_review"
            assert not dispatch.done()
        finally:
            dispatch.cancel()
            await asyncio.gather(dispatch, return_exceptions=True)
