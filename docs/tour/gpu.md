# Part 4: On the GPU

**The situation.** An assessor reruns a developer's GPU training to check a reported model. The run
happens on another machine than the developer's, possibly in a container on a compute cluster.
CUDA libraries, the driver and GPU kernels with atomic operations all add their own variation; the
assessor needs to know which of it reproflow pins, which it controls, and which remains.

**The project.** [cudademo](../../rf-py/examples/cudademo), an existing project: a small MLP
trained with torch 2.3.1 and CUDA 12.1 wheels from the PyTorch index. Its code already calls
`rf.apply_profile()` and seeds its DataLoader with `rf.dataloader_kwargs()`, as in
[part 3](pytorch.md). You need an NVIDIA GPU; the commands use device 0 (`CUDA_VISIBLE_DEVICES=0`):
put in your GPU's index.

## Set up

```bash
cp -r $RF_ROOT/rf-py/examples/cudademo $TOUR/cudademo && cd $TOUR/cudademo
git init -q && git add -A && git commit -qm "plain python project"
rfpy init
#   python = "python312"    # from requires-python ">=3.12,<3.13"
#   scaffold = "uv-torch-cuda-wheel"    # torch with CUDA wheels in the dependencies
rfpy artifact add model --format pt
rfpy artifact add metrics --format json --fingerprint canonical_json
rfpy node add train --profile deterministic --seed-arg seed --seed-default 0 \
    --arg epochs:int=3 --arg device=cuda --arg out-dir:dir! --option-env CUDA_VISIBLE_DEVICES \
    --writes model=--out-dir/model.pt --writes metrics=--out-dir/metrics.json
rfpy addon add reproflow
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
#   ✓ OK    host driver (nodes train)  driver 580.196.07 fits CUDA 12.1 (needs >= 525.60.13)
#   [rf-py] patch: added host NVIDIA driver bridge to app 'train'
reproflow explain --node train                    # …/host_requirements ["nvidia-driver"], …/options
```

What is different from a CPU node:

- **CUDA comes from pinned wheels** (`scaffold = "uv-torch-cuda-wheel"`), like every other package.
- **The kernel driver can't be pinned**: it belongs to the host. The node gets the host requirement
  `nvidia-driver`, and its wrapper links only the host's driver libraries (`libcuda`,
  `libnvidia-ml`, …) into a private directory, never the whole system library directory.
- **The driver is checked.** rfpy reads the CUDA version from the lock (`torch 2.3.1+cu121`) and
  writes the driver it needs into the spec (minimum 525.60.13 for CUDA 12.1). `check` compares it
  with this host's driver. A driver that is too old is a warning, not an error, because you may
  compile here and run elsewhere; a host without a driver (a login node) gets an info. At run time
  the wrapper warns if the driver is below the minimum, also in a container without reproflow, and
  the runlog records the driver it used.
- **The GPU is an option**: `--option-env CUDA_VISIBLE_DEVICES` declares picking a device as a
  run-time choice, recorded but not an override.

## Run and replay

```bash
reproflow run .#train --seed 0 --env CUDA_VISIBLE_DEVICES=0 -- --out-dir out/g0
#   device=cuda accuracy=0.9453 params_sha256=cb291f1eb9c4264c
#   [reproflow] Reproducibility: baseline (…)          <- the GPU choice is an option, not an override
reproflow run "$(reproflow runs --last)" --outputs-to out/replay
#   device=cuda accuracy=0.9453 params_sha256=cb291f1eb9c4264c
#   [reproflow]   output model     out/replay/out/g0/model.pt   …  identical vs. replayed run
reproflow run .#train --seed 1 --env CUDA_VISIBLE_DEVICES=0 -- --out-dir out/g1
#   params_sha256=a9b235641a175da2                     <- another seed, another model
```

Bit-identical weights for the same seed, on the GPU. That is the `deterministic` level: torch's
deterministic algorithms, deterministic cuDNN, TF32 and oneDNN off. Without it, kernels with atomic
operations (convolution gradients, `scatter_add`, `index_add`) sum in a different order on every
run. The measurements in [verified results](../profile-results.md) show GPU runs repeating at
`deterministic` for torch, TensorFlow, JAX and xgboost, without a fixed thread count.

## What the runlog says about a GPU run

```bash
reproflow show                                    # profile, in-process actions, the driver used
```

The runtime report lists every action `apply_profile()` took (`torch.manual_seed`,
`torch.cuda.manual_seed_all`, `torch.cudnn.deterministic`, `torch.tf32_off`, `torch.mkldnn_off`,
`torch.use_deterministic_algorithms`: applied) and a caveat:

```text
profile 'deterministic' on CUDA: bit-exact results still depend on the GPU model, driver, CUDA and cuDNN versions
```

It is a warning, not an error: `deterministic` makes the run deterministic on this stack. Across GPU
models or drivers, results may still differ; the runlog records which driver and which GPU options
were used, so a difference can be traced.

## Without reproflow, and in a container

```bash
env RF_ENV=CUDA_VISIBLE_DEVICES=0 nix run .#train -- --seed 0 --out-dir out/nixrun
#   device=cuda accuracy=0.9453 params_sha256=cb291f1eb9c4264c
reproflow onboard
reproflow sail --gpus device=0 --seed 0 -- --out-dir out/c0
#   [reproflow] docker run … --shm-size 1g --gpus device=0 --entrypoint /bin/train cudademo:0.1.0-<digest> --out-dir out/c0 --seed 0
#   device=cuda accuracy=0.9453 params_sha256=cb291f1eb9c4264c
```

`RF_ENV` is the node's single input channel: plain `nix run` passes options the way reproflow does.
In the container, the NVIDIA container runtime mounts the driver libraries and the node's driver
bridge finds them there. `sail` adds `--gpus all` for nodes that need the driver; `--gpus device=N`
picks one GPU, `--gpus none` none. The weights match the host run.

This is a training step, so there is no PARMA-light export here. For GPU steps that are exported
(an evaluation on the GPU), note that PARMA-light starts containers without `--gpus`: `export parma`
warns that such a node only gets a GPU where Docker's default runtime provides one.

## Packages built from source

Most packages install from wheels. A package without a wheel for your Python and platform is built
from its source, and in Nix every build tool must be there up front (no network). rf-py handles
three common cases:

- **The right Python.** Whether a wheel exists mostly depends on the Python version. `check`
  evaluates the lock for the flake's Python and compares every Python the pinned nixpkgs has;
  `init` picks the one with the fewest source builds, and `check` warns when another one would
  install everything from wheels.
- **setuptools for pure-Python source packages** is added automatically (uv2nix doesn't read the
  build backend a source package declares). Other backends (hatchling, scikit-build) or build-time
  dependencies still need `[tool.uv.extra-build-dependencies]` or a Nix override.
- **torch C++/CUDA extensions** (torch-scatter, flash-attn, xformers and others) have no wheels on
  PyPI, because a binary fits only one torch, CUDA and Python. The torch scaffolds build them
  against the locked torch, with the CUDA toolkit of the version that torch was built with, for the
  GPU architectures in `cuda_archs`:

```toml
[tool.reproflow]
scaffold = "uv-torch-cuda-wheel"
cuda_archs = "7.0"                 # default "7.0;8.0;8.6;8.9;9.0" (V100 … H100); fewer = faster builds
```

The example [scattertoy](../../rf-py/examples/scattertoy) builds torch-scatter from source this way.
Such a `setup.py` imports torch, so uv takes the package's metadata from `pyproject.toml`
(`[[tool.uv.dependency-metadata]]`) instead of building it to lock it. When nixpkgs no longer has
torch's exact CUDA version, the build takes the next newer one of the same major version (the build
log says which).

## What you have now

- A GPU training node whose weights repeat bit for bit for the same seed on this stack, on the host
  and in its image.
- A runlog per run that names the driver, the GPU options and what the profile applied.

Further reading: [profiles and verified results](../profile-results.md), the
[supported range](../overview.md#supported-tested-in-001).
