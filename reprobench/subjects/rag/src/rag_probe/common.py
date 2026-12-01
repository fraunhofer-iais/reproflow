"""Shared by the RAG nodes: pinned inputs, hashing, output files."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

EMBEDDER = "sentence-transformers/all-MiniLM-L6-v2"
LLM = "Qwen/Qwen2.5-0.5B-Instruct"


def corpus_dir() -> str:
    """The pinned rag-mini-wikipedia dataset (reproflow artifact `wiki`, offline)."""
    return os.environ["WIKI_DIR"]


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_summary(out_dir: Path, components: dict[str, bytes], metrics: dict[str, float], extra: dict) -> None:
    """summary.json: per component a 48-bit hash prefix as a number (reprobench compares numeric
    metrics) plus metrics; probe.json: full hashes and details."""
    out_dir.mkdir(parents=True, exist_ok=True)
    hashes = {name: digest(data) for name, data in components.items()}
    train = {f"hash_{n}": int(h[:12], 16) for n, h in hashes.items()} | {k: float(v) for k, v in metrics.items()}
    (out_dir / "summary.json").write_text(json.dumps({"train": train}, indent=2, sort_keys=True) + "\n")
    (out_dir / "probe.json").write_text(json.dumps({"hashes": hashes, "metrics": metrics, **extra},
                                                   indent=2, sort_keys=True, default=str) + "\n")
    print(json.dumps(hashes, sort_keys=True))
