# Overview

## How it works

<p align="center">
  <img src="assets/architecture.svg" alt="reproflow's layers: a language-agnostic core (Nix flakes from templates, runs and replays, runlogs, artifact fingerprints, containers, services), language plugins (rfpy for Python, further languages through the plugin contract), framework profiles and add-ons (PyTorch, TensorFlow, JAX, scikit-learn, Hugging Face, Ray), and an export to the PARMA assessment ecosystem; reprobench for reproducibility benchmarking alongside" width="820">
</p>

The architecture separates three concerns:

- **The core** (`reproflow`, Go) knows no programming language and no framework. It reads a
  language-neutral spec and a Nix flake, and runs, records, replays, packages and serves the nodes
  they describe.
- **Language plugins** turn a project into that spec. **rf-py** (`rfpy`) is the plugin for Python:
  it reads `pyproject.toml`, the lock and the code. Other languages can be added as plugins through
  a small command-line contract ([plugin contract](reference/plugin-contract.md#language-plugins)),
  without changing the core.
- **Framework profiles** live inside a plugin: rf-py's profiles know how to seed and make
  deterministic torch, TensorFlow, JAX, scikit-learn and others
  ([profiles](../rf-py/src/rfpy/profiles.py)); its SDK (`import reproflow as rf`) applies them inside
  the process. Supporting a further framework means adding a profile, not changing the core.

**reprobench** sits on top: it runs a project under varied conditions through reproflow and
compares the results ([reprobench](guide/reprobench.md)). The design documents are under
Architecture: [reproflow and reprobench](reproflow_reprobench_architecture.md) and the
[runtime adapter model](runtime_adapter_model.md).

## Features

| | in 0.0.1 |
|---|---|
| Nodes with a declared interface (flags, variables, the files they read and write), checked on every call | tested |
| Hermetic runs, runlogs, replay with output comparison, `--outputs-to` | tested |
| Profiles `none < seeded < deterministic < serial` and a thread setting, per framework | tested |
| Remote artifacts (Hugging Face, URLs) pinned by digest; state artifacts with snapshots and `--restore-state` | tested |
| Recording and replaying API calls (`network = "record"`) | tested |
| Containers: `ship`, `sail`, `onboard` (the same node as an image, replayable) | tested |
| Service nodes: `serve` with an identity document; clients that pin and record a service | experimental |
| `reprobench`: experiments over arguments, environment, dependency versions, services | experimental |
| `export parma`: node declarations for [PARMA-light](https://github.com/fraunhofer-iais/parma_light) | tested |

Tested: covered by the end-to-end tests ([ci/e2e.py](../ci/e2e.py), [ci/shapes.py](../ci/shapes.py)).
Experimental: works and has tests, but its format is more likely to change. Changes are listed in
the [changelog](project/changelog.md).

## Supported (tested in 0.0.1)

Two kinds of evidence back this table. The **scenarios** (rf-py's examples: plain Python, numpy,
SQLite state, an OpenAI-compatible API, pip and Poetry projects, Hugging Face models and datasets,
containers, a served LLM, CUDA) run end to end in CI ([ci/e2e.py](../ci/e2e.py)): set up, check,
compile, run, and a replay whose outputs are identical. The **framework profiles** are verified
with reprobench over version stacks (each level, repeated, on 1 to 32 CPUs and on a GPU;
[results](profile-results.md)).

| | |
|---|---|
| Platform | Linux x86_64; Nix 2.18 or newer with flakes (tested with 2.34); Docker for containers (tested with 29) |
| Python projects | Python 3.10 to 3.14 (rfpy itself needs 3.11+; TensorFlow has no 3.14 wheels yet); uv (native), pip (`pylock.toml`) and Poetry (`poetry.lock`) |
| Frameworks (profiles) | numpy, scikit-learn, torch, tensorflow/keras, jax, xgboost, lightgbm, onnxruntime, transformers, ray, mlflow |
| GPU | NVIDIA with CUDA 12 (torch, tensorflow, jax; tested on a V100, sm70) |
| Remote artifacts | Hugging Face models and datasets, files from a URL |
| Services | llama.cpp (`llama-server`) from nixpkgs |

Not in the range yet: macOS and other architectures, other GPU vendors, vLLM, data on
stdin/stdout, gated Hugging Face repositories. See the
[known limitations](#known-limitations-001).

## Known limitations (0.0.1)

- **Local path dependencies outside the project** (`helper = { path = "../helper" }`) aren't part
  of the build: `check` reports them. Move the library into the project, make the project the uv
  workspace root that contains both, or depend on a wheel or a git URL.
- **Node interfaces:** positional arguments and subcommands (`cli.py train --epochs 3`) can't be
  declared in a closed interface yet: use `--interface open` for such nodes (extra arguments are
  recorded). Data on stdin/stdout is not supported yet ([node interface](node_interface.md)).
- **Credentials vs. replay:** a non-secret value with a credential-like name (`SORT_KEY=date`) is
  masked too, so a replay needs it from the shell.
- **The SDK comes from a local index** until rf-py-sdk is on PyPI
  ([getting started](getting-started.md#the-sdk-index)). The lock names that index: a first build on
  another machine needs it there too (later builds take the wheel from the Nix store).
- **Packages built from source:** setuptools is added automatically, torch extensions are built by
  the torch scaffolds ([tour, part 4](tour/gpu.md#packages-built-from-source)). Not covered: other
  build backends (hatchling, scikit-build), compiled packages with their own native dependencies
  (llama-cpp-python, kenlm, pycuda), and packages that no longer build with current CUDA or
  compilers. There is no shared binary cache for such builds yet.
- **pip lock** is experimental in pip 26.1; the pylock adapter reads the PEP 751 format, so other
  writers (uv, pdm) work too.
- **Large inputs** are hashed in full on every run (`manifest`); `metadata` is the cheap
  alternative.
- **Remote artifacts:** Hugging Face repositories and files from a URL; an archive from a URL is one
  file (not unpacked). Gated repositories are not tested. Files in the verified cache
  (`store = false`) have no garbage collection yet.
- **Network recording:** only clients that honour `HTTPS_PROXY` are recorded (aiohttp only with
  `trust_env=True`; gRPC partly). Container runs (`sail`) aren't recorded yet. HTTP/2 is negotiated
  down to HTTP/1.1 towards the node.
- **State snapshots** are whole copies per change (a 10 GB index changed by one row is another
  10 GB in the store); `snapshot = false` keeps fingerprints only.
- **Containers:** if the Docker daemon can't enter `~/.cache`, `sail` puts the node's cache under
  `out/.reproflow/` (the run says so).
- **PARMA-light:** `export parma` covers an image's default node; an `entrypoint` field on
  PARMA-light's side would let one image serve all nodes.

## reproflow and PARMA-light

[PARMA-light](https://github.com/fraunhofer-iais/parma_light) composes assessment steps (data
checks, predictions, metrics, robustness, fairness, a report) into workflows of containers and runs
them, passing files between them. reproflow is optional for it: PARMA-light runs any container
image that follows its conventions. reproflow is one way to build such images, when a step should
be reproducible: the image carries a pinned environment, a declared interface and a profile, and
every run of the step can be recorded and replayed outside the workflow as well.

`reproflow onboard && reproflow export parma` onboards a node: `onboard` checks and compiles the
project and builds the image (`check`, `compile`, `ship`), and `export parma` writes the
PARMA-light node declaration from the node's interface, for PARMA-light 2.1: files become mounts
at their paths in the container, environment variables stay environment variables, and flags that
carry values (`--epochs`, `--seed`) become command-line parameters. What PARMA-light can't express
(a file named by a flag without a default path, a switch without a value, data on streams) is
reported instead of exported. The [tour, part 2](tour/classifier.md#export-to-parma-light) exports an
evaluation step.

## Status and maintenance

reproflow is a research prototype, published as a result of a research project. It is tested
within the range above, but it is not a supported product: there is no release schedule, and
updates, fixes and answers to issues happen on a best-effort basis, depending on future projects.
Pin the version you use. Bug reports and pull requests are welcome all the same
([contributing](project/contributing.md)).
