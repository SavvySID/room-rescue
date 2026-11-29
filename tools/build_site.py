"""Export the public explainer, illustration and muted browser recording."""

import argparse
import shutil
from pathlib import Path

from rescue.public_site import ROOT, SITE_FILES


def build_site(output: Path) -> None:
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
        shutil.copyfile(source, output / name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/site")
    args = parser.parse_args()
    try:
        build_site(args.output)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Site export failed: {error}\n")
    print(f"Public site written to {args.output.resolve()}")
