"""Shared by every probe node: arguments, hashing, output files."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import reproflow as rf


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="reproflow profile probe")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    return parser.parse_args()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write(out_dir: Path, components: dict[str, bytes], metrics: dict[str, float], report: dict) -> None:
    """summary.json: per component a 48-bit hash prefix as a number (reprobench compares
    numeric metrics), plus task metrics; probe.json: full hashes and the SDK's report."""
    out_dir.mkdir(parents=True, exist_ok=True)
    hashes = {name: digest(data) for name, data in components.items()}
    train = {f"hash_{name}": int(h[:12], 16) for name, h in hashes.items()}
    train.update({k: float(v) for k, v in metrics.items()})
    (out_dir / "summary.json").write_text(json.dumps({"train": train}, indent=2, sort_keys=True) + "\n")
    (out_dir / "probe.json").write_text(json.dumps(
        {"hashes": hashes, "metrics": metrics, "profile": report}, indent=2, sort_keys=True, default=str) + "\n")
    print(json.dumps(hashes, sort_keys=True))


def main() -> None:
    from .work import run
    args = parse_args()
    report = rf.apply_profile()
    components, metrics = run(args)
    write(args.output_dir, components, metrics, report)
