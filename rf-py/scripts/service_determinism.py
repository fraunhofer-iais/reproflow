"""Measure whether a served LLM gives identical answers to identical requests.

    python3 service_determinism.py BASE_URL [--rounds 3] [--out report.json]

BASE_URL is an OpenAI-compatible endpoint (e.g. a `reproflow serve` gateway + /v1). Each
probe prompt is sent several times in three conditions:

  sequential   one request at a time
  concurrent   all probe prompts at once
  with-noise   all probe prompts at once, together with other (longer) prompts

and every answer is compared with the first sequential answer. Temperature 0 and a fixed
request seed: any difference comes from the server (batching, caches, kernels), not sampling.
The service's identity (gateway header) is recorded with the results.
"""
import argparse
import concurrent.futures as cf
import hashlib
import json
import urllib.request

PROBES = [
    "Explain in two sentences what reproducibility means in machine learning.",
    "List three prime numbers greater than 100.",
    "Write a haiku about a GPU.",
    "What is the capital of Australia? Answer in one word.",
]
NOISE = [
    "Write a detailed paragraph about the history of the printing press, with dates.",
    "Describe, step by step, how to make bread from scratch.",
    "Summarize the plot of a heist movie you invent, in five sentences.",
    "Explain how a hash table works, including collisions and resizing.",
]


def ask(base, prompt, max_tokens=64):
    body = {"model": "local", "messages": [{"role": "user", "content": prompt}],
            "temperature": 0, "seed": 7, "max_tokens": max_tokens}
    req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=900) as resp:
        identity = resp.headers.get("Reproflow-Service-Identity", "")
        return json.load(resp)["choices"][0]["message"]["content"], identity


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--out")
    a = ap.parse_args()
    reference, identity = {}, set()
    results = {"sequential": [], "concurrent": [], "with-noise": []}
    for r in range(a.rounds):
        for p in PROBES:
            text, ident = ask(a.base, p)
            identity.add(ident)
            reference.setdefault(p, text)
            results["sequential"].append(text == reference[p])
        with cf.ThreadPoolExecutor(len(PROBES)) as pool:
            for p, (text, ident) in zip(PROBES, pool.map(lambda p: ask(a.base, p), PROBES)):
                identity.add(ident)
                results["concurrent"].append(text == reference[p])
        with cf.ThreadPoolExecutor(len(PROBES) + len(NOISE)) as pool:
            noise = [pool.submit(ask, a.base, n, 160) for n in NOISE]
            probes = [(p, pool.submit(ask, a.base, p)) for p in PROBES]
            for p, f in probes:
                text, ident = f.result()
                identity.add(ident)
                results["with-noise"].append(text == reference[p])
            for f in noise:
                f.result()
    report = {"identity": sorted(i for i in identity if i),
              "answers": {p: digest(t) for p, t in reference.items()},
              "identical": {k: f"{sum(v)}/{len(v)}" for k, v in results.items()}}
    print(json.dumps(report, indent=2))
    if a.out:
        with open(a.out, "w") as f:
            json.dump(report, f, indent=2)


if __name__ == "__main__":
    main()
