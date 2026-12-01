# Services: serve a model reproducibly, use it reproducibly

A **service node** listens on a port and answers requests, for example llama.cpp's
OpenAI-compatible server on a pinned model. A **client node** calls services. reproflow never
starts a service for a client: `reproflow serve` runs one, clients connect to an endpoint.
That endpoint can be on this machine or run by someone else. Design and rationale:
[docs/service_nodes.md](../service_nodes.md). Worked example:
[examples/servedllm](../../rf-py/examples/servedllm).

Everything below is on by default. Each part has a one-flag opt-out, which is recorded.

## Provider A: offer a reproducible service

### 1. The node

The service must bind the port reproflow passes in an env var (default `RF_SERVICE_PORT`) and
load its model from a pinned artifact. For llama.cpp, a few lines of Python start the server:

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
```

What `rfpy check` looks for:

- the service reads its port variable and has no fixed port;
- a readiness check is declared. Without one, the gateway forwards as soon as the port accepts
  connections. llama.cpp opens its port before the model is loaded and answers 503 until then,
  hence `--ready-http /health`.

### 2. Serve it

```bash
reproflow serve .#llm [--listen 0.0.0.0:8080] [--env CUDA_VISIBLE_DEVICES=1]
```

`serve` runs the node like `run` does (same environment, profile, seed and runlog) and puts a
gateway in front of it:

- `GET /.well-known/reproflow` returns the **identity document**: project, node, spec digest,
  source identity, artifact digests, options, seed, profile, protocol, volatile fields and the
  determinism claim. Its digest is the **identity**: the same for every start of the same build
  and configuration, so clients can pin it.
- every response carries `Reproflow-Service-Identity` and `Reproflow-Service-Instance` (which
  start), so clients notice a redeploy mid-run;
- until the readiness check passes, everything answers 503 with `Retry-After`;
- Ctrl-C (or SIGTERM) stops it: SIGTERM to the service, a kill after 10 s, then the runlog
  (ready time, requests served, why it stopped).

Opt out of publishing the identity: `reproflow serve .#llm --no-identity` (recorded as
`identity_mode: off` in the service runlog).

Publishing the project (flake and spec) lets others rebuild your service and check your
identity claim against it.

## Provider B: use a service in a workflow

```bash
rfpy node add answer --run mypkg.answer:main --outputs answers=--out \
    --uses llm env=LLM_BASE_URL node=llm path=/v1     # same project: found while served
#   --uses llm env=LLM_BASE_URL endpoint=https://llm.provider-a.example identity=sha256:...
```

The client takes the URL from `LLM_BASE_URL`. `rfpy check` warns about hardcoded
`localhost` URLs.

```bash
reproflow run .#answer -- --out out/a.json                       # endpoint from the spec / a running serve
reproflow run .#answer --service llm=https://other.example -- …  # or given now (recorded)
```

Per used service, the run:

1. resolves the endpoint: `--service`, else `endpoint`, else a running `reproflow serve` of
   `node` in this project;
2. fetches the identity, waiting while the gateway says "starting". A pinned identity that
   differs stops the run before the client starts;
3. passes the client a local recorder URL. The recorder forwards to the service and stores
   each request, each response and the identity that answered it;
4. writes `services.<name>` into the runlog: endpoint and where it came from, the identity
   document, the pin result, the identities and instances seen, and the recording.

Afterwards:

```bash
reproflow run RUNLOG                      # replay: answers from the recording, no service needed
reproflow run RUNLOG --service llm=URL    # the client again, against a live service
reproflow resend RUNLOG [--to URL]        # the recorded requests to a service; same answers?
```

`resend` leaves out the fields the service declares volatile (`id`, `created`, `timings` for
llama.cpp). It reports whether the identity it gets is the one recorded.

| opt-out | effect (recorded) |
|---|---|
| `--no-service-identity`, or `identity = "off"` in `uses` | no identity fetched or checked |
| `--allow-identity-change` | a different identity than pinned runs anyway (`pin_status: mismatch (allowed)`) |
| `--no-service-record`, or `record = false` in `uses` | traffic not recorded; the run can't be replayed |
| `--service NAME=URL` on a replay | live service instead of the recording |

## The llama.cpp engine profile

| level | llama-server settings (env, baked into the node) |
|---|---|
| none | none: llama.cpp's defaults (several slots, prompt cache) |
| seeded | seed from the seed binding (the launcher passes `--seed`) |
| deterministic | + no prompt-cache reuse (`LLAMA_ARG_CACHE_PROMPT=false`, `LLAMA_ARG_CACHE_RAM=0`), a fixed number of slots (4), `LLAMA_ARG_KV_UNIFIED=1`, batch sizes pinned |
| serial | + one slot (`LLAMA_ARG_N_PARALLEL=1`): an answer never depends on concurrent requests |

Why: with several slots, concurrent requests are batched together, so an answer depends on
other traffic. With the prompt cache, a repeated prompt reuses a cached prefix computed in
other batch shapes. Both change floating-point results.

**The engine version matters.** llama.cpp b6981 (nixos-25.11) has no server-side switch for
slot prompt reuse, and with one slot set it switches itself to four unless `kv_unified` is
also set. Use a newer nixpkgs (the example pins `nixos-unstable`, locked in flake.lock).
CUDA 13 doesn't build for GPUs older than compute capability 7.5. With `cuda_archs` below
that, rf-py builds the tools against `cudaPackages_12`.

### Measured (Qwen2.5-0.5B-Instruct Q4_K_M, temperature 0, fixed request seed)

`rf-py/scripts/service_determinism.py` sends 4 prompts 3 times in each condition and compares
every answer with the first one: one request at a time, all at once, and all at once together
with 4 longer prompts.

| engine build | device | level | sequential | concurrent | with other traffic |
|---|---|---|---|---|---|
| b6981 (nixos-25.11) | CPU | serial (before the KV_UNIFIED/CACHE_RAM fix) | 10/12 | 8/12 | 8/12 |
| nixos-unstable | CPU | none | 10/12 | 9/12 | 9/12 |
| nixos-unstable | CPU | serial | 12/12 | 12/12 | 12/12 |
| nixos-unstable, CUDA 12, sm70 | V100 (GPU 1) | none | 11/12 | 11/12 | 11/12 |
| nixos-unstable, CUDA 12, sm70 | V100 (GPU 1) | serial | 12/12 | 12/12 | 12/12 |

On the V100, llama.cpp runs part of the attention on the CPU (no flash attention for sm70). The
answers were still identical at `serial`. One of the four probe answers differs between CPU and
GPU, as expected for different kernels, so a service's device is part of what a client must
hold fixed. The identity records the options
(`CUDA_VISIBLE_DEVICES`) the service was started with.
