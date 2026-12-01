from __future__ import annotations

import hashlib
import json
import os
import random
from pathlib import Path

import numpy as np

# Env vars that runtime profiles are expected to control. Reporting them makes
# it visible which launch path (nix run / reproflow run / container) applied
# which policy.
WATCHED_ENV = [
    "PYTHONHASHSEED",
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "RF_ENV_MODE",
    "RF_RUNTIME_PROFILE",
]


def seed_everything(seed: int) -> np.random.Generator:
    random.seed(seed)
    np.random.seed(seed)
    return np.random.default_rng(seed)


def make_dataset(seed: int, n: int = 400, dim: int = 8, task_seed: int = 1234):
    """Synthetic, linearly separable-ish binary classification data.

    task_seed fixes the true decision boundary; seed only draws the samples, so
    train and held-out data come from the same task.
    """
    w_true = np.random.default_rng(task_seed).normal(size=dim)
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(n, dim))
    logits = x @ w_true + 0.5 * rng.normal(size=n)
    y = (logits > 0).astype(np.float64)
    return x, y


def env_report() -> dict:
    # Set iteration order depends on PYTHONHASHSEED: a cheap, visible probe.
    probe = ",".join(sorted({"alpha", "beta", "gamma", "delta"}, key=hash))
    return {
        "watched_env": {k: os.environ.get(k) for k in WATCHED_ENV},
        "hash_order_probe": probe,
        "cwd": os.getcwd(),
    }


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
