# piptoy

A plain pip project: requirements.txt, locked with `pip lock` into pylock.toml.

Tour: [part 10](../../../docs/tour/pip-poetry.md), which explains every step and its output.

## Set up

In a copy of this directory, as a git repository (`git init -q && git add -A && git commit -qm plain`):

```bash
rfpy init
rfpy artifact add model
rfpy node add train --run piptoy.train:main --profile serial --seed-env RF_SEED \
    --output model=--out-dir/model.yaml
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
```

## Run

```bash
reproflow run .#train --seed 1 -- --out-dir out/a
```

rf-py's example tests run the Set up block (the commands before `git add`) and
compare the resulting reproflow.spec.json and flake.nix with a stored reference.
