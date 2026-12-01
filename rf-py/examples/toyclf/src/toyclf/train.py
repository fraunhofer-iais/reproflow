from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from toyclf.common import env_report, make_dataset, seed_everything, sha256_file, write_json


def _sigmoid(z):
    return 1.0 / (1.0 + np.exp(-z))


def main() -> None:
    parser = argparse.ArgumentParser(prog="train", description="Train a toy logistic regression.")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--epochs", type=int, default=200)
    parser.add_argument("--lr", type=float, default=0.1)
    parser.add_argument("--config", type=Path, help="JSON with epochs and lr (overrides --epochs/--lr)")
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.config:
        config = json.loads(args.config.read_text())
        args.epochs, args.lr = config.get("epochs", args.epochs), config.get("lr", args.lr)

    rng = seed_everything(args.seed)
    x, y = make_dataset(seed=1234)  # dataset fixed, training seed varies
    order = rng.permutation(len(y))
    x, y = x[order], y[order]
    w = rng.normal(scale=0.01, size=x.shape[1])

    for _ in range(args.epochs):
        grad = x.T @ (_sigmoid(x @ w) - y) / len(y)
        w -= args.lr * grad

    acc = float(((_sigmoid(x @ w) > 0.5) == y).mean())
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    model_path = out / "model.npy"
    np.save(model_path, w)
    write_json(
        out / "train_metrics.json",
        {
            "seed": args.seed,
            "epochs": args.epochs,
            "lr": args.lr,
            "train_accuracy": acc,
            "model_sha256": sha256_file(model_path),
        },
    )
    # What the process saw (env, Python's hash order, cwd): its own file, so the metrics only
    # depend on the computation. Without a profile, PYTHONHASHSEED is random: this file differs
    # between runs while the model and the metrics don't.
    write_json(out / "runtime_probe.json", env_report())
    print(f"train_accuracy={acc:.4f} model={model_path}")


if __name__ == "__main__":
    main()
