# Core and plugin contract

`reproflow` (directory [reproflow/](../../reproflow), Go) is the language-agnostic core:
reproducible runs of compiled projects. A project is compiled into two derived files, which are
all the core reads:

- `reproflow.spec.json`: the canonical description of the project (environment,
  source boundary, nodes with their interfaces, profiles, seeds, inputs and
  outputs, artifacts), with a digest over its content;
- `flake.nix` (+ `flake.lock`): how to build each node, with every input pinned.

A **language plugin** writes them from the project's own files (for Python:
`rfpy` from [rf-py](rf-py.md), reading `pyproject.toml`, the lock and the
code). The core validates what the plugin wrote, locks the flake inputs, runs
nodes hermetically, and records each run in a runlog that can replay it.

## Install

Requires Nix with flakes (`sh <(curl -L https://nixos.org/nix/install) --no-daemon`).

```bash
nix profile install ./reproflow     # or: nix run ./reproflow -- <command>
```

[Getting started](../getting-started.md) builds the core and the Python plugin into `.tools/`
instead.

## Language plugins

The core knows no language and no plugin by name. It uses the plugins listed in
`RF_PLUGINS` (commands separated by `;`), or else every executable named
`reproflow-plugin-*` on `PATH` (rf-py's package provides
`reproflow-plugin-python`). A plugin implements:

```
<plugin> info                      {"name", "language", "version", "init"}
<plugin> detect  <path>            exit 0 if it handles the project
<plugin> check   <path>            {"plugin": {...}, "findings": [...]}
<plugin> compile <path> --dry-run  the canonical spec JSON, writes nothing
<plugin> compile <path>            writes reproflow.spec.json + flake.nix
<plugin> vary    <path> --set JSON (optional) applies a change set to a project copy and relocks
```

rf-py's implementation of the contract is in
[rf-py/src/rfpy/cli.py](../../rf-py/src/rfpy/cli.py); `vary` is what
[`reproflow variant`](#commands) and [reprobench](../guide/reprobench.md) use.

## Commands

```bash
reproflow check                      # plugin findings + spec schema, artifacts, git, freshness
reproflow compile [--commit]         # plugin writes the derived files; core validates + locks
reproflow explain [--node N]         # every effective value and where it came from
reproflow run .#train --seed 3 -- --out-dir out    # hermetic run, recorded in a runlog
reproflow run <runlog.json>          # replay a recorded run (compares outputs)
reproflow ship && reproflow sail     # the same node as a container image (onboard: check + compile + ship)
reproflow show [RUNLOG] [--node N]   # a runlog, readable: parameters, fingerprints, comparisons
reproflow runs [--node N] [--last]   # this project's runs
reproflow variant . --out DIR --set JSON   # a copy with other pins/settings, relocked and compiled
reproflow serve .#llm                # a service node behind a gateway (identity, readiness)
reproflow run .#answer --service llm=URL   # a client of services: traffic recorded, replayable
reproflow resend <runlog.json>       # send recorded service requests again, compare answers
```

Service nodes: [service nodes (design)](../service_nodes.md).

`reproflow help` lists everything (`push`, `export parma`, `onboard`, the nix
wrappers `build`, `develop`, `relock`, `hash`, `check-build`); its output is the
[reproflow CLI reference](cli-reproflow.md). Node caches live in `~/.cache/reproflow/`. The
[tour](../tour/index.md) uses every command on real projects.

## Runlogs

Every run (`run`, `sail`, `serve`) writes a runlog, a JSON file that is also a command:
`reproflow run RUNLOG` replays the run. `reproflow show [RUNLOG]` prints one readably, `--json` as
it is. Where runlogs go (first match wins): `--runlog-out FILE`;
`$RF_RUNLOG_DIR/<project>-<hash>/`; `runlog_dir` in `[tool.reproflow]` (relative to the project,
for a project that keeps its runs in the repository);
`$XDG_STATE_HOME/reproflow/runs/<project>-<hash>/` (default `~/.local/state/…`). Network
recordings (`<run>.net/`) and the GC roots of state snapshots sit next to the runlog.

| field | meaning |
|---|---|
| `reproducibility` | `baseline`, `overridden`, `inherited_host_env` |
| `target.flake.local_source_identity` | `git:<commit>`, or `git:<commit>-dirty-<hash of the changes>` |
| `target.image` | container runs: image, image id, node, spec digest |
| `invocation.seed` | the seed's value and its source |
| `invocation.parameters` | every parameter of the node's interface: its value, and whether it was given, a default or unset |
| `invocation.env_config` | `--env` values and env-file content (credentials masked): what a replay uses |
| `invocation.options` | values of the variables the node declares as run-time options (not overrides) |
| `invocation.override_warnings` | overrides of values the node or its profile sets |
| `invocation.host_environment` | `--env_mode inherit` only: the host's variables, credentials masked |
| `invocation.host_requirements` | e.g. `nvidia-driver`; with `invocation.host_nvidia_driver`, the driver used |
| `invocation.node_cache` | the node's cache: path, environment key, `cold` or `warm`, files, bytes |
| `runtime_report` | what `rf.apply_profile()` did in the process: each action applied, skipped or failed; `not_applied` if expected but missing |
| `artifacts` | per artifact: role, binding, path, status (`ok`, `missing`, `stale`, `unresolved`, `unbound`, `not_on_host`, `error`, or `pinned` for remote inputs), strategy, fingerprint; for state also the fingerprint before and the snapshots |
| `artifact_comparison` | replays: per artifact `identical`, `differs`, `different_start_state` (state) or `not_comparable` |
| `undeclared_writes` | what the run wrote in its working directory outside its declared artifacts (in a container: outside its mounts) |
| `network` | mode, recording, source (replays), fingerprint, requests, recorded and replayed counts, misses, hosts, models |
| `services` | per used service: endpoint and its origin, identity document, pin result, identities and instances seen, recording |
| `credential_fingerprints` | salted, slow fingerprints of the credentials a run had, to compare on replay |

## Source layout

```
cmd/reproflow/       main
internal/cli/        commands: compile/check/explain (project_commands.go), run and replay
                     (run*.go, state.go, node_cache.go, net.go, ...), containers (sail, resail)
internal/spec/       reproflow.spec.json: types, validation, digest
internal/plugin/     the plugin contract and discovery
internal/runlog/     the runlog format
internal/artifacts/  artifact fingerprints
internal/netrec/     HTTP(S) recording proxy (forward for network-using nodes, reverse for services)
internal/service/    service identity document and answer comparison
internal/nix/        nix invocation
```

## Tests

```bash
nix shell nixpkgs#go -c go test ./...
```

The end-to-end scenarios (rf-py's examples through check, compile, run, replay, containers and
services) are in [ci/e2e.py](../../ci/e2e.py); see also
[reproflow and reprobench](../reproflow_reprobench_architecture.md).
