# Services

A **service node** listens on a port and answers requests: for example llama.cpp's
OpenAI-compatible server on a pinned model, a vector store or an embedding server. A **client
node** calls services. The [tour, part 9](../tour/served-model.md) walks through both with the
[servedllm](../../rf-py/examples/servedllm) example.

Two rules shape the design:

- **Contract, not orchestration.** `reproflow run` runs exactly one node. A client run never
  starts a service; `reproflow serve` runs one, and clients connect to an endpoint.
- **Local and remote are the same case.** A service started with `reproflow serve` on this
  machine and one run by another provider differ only in the URL.

The core knows "a node that listens, gets ready and has an identity", never "llama.cpp" or "an
LLM". Everything below is on by default; each part has a one-flag opt-out, which is recorded.

## Provider: offer a service

The service binds the port reproflow passes in an environment variable (default
`RF_SERVICE_PORT`) and loads its model from a pinned artifact. For llama.cpp, a few lines of
Python start the server:

```python
def serve() -> int:
    model = sorted(Path(os.environ["RF_ARTIFACT_MODEL"]).rglob("*.gguf"))[0]
    args = ["llama-server", "--model", str(model), "--host", "127.0.0.1", "--port", os.environ["RF_SERVICE_PORT"]]
    seed = os.environ.get("RF_SEED") or os.environ.get("RF_SEED_DEFAULT")
    if seed:
        args += ["--seed", seed]
    os.execvp(args[0], args)
```

```bash
# llama-server from nixpkgs on the node's PATH (cuda = true builds it with CUDA for cuda_archs)
printf '\n[tool.reproflow.tools]\npackages = ["llama-cpp"]\n' >> pyproject.toml
rfpy artifact add model --hf Qwen/Qwen2.5-0.5B-Instruct-GGUF --include qwen2.5-0.5b-instruct-q4_k_m.gguf --no-store
rfpy node add llm --run mypkg.llm:serve --profile serial --input model \
    --service --ready-http /health --start-timeout 600 --protocol openai-chat
reproflow check && reproflow compile
reproflow serve .#llm [--listen 0.0.0.0:8080] [--env CUDA_VISIBLE_DEVICES=1]
```

`rfpy check` makes sure the service reads its port variable and declares a readiness check
(llama.cpp opens its port before the model is loaded and answers 503 until then, hence
`--ready-http /health`).

`serve` runs the node like `run` does (same environment, profile, seed and runlog) and puts a
gateway in front of it:

- until the readiness check passes, the gateway answers 503 with `Retry-After`;
- `GET /.well-known/reproflow` returns the [identity document](#identity-document);
- every response carries `Reproflow-Service-Identity` (what runs) and
  `Reproflow-Service-Instance` (which start of it), so a client notices a redeploy mid-run;
- Ctrl-C or SIGTERM stops it: SIGTERM to the service, a kill after 10 s, then the runlog
  (ready time, requests served, why it stopped).

Publishing the project (flake and spec) lets others rebuild the service and check its identity.

## Client: use a service

```bash
rfpy node add answer --run mypkg.answer:main --outputs answers=--out \
    --uses llm env=LLM_BASE_URL node=llm path=/v1     # same project: found while it is served
#   --uses llm env=LLM_BASE_URL endpoint=https://llm.provider.example identity=sha256:...

reproflow run .#answer -- --out out/a.json                        # endpoint from the spec or a running serve
reproflow run .#answer --service llm=https://other.example -- …   # or given now (recorded)
```

The client takes the URL from `LLM_BASE_URL`; `rfpy check` warns about hardcoded `localhost`
URLs. For each service it uses, the run:

1. resolves the endpoint: `--service`, else `endpoint`, else a running `reproflow serve` of `node`
   in this project;
2. fetches the identity, waiting while the gateway says "starting". A pinned identity that
   differs stops the run before the client starts;
3. passes the client a local recorder URL. The recorder forwards to the service and stores each
   request, each response and the identity that answered it;
4. writes `services.<name>` into the runlog: the endpoint and where it came from, the identity
   document, the pin result, the identities and instances seen, and the recording.

Afterwards:

```bash
reproflow run RUNLOG                      # replay: answers from the recording, no service needed
reproflow run RUNLOG --service llm=URL    # the client again, against a live service
reproflow resend RUNLOG [--to URL]        # the recorded requests to a service: same answers?
```

`resend` leaves out the fields the service declares volatile (`id`, `created`, `timings` for
llama.cpp) and reports whether the identity it gets is the one recorded. It tests a service's
determinism without the client, and lets anyone check a recording against a rebuilt service.

## Identity document

```json
{
  "schema": "reproflow.service-identity/1",
  "identity": "sha256:…",
  "what": {
    "project": "…", "node": "llm", "spec_digest": "sha256:…",
    "source": {"flake_hash": "…", "source_identity": "git:…"},
    "artifacts": {"model": "sha256:…"},
    "options": {…}, "seed": 0, "profile": {"name": "reproflow/serial", "level": "serial"},
    "reproducibility": "baseline",
    "protocol": "openai-chat",
    "volatile_fields": ["id", "created", "system_fingerprint", "timings"],
    "determinism": "…",
    "host": {"system": "x86_64-linux"}
  },
  "instance": {"run_id": "…", "started_at": "…", "ready_at": "…", "reproflow_version": "…"},
  "attestations": []
}
```

`identity` is the digest over `what`: the same for every start of the same build and
configuration, so clients can pin it. `instance` changes with every start. Credentials are masked
as in runlogs, and no host names or internal addresses are published.

The identity is self-reported: it says what the provider claims runs, and can be checked by
rebuilding the service and `resend`ing a recording to it. Signed identities, signed responses and
hardware attestation are not implemented; `attestations` is where they would go.

## Opt-outs

| default | opt-out | recorded as |
|---|---|---|
| the gateway publishes identity and headers | `reproflow serve --no-identity` | `identity_mode: off (--no-identity)` in the service runlog |
| the client fetches and checks the identity | `--no-service-identity`, or `identity = "off"` in `uses` | `identity_check: off` |
| a pinned identity must match | `--allow-identity-change` | `pin_status: mismatch (allowed)` |
| client traffic is recorded | `--no-service-record`, or `record = false` in `uses` | `recording_off`; the run can't be replayed |
| a replay answers from the recording | `--service NAME=URL` | a live endpoint, recorded anew |

## llama.cpp

| level | llama-server settings (environment, baked into the node) |
|---|---|
| none | llama.cpp's defaults (several slots, prompt cache) |
| seeded | the seed (the launcher passes `--seed`) |
| deterministic | + no prompt-cache reuse (`LLAMA_ARG_CACHE_PROMPT=false`, `LLAMA_ARG_CACHE_RAM=0`), 4 slots, `LLAMA_ARG_KV_UNIFIED=1`, fixed batch sizes |
| serial | + one slot (`LLAMA_ARG_N_PARALLEL=1`): an answer never depends on concurrent requests |

With several slots, concurrent requests are batched together, so an answer depends on other
traffic; with the prompt cache, a repeated prompt reuses a prefix computed in other batch shapes.
Both change floating-point results.

- **The engine version matters.** llama.cpp b6981 (nixos-25.11) has no server-side switch for
  prompt reuse, and turns one slot into four unless `kv_unified` is set. Use a newer nixpkgs
  (the example pins `nixos-unstable`).
- **CUDA 13 doesn't build for GPUs older than compute capability 7.5.** With `cuda_archs` below
  that, rf-py builds the tools against `cudaPackages_12`.
- **The device is part of the answer.** CPU and GPU can answer some prompts differently. The
  identity records the options the service was started with (`CUDA_VISIBLE_DEVICES`) and the
  driver version, not the GPU model.

## Not covered yet

- **State:** a service starts fresh with every `serve`; state written while serving isn't
  tracked.
- **Orchestration:** starting services for a client run automatically and chaining nodes are left
  to external tools (PARMA-light, reprobench, Make), which use the per-node contract above.
- **Engines:** llama.cpp is the supported engine; vLLM is not tested.
