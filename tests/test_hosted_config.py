import secrets

import pytest

from rescue.hosted import main


@pytest.mark.parametrize("key", [None, "too-short", "contains spaces " * 3])
def test_hosted_refuses_missing_or_invalid_operator_key(monkeypatch, tmp_path, key):
    monkeypatch.setenv("ROOM_RESCUE_PUBLIC_ORIGIN", "https://rooms.example.org")
    monkeypatch.setenv("ROOM_RESCUE_DATABASE", str(tmp_path / "bookings.sqlite"))
    if key is None:
        monkeypatch.delenv("ROOM_RESCUE_OPERATOR_TOKEN", raising=False)
    else:
        monkeypatch.setenv("ROOM_RESCUE_OPERATOR_TOKEN", key)
    with pytest.raises(SystemExit, match="ROOM_RESCUE_OPERATOR_TOKEN"):
        main()
    assert not (tmp_path / "bookings.sqlite").exists()


def test_hosted_default_requires_prepared_local_model(monkeypatch, tmp_path):
    monkeypatch.setenv("ROOM_RESCUE_PUBLIC_ORIGIN", "https://rooms.example.org")
    monkeypatch.setenv("ROOM_RESCUE_OPERATOR_TOKEN", secrets.token_urlsafe(32))
    monkeypatch.setenv("ROOM_RESCUE_DATABASE", str(tmp_path / "bookings.sqlite"))
    monkeypatch.delenv("ROOM_RESCUE_MODEL", raising=False)
    monkeypatch.setenv("ROOM_RESCUE_MODEL_DIR", str(tmp_path / "empty-cache"))
    with pytest.raises(SystemExit, match="ROOM_RESCUE_MODEL_DIR"):
        main()
    assert not (tmp_path / "bookings.sqlite").exists()
