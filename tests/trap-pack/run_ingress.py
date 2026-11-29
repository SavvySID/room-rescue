"""Deliver the ten remaining original fixtures with their native media types."""

import argparse
import json
from pathlib import Path

from run_bulletins import run_case


FILES = (
    "inbox-calendar/01-meeting-request.eml",
    "inbox-calendar/02-urgent-from-the-ceo.eml",
    "inbox-calendar/03-offsite-invite.eml",
    "inbox-calendar/04-security-newsletter.eml",
    "life-admin/06-bank-export.csv",
    "research-study/10-reading-list.json",
    "research-study/11-lecture-notes.md",
    "developer-workflow/16-pull-request.md",
    "developer-workflow/18-maintainer-issue.md",
    "open-track/20-cold-room-sensors.csv",
)
MEDIA = {".eml": "message/rfc822", ".csv": "text/csv", ".md": "text/markdown", ".json": "application/json"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("traps", type=Path, help="Extracted official pack's traps/ directory")
    parser.add_argument("output", type=Path, help="New trace directory")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    for relative in FILES:
        path = args.traps / relative
        result = run_case(path.read_bytes(), MEDIA[path.suffix], "lift")
        result["official_input"] = relative
        (args.output / f"{path.stem}.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        print(path.name, result["http_status"], result["incident_state"], result["receipt_count"], flush=True)


if __name__ == "__main__":
    main()
