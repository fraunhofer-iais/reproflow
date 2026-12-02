# Getting started

## Requirements

- Linux on x86_64
- [Nix](https://nixos.org/download) 2.18 or newer, a multi-user installation with flakes enabled
  ([below](#nix))
- Python 3.11 or newer and [uv](https://docs.astral.sh/uv/), to build the SDK's wheel
- git: Nix flakes only see files git tracks, so every project is a git repository
- optional: Docker (containers: `ship`, `sail`), an NVIDIA GPU with CUDA 12 (GPU nodes)

## Nix

Install Nix as a multi-user installation: a daemon owns `/nix` and builds for every user, and you
run `nix` as yourself, never with `sudo`.

```bash
sh <(curl -L https://nixos.org/nix/install) --daemon     # asks for sudo once; open a new shell afterwards
```

Distribution packages work too, once the daemon runs and you are in its group (log in again
afterwards):

```bash
sudo pacman -S nix && sudo systemctl enable --now nix-daemon.socket && sudo usermod -aG nix-users $USER   # Arch
sudo apt install nix-setup-systemd && sudo usermod -aG nix-users $USER                                     # Debian, Ubuntu
```

Then enable the `nix` command and flakes:

```bash
mkdir -p ~/.config/nix && echo "experimental-features = nix-command flakes" >> ~/.config/nix/nix.conf
nix run nixpkgs#hello                                     # check: prints "Hello, world!"
```

reproflow passes these features to its own Nix calls. The setting is for the `nix` commands you
type yourself, such as the builds below. Without it they fail with
`experimental Nix feature 'nix-command' is disabled`.

If Nix fails:

- `creating directory "/nix/store": Permission denied`: `nix` can't reach a daemon and tries to
  write the store itself. This happens when the daemon is not running (`systemctl status nix-daemon`)
  or when you are not allowed to use it: the Arch and Debian packages only admit the group `nix-users`. Don't
  work around it with `sudo nix`.
- `opening lock file "/nix/var/nix/db/big-lock": Permission denied`: an earlier `sudo nix` used the
  store directly as root. Once the daemon runs and you may use it, `nix` goes through the daemon
  again and the root-owned files don't matter. If `sudo` kept your home directory, also run
  `sudo chown -R $USER ~/.cache/nix`.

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
