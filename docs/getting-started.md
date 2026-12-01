# Getting started

## Requirements

- Linux on x86_64
- [Nix](https://nixos.org/download) 2.18 or newer with flakes enabled
  (`experimental-features = nix-command flakes`)
- Python 3.11 or newer and [uv](https://docs.astral.sh/uv/), to build the SDK's wheel
- git: Nix flakes only see files git tracks, so every project is a git repository
- optional: Docker (containers: `ship`, `sail`), an NVIDIA GPU with CUDA 12 (GPU nodes)

## Install

reproflow and its Python plugin are built from the repository with Nix. There are no binary
releases or PyPI packages yet.

```bash
git clone https://github.com/fraunhofer-iais/reproflow && cd reproflow
nix build ./reproflow -o .tools/reproflow          # the core: `reproflow`
nix build ./rf-py -o .tools/rfpy                    # the Python plugin: `rfpy`
export PATH=$PWD/.tools/reproflow/bin:$PWD/.tools/rfpy/bin:$PATH
```

reproflow finds the plugin on `PATH` (rf-py's build provides `reproflow-plugin-python`) or through
`RF_PLUGINS`.

### The SDK index

rf-py-sdk, the small library node code imports (`import reproflow as rf`), is **not on PyPI yet**.
Until it is, the repository serves it from a local package index. This is a workaround: once
rf-py-sdk and rfpy are published on PyPI, projects lock them from there and this step goes away.

```bash
./dev.sh --update-local-pypi                         # build rf-py-sdk's wheel into local/pypi
./dev.sh --start-local-pypi &                        # serve it at http://127.0.0.1:8025/
```

The index is only needed while you lock a project that uses the SDK (`rfpy addon add reproflow`);
afterwards the wheel is in the Nix store. `RFPY_SDK_INDEX` points `rfpy` to another index. A
project that never imports the SDK (like the one below) doesn't need it.

## Quickstart

The `hello` example is a Python project without dependencies. Copy it into a git repository and
make it a reproflow project:

```bash
cp -r rf-py/examples/hello /tmp/hello && cd /tmp/hello
git init -q && git add -A && git commit -qm "plain python project"

rfpy init                                            # [tool.reproflow] in pyproject.toml
rfpy node add hello --run hello.main:main --summary "Say hello" --arg name=world --commit
reproflow check                                      # what would undermine reproducibility
reproflow compile --commit                           # reproflow.spec.json + flake.nix, locked, committed
```

`--arg name=world` declares the node's one flag, `--name` (default `world`). A node's interface
is closed: every call is checked against what it declares ([node interface](node_interface.md)).

Run the node. reproflow builds its environment with Nix, runs it hermetically (variables from your
shell don't reach it) and writes a runlog:

```bash
reproflow run .#hello -- --name you
reproflow run .#hello --env GREETING_STYLE=shout -- --name you   # an override, recorded
reproflow runs                                       # this project's runs
reproflow show                                       # the last runlog, readable
reproflow run "$(reproflow runs --last)"             # replay it, with the recorded override
```

## Next steps

- [A tour of reproflow](tour/index.md) covers every feature in eleven self-contained parts, each
  on a real project: interfaces and artifacts, profiles and seeds, PyTorch on the CPU and the GPU,
  Hugging Face models and datasets, state, recorded API calls, served models, pip and Poetry
  projects, containers, PARMA-light, and experiments with reprobench.
- The [CLI reference](reference/cli-reproflow.md) lists every command.
