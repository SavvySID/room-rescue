import os
import subprocess
import sys
from pathlib import Path

import pytest

from rescue.public_site import ROOT, SITE_FILES, guide_html
from tools.build_site import build_site


def test_vercel_build_links_desk_only_when_configured(tmp_path: Path) -> None:
    output = tmp_path / "site"
    env = {
        **os.environ,
        "ROOM_RESCUE_BACKEND_ORIGIN": "https://rooms.example.test:9443/",
        "ROOM_RESCUE_OPERATOR_TOKEN": "test-value-that-must-stay-on-the-server",
    }
    subprocess.run(
        [sys.executable, "-m", "tools.build_site", "--output", str(output)],
        cwd=ROOT, env=env, check=True, capture_output=True,
    )
    index = output / "index.html"
    page = index.read_text(encoding="utf-8")
    assert 'href="https://rooms.example.test:9443/desk/#sign-in"' in page
    relay = output / "launch.html"
    assert 'href="https://rooms.example.test:9443/desk/#sign-in"' in relay.read_text(encoding="utf-8")
    assert page.count('class="desk-link"') == 1
    assert all(env["ROOM_RESCUE_OPERATOR_TOKEN"] not in path.read_text(encoding="utf-8") for path in (index, relay))
    assert {f.relative_to(output).as_posix() for f in output.rglob("*") if f.is_file()} == set(SITE_FILES)

    hosted_page = guide_html(index, "/desk/#sign-in")
    assert 'href="/desk/#sign-in"' in hosted_page
    assert "rooms.example.test" not in hosted_page
    assert hosted_page.count('class="desk-link"') == 1

    build_site(output)
    assert index.read_bytes() == SITE_FILES["index.html"].read_bytes()
    assert relay.read_bytes() == SITE_FILES["launch.html"].read_bytes()


@pytest.mark.parametrize("origin", [
    "http://rooms.example.test",
    "https://operator@rooms.example.test",
    "https://rooms.example.test/desk/",
    "https://rooms.example.test?operator=value",
    "https://rooms.example.test/#operator=value",
    "https://rooms.example.test:99999",
    "https://rooms.example.test:0",
    r"https://rooms.example.test\other",
])
def test_invalid_desk_origin_cannot_enter_export(tmp_path: Path, origin: str) -> None:
    output = tmp_path / "site"
    with pytest.raises(ValueError):
        build_site(output, origin)
    assert not output.exists()
