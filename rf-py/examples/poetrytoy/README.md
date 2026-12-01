# poetrytoy

A Poetry project: the flake builds from poetry.lock through rf-py's Poetry adapter (no second lock).

Tour: [part 10](../../../docs/tour/pip-poetry.md), which explains every step and its output.

## Set up

In a copy of this directory, as a git repository (`git init -q && git add -A && git commit -qm plain`):

```bash
rfpy init --with-scripts
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
```

## Run

```bash
reproflow run .#train -- --out-dir out/a
```

rf-py's example tests run the Set up block (the commands before `git add`) and
compare the resulting reproflow.spec.json and flake.nix with a stored reference.
