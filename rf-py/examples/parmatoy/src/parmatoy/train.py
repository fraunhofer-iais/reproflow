"""Fit a 1-d threshold classifier on synthetic data."""
import os
import random

from parmatoy.common import data_dir, write_json


def main() -> None:
    seed = int(os.environ.get("RF_SEED", "0"))
    rng = random.Random(seed)
    xs = [rng.gauss(0.0, 1.0) for _ in range(200)] + [rng.gauss(2.0, 1.0) for _ in range(200)]
    ys = [0] * 200 + [1] * 200
    best = max((sum((x > t) == bool(y) for x, y in zip(xs, ys)), t) for t in sorted(xs))
    model = {"threshold": round(best[1], 6), "seed": seed}
    out = data_dir() / "out"
    write_json(out / "model.json", model)
    write_json(out / "train_metrics.json", {"train_accuracy": best[0] / len(xs), "n": len(xs)})
    print(f"seed={seed} threshold={model['threshold']} train_accuracy={best[0] / len(xs):.4f}")


if __name__ == "__main__":
    main()
