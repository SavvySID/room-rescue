import secrets

import pytest
from aiohttp.test_utils import TestClient, TestServer

from rescue import hosted
from rescue.hosted import build_hosted_app, main
from tools.build_site import build_site


@pytest.mark.parametrize(("requested", "expected"), [(None, "127.0.0.1"), ("0.0.0.0", "0.0.0.0")])
def test_hosted_binds_to_loopback_unless_configured(monkeypatch, tmp_path, requested, expected):
    site = tmp_path / "site"
    build_site(site)
    monkeypatch.setenv("ROOM_RESCUE_PUBLIC_ORIGIN", "https://desk.example.org")
    monkeypatch.setenv("ROOM_RESCUE_OPERATOR_TOKEN", secrets.token_urlsafe(32))
    monkeypatch.setenv("ROOM_RESCUE_DATABASE", str(tmp_path / "bookings.sqlite"))
    monkeypatch.setenv("ROOM_RESCUE_SITE_DIR", str(site))
    monkeypatch.setenv("ROOM_RESCUE_MODEL", "rules")
    if requested is None:
        monkeypatch.delenv("ROOM_RESCUE_BIND", raising=False)
    else:
        monkeypatch.setenv("ROOM_RESCUE_BIND", requested)
    listeners = []
    monkeypatch.setattr(hosted.web, "run_app", lambda app, *, host, **kwargs: listeners.append(host))
    main()
    assert listeners == [expected]


def test_hosted_refuses_empty_bind(monkeypatch):
    monkeypatch.setenv("ROOM_RESCUE_BIND", "")
    with pytest.raises(SystemExit, match="ROOM_RESCUE_BIND"):
        main()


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


@pytest.mark.parametrize("site_origin", [
    "http://127.0.0.1", "//example.org", "https://user@example.org",
    "https://example.org/redirect", "https://example.org/?next=x", "https://example.org/#faq",
])
def test_hosted_rejects_invalid_visitor_origin(monkeypatch, tmp_path, site_origin):
    monkeypatch.setenv("ROOM_RESCUE_PUBLIC_ORIGIN", "https://desk.example.org")
    monkeypatch.setenv("ROOM_RESCUE_OPERATOR_TOKEN", secrets.token_urlsafe(32))
    monkeypatch.setenv("ROOM_RESCUE_MODEL", "rules")
    monkeypatch.setenv("ROOM_RESCUE_DATABASE", str(tmp_path / "bookings.sqlite"))
    monkeypatch.setenv("ROOM_RESCUE_SITE_ORIGIN", site_origin)
    with pytest.raises(SystemExit, match="ROOM_RESCUE_SITE_ORIGIN"):
        main()
    assert not (tmp_path / "bookings.sqlite").exists()


@pytest.mark.parametrize(("site_origin", "destination"), [
    (None, "/"), ("https://desk.example.org/", "/"),
    ("https://Visit.example.org:443/", "https://visit.example.org/"),
])
async def test_guide_returns_to_configured_home(tmp_path, unused_tcp_port, site_origin, destination):
    site = tmp_path / "site"
    build_site(site)
    app = build_hosted_app(
        "https://desk.example.org", secrets.token_urlsafe(32), tmp_path / "db.sqlite",
        unused_tcp_port, "rules", None, site, site_origin=site_origin,
    )
    async with TestClient(TestServer(app), headers={"Host": "desk.example.org"}) as client:
        for path in ("/about", "/about/?next=https://untrusted.example"):
            response = await client.get(path, allow_redirects=False)
            assert response.status == 302
            # A fragment-free Location lets the browser retain the requested FAQ or how-to anchor.
            assert response.headers["Location"] == destination
        desk = await client.get("/desk", allow_redirects=False)
        assert desk.headers["Location"] == "/desk/"
