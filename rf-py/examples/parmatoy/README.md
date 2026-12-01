# parmatoy

A node in parma-light's conventions (paths from DATA_DIR) and `reproflow export parma`.

Tour: [part 2, export to PARMA-light](../../../docs/tour/classifier.md#export-to-parma-light), which explains the export and these conventions.

## Set up

In a copy of this directory, as a git repository (`git init -q && git add -A && git commit -qm plain`):

```bash
rfpy init
rfpy artifact add model --format json
rfpy artifact add train_metrics --format json
rfpy artifact add eval_metrics --format json
rfpy node add train --seed-env RF_SEED \
    --output model=env:DATA_DIR/out/model.json --output train_metrics=env:DATA_DIR/out/train_metrics.json
rfpy node add evaluate --option-env EVAL_SEED \
    --input model=env:DATA_DIR/in/model.json --output eval_metrics=env:DATA_DIR/out/eval_metrics.json
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
```

rf-py's example tests run the Set up block (the commands before `git add`) and
compare the resulting reproflow.spec.json and flake.nix with a stored reference.
