# rf-py

reproflow's Python support (directory [rf-py/](../../rf-py)). Two packages with separate roles:

| | `rf-py` | `rf-py-sdk` ([rf-py/sdk/](../../rf-py/sdk)) |
|---|---|---|
| what | the authoring tool and language plugin: the `rfpy` command | what a node's own code calls |
| import name | `rfpy` (nobody imports it) | `reproflow` (`import reproflow as rf`) |
| where it runs | your machine, at development time | inside the nodes, at run time |
| dependencies | `rf-py-sdk`, nothing else | none (numpy and torch are used if installed) |

The reproflow core (Go) knows no language: it reads
`reproflow.spec.json` and the flake, and asks a language plugin to write them
([plugin contract](plugin-contract.md)). `rfpy` is that plugin for Python projects. The SDK is
described in [rf-py-sdk](rf-py-sdk.md).

## Install

```bash
nix build ./rf-py -o .tools/rfpy    # from the repository root: bin/rfpy, and bin/reproflow-plugin-python
```

The core finds the plugin as `reproflow-plugin-python` on `PATH`, or through
`RF_PLUGINS` (a `;`-separated list of plugin commands), e.g.
`RF_PLUGINS=$PWD/.tools/rfpy/bin/rfpy`.

## Use

```bash
rfpy init                                   # [tool.reproflow] in pyproject.toml, inferred
rfpy node add train --profile seeded --seed-arg seed --writes model=--out-dir/model.npy
rfpy node arg train epochs --type int --default 200   # the interface, one element at a time
reproflow check && reproflow compile        # the core calls `rfpy check` / `rfpy compile`
reproflow run .#train --seed 3 -- --out-dir out
```

`rfpy --help` lists the commands (the [rfpy CLI reference](cli-rfpy.md)); the plugin contract the
core calls (`info`, `detect`, `check`, `compile`, and `vary` for `reproflow variant`) is described
in [src/rfpy/cli.py](../../rf-py/src/rfpy/cli.py). Profiles: levels
`none < seeded < deterministic < serial` and a thread setting (`threads = "host"` or N), see
[src/rfpy/profiles.py](../../rf-py/src/rfpy/profiles.py) and
[profiles and verified results](../profile-results.md); node interfaces:
[node interface](../node_interface.md); service nodes: [services in rf-py](../guide/services.md).

- [A tour of reproflow](../tour/index.md): every feature on real projects, part by part.
- [rf-py/examples/](../../rf-py/examples): the canonical examples; each README's *Set up* block is
  the exact setup, and the example tests run it.

## `pyproject.toml` keys

What `rfpy init`, `rfpy node …` and `rfpy artifact …` write; all of it can be edited by hand. The
interface tables of a node (`args`, `env`, `files`, `streams`) are described in
[node interface](../node_interface.md).

```toml
[tool.reproflow]
nixpkgs = "nixos-25.11"          # pinned; never "latest"
python = "python312"             # default: inferred from requires-python and the lock
scaffold = "uv"                  # or uv-torch, uv-torch-cuda-wheel, …
dependencies = "uv"              # or "poetry" / "pylock": the lock the environment is built from (inferred)
default = "train"                # the image's default node (default: the first node)
threads = 8                      # for all nodes: "host" or a fixed N
cuda_archs = "7.0;8.0;8.6;8.9;9.0"   # torch scaffolds: GPU architectures torch extensions are compiled for
wrapper_cwd = "caller"           # or "source" if the code reads files relative to its source directory
runlog_dir = "runs"              # optional: keep this project's runlogs in the repository

[tool.reproflow.source]          # optional; inferred from the hatch config or ./src
include = ["…"]                  # flat layouts: list files and directories explicitly

[tool.reproflow.tools]           # tools from nixpkgs on the nodes' PATH
packages = ["llama-cpp"]

[tool.reproflow.nodes.NAME]
run = "module:function"          # or a script path, run like `python train.py`
summary = "…"
interface = "closed"             # or "open": extra arguments allowed (recorded)
template = "pytorch_training"    # profile family
profile = "serial"               # none < seeded < deterministic < serial
threads = 8                      # "host" or N
apply_profile = "launcher"       # optional: the launcher calls rf.apply_profile() (default: the code)
network = "record"               # or "audit", "off"; undeclared: observed

[tool.reproflow.nodes.NAME.args]  # the interface: see node interface
seed    = { flag = "--seed", type = "int", default = 0, role = "seed" }
out_dir = { flag = "--out-dir", type = "dir", required = true, writes = { model = "model.npy" } }

[tool.reproflow.artifacts]
NAME = { kind = "file", format = "npy", fingerprint = "sha256" }   # sha256 | canonical_json | manifest | metadata | sqlite | probe
#        sqlite: ignore = ["table.column"]; probe: probe = "module:function"; state: snapshot = false
NAME = { kind = "dir", source = "hf", type = "model", repo = "org/name", revision = "main" }   # a pinned remote input; optional:
#        include = ["*.json"], exclude = ["*.bin"], env = "VAR" (default RF_ARTIFACT_<NAME>), store = false (verified cache)
NAME = { kind = "file", source = "url", url = "https://…", sha256 = "…" }   # one pinned file
```

## Source layout

```
src/rfpy/          the plugin
  cli.py           commands and the plugin contract
  project.py       pyproject.toml + lock + code -> the spec; compile to disk
  check.py         language-level findings (lockfiles.py, wheels.py: lock and wheel checks)
  decorators.py    @rf.node declarations, read from the source without importing it
  source.py        questions about the project's code, answered from its AST
  artifacts.py     Hugging Face / URL artifacts pinned in reproflow.lock.json
  authoring.py     init, node and artifact commands (edit pyproject.toml)
  addons.py        rf-py-sdk as a dependency (`rfpy addon add reproflow`), or a copy (`--copy`)
  render.py        the flake from the spec (template data + rf-render)
  snippets.py      shell and Nix snippets the wrapper templates embed
  profiles.py      the profile levels and thread setting (env per framework; the SDK does the in-process part)
  gpu.py           CUDA knowledge: driver requirements, CUDA archs, CUDA package sets for tools
  services.py      service nodes and the services a node uses (spec, checks)
  vary.py          `rfpy vary`: change sets for `reproflow variant` (pins, workspace), relocked
  onboard.py       `rfpy init` for existing projects (lock managers, uv)
templates/python/  flake scaffolds: uv, uv-torch, uv-torch-cuda-wheel, uv-torch-cuda-nixpkgs
                   (shared parts in _partials/, linked into each scaffold)
scripts/rf-render.sh   mustache renderer the plugin calls
sdk/               rf-py-sdk
```

## Tests

```bash
(cd rf-py && uv run --frozen --with pytest python -m pytest -q tests)   # unit tests
python3 rf-py/tests/examples/run_examples.py --rfpy .tools/rfpy/bin/rfpy
                   # sets every example up from its README, compiles it and compares
                   # spec and flake with tests/examples/expected/ (--update rewrites them)
```
