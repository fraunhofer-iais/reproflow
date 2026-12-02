# Changelog

All notable changes are listed here. Versions follow [Semantic Versioning](https://semver.org/);
before 1.0, minor versions may change the spec and the CLI (with a note here).

Components and their versions in a release: reproflow (core), rf-py (`rfpy`), rf-py-sdk.

reproflow is a research prototype (a result of the project ZERTIFIZIERTE KI); releases happen on a
best-effort basis, without a schedule.

## 0.0.1 (unreleased)

First public release.

**Core (reproflow)**
- `compile`, `check`, `explain`: a language-neutral `reproflow.spec.json` and a Nix flake per
  project, written by a language plugin; every effective value with its origin.
- `run`: hermetic runs (a node's own environment only), runlogs with source identity, environment
  (credentials masked), seed, profile, every parameter of the node's interface, fingerprints of all
  inputs and outputs, host checks (GPU driver) and undeclared writes.
- Replay (`run RUNLOG`) with output comparison, `--outputs-to`, `--restore-state` for state
  artifacts (snapshots in the Nix store).
- Node interfaces: flags, environment variables and data per channel; closed interfaces are checked
  before each run.
- Network recording and replay for API calls (`network = "record"`); a replay answers from the recording, and credentials
  it doesn't need get a placeholder (the real value is never recorded).
- Service nodes: `serve` (gateway, readiness, identity document), clients that pin and record a
  service (`uses`), `resend`.
- Containers: `ship`, `sail` (mounts for the output directory and declared artifacts, lost-write
  report, replay in the same image), `onboard`.
- `variant` (dependency variants through the language plugin), `show`, `runs`.
- Nodes without a network declaration are observed: the run names the hosts it contacted (HTTPS
  tunnelled as is); `network = "off"` opts out.
- `run` refuses when `pyproject.toml` or the lock changed since `compile`, or when files under the
  source roots aren't tracked by git (Nix wouldn't see them); `--allow-stale` runs anyway, recorded.
- `export parma`: PARMA-light 2.1 node declarations from the node's interface (files as mounts,
  values as environment variables or command-line parameters).

**rf-py**
- `rfpy init`, `node add|update|arg|var|file|stream`, `artifact add`, `addon add`, `check`,
  `compile`; uv natively, pip and Poetry through lock adapters.
- Profiles `none < seeded < deterministic < serial` and a thread setting, over the frameworks
  detected in the lock (adjustable per node).
- Remote artifacts (Hugging Face, URLs) pinned by digest; tools from nixpkgs (e.g. llama.cpp).
- Every node runs with a PATH of bash and coreutils (plus its tools), and images contain `/bin/sh`:
  code that starts processes (`subprocess(shell=True)`, Ray's workers) works in containers, and a
  node no longer falls back to the host's `/bin`.
- The scaffold templates share `_partials` without symlinks, so a copy of the repository that lost
  them (a ZIP download, some unzip tools) still generates working flakes.

**rf-py-sdk**
- `rf.apply_profile()` with adapters per framework, the in-process runtime report, node decorators.

**reprobench**
- Experiment specs (reference run plus factors: arguments, environment, dependency versions,
  version stacks, services), run through reproflow, with result comparison.
