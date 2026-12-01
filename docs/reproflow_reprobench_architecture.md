# Reproflow / Reprobench Architecture

## Core Split

`reproflow` is the packaging and execution layer.

Its responsibilities are:

- define executable nodes and pipelines
- package them into reproducible runnable subjects
- pin environment and dependency state
- expose controlled override surfaces
- execute runs
- capture provenance for each run

`reprobench` is the controlled-variation and aggregation layer.

Its responsibilities are:

- define experiment specs over runnable subjects
- prepare controlled variants
- invoke `reproflow run` repeatedly
- collect run provenance and outputs
- aggregate and compare results across runs

Short version:

- `reproflow`: make workflows executable and reproducible
- `reprobench`: systematically vary and study those executable workflows

## Reproflow Responsibilities

`reproflow` should own:

- node and pipeline definition
- environment packaging
- dependency pinning
- runtime entrypoints
- artifact wiring
- provenance capture
- actual execution

`reproflow` subjects should be pinned but intentionally parameterizable.

There are two kinds of parameterization:

### 1. Packaging-time parameterization

- dependency versions
- selected package stacks
- backend/runtime choices
- default environment variables
- pipeline composition choices

### 2. Run-time parameterization

- CLI arguments
- environment variable overrides
- seed values
- input artifact choices
- runtime resource settings

`reproflow run` should:

- resolve the packaged subject
- apply declared overrides
- execute the node or pipeline
- record provenance for the effective run state

The provenance should reflect both:

- the packaged baseline
- the actual overridden effective state used for that run

## Reprobench Responsibilities

`reprobench` should not be a second execution engine.

Instead it should:

- define experiment cases
- expand case matrices
- prepare case-specific variants
- invoke `reproflow run`
- collect provenance and outputs
- aggregate, compare, and report

So the intended flow is:

1. `reproflow` packages a runnable subject
2. `reprobench` defines controlled variations over that subject
3. `reprobench` invokes `reproflow run` for each case
4. `reprobench` aggregates provenance and results

## Across Language Barriers

Both tools should stay generic.

`reproflow` should not fundamentally care whether a subject is:

- Python-based
- R-based
- shell-based
- container-based
- Nix-based
- mixed-language

The cross-language abstraction should be:

- a packaged executable subject
- a pinned environment identity
- declared override surfaces
- provenance capture

Likewise, `reprobench` should not encode language-specific experiment semantics.

It should vary generic properties of runnable subjects such as:

- invocation arguments
- environment variables
- artifact bindings
- dependency state
- subject selection
- pipeline selection/composition state

Language- or ecosystem-specific realization lives in the language plugins, not in the generic spec model or in reprobench.

## Dependency Drift

Dependency drift crosses the language boundary, so it should be represented semantically in `reprobench`, not as package-manager commands.

Example:

- desired dependency state:
  - `torch = 2.4.0`

This means:

- the intended package state changed

It does **not** mean:

- run a Python-specific `uv add ...` command directly in the core spec model

Instead:

- `reprobench` expresses the desired dependency variation generically
- for compiled subjects (backend `compiled_project`) it calls
  `reproflow variant <subject> --out DIR --set JSON`: the core copies the project, the
  project's language plugin applies the change set and relocks (plugin verb `vary`), the
  core compiles the copy

Examples of realization:

- Python project (rf-py, `rfpy vary`):
  - rewrite `pyproject.toml` pins / Python / nixpkgs
  - relock (`uv lock`)
  - the core compiles and runs the resulting flake
- container-based workflow:
  - swap base image / image tag
- future R workflow:
  - update lockfile / package set in an R-specific adapter

## Practical Rule Of Thumb

`reproflow` owns the mechanics of execution and provenance.

`reprobench` owns the mechanics of controlled variation and aggregation.

More concretely:

- if the question is:
  - "what exactly is executable, how is it packaged, and how is it tracked?"
  - this belongs to `reproflow`

- if the question is:
  - "which factors should be varied across repeated runs, and how should the results be compared?"
  - this belongs to `reprobench`

## Domain Templates

Domain conventions such as:

- `prepare_dataset`
- `train`
- `eval`

should not be hard requirements of either core tool.

Those belong in optional domain template layers, for example:

- object detection pipeline templates
- later other ML or non-ML workflow templates

The cores remain generic.
The templates provide suggested roles, contracts, and scaffolds.

## Internal Layering

Without adding new top-level tools, the current architecture works best when
each component also keeps a clear internal split:

### `rf-py`

- scaffold:
  - packaging/build realization for a language or ecosystem
- source boundary:
  - the effective packaged subject definition
- runtime profile:
  - reproducibility/runtime policy attached to generated apps
- nodes:
  - `[tool.reproflow.nodes]` in pyproject.toml (or `@rf.node` in code): run
    target, template + profile, seed binding, options, inputs and outputs

### `reproflow`

- target resolution
- runtime env assembly
- runtime adapters
- execution
- profiling
- provenance emission

### `reprobench`

- spec expansion
- case preparation/materialization
- case execution
- result collection
- comparison/reporting

This keeps the user-facing architecture stable while still allowing the code
and config model to get sharper over time.

## Generic Profiling Split

Profiling should also follow the same boundary:

- `reproflow`:
  - per-run execution profiling
  - examples: captured IO size, output-dir size, later peak memory / GPU
- `reprobench`:
  - aggregation and comparison of profiling across cases
  - examples: runtime deltas, storage deltas, resource regressions
