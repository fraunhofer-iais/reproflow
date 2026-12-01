# cudademo

A torch MLP on the GPU: the host driver bridge and driver check, GPU options, determinism, GPU containers.

Tour: [part 4](../../../docs/tour/gpu.md), which explains every step and its output.

## Set up

In a copy of this directory, as a git repository (`git init -q && git add -A && git commit -qm plain`):

```bash
rfpy init
rfpy artifact add model --format pt
rfpy artifact add metrics --format json --fingerprint canonical_json
rfpy node add train --profile deterministic --seed-arg seed --seed-default 0 \
    --arg epochs:int=3 --arg device=cuda --arg out-dir:dir! --option-env CUDA_VISIBLE_DEVICES \
    --writes model=--out-dir/model.pt --writes metrics=--out-dir/metrics.json
rfpy addon add reproflow
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
```

## Run

```bash
reproflow run .#train --seed 0 --env CUDA_VISIBLE_DEVICES=1 -- --out-dir out/g0
```

rf-py's example tests run the Set up block (the commands before `git add`) and
compare the resulting reproflow.spec.json and flake.nix with a stored reference.
