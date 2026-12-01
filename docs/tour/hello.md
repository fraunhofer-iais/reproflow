# Part 1: Hello world

**The situation.** Before reproflow goes near a real model, you want to see its whole process once,
on a project where nothing can go wrong: write a few lines of Python, make them a reproflow node,
run it, replay it, and run the same node in a container. Everything later parts do builds on these
steps.

**The project.** A greeting, written here from scratch: no dependencies, one entry point, one flag
and one output file.

## Write the project

```bash
mkdir -p $TOUR/hello/src/hello && cd $TOUR/hello
cat > pyproject.toml <<'EOF'
[project]
name = "hello"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = []

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
EOF
touch src/hello/__init__.py
```

and `src/hello/main.py`:

```python
import argparse
import os
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Write a greeting.")
    parser.add_argument("--name", default="world")
    parser.add_argument("--out-dir", type=Path, default=Path("out"))
    args = parser.parse_args()

    greeting = f"hello {args.name}"
    if os.environ.get("GREETING_STYLE") == "shout":
        greeting = greeting.upper() + "!"
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "greeting.txt").write_text(greeting + "\n")
    print(greeting)
```

`GREETING_STYLE` is there to show what reaches the process. Lock the (empty) dependencies with uv
and make the project a git repository:

```bash
uv lock
git init -q && git add -A && git commit -qm "hello"
```

## Make it a reproflow project

```bash
rfpy init
#   [tool.reproflow]
#   nixpkgs = "nixos-25.11"    # pinned; change deliberately
#   python = "python314"    # uv.lock: all packages from wheels (compared 3.11, 3.12, 3.13, 3.14)
```

`init` writes only what it can infer: the pinned nixpkgs, the Python version and, where they apply,
a scaffold (for example CUDA wheels) and the files of a flat layout. Nodes are added explicitly. In
a project with `[project.scripts]`, `init` prints the matching `node add` commands
(`--with-scripts` adds them all).

## Declare the node

A **node** is an entry point reproflow runs, with a declared **interface**: every flag it takes and
every file it reads or writes ([node interface](../node_interface.md)).

```bash
rfpy node add hello --run hello.main:main --summary "Write a greeting" \
    --arg name=world --writes greeting=--out-dir/greeting.txt
#   [tool.reproflow.nodes.hello]
#   run = "hello.main:main"
#   interface = "closed"    # closed: every call is checked against the tables below
#   summary = "Write a greeting"
#
#   [tool.reproflow.nodes.hello.args]
#   name = { flag = "--name", type = "str", default = "world" }
#   out_dir = { flag = "--out-dir", type = "dir", writes = { greeting = "greeting.txt" } }
#
#   declared [tool.reproflow.artifacts] greeting = { kind = "file", fingerprint = "sha256" }    # implied by a node binding
```

- `--arg name=world` declares the flag `--name` with its default (`--arg FLAG[:TYPE][=DEFAULT][!]`,
  the flag written without its dashes; `!` makes it required).
- `--writes greeting=--out-dir/greeting.txt` says that the node writes the **artifact** `greeting`,
  the file `greeting.txt` in the directory `--out-dir` names. Naming the flag declares it too.
- The artifact wasn't declared yet, so `node add` declared it, with a fingerprint guessed from the
  file name (an **implied artifact**; `rfpy artifact add` declares one explicitly, `--no-declare`
  turns the guessing off).

Everything goes into `pyproject.toml` as plain TOML, which you can also edit by hand.

## Check and compile

```bash
git add -A && git commit -qm reproflow
reproflow check
#     rf-py 0.0.5 (python) - language checks
#       ✓ OK    nodes.hello                run target hello.main:main found
#       · INFO  nodes.hello                no profile - runs with the scaffold baseline env only
#       · INFO  nodes.hello                interface closed: 2 flag(s), 0 variable(s) - every call is checked against them
#       ✓ OK    uv.lock                    up to date with pyproject.toml
#     reproflow (core) - spec, git and derived files
#       ✓ OK    spec schema                reproflow.spec/0.1, 1 nodes, plugin rf-py
#       · INFO  reproflow.spec.json        not generated yet - run `reproflow compile`
#     0 error(s)
reproflow compile --commit
#     committed 682329e: reproflow compile: hello 0.1.0 (spec 08d65a5ac771)  (reproflow.spec.json, flake.nix, flake.lock, pyproject.toml, uv.lock)
reproflow explain --node hello
#     /nodes/hello/run                 hello.main:main            <- pyproject.toml [tool.reproflow.nodes.hello].run
#     /nodes/hello/bindings/greeting   output greeting: arg:--out-dir/greeting.txt (default out)
#                                      <- …; default from add_argument('--out-dir') in src/hello/main.py:9
```

`check` reports what would undermine reproducibility, in two sections: the plugin's language checks
and the core's checks on the spec, git and the derived files. `compile` has the plugin write
`reproflow.spec.json` (the language-neutral description of the project) and `flake.nix` (how to
build each node, every input pinned), then locks the flake's inputs. `explain` shows every
effective value and where it came from; here it found the default of `--out-dir` in the code.

`--commit` commits the derived files together with the inputs they came from, so the commit is
consistent. Without it, `compile` only stages them (Nix only sees files git knows). Every `rfpy`
command that changes the project takes `--commit` too, and commits exactly the files it changed.

## Run

```bash
reproflow run .#hello -- --name assessor --out-dir out/a
#   hello assessor
#   [reproflow] Artifacts:
#   [reproflow]   output greeting         out/a/greeting.txt          sha256:7a883846c9ba66ce (sha256)
#   [reproflow] Reproducibility: baseline (the node's own env only: no overrides, no host env)
#   [reproflow] Run log written to ~/.local/state/reproflow/runs/hello-f23db22f/20261201T134306Z-1286105.runlog.json
```

The first run builds the node's environment with Nix: the Python interpreter, the locked packages
and the code, all pinned. The node runs **hermetically**, with its own environment only, and every
run writes a **runlog**: the source identity (the git commit), the environment, every parameter and
where its value came from, and a fingerprint of every input and output.

`nix run .#hello -- --name you` runs the same node without reproflow (and without a runlog).

```bash
reproflow runs
#   created (UTC)        node   where  status   reproducibility  seed  runlog
#   2026-12-01 13:43:06  hello  host   success  baseline               20261201T134306Z-1286105.runlog.json
reproflow show                                    # the last runlog, readable
#   node             hello (host)
#   label            baseline
#   source           git:682329ebc464108a6ce060f5f3b102bf45e64f1f
#   profile          none declared
#   parameters
#     --name             assessor                 argument
#     --out-dir          out/a                    argument
#   artifacts
#     output  greeting           sha256:7a883846c9ba66ce sha256          …/hello/out/a/greeting.txt
```

### The interface is closed

```bash
reproflow run .#hello -- --nmae x
#   error: the call doesn't match node hello's interface (closed): undeclared: --nmae x. Declare what's
#   missing (`rfpy node arg hello FLAG`), or allow extra arguments (interface = "open")
```

Every call is checked against the interface before the run: an undeclared or misspelt flag, a
missing required one, or a value of the wrong type stops the run with the reason. A flag the code
gains later is declared with `rfpy node arg hello FLAG …`. For a node whose command line can't be
declared completely (positional arguments, subcommands), `rfpy node update hello --interface open`
allows extra arguments; they are recorded in the runlog.

## Replay

A runlog is also a command: `reproflow run RUNLOG` runs the node again under the recorded
conditions (environment, arguments, seed) and compares every output with the recorded fingerprint.

```bash
reproflow run "$(reproflow runs --last)" --outputs-to out/replay
#   [reproflow] Replay: outputs go under …/hello/out/replay
#   hello assessor
#   [reproflow]   output greeting         out/replay/out/a/greeting.txt   sha256:7a883846c9ba66ce (sha256)  identical vs. replayed run
```

`--outputs-to` keeps the original outputs: every output bound to a flag or a variable is moved under
the given directory, so the replay doesn't overwrite what it is compared with. Without it, a replay
writes to the recorded paths. Outputs at a path fixed in the code can't be moved, and the replay
says so. A replay refuses if the project's source changed since the run
(`--allow-changed-target` overrides that).

## Hermetic runs and overrides

A variable in your shell doesn't reach the node:

```bash
GREETING_STYLE=shout reproflow run .#hello -- --out-dir out/b
#   hello world
#   [reproflow] Reproducibility: baseline (the node's own env only: no overrides, no host env)
```

For a quick test, set it as an **override**. Overrides are recorded, replayed, and change the run's
label from `baseline` to `overridden`:

```bash
reproflow run .#hello --env GREETING_STYLE=shout -- --out-dir out/c
#   HELLO WORLD!
#   [reproflow]   output greeting         out/c/greeting.txt          sha256:dae9bb3c36d97402 (sha256)
#   [reproflow] Reproducibility: overridden (1 override(s), recorded for replay)
RL=$(reproflow runs --last)
reproflow run "$RL"                               # HELLO WORLD! again: the override is replayed
reproflow run "$RL" --without-overrides           # the same run, back to baseline
```

`--env_mode inherit` lets your whole shell environment in instead; the run is then labelled
`inherited_host_env`, and the runlog records the host's variables, credentials masked, so a replay
can restore them.

## What Nix sees, and what it doesn't

Nix builds a node from the files git tracks. A new file the code needs but git doesn't know would
be missing from the build, so `run` refuses:

```bash
echo "GREETINGS = []" > src/hello/extra.py
reproflow run .#hello
#   error: src/hello/extra.py not tracked by git: Nix builds from the git tree, so the run doesn't see it.
#   `git add` it (or `--allow-stale` to run without it, recorded)
rm src/hello/extra.py
```

`run` also refuses when `pyproject.toml` or the lock changed since the last `compile`;
`--allow-stale` runs anyway and records that it did. Uncommitted changes to tracked files are built
as they are: the run is recorded as `git:<commit>-dirty-<hash of the changes>`, so a replay can tell
whether the changes are the same. `reproflow check` warns about them up front.

## The same node in a container

```bash
reproflow onboard
#   == check
#   == compile (plugin rf-py)
#   == ship
#   Loaded image: hello:0.1.0-e9f07cfa2244
#     ✓ image label spec-digest matches reproflow.spec.json (08d65a5ac7714993)
#   == onboarded
#     image        hello:0.1.0-e9f07cfa2244  sha256:72d4a0b5d1a3
#     node         hello      profile=none
#     next:
#       reproflow sail --node hello -- <args>   # outputs written to out/ land in ./out
reproflow sail -- --name assessor --out-dir out/s
#   [reproflow] docker run … -v …/hello/out:/work/out … --entrypoint /bin/hello hello:0.1.0-e9f07cfa2244 --name assessor --out-dir out/s
#   hello assessor
#   [reproflow]   output greeting         out/s/greeting.txt          sha256:7a883846c9ba66ce (sha256)
```

`onboard` runs `check`, `compile` and `ship`, and stops at the first error (`--commit` commits the
derived files, as for `compile`). `ship` builds the image from the flake's node: the same pinned
environment, nothing else. The image's tag carries the spec's digest, and `ship` checks that the
image's label matches the current spec. `sail` runs a node in its image, as you (files it writes are
yours), with the output directory mounted (`out/` at `/work/out`, the container's working
directory), and writes a runlog like a host run. The greeting has the same fingerprint as on the
host.

A container run is replayed like any other run, in the same image:

```bash
reproflow run "$(reproflow runs --last)" --outputs-to out/replay-s
#   [reproflow]   output greeting         out/replay-s/s/greeting.txt   sha256:7a883846c9ba66ce (sha256)  identical vs. replayed run
```

`reproflow push --to REGISTRY` tags and pushes the image (a dry run unless `--execute`).

## What you have now

- `pyproject.toml` with `[tool.reproflow]`, one node and its interface; `reproflow.spec.json`,
  `flake.nix` and `flake.lock`, committed.
- Runlogs for every run, each a replayable record.
- An image of the node that produces the same output.

There is nothing to export to PARMA-light here: a greeting is no assessment step. Part 2 exports one.

Further reading: [node interface](../node_interface.md), the
[reproflow CLI](../reference/cli-reproflow.md), [runlogs](../reference/plugin-contract.md#runlogs).
