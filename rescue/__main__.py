import argparse
from pathlib import Path

from aiohttp import web

from .service import CONTROL, build_app


def main():
    parser = argparse.ArgumentParser(description="Run the Room Rescue local booking sandbox.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--model", choices=("local", "rules"),
                        help="Use the rules baseline (default) or live local inference.")
    parser.add_argument("--db", type=Path, default=Path("var/room-rescue.sqlite"))
    parser.add_argument("--model-dir", type=Path,
                        help="Use a prepared llama.cpp cache for live inference. Stop terminates the owned model.")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535.")
    if args.model_dir and args.model == "rules":
        parser.error("--model-dir cannot be used with --model rules.")
    args.db.parent.mkdir(parents=True, exist_ok=True)
    model = args.model or ("local" if args.model_dir else "rules")
    app = build_app(args.db, model, args.port, args.model_dir)
    control = app[CONTROL]
    print(f"Operator console: {control.base_url}/#operator={control.operator_token}", flush=True)
    web.run_app(app, host="127.0.0.1", port=args.port, access_log=None, print=None)


if __name__ == "__main__":
    main()
