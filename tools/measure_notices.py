"""Compare live and rules decisions on the separately frozen facilities bulletins."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path

from rescue.model import INSTRUCTION, classify_notice


async def measure(output):
    dataset = Path(__file__).resolve().parents[1] / "tests/model_independent.json"
    dataset_text = dataset.read_text(encoding="utf-8")
    cases = json.loads(dataset_text)
    report = {"dataset_lf_sha256": hashlib.sha256(dataset_text.encode()).hexdigest(),
              "instruction_sha256": hashlib.sha256(INSTRUCTION.encode()).hexdigest(),
              "case_count": len(cases), "modes": {}}
    for mode in ("local", "rules"):
        observations = []
        for case in cases:
            decision = await classify_notice(case["notice"], ["EVT-0001"], mode=mode)
            observations.append({"name": case["name"], "expected": case["action"], **decision})
        if mode == "local" and not any(row["usage"].get("completion_tokens") for row in observations):
            raise RuntimeError("No live classification was observed. Check the shared model server.")
        totals = {expected: sum(row["action"] == expected and row["expected"] == expected
                                for row in observations) for expected in ("inspect", "review")}
        report["modes"][mode] = {"correct": sum(totals.values()), "correct_by_expected": totals,
                                  "observations": observations}
        print(mode, totals, "correct", sum(totals.values()), "of", len(cases))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    asyncio.run(measure(parser.parse_args().output))
