from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np

from toyclf.common import make_dataset, sha256_file, write_json


def main() -> None:
    parser = argparse.ArgumentParser(prog="evaluate", description="Evaluate a toy model on held-out data.")
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--threshold", type=float, default=0.5)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()

    model_path = args.model.resolve()
    w = np.load(model_path)
    x, y = make_dataset(seed=99)
    pred = (1.0 / (1.0 + np.exp(-(x @ w)))) > args.threshold
    acc = float((pred == y).mean())
    write_json(
        args.out_dir.resolve() / "eval_metrics.json",
        {
            "threshold": args.threshold,
            "eval_accuracy": acc,
            "model_sha256": sha256_file(model_path),
        },
    )
    print(f"eval_accuracy={acc:.4f}")


if __name__ == "__main__":
    main()
