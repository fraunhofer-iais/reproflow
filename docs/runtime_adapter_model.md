# Runtime Adapter Model

This note explains the intended separation between scaffold env, profile env,
user overrides, and runtime adapters in `reproflow`.

## Goal

`reproflow` should execute a packaged subject with one declared effective
runtime env, while still allowing machine/runtime-specific integration points
to be modeled explicitly.

The runtime adapter exists to support that.

## Layers

### 1. Scaffold baseline env

Defined by the generated flake.

Examples:

- `LANG`
- `LC_ALL`
- `TZ`
- `HOME`
- `XDG_*`
- scaffold-intrinsic `LD_LIBRARY_PATH` fragments for wheel-based CUDA runtimes

This is the packaging/runtime-family layer.

### 2. Runtime profile env

Resolved from:

- node template
- reproducibility profile reference

Examples:

- `PYTHONHASHSEED`
- thread limits
- `CUBLAS_WORKSPACE_CONFIG`

This is the reproducibility policy layer.

### 3. User overrides

Provided at run time.

Examples:

- CLI `--env`
- CLI `--env-file`
- later possibly project or experiment config

This is the user intent layer.

### 4. Runtime adapter contributions

Computed at execution time by `reproflow run`.

Examples:

- host library bridge for legacy, uncompiled flakes (`RF_HOST_LIBRARIES`)
- future site/runtime integrations

Compiled nodes don't need it: their wrapper bridges host libraries itself.

This is the host/runtime bridge layer.

## Important boundary

Runtime adapters should be:

- generic
- environment-oriented
- host/runtime oriented
- separate from benchmark semantics

Runtime adapters should not contain:

- object-detection logic
- train/eval workflow semantics
- benchmark-specific path conventions

Those belong in:

- the benchmark project
- its wrappers
- its UX metadata

## Current validated adapter

The current concrete adapter is:

- `host_library_bridge` (legacy, uncompiled flakes; was `host_nvidia_driver_bridge`)

Its job:

- for each library the flake lists in `runtimeEnv.RF_HOST_LIBRARIES`
  (e.g. a GPU driver's `libcuda.so.1`), detect it on the host
- append its directory into `LD_LIBRARY_PATH`
- only as an explicit runtime contribution; nothing is bridged unless declared
- record that in provenance

Compiled nodes bridge host libraries in their own wrapper and state the
requirement in the spec (`nodes.<n>.host_requirements[]`: library, version
sources, versions, hints); the core checks and records it without naming a
vendor.

This is intentionally separate from:

- the scaffold baseline CUDA user-space library path

So the split is:

- packaged CUDA user-space stack: scaffold/flaked subject
- host driver boundary: the node's wrapper and spec `host_requirements[]` (compiled nodes),
  the runtime adapter (legacy flakes)

## Provenance expectation

The runlog should record:

- `runtime_profile`
- final `runtime_env`
- `runtime_adapters`

The benchmark runtime fingerprint should additionally record:

- visible devices
- CUDA availability
- driver version
- effective `LD_LIBRARY_PATH`

## Why this model is useful

It avoids two bad extremes:

1. forcing everything into the scaffold
- too inflexible
- leaks machine-local details into generic packaging

2. hiding env mutation in wrappers
- poor provenance
- hard to explain
- hard to generalize

Instead we get:

- one final effective env
- explicit host/runtime bridge
- generic architecture
- benchmark semantics kept out of core runtime machinery
