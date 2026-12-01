"""Fit a toy model: the mean of noisy samples. Reads the seed from RF_SEED."""
import argparse
import os
import random
from pathlib import Path

import yaml
from tabulate import tabulate


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out-dir", default="out")
    args = p.parse_args()
    seed = int(os.environ.get("RF_SEED", "0"))
    rng = random.Random(seed)
    samples = [rng.gauss(3.0, 1.0) for _ in range(1000)]
    model = {"seed": seed, "mean": round(sum(samples) / len(samples), 6), "n": len(samples)}
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "model.yaml").write_text(yaml.safe_dump(model, sort_keys=True))
    print(tabulate(model.items(), headers=["key", "value"]))


if __name__ == "__main__":
    main()
