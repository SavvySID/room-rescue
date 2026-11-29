"""Reproduce the frozen, paired notice study using a full Git clone and prepared model cache.

uv run python -m tools.measure_fresh_notices --model-dir <cache> --output var/fresh-pair.json
"""

import argparse
import asyncio
from collections import Counter
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import subprocess
import time
from types import ModuleType
from unittest.mock import patch

import aiohttp

from rescue import model
from rescue.runtime import OwnedModel


ROOT = Path(__file__).resolve().parents[1]
BASE_REV = "d65a7d3d28d1d154b2ab3027213bb0a20ad825ef"
BASE_SHA = "dff9b91a9d8cf19e34b6a013e85aac1737197b8ef1dea3d2a199099d9c20bdba"
FROZEN_REV = "3f1476c9ffcfc1e2f737220bb7cee98c3c54681d"
FROZEN_SHA = "48e9821db7c79d98a3de4d142b3f35df35a370cf3e6bb2c3ee648be3c1f9a4da"
DATA_SHA = "016421816482bf1193760b66ac2bd9e060e2209cac1e3537bbc4a4b1c6dce90f"
WEIGHT_SHA = "6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e"
EVENT_ID, EVENT_NAME, ROOM_NAME = "EVT-0001", "Design Workshop", "Orchid Hall"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def archived_module(revision, path, expected_hash):
    data = subprocess.check_output(["git", "show", f"{revision}:{path}"], cwd=ROOT)
    normalized = data.replace(b"\r\n", b"\n")
    if sha(normalized) != expected_hash:
        raise ValueError(f"{path} differs from its frozen source")
    module = ModuleType(Path(path).stem)
    exec(compile(normalized, path, "exec"), module.__dict__)
    return module


async def run_arm(arm, rows, model_dir, baseline, frozen):
    """Start each arm with its own authenticated local inference process."""
    runtime = OwnedModel(model_dir)
    answers = []
    payloads = []
    original_post = aiohttp.ClientSession.post

    def record_post(session, url, *args, **kwargs):
        if str(url).endswith("/v1/chat/completions"):
            encoded = json.dumps(kwargs["json"], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            payloads.append(sha(encoded.encode()))
        return original_post(session, url, *args, **kwargs)

    try:
        port = await runtime.start()
        access = {"model_port": port, "model_api_key": runtime.api_key}
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {runtime.api_key}"}, trust_env=False) as session:
            for case in rows:
                note = case["notice"]
                payloads.clear()
                with patch.object(aiohttp.ClientSession, "post", record_post):
                    if arm == "frozen":
                        result = await frozen.predict(session, note, EVENT_NAME, ROOM_NAME, EVENT_ID, port=port)
                        action = result["decision"]
                    else:
                        classifier = baseline.classify_notice if arm == "historical" else model.classify_notice
                        context = {} if arm == "historical" else {"event_name": EVENT_NAME, "room_name": ROOM_NAME}
                        result = await classifier(note, [EVENT_ID], mode="local", **access, **context)
                        action = result["action"]
                        if result["event_id"] != (EVENT_ID if action == "inspect" else None):
                            raise ValueError("Classifier returned an inconsistent event binding")
                if action not in {"inspect", "review"} or len(payloads) > 1:
                    raise ValueError("Unexpected classifier output or call count")
                if payloads and not result.get("usage", {}).get("completion_tokens"):
                    raise RuntimeError("Inference was attempted without a completed model response")
                answers.append((action, payloads[0] if payloads else None))
    finally:
        await runtime.stop()
    return answers


def metrics(rows, arm):
    counts = Counter((row["expected"], row[arm]) for row in rows)
    ti, tr = counts["inspect", "inspect"], counts["review", "review"]
    return {"correct": ti + tr, "true_inspections": ti, "false_inspections": counts["review", "inspect"],
            "true_reviews": tr, "false_reviews": counts["inspect", "review"]}


async def measure(model_dir):
    data = (ROOT / "tests/model_fresh.json").read_bytes().replace(b"\r\n", b"\n")
    if sha(data) != DATA_SHA:
        raise ValueError("Dataset differs from its preregistered bytes")
    with (model_dir / "qwen2.5-1.5b-instruct-q4_k_m.gguf").open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != WEIGHT_SHA:
            raise ValueError("Use the documented model weights")
    baseline = archived_module(BASE_REV, "rescue/model.py", BASE_SHA)
    frozen = archived_module(FROZEN_REV, "tests/frozen_notice_candidate.py", FROZEN_SHA)
    cases = json.loads(data)
    report = {
        "started_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "task": "Decide whether the assigned event appears displaced and merits inspecting the authorized alternatives. This study measures notice classification before the independent booking permission check.",
        "scope": "One fixed sandbox event and room, 24 synthetic English notices, 12 labeled for each action. The test measures these decisions on a single model and machine.",
        "selection": "24 labeled cases were frozen before candidate selection. Candidate was selected on earlier examples using Qwen2.5-1.5B-Instruct Q4_K_M and a fixed log(0.90) acceptance threshold for Yes. This threshold is an uncalibrated model score.",
        "gate": "More correct decisions, more genuine closures inspected, and no increase in false inspections on these cases.",
        "historical_revision": BASE_REV, "historical_source_lf_sha256": BASE_SHA,
        "frozen_candidate_archive_revision": FROZEN_REV,
        "frozen_candidate_lf_sha256": FROZEN_SHA, "dataset_lf_sha256": DATA_SHA,
        "production_source_lf_sha256": sha(Path(model.__file__).read_bytes().replace(b"\r\n", b"\n")),
        "model_weights_sha256": WEIGHT_SHA, "model_runtime": "llama.cpp b12845",
        "context": {"event_id": EVENT_ID, "event_name": EVENT_NAME, "room_name": ROOM_NAME},
        "historical_context": "The released classifier received the assigned ID and the notice.",
        "evaluation_timing": "Per-arm seconds include model startup and teardown on this Windows machine. Independent repeats may vary.",
        "elapsed_s": {},
    }
    arms = {}
    for arm in ("historical", "frozen", "production"):
        start = time.monotonic()
        arms[arm] = await run_arm(arm, cases, model_dir, baseline, frozen)
        report["elapsed_s"][arm] = round(time.monotonic() - start, 3)
    paired = []
    for case, old_result, frozen_result, prod_result in zip(cases, arms["historical"], arms["frozen"], arms["production"], strict=True):
        paired.append({"case": case["name"], "expected": case["action"], "historical": old_result[0],
                       "frozen": frozen_result[0], "production": prod_result[0],
                       "same_payload": frozen_result[1] == prod_result[1],
                       "model_called": prod_result[1] is not None})
    before, after = metrics(paired, "historical"), metrics(paired, "production")
    report.update(case_count=len(paired), historical=before, frozen=metrics(paired, "frozen"), production=after,
        matching_payloads=sum(x["same_payload"] for x in paired),
        production_inference_calls=sum(x["model_called"] for x in paired),
        shared_prechecks=sum(x["same_payload"] and not x["model_called"] for x in paired),
        matching_decisions=sum(x["frozen"] == x["production"] for x in paired),
        improved=sum(x["historical"] != x["expected"] == x["production"] for x in paired),
        regressed=sum(x["historical"] == x["expected"] != x["production"] for x in paired),
        meets_gate=(after["correct"] > before["correct"] and after["true_inspections"] > before["true_inspections"]
                    and after["false_inspections"] <= before["false_inspections"]), observations=paired)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="A new JSON file for this measurement")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output path to preserve existing measurements.")
    report = asyncio.run(measure(args.model_dir))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8", newline="\n") as output:
        json.dump(report, output, indent=2)
        output.write("\n")
    print(f"{report['case_count']} cases, {report['matching_decisions']} matching frozen/production decisions,"
          f" {report['matching_payloads']} matching requests or prechecks")
