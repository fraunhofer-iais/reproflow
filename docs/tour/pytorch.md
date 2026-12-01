# Part 3: Training a PyTorch model

**The situation.** A team retrains a small network on the CPU for a model selection, and every run
gives a different model: other weights, another accuracy in the third decimal. To compare
candidates fairly, a run with the same seed has to give the same model, and the team wants to know
what that costs.

**The project.** A small multi-layer perceptron on synthetic data, written here from scratch:
PyTorch from the CPU wheel index, a `DataLoader` with two worker processes, dropout. The code calls
two functions of rf-py-sdk and otherwise does nothing about reproducibility.

## Write the project

```bash
mkdir -p $TOUR/mlp/src/mlp && cd $TOUR/mlp
cat > pyproject.toml <<'EOF'
[project]
name = "mlp"
version = "0.1.0"
requires-python = ">=3.12,<3.13"
dependencies = ["numpy", "torch==2.9.1"]

[project.scripts]
train = "mlp.train:main"

[tool.uv.sources]
torch = { index = "pytorch-cpu" }

[[tool.uv.index]]
name = "pytorch-cpu"
url = "https://download.pytorch.org/whl/cpu"
explicit = true

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
EOF
touch src/mlp/__init__.py
```

`src/mlp/train.py`:

```python
"""Train a small MLP on synthetic data (CPU)."""
import argparse
import hashlib
import json
from pathlib import Path

import torch
from torch import nn
from torch.utils.data import DataLoader, TensorDataset

import reproflow as rf


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--epochs", type=int, default=5)
    parser.add_argument("--out-dir", type=Path, default=Path("out"))
    args = parser.parse_args()
    rf.apply_profile()  # the node's profile: seeds, deterministic kernels, threads

    # a fixed synthetic task; initialisation, dropout and shuffling use the global RNG
    g = torch.Generator().manual_seed(1234)
    x = torch.randn(4096, 32, generator=g)
    y = ((x @ torch.randn(32, 1, generator=g)) > 0).float()
    loader = DataLoader(TensorDataset(x, y), batch_size=128, shuffle=True, num_workers=2,
                        **rf.dataloader_kwargs())

    model = nn.Sequential(nn.Linear(32, 64), nn.ReLU(), nn.Dropout(0.1), nn.Linear(64, 1))
    optimizer = torch.optim.SGD(model.parameters(), lr=0.1)
    loss_fn = nn.BCEWithLogitsLoss()
    for _ in range(args.epochs):
        for xb, yb in loader:
            optimizer.zero_grad()
            loss_fn(model(xb), yb).backward()
            optimizer.step()

    model.eval()
    with torch.no_grad():
        accuracy = ((model(x) > 0).float() == y).float().mean().item()
    params = torch.cat([p.detach().flatten() for p in model.parameters()])
    digest = hashlib.sha256(params.numpy().tobytes()).hexdigest()[:16]
    args.out_dir.mkdir(parents=True, exist_ok=True)
    torch.save(model.state_dict(), args.out_dir / "model.pt")
    (args.out_dir / "metrics.json").write_text(json.dumps({"accuracy": accuracy, "params_sha256": digest}) + "\n")
    print(f"accuracy={accuracy:.4f} params_sha256={digest}")
```

- `rf.apply_profile()` performs the in-process part of the node's profile: it seeds Python's,
  numpy's and torch's generators from the node's seed and, at `deterministic`, switches on torch's
  deterministic algorithms. Called first, before torch runs its first operation.
- `rf.dataloader_kwargs()` gives the `DataLoader` a generator seeded from the run's seed and a
  worker initialiser, so the shuffling and every worker process are seeded too. Seeding the main
  process alone doesn't reach them.

## Make it a reproflow project

```bash
uv lock
git init -q && git add -A && git commit -qm "mlp"
rfpy init
#   python = "python312"    # uv.lock: all packages from wheels (compared 3.12)
#   scaffold = "uv-torch"    # torch in the dependencies
rfpy addon add reproflow                          # rf-py-sdk, which the code imports
rfpy node add train --profile none --arg epochs:int=5 \
    --writes model=--out-dir/model.pt --writes metrics=--out-dir/metrics.json
#   template = "pytorch_training"     <- guessed from the node name and the torch dependency
#   profile = "none"
git add -A && git commit -qm reproflow
reproflow check
#   · INFO  nodes.train   profile 'none' over numpy, torch (detected in uv.lock)
reproflow compile --commit
```

`init` picked the `uv-torch` scaffold (torch from its own index, CPU builds). The node starts at
`none`, the baseline, to see what varies.

## Run and replay at `none`

```bash
reproflow run .#train -- --out-dir out/n1
#   accuracy=0.9817 params_sha256=4726f5998854d7de
#   [reproflow] WARNING: in-process profile: profile 'none' intentionally leaves seeds and backend settings untouched
#   [reproflow]   output metrics          out/n1/metrics.json          sha256:67a44fb0f8b8a289 (canonical_json)
#   [reproflow]   output model            out/n1/model.pt              sha256:214912f1c2093290 (sha256)
reproflow run "$(reproflow runs --last)" --outputs-to out/replay-n1
#   accuracy=0.9763 params_sha256=851e95aadcee42e7
#   [reproflow]   output metrics          out/replay-n1/out/n1/metrics.json   sha256:36fefb7f63249714 (canonical_json)  differs vs. replayed run
#   [reproflow]   output model            out/replay-n1/out/n1/model.pt       sha256:c51df98d8333385b (sha256)  differs vs. replayed run
```

The environment is the same down to the last library, and the model still differs: at `none`,
`apply_profile()` leaves torch's global generator alone, so the initialisation and dropout differ
from run to run.

## Raise the level to `deterministic`

```bash
rfpy node update train --profile deterministic --commit
reproflow compile --commit
reproflow run .#train --seed 1 -- --out-dir out/d1
#   [reproflow] Seed for node train: 1 from reproflow --seed (env:RF_SEED)
#   accuracy=0.9763 params_sha256=601d2833d4115c23
#   [reproflow] In-process runtime report: applied
#   [reproflow]   output model            out/d1/model.pt              sha256:6b5e39580a780407 (sha256)
reproflow run "$(reproflow runs --last)" --outputs-to out/replay-d1
#   accuracy=0.9763 params_sha256=601d2833d4115c23
#   [reproflow]   output metrics          out/replay-d1/out/d1/metrics.json   sha256:b97f11a6e304aad4 (canonical_json)  identical vs. replayed run
#   [reproflow]   output model            out/replay-d1/out/d1/model.pt       sha256:6b5e39580a780407 (sha256)  identical vs. replayed run
reproflow show
#   seed             1 (env:RF_SEED, from reproflow --seed)
#   profile          deterministic over numpy, torch
#   in-process       applied
```

The code reads no seed itself, so the seeding profile gives the node one: the variable `RF_SEED`
(default 0), which `reproflow run --seed N` sets. The runtime report in the runlog lists each action
(`torch.manual_seed`, `torch.use_deterministic_algorithms`, …) as applied, skipped or failed.

For torch, the levels do this (the table for every framework is in
[rf-py-sdk](../reference/rf-py-sdk.md#profiles-apply_profile)):

| level | torch |
|---|---|
| `seeded` | `manual_seed` (and the CUDA generators), the DataLoader through `rf.dataloader_kwargs()` |
| `deterministic` | cuDNN deterministic, TF32 and oneDNN off, `use_deterministic_algorithms` |
| `serial` | one thread |

## What each level costs

The levels are cumulative, and each one only pays for what it controls. Measured with reprobench
over version stacks ([verified results](../profile-results.md)):

| | holds | cost |
|---|---|---|
| `seeded` | same seed, same host: identical, for every CPU stack | little |
| `deterministic` | GPU runs repeat as well ([part 4](gpu.md)) | little on the CPU; on the GPU what the framework's deterministic algorithms cost |
| `threads = 8` (with any level) | identical on hosts with 8, 16 and 32 CPUs | about 2.4× on a 32-thread matrix product |
| `serial` | identical on 1 and 32 CPUs | about 15× on the same product |

On the CPU the open question after `seeded` is the host: threaded reductions are split differently
on machines with different CPU counts. A fixed thread count answers it at a fraction of `serial`'s
cost:

```bash
rfpy node update train --threads 4 --commit
#   +threads = 4    # "host" or N: a fixed thread count (identical on hosts with >= N CPUs)
```

`threads = 4` gives identical results on every host with at least 4 CPUs; `threads = "host"` leaves
it to the host. The setting can also go into `[tool.reproflow]` for all nodes.

## The same training in a container

```bash
reproflow onboard --commit
#     image        mlp:0.1.0-a23740787b8f  sha256:b42471a5586a
#     node         train      profile=reproflow/deterministic
reproflow sail --seed 1 -- --out-dir out/c1
#   [reproflow] docker run … -e RF_SEED=1 --userns=host --user … --shm-size 1g … --entrypoint /bin/train mlp:0.1.0-a23740787b8f --out-dir out/c1
#   accuracy=0.9763 params_sha256=601d2833d4115c23
#   [reproflow]   output model            out/c1/model.pt              sha256:6b5e39580a780407 (sha256)
```

The same model as on the host, byte for byte. `sail` passes `--shm-size 1g` because PyTorch's
DataLoader workers exchange batches through shared memory and Docker's default of 64 MB is too
small for most loaders (the spec sets it for frameworks that need it; `--shm-size` changes it).

A training run is no PARMA-light step, so this part exports nothing; an evaluation of the trained
model would be one, as in [part 2](classifier.md#export-to-parma-light).

## What you have now

- A training node whose model is identical for the same seed, on the host and in its image.
- A measured idea of the price: `seeded` and `deterministic` cost little on the CPU, a fixed thread
  count makes the result hold across hosts for a moderate cost, `serial` for a high one.

Further reading: [profiles and verified results](../profile-results.md),
[rf-py-sdk](../reference/rf-py-sdk.md), [part 11](does-it-hold.md) for measuring whether a result
needs a stronger level.
