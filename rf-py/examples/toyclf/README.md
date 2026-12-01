# toyclf

A numpy logistic regression: artifacts and bindings, fingerprints, profiles, seeds, rf-py-sdk (`import reproflow as rf`); the same nodes declared in code; env files; containers.

Tour: [part 2](../../../docs/tour/classifier.md), which adopts this project and explains every step and its output.

## Set up

In a copy of this directory, as a git repository (`git init -q && git add -A && git commit -qm plain`):

```bash
rfpy init
rfpy artifact add model --format npy
rfpy artifact add train_metrics --format json
rfpy artifact add eval_metrics --format json
rfpy node add train --profile serial --template sklearn_training --seed-arg seed \
    --output model=--out-dir/model.npy --output train_metrics=--out-dir/train_metrics.json
rfpy node add evaluate --profile seeded --template sklearn_inference \
    --input model=--model --output eval_metrics=--out-dir/eval_metrics.json
rfpy addon add reproflow
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
```

## Run

```bash
reproflow run .#train --seed 3 -- --out-dir out/t3
reproflow run .#evaluate -- --model out/t3/model.npy --out-dir out/t3
```

rf-py's example tests run the Set up block (the commands before `git add`) and
compare the resulting reproflow.spec.json and flake.nix with a stored reference.
