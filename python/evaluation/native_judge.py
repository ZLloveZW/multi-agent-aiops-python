"""Isolated bridge to the unmodified upstream HolmesGPT LLM-as-a-Judge classifier."""

import json
import sys
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "third_party" / "rca-engine"))


def main():
    from tests.llm.utils.classifiers import evaluate_correctness

    cases = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    scores = []
    for item in cases:
        result = evaluate_correctness(item["expected_output"], item["output"], None, Mock())
        if result.score not in (0, 1):
            raise ValueError("Missing binary judgment")
        scores.append(int(result.score))
    print(json.dumps(scores))


if __name__ == "__main__":
    main()
