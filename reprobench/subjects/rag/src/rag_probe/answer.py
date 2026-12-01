"""Answer node: retrieve top-k passages for questions, answer with a local LLM (greedy and sampled)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

import reproflow as rf

from .common import EMBEDDER, LLM, corpus_dir, write_summary


def main() -> None:
    p = argparse.ArgumentParser(description="RAG answer: retrieval + generation")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--index-dir", type=Path, required=True)
    p.add_argument("--output-dir", type=Path, required=True)
    p.add_argument("--questions", type=int, default=50)
    p.add_argument("--k", type=int, default=3)
    p.add_argument("--max-new-tokens", type=int, default=48)
    args = p.parse_args()
    report = rf.apply_profile()

    import faiss
    import torch
    from datasets import load_dataset
    from sentence_transformers import SentenceTransformer
    from transformers import AutoModelForCausalLM, AutoTokenizer

    device = "cuda" if torch.cuda.is_available() else "cpu"
    passages = load_dataset(corpus_dir(), "text-corpus")["passages"]
    qa = load_dataset(corpus_dir(), "question-answer")["test"].select(range(args.questions))
    index = faiss.read_index(str(args.index_dir / "index.faiss"))

    embedder = SentenceTransformer(EMBEDDER, device=device)
    q_emb = embedder.encode(list(qa["question"]), normalize_embeddings=True, convert_to_numpy=True).astype("float32")
    scores, ids = index.search(q_emb, args.k)

    tok = AutoTokenizer.from_pretrained(LLM)
    llm = AutoModelForCausalLM.from_pretrained(LLM, torch_dtype=torch.float16).to(device).eval()

    def generate(question: str, context: list[str], sample: bool) -> str:
        messages = [{"role": "system", "content": "Answer briefly, using only the context."},
                    {"role": "user", "content": "Context:\n" + "\n\n".join(context) + f"\n\nQuestion: {question}"}]
        inputs = tok.apply_chat_template(messages, add_generation_prompt=True, return_tensors="pt",
                                         return_dict=True).to(device)
        with torch.no_grad():
            out = llm.generate(**inputs, max_new_tokens=args.max_new_tokens, do_sample=sample,
                               temperature=0.7 if sample else None, top_p=0.9 if sample else None,
                               top_k=None, pad_token_id=tok.eos_token_id)
        return tok.decode(out[0, inputs["input_ids"].shape[1]:], skip_special_tokens=True).strip()

    rows = []
    for i, ex in enumerate(qa):
        context = [passages[int(j)]["passage"] for j in ids[i]]
        rows.append({"question": ex["question"], "gold": ex["answer"], "retrieved": [int(j) for j in ids[i]],
                     "greedy": generate(ex["question"], context, sample=False),
                     "sampled": generate(ex["question"], context, sample=True)})

    def contains(text: str, gold: str) -> bool:
        return gold.strip().lower() in text.lower()
    hit = np.mean([any(contains(passages[j]["passage"], r["gold"]) for j in r["retrieved"]) for r in rows])
    acc = np.mean([contains(r["greedy"], r["gold"]) for r in rows])
    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "answers.json").write_text(json.dumps(rows, indent=2) + "\n")
    write_summary(args.output_dir,
                  {"query_embeddings": q_emb.tobytes(), "retrieval": ids.tobytes(), "scores": scores.tobytes(),
                   "greedy": json.dumps([r["greedy"] for r in rows]).encode(),
                   "sampled": json.dumps([r["sampled"] for r in rows]).encode()},
                  {"retrieval_hit_rate": hit, "answer_contains_gold": acc}, {"profile": report})
