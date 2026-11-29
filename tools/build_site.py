"""Export the public explainer, illustration and muted browser recording."""

import argparse
import os
import re
import shutil
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

from rescue.public_site import ROOT, SITE_FILES, guide_html


def build_site(output: Path, backend_origin: str = "") -> None:
    pages = {}
    if backend_origin:
        if not re.fullmatch(r"https://(?:[a-zA-Z0-9.-]+|\[[a-fA-F0-9:]+\])(?::[0-9]{1,5})?/?", backend_origin):
            raise ValueError("ROOM_RESCUE_BACKEND_ORIGIN must be a bare HTTPS origin without credentials, path, query or fragment.")
        if urlsplit(backend_origin).port == 0:
            raise ValueError("ROOM_RESCUE_BACKEND_ORIGIN must use a valid port.")
        desk = backend_origin.rstrip("/") + "/desk/#sign-in"
        pages["index.html"] = guide_html(SITE_FILES["index.html"], desk)
        launch = SITE_FILES["launch.html"].read_text(encoding="utf-8")
        href = escape(desk, quote=True)
        pages["launch.html"] = launch.replace("<!-- launch-redirect -->",
            f'<meta http-equiv="refresh" content="0;url={href}">').replace("<!-- launch-action -->",
            f'<p><a class="watch" href="{href}">Continue to the operator desk</a></p>')
    output = output.resolve()
    allowed = {*SITE_FILES, "assets"}
    for path in output.rglob("*"):
        if path.is_symlink() or path.relative_to(output).as_posix() not in allowed:
            raise ValueError("Choose an empty output directory or a previous Room Rescue site export.")
    for source in SITE_FILES.values():
        if not source.is_file():
            raise FileNotFoundError(source)
    (output / "assets").mkdir(parents=True, exist_ok=True)
    for name, source in SITE_FILES.items():
        if name in pages:
            (output / name).write_text(pages[name], encoding="utf-8")
        else:
            shutil.copyfile(source, output / name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/site")
    args = parser.parse_args()
    try:
        build_site(args.output, os.environ.get("ROOM_RESCUE_BACKEND_ORIGIN", ""))
    except (OSError, ValueError) as error:
        parser.exit(1, f"Site export failed: {error}\n")
    print(f"Public site written to {args.output.resolve()}")
