# Overview

## How it works

<p align="center">
  <img src="assets/architecture.svg" alt="reproflow's layers: a language-agnostic core (Nix flakes from templates, runs and replays, runlogs, artifact fingerprints, containers, services), language plugins (rfpy for Python, further languages through the plugin contract), framework profiles and add-ons (PyTorch, TensorFlow, JAX, scikit-learn, Hugging Face, Ray), and an export to the PARMA assessment ecosystem; reprobench for reproducibility benchmarking alongside" width="820">
</p>

A language plugin (rf-py for Python) reads a project and writes a language-neutral spec and a Nix
flake. The core (`reproflow`) builds the node's environment from them, runs it hermetically,
writes a runlog of everything the run used, and replays runs from their runlogs. Framework
profiles control what varies inside the process; reprobench measures which of these controls a
result actually needs. Details: [architecture](architecture.md).

## Features

- Nodes with a declared interface (flags, variables, the files they read and write), checked on
  every call
- Hermetic runs, runlogs, replay with output comparison, `--outputs-to`
- [Profiles](guide/profiles.md) `none < seeded < deterministic < serial` and a thread setting,
  per framework
- Remote artifacts (Hugging Face, URLs) pinned by digest; state with snapshots and
  `--restore-state`
- Recording and replaying API calls
- Containers: `ship`, `sail`, `onboard`: the same node as an image, replayable
- `export parma`: node declarations for [PARMA-light](https://github.com/fraunhofer-iais/parma_light)
- [Service nodes](guide/services.md) (experimental): `serve` with an identity document; clients
  that pin and record a service
- [reprobench](guide/reprobench.md) (experimental): experiments over arguments, environment,
  dependency versions, services

Experimental: works, but its format is more likely to change. Changes are listed in the
[changelog](project/changelog.md).

## Supported

| | |
|---|---|
| Platform | Linux x86_64; Nix 2.18 or newer with flakes; Docker for containers |
| Python projects | Python 3.10 to 3.14 (rfpy itself needs 3.11+; TensorFlow has no 3.14 wheels yet); uv, pip (`pylock.toml`) and Poetry (`poetry.lock`) |
| Frameworks (profiles) | numpy, scikit-learn, torch, tensorflow/keras, jax, xgboost, lightgbm, onnxruntime, transformers, ray, mlflow |
| GPU | NVIDIA with CUDA 12 (torch, tensorflow, jax) |
| Remote artifacts | Hugging Face models and datasets, files from a URL |
| Services | llama.cpp (`llama-server`) from nixpkgs |

Not supported yet: macOS and other architectures, other GPU vendors, vLLM, data on stdin/stdout,
gated Hugging Face repositories.

## reproflow and PARMA-light

[PARMA-light](https://github.com/fraunhofer-iais/parma_light) composes assessment steps (data
checks, predictions, metrics, robustness, fairness, a report) into workflows of containers and runs
them, passing files between them. reproflow is optional for it: PARMA-light runs any container
image that follows its conventions. reproflow is one way to build such images when a step should
be reproducible: the image carries a pinned environment, a declared interface and a profile, and
every run of the step can be recorded and replayed outside the workflow as well.

`reproflow onboard && reproflow export parma` onboards a node: `onboard` checks and compiles the
project and builds the image, and `export parma` writes the PARMA-light 2.1 node declaration from
the node's interface. Files become mounts at their paths in the container, environment variables
stay environment variables, and flags that carry values (`--epochs`, `--seed`) become command-line
parameters. What PARMA-light can't express (a file named by a flag without a default path, a
switch without a value, data on streams) is reported instead of exported. The
[tour, part 2](tour/classifier.md#export-to-parma-light) exports an evaluation step.

## Known limitations

- **Local path dependencies outside the project** (`helper = { path = "../helper" }`) aren't part
  of the build: `check` reports them. Move the library into the project, make the project the uv
  workspace root that contains both, or depend on a wheel or a git URL.
- **Node interfaces:** positional arguments and subcommands (`cli.py train --epochs 3`) can't be
  declared in a closed interface yet: use `--interface open` for such nodes (extra arguments are
  recorded).
- **Credentials vs. replay:** a non-secret value with a credential-like name (`SORT_KEY=date`) is
  masked too, so a replay needs it from the shell.
- **The SDK comes from a local index** until rf-py-sdk is on PyPI
  ([getting started](getting-started.md#the-sdk-index)). A first build on another machine needs
  the index there too; later builds take the wheel from the Nix store.
- **Packages built from source:** setuptools is added automatically, and torch extensions are
  built by the torch scaffolds ([tour, part 4](tour/gpu.md#packages-built-from-source)). Other
  build backends (hatchling, scikit-build), compiled packages with their own native dependencies
  (llama-cpp-python, kenlm, pycuda), and packages that no longer build with current CUDA or
  compilers are not covered.
- **Large inputs** are hashed in full on every run (`manifest`); `metadata` is the cheap
  alternative.
- **Remote artifacts:** an archive from a URL is one file (not unpacked). Files in the verified
  cache (`store = false`) have no garbage collection yet.
- **Network recording:** only clients that honour `HTTPS_PROXY` are recorded (aiohttp only with
  `trust_env=True`; gRPC partly). Container runs (`sail`) aren't recorded yet. HTTP/2 is negotiated
  down to HTTP/1.1 towards the node.
- **State snapshots** are whole copies per change (a 10 GB index changed by one row is another
  10 GB in the store); `snapshot = false` keeps fingerprints only.
- **PARMA-light:** `export parma` covers an image's default node.

## Status and maintenance

reproflow is a research prototype, published as a result of a research project. There is no
release schedule; updates, fixes and answers to issues happen on a best-effort basis, depending on
future projects. Pin the version you use. Bug reports and pull requests are welcome all the same
([contributing](project/contributing.md)).
