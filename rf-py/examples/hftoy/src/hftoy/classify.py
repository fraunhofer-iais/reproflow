"""Classify movie reviews as positive/negative: k nearest neighbours on sentence embeddings."""
import argparse
import hashlib
import json
import os  # noqa: F401 (the README's Set up switches load_dataset to os.environ)
from pathlib import Path

import numpy as np
from datasets import load_dataset
from sentence_transformers import SentenceTransformer

MODEL = "sentence-transformers-testing/stsb-bert-tiny-safetensors"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default="out")
    parser.add_argument("--train", type=int, default=400)
    parser.add_argument("--test", type=int, default=200)
    parser.add_argument("--k", type=int, default=7)
    args = parser.parse_args()

    reviews = load_dataset("cornell-movie-review-data/rotten_tomatoes")
    train = reviews["train"].shuffle(seed=0).select(range(args.train))
    test = reviews["test"].shuffle(seed=0).select(range(args.test))

    model = SentenceTransformer(MODEL, device="cpu")
    emb_train = model.encode(train["text"], normalize_embeddings=True)
    emb_test = model.encode(test["text"], normalize_embeddings=True)

    nearest = np.argsort(-(emb_test @ emb_train.T), axis=1)[:, :args.k]
    votes = np.asarray(train["label"])[nearest].mean(axis=1)
    accuracy = float(((votes > 0.5) == np.asarray(test["label"])).mean())
    digest = hashlib.sha256(np.round(emb_test, 5).tobytes()).hexdigest()[:16]

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "metrics.json").write_text(json.dumps({"accuracy": accuracy, "embeddings_sha256": digest}, indent=2) + "\n")
    print(f"accuracy={accuracy:.4f} embeddings_sha256={digest}")
    return 0
