from contextlib import asynccontextmanager

from rescue.service import CONTROL, build_app, lifecycle
from rescue.store import Store


async def test_recovered_stop_cannot_attest_to_previous_process_cleanup(tmp_path):
    database = tmp_path / "bookings.sqlite"
    before = Store(database)
    incident = before.create_incident()
    assert before.claim()[0] == incident

    app = build_app(database, "local", 8765, model_dir=tmp_path)
    # The preceding coordinator can stop after this app is constructed, before ownership transfers.
    (tmp_path / "bookings.sqlite.stop-pending").touch()
    async with asynccontextmanager(lifecycle)(app):
        control = app[CONTROL]
        state = control.state()
        assert not state["armed"] and not state["stop_pending"]
        assert control.store.detail(incident)["status"] == "stopped"
        assert state["receipt_count"] == 0
        cleanup, = [row["detail"] for row in state["logs"] if row["step"] == "operator.cleanup"]
        assert cleanup["recovered_marker"] is True
        assert cleanup["model_process"] == "prior process exit unknown"
        assert cleanup["reaped_pid"] is None
        assert "write_barrier_ms" not in cleanup and "cleanup_ms" not in cleanup
        assert 0 <= cleanup["recovery_write_ms"] <= cleanup["recovery_cleanup_ms"]
        assert state["stop_write_ms"] is None and state["stop_cleanup_ms"] is None
