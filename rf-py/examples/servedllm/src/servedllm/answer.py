"""The client node: asks the served LLM a few questions and writes the answers.

It takes the service's URL from LLM_BASE_URL (reproflow connects it to the service,
records the traffic and can replay it without the service).
"""
import argparse
import json
import os
import urllib.request
from pathlib import Path

QUESTIONS = [
    "Explain in two sentences what reproducibility means in machine learning.",
    "List three prime numbers greater than 100.",
    "Write a haiku about a GPU.",
]


def ask(base: str, question: str) -> str:
    body = {"model": "local", "messages": [{"role": "user", "content": question}],
            "temperature": 0, "seed": 7, "max_tokens": 96}
    req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as resp:
        return json.load(resp)["choices"][0]["message"]["content"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="answers.json")
    args = parser.parse_args()
    base = os.environ["LLM_BASE_URL"]
    answers = [{"question": q, "answer": ask(base, q)} for q in QUESTIONS]
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(answers, indent=2) + "\n")
    return 0
