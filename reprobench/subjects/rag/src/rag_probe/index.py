"""Index node: embed the corpus on the GPU, build an exact FAISS inner-product index."""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np

import reproflow as rf

from .common import EMBEDDER, corpus_dir, write_summary


def main() -> None:
    p = argparse.ArgumentParser(description="RAG index: embeddings + FAISS")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--index-dir", type=Path, required=True)
    p.add_argument("--batch-size", type=int, default=64)
    args = p.parse_args()
    report = rf.apply_profile()

    import faiss
    import torch
    from datasets import load_dataset
    from sentence_transformers import SentenceTransformer

    passages = load_dataset(corpus_dir(), "text-corpus")["passages"]
    texts = list(passages["passage"])
    model = SentenceTransformer(EMBEDDER, device="cuda" if torch.cuda.is_available() else "cpu")
    emb = model.encode(texts, batch_size=args.batch_size, normalize_embeddings=True, convert_to_numpy=True).astype("float32")
    index = faiss.IndexFlatIP(emb.shape[1])
    index.add(emb)

    args.index_dir.mkdir(parents=True, exist_ok=True)
    faiss.write_index(index, str(args.index_dir / "index.faiss"))
    np.save(args.index_dir / "embeddings.npy", emb)
    (args.index_dir / "ids.txt").write_text("\n".join(str(i) for i in passages["id"]) + "\n")
    write_summary(args.index_dir, {"embeddings": emb.tobytes()},
                  {"passages": len(texts), "dim": emb.shape[1]}, {"profile": report})
