"""The client node: retrieve passages for each question, ask the served LLM, write the answers.

Retrieval is plain word overlap (deterministic, no model). The LLM is a service: reproflow
passes its URL in LLM_BASE_URL, records the traffic and can replay it without the service.
"""
import argparse
import json
import os
import re
import urllib.request
from pathlib import Path

from .corpus import PASSAGES, QUESTIONS

STOP = {"the", "a", "an", "of", "in", "do", "does", "is", "how", "why", "what", "where", "to", "and", "each", "other"}


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]+", text.lower()) if w not in STOP}


def retrieve(question: str, k: int = 2) -> list[str]:
    q = words(question)
    ranked = sorted(PASSAGES, key=lambda pid: (-len(q & words(PASSAGES[pid])), pid))
    return ranked[:k]


def ask(base: str, question: str, passages: list[str]) -> str:
    context = "\n".join(f"[{pid}] {PASSAGES[pid]}" for pid in passages)
    body = {"model": "local", "temperature": 0, "seed": 7, "max_tokens": 80,
            "messages": [{"role": "system", "content": "Answer in one sentence using only the context."},
                         {"role": "user", "content": f"Context:\n{context}\n\nQuestion: {question}"}]}
    req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=900) as resp:
        return json.load(resp)["choices"][0]["message"]["content"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", default="out")
    args = parser.parse_args()
    base = os.environ["LLM_BASE_URL"]
    results = []
    for q in QUESTIONS:
        passages = retrieve(q)
        results.append({"question": q, "passages": passages, "answer": ask(base, q, passages)})
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "answers.json").write_text(json.dumps(results, indent=2) + "\n")
    return 0
