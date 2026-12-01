"""Ask a chat model a few questions (one answer streamed) and fetch a model's metadata over HTTPS."""
import argparse
import json
from pathlib import Path

import httpx
import requests
from openai import OpenAI

MODEL = "gpt-4o-mini-2024-07-18"
HUB = "https://huggingface.co/api/models/sentence-transformers-testing/stsb-bert-tiny-safetensors"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default="out")
    args = parser.parse_args()

    client = OpenAI()  # OPENAI_BASE_URL and OPENAI_API_KEY from the environment
    answers = []
    for question in ["What is reproducibility?", "Name a prime.", "Name a prime."]:
        reply = client.chat.completions.create(model=MODEL, temperature=1.0,
                                               messages=[{"role": "user", "content": question}])
        answers.append(reply.choices[0].message.content)
    stream = client.chat.completions.create(model=MODEL, stream=True,
                                            messages=[{"role": "user", "content": "Count to three."}])
    answers.append("".join(chunk.choices[0].delta.content or "" for chunk in stream if chunk.choices))

    hub = {"httpx": httpx.get(HUB, timeout=30).json()["sha"], "requests": requests.get(HUB, timeout=30).json()["sha"]}

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "answers.json").write_text(json.dumps({"answers": answers, "hub": hub}, indent=2) + "\n")
    for a in answers:
        print("answer:", a)
    print("hub:", hub)
    return 0
