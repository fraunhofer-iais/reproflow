"""Evaluate the threshold classifier on fresh synthetic data."""
import json
import os
import random

from parmatoy.common import data_dir, write_json


def main() -> None:
    model = json.loads((data_dir() / "in" / "model.json").read_text())
    rng = random.Random(int(os.environ.get("EVAL_SEED", "1000")))
    xs = [rng.gauss(0.0, 1.0) for _ in range(500)] + [rng.gauss(2.0, 1.0) for _ in range(500)]
    ys = [0] * 500 + [1] * 500
    acc = sum((x > model["threshold"]) == bool(y) for x, y in zip(xs, ys)) / len(xs)
    write_json(data_dir() / "out" / "eval_metrics.json", {"accuracy": acc, "threshold": model["threshold"]})
    print(f"accuracy={acc:.4f}")


if __name__ == "__main__":
    main()
