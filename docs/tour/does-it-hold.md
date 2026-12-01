# Part 11: Does the result hold?

**The situation.** A model selection ranks two candidates by an evaluation metric. Before the
ranking goes into a report, the assessor wants to know whether it survives conditions nobody chose
on purpose: another seed, another thread count, another library version, a served model at another
setting. And for the profiles of parts 2 to 4: which interventions does this result actually need,
and which would only cost runtime?

**The project.** [reprobench](../../reprobench), which runs a compiled reproflow project under
varied conditions and compares the results. Its subjects are ordinary reproflow projects (here
[profile-probes](../../reprobench/subjects/profile-probes), small probes of what typically varies
per framework, and [rag-served](../../reprobench/subjects/rag-served), a client of a served LLM as
in [part 9](served-model.md)). reprobench is experimental in 0.0.1: the spec format may change.

## An experiment is a spec

A spec is JSON: a **reference** run (the subject, its node, the arguments and environment) plus
**factors**, the conditions to vary. reprobench expands the factors into cases (their product),
runs each case with `reproflow run` and collects runlogs and outputs. An excerpt of
[profile_probes_cpu.json](../../reprobench/examples/profile_probes_cpu.json):

```json
{
  "kind": "reprobench_spec",
  "name": "profile_probes_cpu",
  "reference": {
    "subject": { "flake": "../subjects/profile-probes/classical", "app": "run_serial" },
    "executor": { "kind": "reproflow", "subject": { "flake": "../../reproflow", "app": "reproflow" },
                  "plugins": [{ "flake": "../../rf-py", "app": "rfpy" }] },
    "invocation": { "args": ["--seed", "3", "--output-dir", "/tmp/reprobench-profile-probes/{case_slug}"] }
  },
  "factors": [
    { "name": "group",  "kind": "subject", "target": "flake",
      "values": ["../subjects/profile-probes/classical", "../subjects/profile-probes/torch", "…"] },
    { "name": "level",  "kind": "subject", "target": "app", "values": ["run_none", "run_seeded", "…", "run_serial"] },
    { "name": "repeat", "kind": "env", "target": "REPROBENCH_REPEAT", "values": ["1", "2"] }
  ]
}
```

Factor kinds include `arg` (a flag's value, for a seed sweep:
`{"name": "seed", "kind": "arg", "target": "--seed", "values": [0, 1, 2]}`), `env`, `subject` (another
node or project), `dependency`, `stack`, `workspace` and `service`.

## Inspect, expand, dry-run

From the repository root, reprobench runs as a flake app:

```bash
nix run ./reprobench#reprobench -- inspect reprobench/examples/rag_served_cpu.json
#   Spec: rag_served_cpu
#   Reference flake: ../subjects/rag-served
#   Reference app:   answer
#   Executor:        reproflow via ../../reproflow#reproflow
#   Backend:         compiled_project
#   Cases:           6
#   Factors:
#     - service_level (service:llm.app) -> ['llm_none', 'llm']
#     - repeat (env:REPROBENCH_REPEAT) -> ['1', '2', '3']
nix run ./reprobench#reprobench -- expand reprobench/examples/profile_probes_cpu.json      # the cases
nix run ./reprobench#reprobench -- run reprobench/examples/rag_served_cpu.json --dry-run  # the resolved commands, not executed
```

## Run and compare

```bash
nix run ./reprobench#reprobench -- run reprobench/examples/profile_probes_cpu.json --output-json probes.json
nix run ./reprobench#reprobench -- compare probes.json
```

`compare` reads the run report and computes metric deltas against a baseline case (`--baseline
NAME`) and the provenance differences between cases. The report records, per case, the resolved
command and environment, the linked reproflow runlog, the output files and the numeric metrics found
in them; the campaign manifest records the spec's hash and reprobench's own identity. There is no
timeout by default (`--case-timeout SECONDS` is an optional safeguard): building GPU stacks or
relocking variants may legitimately take long. A long campaign can be prepared once
(`prepare … --output-json FILE`, which materialises the variants and can warm the builds) and run
later (`run FILE`).

What the shipped experiments found:

- **Profiles** ([verified results](../profile-results.md)): at `none`, 61 probe components vary; from
  `seeded` on, repeats are identical on every CPU stack; `threads = 8` holds across hosts with 8, 16
  and 32 CPUs; GPU runs repeat at `deterministic`.
- **A served LLM** (`rag_served_cpu.json`): with the service at `none`, repeats 2 and 3 drift because
  of llama.cpp's prompt cache; at `serial`, all three are identical.

## Versions as a factor

Dependency drift is described in the spec, not as package-manager commands: a `dependency` value is
a version (`"2.4.1"`) or a specifier (`"<2"`). Versions that must change together (pins plus the
Python version) go into one `stack` factor of labelled bundles, as in
[profile_matrix_torch_cpu.json](../../reprobench/examples/profile_matrix_torch_cpu.json):

```json
{"name": "stack", "kind": "stack", "values": [
  {"label": "torch2.4-py3.10",
   "dependencies": {"torch": "2.4.1", "numpy": "<2", "transformers": "4.44.2"},
   "workspace": {"requires_python": ">=3.10,<3.11", "reproflow_python": "python310"}},
  {"label": "locked-py3.12", "dependencies": {},
   "workspace": {"requires_python": ">=3.12,<3.13", "reproflow_python": "python312"}}
]}
```

reprobench never edits or relocks a subject itself, and stays language-agnostic. For each variant it
runs

```bash
reproflow variant <subject> --out DIR --set JSON --force
```

The core copies the subject, the subject's language plugin applies the change set and relocks
(`rfpy vary` for Python), and the core compiles the copy; reprobench then runs the case on it. The
measured outcome for the probes: results change with framework versions (which is what the lock is
for), and the same versions under Python 3.12 and 3.13 gave bitwise identical results.

## Services as a factor

A spec can declare services (`invocation.services`, started with `reproflow serve`, or a `url` for an
endpoint someone else runs). reprobench starts each distinct service once, waits until its gateway
reports ready, passes every case `--service NAME=URL` and stops the services at the end. The factor
kind `service` varies them, as `service_level` does above (`llm.app`, `llm.env.CUDA_VISIBLE_DEVICES`,
`llm.url`).

## How it fits

reprobench is not a second execution engine. Every case is a `reproflow run` with its own runlog, so
every case can be replayed on its own, and a container or PARMA-light export of the subject works
as in the other parts. The intended workflow across the tour: start with weak profiles, let
reprobench show whether a result already holds, and strengthen only where it doesn't.

## What you have now

- Experiments that vary seeds, environment, versions and services around one reference run.
- Evidence of which interventions a result needs, instead of a guess.

Further reading: [reprobench](../guide/reprobench.md),
[reproflow and reprobench](../reproflow_reprobench_architecture.md),
[profiles and verified results](../profile-results.md).
