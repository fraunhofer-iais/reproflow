# Architecture

The [overview](overview.md) shows the layers in one picture; this page describes them.

## Components

- **The core** (`reproflow`, Go) knows no programming language and no framework. It reads a
  language-neutral spec and a Nix flake, and runs, records, replays, packages and serves the nodes
  they describe ([core and plugin contract](reference/plugin-contract.md)).
- **Language plugins** turn a project into that spec. **rf-py** (`rfpy`) is the plugin for Python:
  it reads `pyproject.toml`, the lock and the code. Another language is another plugin, behind a
  small command-line contract, without changes to the core.
- **Framework profiles** live inside a plugin. rf-py's [profiles](guide/profiles.md) know how to
  seed torch, TensorFlow, JAX, scikit-learn and others and make them deterministic; its SDK
  (`import reproflow as rf`) applies them inside the process. A further framework is a further
  profile, not a change to the core.
- **reprobench** runs a project under varied conditions through reproflow and compares the
  results ([reprobench](guide/reprobench.md)). It is not a second execution engine: every case is
  a `reproflow run`.

## What a project contains

| kind | files | written by |
|---|---|---|
| **authored** | `pyproject.toml` (`[project]` and `[tool.reproflow.*]`), your code | you, helped by `rfpy init`, `rfpy node …`, `rfpy artifact …` |
| **resolved** | `uv.lock` (or `poetry.lock`, `pylock.toml`), `flake.lock`, `reproflow.lock.json` (remote artifacts) | uv (or Poetry, pip), Nix, `rfpy lock`; committed |
| **derived** | `reproflow.spec.json`, `flake.nix` | `reproflow compile`; committed, never edited |

The core reads only the derived files. reproflow writes nothing else into the project: runlogs
go to `~/.local/state/reproflow/runs/<project>-<hash>/` (`RF_RUNLOG_DIR` moves them), caches to
`~/.cache/reproflow/`.

## A run's environment

A node runs hermetically: variables from the caller's shell don't reach it. Its environment is
assembled in layers, and the runlog records the result and where each value came from:

1. **the baseline** from the flake: locale, time zone, a fixed home, cache directories, the
   library paths of the packaged stack (CUDA user-space libraries included);
2. **the profile**: the variables of the node's level and thread setting;
3. **overrides** given for this run (`--env`, `--env-file`): the run is marked overridden, and
   credentials are masked;
4. **host requirements**: what can't be packaged, such as the GPU driver's `libcuda`, is declared
   in the spec (`host_requirements`), bridged by the node's wrapper, and checked and recorded by
   the core without naming a vendor.

## Varying a project

reprobench varies generic properties of a project: arguments, environment variables, artifact
bindings, dependency versions. It expresses a dependency change as data (`torch = 2.4.0`), not as
a package-manager command. The core realises it with `reproflow variant`: it copies the project,
the project's plugin applies the change and relocks (`rfpy vary` for Python), and the core
compiles the copy. reprobench then runs each case through `reproflow run` and compares the
runlogs and outputs.

## Boundaries

- The core and reprobench know no language, framework or vendor; that knowledge lives in the
  plugins and their profiles.
- Domain conventions (`prepare`, `train`, `evaluate`) are not required by either tool: a node is
  whatever the project declares.
- Profiling follows the same split: the core measures each run (time, memory, output sizes);
  reprobench compares those measurements across cases.
