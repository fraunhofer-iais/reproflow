# Service nodes

Goal: services such as a local LLM behind an OpenAI-compatible HTTP API, a vector store or an
embedding server, used reproducibly by workflows. The core stays language-, framework- and
vendor-agnostic: it knows "a node that listens, gets ready and has an identity", never
"llama.cpp" or "an LLM".

## Principles

1. **Contract, not orchestration.** `reproflow run` keeps running exactly one node. A client run
   doesn't start or stop services; it connects to an endpoint. Starting several nodes, chaining
   their artifacts and managing service lifetimes is a separate, later design (see
   [Orchestration](#orchestration-later)).
2. **Local and remote are the same case.** A client binds to an endpoint. A service started with
   `reproflow serve` on this machine and a service run by another provider on the internet differ
   only in the URL.
3. **High reproducibility by default, a low-friction opt-out for everything.** Every mechanism
   below is on by default. Each can be switched off with one flag or one spec key, and the opt-out
   is recorded (runlog, identity document), so a conscious decision stays visible instead of
   looking like a gap.

## Three kinds of reproducibility

| what | question | mechanism |
|---|---|---|
| the service itself | Is it the same server, and does the same request give the same answer? | node env, pinned model artifacts and options make it rebuildable; engine profiles fix what matters for determinism; `reproflow resend` measures it |
| a workflow using the service | Which service exactly answered this client run? | the client runlog records the service identity: once at the start and per response |
| one side without the other | Can the client be rerun without the service, or the service tested without the client? | client replay from the recorded traffic; `reproflow resend` sends recorded requests to a service and compares the answers |

## Roles

### Provider A: run a service

1. Describe the service node (rf-py: `[tool.reproflow.nodes.llm.service]`, see below): the port
   comes from an env var, a readiness check, model files from pinned artifacts, an engine
   profile.
2. `reproflow compile`.
3. `reproflow serve .#llm [--listen HOST:PORT]`. `serve` runs the node like `run` does (same
   wrapper, profile, seed and runlog) and puts a thin **gateway** in front of it:
   - The service binds to a free port on 127.0.0.1 that the core passes through the declared env
     var. Only the gateway listens on `--listen` (default `127.0.0.1`, a free port).
   - Until the readiness check passes, the gateway answers 503 with `Retry-After`; afterwards it
     forwards.
   - `GET /.well-known/reproflow` returns the **identity document** (below).
   - Every response carries `Reproflow-Service-Identity: sha256:…` (what runs) and
     `Reproflow-Service-Instance: <run id>` (which start of it), so a redeploy during a client
     run shows up per response.
   - On SIGINT/SIGTERM: stop forwarding, SIGTERM to the service, a kill after a grace period,
     then the runlog is written.
4. Optionally publish the project (flake + spec) so others can rebuild and verify the service.

### Provider B: use a service in a workflow

```json
"uses": {
  "llm": {"env": "LLM_BASE_URL",
          "node": "llm",                                    // same project: found while served
          "endpoint": "https://llm.provider-a.example/v1",  // or a fixed endpoint
          "identity": "sha256:…"}                           // optional pin
}
```

`reproflow run .#answer [--service llm=URL]`:

1. Resolves the endpoint: `--service` (recorded), else `endpoint`, else a running
   `reproflow serve` of `node` in this project.
2. Fetches the identity document, waiting while the gateway reports "starting". If `identity`
   is pinned and differs, the run stops before the client starts.
3. Starts a local **recorder** per service (netrec, reverse-proxy mode) and passes its URL in
   `env`. The client needs no proxy settings; `NO_PROXY=localhost` can't bypass it.
4. Records every request and response, keyed by service name rather than host (replay works no
   matter where the service ran), plus the identity and instance header of each response.
5. The runlog gets a `services` section: endpoint and where it came from, identity document and
   digest, pin and its result, instances seen, the recording and its fingerprint, opt-outs.

**Replay:** `reproflow run RUNLOG` answers service calls from the recording; no service, GPU or
model download is needed. `--service llm=URL` replays the client against a live service instead
(recording again). A request that the recording doesn't have fails with the reason (changed
body, asked more often), as netrec replays do today.

**Resend (service replay):** `reproflow resend RUNLOG [--service llm] [--to URL]` sends the
recorded requests to a service and compares the answers with the recording. Fields the service
declares volatile (`volatile_fields` in its identity, e.g. ids and timestamps) are left out of
the comparison. This tests a service's determinism without the client, and lets anyone check a
recording against a rebuilt service.

### What B gets

| B always gets | if A also… | B additionally gets |
|---|---|---|
| a record of which service version answered each request, and a replayable client run | runs a deterministic mode | rerunning against A gives the same answers; `resend` against A checks it |
| | publishes the project | B or a reviewer can rebuild A's service, `resend` the recording to it and so **verify** the identity instead of trusting it |

## Identity document

```json
{
  "schema": "reproflow.service-identity/1",
  "identity": "sha256:…",          // digest over the "what runs" fields below
  "what": {
    "project": "…", "node": "llm", "spec_digest": "sha256:…",
    "source": {"flake_hash": "…", "source_identity": "git:…"},
    "artifacts": {"model": "sha256:…"},
    "options": {…}, "seed": …, "profile": {"name": "…", "level": "serial"},
    "reproducibility": "baseline",     // or "overridden" (overrides are listed, masked)
    "protocol": "openai-chat",
    "volatile_fields": ["id", "created", "system_fingerprint", "timings"],
    "determinism": "…",                // what the profile claims; "unknown" if nothing
    "host": {"system": "x86_64-linux", "<host requirement>": "<version found>"}
  },
  "instance": {"run_id": "…", "started_at": "…", "ready_at": "…", "reproflow_version": "…"},
  "attestations": []
}
```

- `identity` stays the same across restarts of the same build and configuration, so B can pin
  it. `instance` changes per start.
- Credentials are masked as in runlogs. No host names or internal addresses are published.
- `attestations` is empty in v1. It is where the verification chain below plugs in, without
  changing the document's shape.

## Verification chain (later)

v1 identity is **self-reported**: it tells B what A says runs, and is checkable by rebuilding.
Stronger steps, each optional and additive (they fill `attestations`):

1. **Signed identity:** A signs the identity document and response headers with a key (e.g.
   Sigstore/cosign keyless, or a plain Ed25519 key published with the project). Proves the claim
   comes from A and wasn't altered in transit; doesn't prove it's true.
2. **Signed responses:** the gateway signs a digest over each (request, response, identity)
   triple. A recording then becomes evidence a third party can check: "A's service with
   identity X gave this answer to this request".
3. **Reproducible builds as verification:** the identity names the Nix closure (store paths).
   Anyone can rebuild it and compare the hashes; `resend` checks that the rebuilt service gives
   the recorded answers.
4. **Hardware attestation:** run the service in a TEE (e.g. AMD SEV-SNP, Intel TDX, NVIDIA
   confidential computing on H100+) and include the attestation report, with the measured image
   bound to the identity digest. Proves that the stated build actually runs on that machine,
   without trusting A's operator.
5. **Transparency log:** publish identity digests (and optionally response digests) to an
   append-only log such as Rekor, so A can't later deny or rewrite which service it ran.

## Opt-outs

| default | opt-out | recorded as |
|---|---|---|
| gateway publishes identity and headers | `reproflow serve --no-identity` | service runlog `identity_mode: off (--no-identity)`; clients see no identity |
| client fetches and checks identity | `--no-service-identity`, or `"identity": "off"` in `uses` | client runlog `services.<n>.identity_check: off` |
| a pinned identity must match | `--allow-identity-change` | `pin_status: mismatch (allowed)` |
| client traffic is recorded | `--no-service-record`, or `"record": false` in `uses` | `services.<n>.recording_off`; the run can't be replayed |
| replay of a runlog answers from the recording | `--service NAME=URL` | live endpoint, recorded anew |

## State

Not designed yet. Likely rule: a service starts from fresh state per `serve`, seeded from pinned
artifacts (e.g. a prebuilt vector index); state written while serving is a declared output.

## Orchestration (later)

Starting a service automatically for a client run, chaining node artifacts and managing service
lifetimes belong to one orchestration design, not to `run`. It may become a workflow mode of the
core, or stay with external orchestrators (parma, reprobench, Make, Airflow) that use the
per-node contract above.

## Engine choice

- **llama.cpp first:** it runs on CPU and on sm70, GGUF weights are single pinned files, and it
  has an OpenAI-compatible server. It is the engine reproflow 0.1 supports and tests.
- **vLLM:** V1 supported compute capability below 8.0 in the 0.10.x line ([vLLM 0.10.2 release
  notes](https://newreleases.io/project/pypi/vllm/release/0.10.2)); later wheels reportedly dropped
  sm70 ([vLLM forum](https://discuss.vllm.ai/t/support-for-v100-sm-70-on-vllm-0-20/2605), not
  official). Planned for sm80+ hosts.

## Practical notes

- **Engine versions matter for the profile.** llama.cpp b6981 (nixos-25.11) has no server-side
  switch for slot prompt reuse, and switches one slot to four unless `kv_unified` is set. The
  profile sets both variables; reproducible serving needs a newer build (nixos-unstable).
- **CUDA 13 dropped sm70.** nixos-unstable's default CUDA is 13.x. rf-py picks
  `cudaPackages_12` for tools when `cuda_archs` include GPUs below 7.5.
- **Device is part of the answer.** CPU and V100 answers differ for some prompts. The identity
  includes the declared options (`CUDA_VISIBLE_DEVICES`) and the host requirement versions found
  (driver), but not the GPU model; that is what hardware attestation would add.
