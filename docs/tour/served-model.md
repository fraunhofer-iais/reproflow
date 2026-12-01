# Part 9: A served model

**The situation.** A provider serves an LLM; an assessor's evaluation runs against it. Two
questions come up. Can the provider show exactly what was served, build and model and settings, and
that it answers the same way every time? And can the assessor make their own runs reproducible
against a service they don't control, replay them later without it, and notice when the service
changed?

**The project.** [servedllm](../../rf-py/examples/servedllm), an existing project with two
entry points: `llm` starts llama.cpp's OpenAI-compatible server on a pinned GGUF model (the
service), and `answer` asks it three questions and writes the answers (the client). Both sides are
in one project here; the design is for two parties.

## Set up

```bash
cp -r $RF_ROOT/rf-py/examples/servedllm $TOUR/servedllm && cd $TOUR/servedllm
git init -q && git add -A && git commit -qm "plain python project"
rfpy init
sed -i 's/^nixpkgs = .*/nixpkgs = "nixos-unstable"    # llama.cpp with a server-side prompt-cache switch/' pyproject.toml
sed -i 's/^\[tool.reproflow\]$/[tool.reproflow.tools]\npackages = ["llama-cpp"]\n\n[tool.reproflow]/' pyproject.toml
rfpy artifact add model --hf Qwen/Qwen2.5-0.5B-Instruct-GGUF --include qwen2.5-0.5b-instruct-q4_k_m.gguf --no-store
rfpy node add llm --run servedllm.llm:serve --profile serial --input model --service --ready-http /health --start-timeout 600 --protocol openai-chat
rfpy node add answer --run servedllm.answer:main --outputs answers=--out --uses llm env=LLM_BASE_URL node=llm path=/v1
rfpy artifact add answers --format json
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
```

- `[tool.reproflow.tools] packages = ["llama-cpp"]` puts `llama-server` from the pinned nixpkgs on
  the node's `PATH`. The example pins `nixos-unstable` (locked in `flake.lock`): the llama.cpp in
  `nixos-25.11` has no server-side switch for prompt reuse.
- The model is a pinned remote artifact ([part 5](huggingface.md)): one GGUF file of a Hugging Face
  repository, in the verified cache.
- `llm` is a **service node** (`--service`): it listens on the port reproflow passes in
  `RF_SERVICE_PORT`. `--ready-http /health` tells the gateway when it is ready (llama.cpp opens its
  port before the model is loaded and answers 503 until then). `--protocol openai-chat` names the
  fields of an answer that change on every call (`id`, `created`, `timings`).
- `answer` is a **client node**: `--uses llm env=LLM_BASE_URL node=llm path=/v1` says it calls the
  service `llm`, takes its URL from `LLM_BASE_URL`, and finds it as a running `serve` of the node
  `llm` in this project. Another party's service is `endpoint=https://…` instead, optionally pinned
  with `identity=sha256:…`.

## Serve

```bash
reproflow serve .#llm                             # terminal 1: llama.cpp behind reproflow's gateway; Ctrl-C stops it
```

`serve` runs the node like `run` does (same environment, profile, seed, runlog) and puts a gateway
in front of it:

- `GET /.well-known/reproflow` returns the **identity document**: project, node, spec digest,
  source identity, artifact digests, options, seed, profile, protocol, volatile fields and the
  determinism claim. Its digest is the service's **identity**, the same for every start of the same
  build and configuration, so clients can pin it.
- Every response carries `Reproflow-Service-Identity` and `Reproflow-Service-Instance`, so clients
  notice a redeploy in the middle of a run.
- Until the readiness check passes, everything answers 503 with `Retry-After`.
- Ctrl-C (or SIGTERM) stops it and writes the service's runlog: ready time, requests served, why it
  stopped.

```bash
curl -s http://127.0.0.1:<port>/.well-known/reproflow | jq '{identity, what: .what | {node, artifacts, profile, determinism}}'
```

`--listen 0.0.0.0:8080` serves on a fixed address; `--no-identity` opts out of publishing the
identity (recorded in the service's runlog).

## Run the client, and replay without the service

```bash
reproflow run .#answer -- --out out/a.json        # terminal 2: finds the running service, records the traffic
reproflow run .#answer -- --out out/b.json && cmp out/a.json out/b.json && echo identical
```

For each service it uses, a client run resolves the endpoint (`--service NAME=URL`, else the
declared `endpoint`, else a running `serve` of `node` in this project), fetches the identity and
checks a pin (a pinned identity that differs stops the run before the client starts), passes the
client a local recorder URL, and writes `services.llm` into the runlog: endpoint, identity document,
pin result, identities and instances seen, and the recording.

```bash
reproflow resend "$(reproflow runs --node answer --last)"   # the recorded requests, sent again: same answers?
# terminal 1: Ctrl-C (the service writes its runlog), then in terminal 2:
reproflow run "$(reproflow runs --node answer --last)" --outputs-to out/replay   # no service needed
```

`resend` sends a runlog's recorded requests to the service again and compares the answers, leaving
out the fields the protocol declares volatile; it reports whether the identity it gets is the one
recorded. It checks a service's determinism, or a rebuilt service against an old recording
(`--to URL`). The replay answers from the recording, so the client's run can be checked without
the service.

## The llama.cpp profile

The profile levels apply to the service too. For llama.cpp they set llama-server's own settings:

| level | llama-server settings (environment, baked into the node) |
|---|---|
| `none` | llama.cpp's defaults (several slots, prompt cache) |
| `seeded` | the seed from the seed binding (the launcher passes `--seed`) |
| `deterministic` | no prompt-cache reuse, a fixed number of slots (4), a unified KV cache, pinned batch sizes |
| `serial` | one slot: an answer never depends on concurrent requests |

With several slots, concurrent requests are batched together, so an answer depends on other
traffic; with the prompt cache, a repeated prompt reuses a prefix computed in another batch shape.
Both change floating-point results. Measured with Qwen2.5-0.5B-Instruct: at `serial`, every answer
was identical, sequential, concurrent and with other traffic, on the CPU and on a V100 GPU; at
`none` they weren't ([services in rf-py](../guide/services.md#the-llamacpp-engine-profile)). One of
four answers differed between CPU and GPU, as expected for different kernels: a service's device is
part of what a client has to hold fixed, and the identity records the options it was started with.

On a GPU: add `cuda = true` to `[tool.reproflow.tools]` and your GPUs' architecture (for example
`cuda_archs = "7.0"`) to `[tool.reproflow]`; llama.cpp is then built with CUDA, and
`reproflow serve .#llm --env CUDA_VISIBLE_DEVICES=0` picks the GPU (your GPU's index).

## Two parties

```text
 provider A                                   client B
 ──────────                                   ────────
 project with a service node (llm)            project with a client node (answer)
 reproflow serve .#llm --listen 0.0.0.0:8080   uses llm: endpoint=https://llm.a.example
   ├─ pinned build, model digest, profile       identity=sha256:… (pinned)
   ├─ /.well-known/reproflow: identity doc  ◄── reproflow run .#answer
   ├─ every response: identity header             ├─ fetches the identity, checks the pin
   └─ service runlog (requests, stop reason)      ├─ records requests, answers, identity
                                                  └─ runlog: services.llm
 publishes flake + spec  ──────────────────►  anyone can rebuild A's service
                                              and check that it has A's identity
```

- **A** makes the service reproducible on its side: a pinned environment and model, a profile, an
  identity that changes when the build or the model does, a runlog per service run.
- **B** makes its own runs reproducible against A: each run checks that A still serves the pinned
  identity, records the traffic, and can be replayed without A. `resend` asks A again and shows
  whether A still answers the same.
- **Trust** comes in steps: today an identity is a claim A makes, which B can check by rebuilding
  A's published project. Signed identity documents and hardware attestation would let B check it
  without rebuilding ([service nodes](../service_nodes.md)).

**Every mechanism can be switched off**, and the opt-out is recorded: `--no-identity` (serve),
`--no-service-identity` or `identity = "off"` in `uses` (no identity fetched or checked),
`--allow-identity-change` (a different identity than pinned runs anyway), `--no-service-record` or
`record = false` (traffic not recorded; the run can't be replayed), `--service NAME=URL` on a replay
(a live service instead of the recording).

`run` never starts a service, and a service isn't something PARMA-light runs as a workflow step, so
this part has neither a container step nor an export. Services as a factor in experiments are in
[part 11](does-it-hold.md).

## What you have now

- A served model with an identity that says exactly what runs, and a profile under which its
  answers repeat.
- Client runs that record which service answered and what it said, replay without it, and can ask
  it again.

Further reading: [services in rf-py](../guide/services.md), [service nodes (design)](../service_nodes.md).
