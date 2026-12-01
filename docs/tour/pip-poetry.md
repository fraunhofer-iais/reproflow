# Part 10: pip and Poetry projects

**The situation.** Not every project an assessor receives uses uv. Many come with a
`requirements.txt`, others with Poetry. Converting them first would change what is being assessed;
reproflow should take them as they are, with their own lock as the only lock.

**The projects.** Two existing projects with the same small code (the mean of seeded noisy
samples, written to `model.yaml`): [piptoy](../../rf-py/examples/piptoy), a plain pip project
without `pyproject.toml`, and [poetrytoy](../../rf-py/examples/poetrytoy), a Poetry 2 project.

## How dependency managers are handled

| manager | how the environment is built | |
|---|---|---|
| **uv** | uv2nix reads `uv.lock` | native, recommended |
| **pip** | an adapter in the flake reads `pylock.toml` (PEP 751, written by `pip lock`) | supported via adapter |
| **Poetry** | an adapter in the flake reads `poetry.lock` | supported via adapter |

The adapters are plain Nix, written into the generated `flake.nix`. They read the project's own lock
when the flake is evaluated and hand uv2nix the same data it would read from a `uv.lock`. They
resolve nothing: every package, version, file and hash comes from the project's lock, Nix refuses a
file whose hash doesn't match, and there is no second lock that could disagree.

## A pip project

`requirements.txt` is not a lock: even fully pinned with `--hash`, it doesn't say which file belongs
to which hash or where to download it. pip's lock is `pylock.toml`, written from the same
requirements:

```bash
pip lock -r requirements.txt -o pylock.toml       # pip >= 25.1; experimental in pip 26.1
```

It resolves exactly like `pip install -r requirements.txt` and records every package with its URL
and sha256, for **one** Python version and platform: lock with the Python the node will use.
(`uv pip compile --format pylock.toml` writes the same format.) piptoy ships its `pylock.toml`, made
with Python 3.13.

```bash
cp -r $RF_ROOT/rf-py/examples/piptoy $TOUR/piptoy && cd $TOUR/piptoy
git init -q && git add -A && git commit -qm "plain pip project"
rfpy init
#   dependencies = "pylock"    # the flake reads pylock.toml directly; nothing is re-resolved
#   python = "python313"    # the wheels in pylock.toml are for Python 3.13
#   created pyproject.toml; next: `reproflow check`, then `reproflow compile`
rfpy artifact add model
rfpy node add train --run piptoy.train:main --profile serial --seed-env RF_SEED \
    --output model=--out-dir/model.yaml
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
#   · INFO  dependencies   pylock (pyproject.toml [tool.reproflow].dependencies): the flake reads pylock.toml through the pylock adapter; nothing is resolved
#   ✓ OK    pylock.toml    locks every requirement of requirements.txt (2; pins match)
```

`init` created a `pyproject.toml` with only a `[project]` name and version (written down, so the
image's name doesn't depend on where the project is checked out) and `[tool.reproflow]`;
`pip install -r requirements.txt` works as before. `requirements.txt` is an input of the spec
(`compile --commit` commits it). The code reads its seed from `RF_SEED`, which `--seed-env`
declares.

A requirements project **without** `pylock.toml` is converted instead: `rfpy init` writes the
requirements into `[project].dependencies` and locks them with uv (the native path), leaving
`requirements.txt` as it is. `rfpy init --keep-requirements` keeps pip instead: lock with `pip lock` as above.

```bash
reproflow run .#train --seed 1 -- --out-dir out/a
#   [reproflow]   output model            out/a/model.yaml            sha256:… (sha256)
reproflow run "$(reproflow runs --last)" --outputs-to out/replay
#   [reproflow]   output model            out/replay/out/a/model.yaml  sha256:… (sha256)  identical vs. replayed run
```

**A stale lock fails early**, before Nix. A pylock doesn't record what it was locked from, so
`check` compares it with `requirements.txt` (and files it includes with `-r`):

```text
# pyyaml==6.0.2 in requirements.txt, not relocked:
✗ ERROR pylock.toml   out of date with requirements.txt: pyyaml==6.0.2 (requirements.txt:2) is locked as 6.0.3 - run `pip lock -r requirements.txt -o pylock.toml`
# python = "python312" in [tool.reproflow]:
✗ ERROR pylock.toml   its wheels are for Python 3.13, the node uses 3.12: lock with that Python, or set [tool.reproflow].python
```

It checks names, exact pins (`==`) and git revisions; a changed range (`>=7`) isn't detected yet.

## A Poetry project

You keep working with Poetry (`poetry add`, `poetry lock`); `poetry.lock` stays the only lock.

```bash
cp -r $RF_ROOT/rf-py/examples/poetrytoy $TOUR/poetrytoy && cd $TOUR/poetrytoy
git init -q && git add -A && git commit -qm "poetry project"
rfpy init --with-scripts
#   dependencies = "poetry"    # the flake reads poetry.lock directly; nothing is re-resolved
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
#   · INFO  dependencies   poetry (pyproject.toml [tool.reproflow].dependencies): the flake reads poetry.lock through the Poetry adapter; nothing is resolved
reproflow run .#train -- --out-dir out/a
#   key    value
#   -----  -------
#   mean   …
```

- **What's installed:** the main dependencies only. pytest from the `dev` group is in `poetry.lock`,
  but not in the node's environment, and packages whose markers don't apply (e.g. `colorama` on
  Windows) are left out. `reproflow explain` shows the locked versions with `poetry.lock` as their
  origin.
- **Sources:** PyPI, other package indexes (`[[tool.poetry.source]]`, e.g. the PyTorch index) and git
  dependencies (at the commit `poetry.lock` records) were tested in builds. Poetry 1 projects
  (dependencies in `[tool.poetry.dependencies]`) work the same way.
- **Checks:** without `poetry` on the `PATH`, `check` verifies that every declared dependency is
  locked; with it, it also runs `poetry check --lock`. A dependency added to `pyproject.toml` without
  `poetry lock` is an error before any build:
  `✗ ERROR poetry.lock   out of date: pyproject.toml declares attrs, which it doesn't lock - run poetry lock`.

On every path (uv, pip, Poetry), packages built from source get setuptools in their build
environment ([part 4](gpu.md#packages-built-from-source)).

Not supported yet, and reported by `check`: a package locked in several versions in one lock (for
example a universal pylock with per-Python versions), packages selected by extras or dependency
groups in a pylock, local files and archives, `-e .`, and `url`/`file` sources in `poetry.lock`.

## In a container

```bash
cd $TOUR/piptoy
reproflow onboard
reproflow sail --seed 1 -- --out-dir out/s1
#   [reproflow]   output model            out/s1/model.yaml           sha256:… (sha256)   <- the same as the host run with seed 1
```

The image is built from the same flake, so the same adapter and the same lock. Same seed, same code,
same versions: piptoy and poetrytoy write the same `model.yaml`, whichever manager locked them.

These are training-style toys, so there is nothing to export to PARMA-light.

## What you have now

- A pip project and a Poetry project, each built from its own lock, without a second lock or a
  conversion.
- Checks that catch a lock that no longer matches its requirements before anything is built.

Further reading: the [supported range](../overview.md#supported-tested-in-001).
