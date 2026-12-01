# reprobench

`reprobench` (directory [reprobench/](../../reprobench)) is the controlled-variation layer that
sits on top of packaged `reproflow` subjects. It answers "does this result still hold if X
changes?" by running a project under varied conditions through reproflow and comparing the
results. Status in 0.0.1: experimental (the spec format may change).

Its job is to:

- define experiment specs
- expand case matrices
- prepare case-specific variants
- invoke `reproflow run`
- collect run provenance and outputs
- aggregate and compare results across runs

`reprobench` is not meant to be a second execution engine. The intended layering is:

1. `reproflow` packages an executable subject
2. `reprobench` defines controlled variations over that subject
3. `reprobench` invokes `reproflow run`
4. `reprobench` aggregates provenance and results

The shared architecture is described in
[reproflow and reprobench](../reproflow_reprobench_architecture.md).

## Commands

The current generic CLI is:

- `reprobench inspect <spec>`
- `reprobench expand <spec>`
- `reprobench prepare <spec>`
- `reprobench run <spec>`
- `reprobench compare <run-report>`

Typical usage:

```bash
nix run ./reprobench#reprobench -- inspect reprobench/examples/rag_served_cpu.json
nix run ./reprobench#reprobench -- expand reprobench/examples/profile_probes_cpu.json
nix run ./reprobench#reprobench -- run reprobench/examples/profile_probes_cpu.json --output-json /tmp/probes.json
nix run ./reprobench#reprobench -- compare /tmp/probes.json
```

A long campaign can be prepared once and run later (`prepare … --output-json FILE`, then
`run FILE`); `--case-timeout SECONDS` is an optional safeguard. Without it, `reprobench run`
waits as long as needed.

## Examples

| spec | what it varies |
|---|---|
| [examples/profile_probes_cpu.json](../../reprobench/examples/profile_probes_cpu.json) | the profile level (`none` … `serial`) and repeats, over probes for the classical frameworks: which interventions a result needs |
| [examples/profile_matrix_torch_cpu.json](../../reprobench/examples/profile_matrix_torch_cpu.json) | whole version stacks (torch, numpy, Python) as one factor |
| [examples/rag_served_cpu.json](../../reprobench/examples/rag_served_cpu.json) | a served LLM's profile level, with the service started through `reproflow serve` |
| `examples/*_gpu.json`, [examples/profile_probes_ray.json](../../reprobench/examples/profile_probes_ray.json) | the same on a GPU (set the device in the spec's env) |

Their subjects are in [subjects/](../../reprobench/subjects): `profile-probes` (one small probe
per framework, results in [profiles and verified results](../profile-results.md)), `rag-served`,
and `repos` (overlays that make public ML repositories reproflow projects; `repos.json` lists
their upstream commits, `scripts/prepare_repo_subject.py` clones and overlays one).

## Subjects and dependency variants

Dependency drift is represented semantically in the spec, not as language-specific package-manager
commands.

For example, a spec can declare that:

- `torch = 2.4.0`

and reprobench never edits or relocks the subject itself: for compiled subjects (backend
`compiled_project`, any language) it runs one pre-command per variant,
`reproflow variant <subject> --out DIR --set JSON --force`. The core copies the subject's
source boundary plus its derived files, the subject's language plugin applies the change set
and relocks (plugin verb `vary`, e.g. `rfpy vary`: pins, `requires_python`,
`[tool.reproflow].python` / `nixpkgs`; see the [plugin contract](../reference/plugin-contract.md)),
and the core compiles the copy; reprobench then runs `reproflow run` on it. The plugin comes from
`executor.plugins` in the spec.

Subjects therefore have to be compiled reproflow projects (`reproflow compile`).

## Factors

A `dependency` value is a version (`"2.4.1"` → `torch==2.4.1`) or a specifier
(`"<2"`, `">=0.4.30,<0.5"`). Factors combine as a product; parts that must vary
together (a consistent version stack: pins plus Python) go into one `stack` factor,
whose values are labelled bundles:

```json
{"name": "stack", "kind": "stack", "values": [
  {"label": "torch2.4-py3.10",
   "dependencies": {"torch": "2.4.1", "numpy": "<2", "transformers": "4.44.2"},
   "workspace": {"requires_python": ">=3.10,<3.11", "reproflow_python": "python310"}},
  {"label": "locked-py3.12", "dependencies": {},
   "workspace": {"requires_python": ">=3.12,<3.13", "reproflow_python": "python312"}}
]}
```

Parts: `dependencies`, `workspace` (`requires_python`, `reproflow_python`,
`reproflow_nixpkgs`), `env`. Case names use the label. Example:
`examples/profile_matrix_torch_cpu.json`.

## Services

A spec can declare `invocation.services` (`{name: {app, flake?, args?, env?}}` to
start with `reproflow serve`, or `{url}` for an endpoint someone else runs). reprobench starts
each distinct service once, waits until its gateway reports ready, passes every case
`--service NAME=URL` and stops the services at the end; the factor kind `service` varies them
(`llm.app`, `llm.env.CUDA_VISIBLE_DEVICES`, `llm.url`). Example: `examples/rag_served_cpu.json`
with the subject `subjects/rag-served`. Service nodes themselves are described in
[service nodes (design)](../service_nodes.md).

## Prepare and compare

`reprobench prepare` makes long experiment campaigns more operational without changing the
conceptual model.

It can:

- materialize persistent dependency-variant workspaces
- run pre-commands (`reproflow variant ... --set JSON --force`)
- optionally warm-build executor and subject apps
- write a prepared manifest that can be reused later

Then `reprobench run <prepared-manifest>` executes those already-prepared cases instead of
re-preparing them.

`reprobench compare` reads a campaign report and computes:

- metric deltas relative to a baseline case
- provenance differences across cases

This is intentionally simple and JSON-based today, but it is enough to support seed sweeps,
evaluator perturbation studies, and environment-drift comparisons.

## Timeouts

`reprobench run` supports:

- `--case-timeout <seconds>`

This timeout is **optional** and exists only as an operational safeguard.

By default there is **no timeout**.

That is intentional: a reproducible flake-backed workflow may legitimately take a long time to:

- evaluate
- relock
- build dependencies
- warm caches
- build GPU stacks

So runtime limits should be user-controlled, not part of the reproducibility semantics.

If a timeout is provided, it applies to:

- backend preparation commands (`reproflow variant` for dependency/workspace variants)
- the case execution command itself

Timeouts are reported as case statuses such as:

- `pre-command-timeout`
- `timeout`

## Provenance

`reprobench run` writes a top-level campaign manifest with:

- spec path and spec hash
- expanded-case hash
- prepared-manifest hash when applicable
- report hash
- `reprobench` executor identity

When launched via:

```bash
nix run ./reprobench#reprobench -- run ...
```

the manifest records `flake_packaged: true`, so the orchestration layer is packaged and versioned
in the same way as the underlying `reproflow` case executions.

Case reports also record:

- the resolved command and environment
- linked `reproflow` runlog path/hash when available
- linked output files such as `summary.json`, `evaluation_details.json`, and `runtime.json`
- flattened numeric metrics extracted from those outputs for later comparison
