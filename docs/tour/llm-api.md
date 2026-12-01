# Part 8: Calling an LLM API

**The situation.** An assessment checks how a hosted LLM answers a set of test prompts. The API
can't be pinned: models change behind their names, answers are sampled, and the same request may
get another answer tomorrow. What can be done is to record what the run got, so the run can be
replayed and audited later, without the API and without the key.

**The project.** [nettoy](../../rf-py/examples/nettoy), an existing project: one entry point, `ask`,
asks a chat model four questions with the official `openai` SDK (one answer streamed) and fetches a
model's metadata from the Hugging Face API with `httpx` and `requests`. For the tour, a small fake
OpenAI-compatible server stands in for the API (random answers, like sampling; no key). With a real
API, only `OPENAI_BASE_URL` and the key differ.

## Set up

```bash
cp -r $RF_ROOT/rf-py/examples/nettoy $TOUR/nettoy && cd $TOUR/nettoy
git init -q && git add -A && git commit -qm "plain python project"
rfpy init --with-scripts                          # the node `ask`
rfpy artifact add answers --format json
rfpy node update ask --network record --option-env OPENAI_API_KEY --option-env OPENAI_BASE_URL \
    --output answers=--out-dir/answers.json
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
```

- `--network record`: the node's HTTP(S) traffic goes through a proxy reproflow starts for each
  run, and the run keeps every request and answer.
- `--option-env`: the API's address and key are run-time choices (recorded, not overrides).

## What happens without a declaration

A node that declares no network access is **observed**: the proxy tunnels its HTTPS as it is (no
certificate of reproflow's, nothing decrypted or stored), and the run names the hosts it contacted,
for example:

```text
WARNING: the run contacted huggingface.co:443, which the node doesn't declare (undeclared network access):
its results may depend on what these hosts answered. Declare network = "record" to record the traffic
(replays answer from it), pin downloads as artifacts, or network = "off" to stop observing
```

The three ways out: record the traffic (this part), pin a download as an artifact
([part 5](huggingface.md)), or opt out with `network = "off"` (`--net off` for one run).

## Record

```bash
python3 fake_openai.py 18471 &                    # the stand-in API (not part of the node)
reproflow run .#ask --env OPENAI_API_KEY=sk-dummy OPENAI_BASE_URL=http://127.0.0.1:18471/v1 -- --out-dir out/rec
#   [reproflow] Network: record (recording into ~/.local/state/reproflow/runs/nettoy-…/20261028T154349Z-2201884.net)
#   answer: a three eleven seven
#   answer: five lot five eleven                  <- "Name a prime." asked twice: two different answers
#   answer: reproducible a eleven five
#   answer: reproducible lot three two            <- streamed
#   hub: {'httpx': 'f3cb857c…', 'requests': 'f3cb857c…'}
#   [reproflow] Network: 6 requests to 127.0.0.1:18471, huggingface.co, 6 recorded (models: gpt-4o-mini-2024-07-18)
```

The proxy intercepts HTTPS with a certificate authority made for this run only, trusted by nothing
but this node's CA bundle (`SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`), and gives the
node `HTTPS_PROXY`/`HTTP_PROXY`. The recording sits next to the runlog (`<run>.net/`), and the
runlog's `network` section holds its fingerprint, the hosts contacted and the models that answered
(`model`, `system_fingerprint`), so a model change behind an alias shows up there. The recording
holds the prompts and the answers: treat it like the data.

## Replay without the API

Stop the API and replay:

```bash
kill %1                                           # the API is gone
reproflow run "$(reproflow runs --node ask --last)" --outputs-to out/replay
#   [reproflow] Network: replay (answering from …/20261028T154349Z-2201884.net, nothing goes out)
#   answer: a three eleven seven
#   answer: five lot five eleven
#   …
#   [reproflow] Network: 6 requests to 127.0.0.1:18471, huggingface.co, 6 replayed (models: gpt-4o-mini-2024-07-18)
#   [reproflow]   output answers   out/replay/out/rec/answers.json   sha256:69c0a72fb7de80b4 (canonical_json)  identical vs. replayed run
```

The answers come from the recording, nothing goes out, the output is identical. A request is
identified by its method, URL (query sorted), body (JSON with sorted keys) and a few
content-negotiation headers; a request asked twice gets its two recorded answers in order.

## Credentials

API keys, cookies, user agents and request ids are not part of a request's identity, and they are
**never stored**. Everywhere in a runlog (overrides, options, env files, the effective
environment), variables with credential-like names (`*TOKEN*`, `*SECRET*`, `*PASSWORD*`, `*_KEY`,
…) are masked. In an interface, `--secret NAME` declares such a variable explicitly.

A replay takes masked values from your shell. When a replay answers from a recording, it never
reaches the real service, so a key your shell doesn't have gets a placeholder (clients that insist
on a key still start):

```text
Credential OPENAI_API_KEY: not set here; the replay answers from the recording, so it gets a placeholder
```

To tell whether a replay uses the same key as the original run, the runlog keeps a salted, slow
fingerprint of each credential (PBKDF2, 64 bits), which reveals nothing usable. A replay with the key
in the shell says which case it is:

```text
Credential OPENAI_API_KEY: the same value as the replayed run (checked by fingerprint)
WARNING: OPENAI_API_KEY is not the value the replayed run used (another key or account)
```

**Env files** work the same way: `reproflow run .#ask --env-file dev.env -- …` records the file's
content (credentials masked) and its hash, so a replay doesn't need the file.

## A changed request

A request that changed has no recorded answer. Change the first prompt in `src/nettoy/ask.py` and
replay the same runlog (`--allow-changed-target`: the code changed since the run):

```bash
reproflow run RUNLOG --allow-changed-target
#   openai.APIStatusError: Error code: 424 - reproflow replay: POST http://127.0.0.1:18471/v1/chat/completions: …
#   WARNING: replay: no recorded response for POST …/v1/chat/completions: the recording has 4 request(s) to this URL,
#            none with this body (the request changed)
reproflow run RUNLOG --allow-changed-target --net record-missing   # with the API up: only the new question goes out
#   [reproflow] Network: 6 requests to 127.0.0.1:18471, huggingface.co, 1 recorded, 5 replayed (models: …)
```

The node gets an error it won't retry, and the run names the difference. `--net` sets the mode for
one run: `record`, `audit` (only note what is contacted), `off`, and for replays `replay` (the
default when the replayed run has a recording) and `record-missing`.

## Containers

Network recording works in host runs; container runs (`sail`) aren't recorded yet. Only clients
that honour `HTTPS_PROXY` are recorded (the `openai` SDK, `httpx` and `requests` are tested; aiohttp
only with `trust_env=True`). There is no PARMA-light export here: the step's result depends on an
outside API, and its traffic can only be recorded in host runs so far.

## What you have now

- A node whose API traffic is recorded with every run, without credentials.
- Replays that answer from the recording, so the run can be checked without the API and without a
  key, and that notice when a request changed.

Further reading: [part 9](served-model.md) for a model you serve yourself, where the service side
can be made reproducible too.
