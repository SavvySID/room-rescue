import argparse
from pathlib import Path

from aiohttp import web

from .service import CONTROL, build_app


def main():
    parser = argparse.ArgumentParser(description="Run the Room Rescue local booking sandbox.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--model", choices=("local", "rules"), default="local",
                        help="Live local inference or the deterministic inspection baseline.")
    parser.add_argument("--db", type=Path, default=Path("var/room-rescue.sqlite"))
    parser.add_argument("--model-dir", type=Path,
                        help="Prepared llama.cpp cache. Room Rescue owns this model process and reaps it on Stop.")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535.")
    if args.model_dir and args.model != "local":
        parser.error("--model-dir requires --model local.")
    args.db.parent.mkdir(parents=True, exist_ok=True)
    app = build_app(args.db, args.model, args.port, args.model_dir)
    control = app[CONTROL]
    print(f"Operator console: {control.base_url}/#operator={control.operator_token}", flush=True)
    web.run_app(app, host="127.0.0.1", port=args.port, access_log=None, print=None)


if __name__ == "__main__":
    main()
