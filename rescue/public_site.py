"""Files a visitor can download from the public Room Rescue website."""

from html import escape
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
GUIDE_CSP = "default-src 'none'; style-src 'self'; img-src 'self'; media-src 'self'; base-uri 'none'; form-action 'none'"
SITE_FILES = {
    "index.html": ROOT / "site/index.html",
    "launch.html": ROOT / "site/launch.html",
    "near-miss.html": ROOT / "site/near-miss.html",
    "assets/site.css": ROOT / "site/site.css",
    "assets/campus-model.webp": ROOT / "rescue/static/campus-model.webp",
    "assets/console.png": ROOT / "demo/console.png",
    "assets/room-rescue.mp4": ROOT / "demo/room-rescue.mp4",
    "assets/near-miss-route-replay.json": ROOT / "traces/near-miss-route-replay.json",
    "assets/route-language-regressions.json": ROOT / "traces/route-language-regressions.json",
}


def guide_html(path: Path, desk_url: str) -> str:
    link = f'<a class="desk-link" href="{escape(desk_url, quote=True)}">Start AI agent</a>'
    page = path.read_text(encoding="utf-8")
    head, slot, tail = page.partition("<!-- operator-desk -->")
    if not slot:
        return page
    # A hosted desk can reuse a static export previously linked to another origin.
    tail = tail.split("<!-- /operator-desk -->", 1)[-1]
    return f"{head}{slot}{link}<!-- /operator-desk -->{tail}"
