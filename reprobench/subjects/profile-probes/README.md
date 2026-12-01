# Profile probes

Do reproflow's reproducibility profiles hold, per framework? Each project here runs the
same probe under five nodes, one per level (`run_none`, `run_seeded`, `run_deterministic`,
`run_serial`) plus `run_pinned` (`seeded` with `threads = 8`), declared with `@rf.node` in
`levels.py`. The probe calls `rf.apply_profile()`
and the framework helpers (`rf.xgboost_params`, `rf.lightgbm_params`,
`rf.onnxruntime_session_options`, `rf.jax_key`), then does work that draws on every RNG
a profile is responsible for:

| project | frameworks | components hashed |
|---|---|---|
| classical | numpy, scikit-learn, xgboost, lightgbm, onnxruntime | global-RNG shuffle, random forest without `random_state`, subsampled boosting (xgboost, lightgbm), onnxruntime with RNG weights |
| torch | torch (CPU), transformers | MLP with dropout and a shuffling DataLoader, randomly initialised BERT in train mode |
| tensorflow | tensorflow (CPU), keras 3 | Keras model with dropout and shuffled `fit`, `tf.random` op |
| jax | jax (CPU) | global-RNG shuffle, logistic regression with key-driven dropout |
| ray | Ray Data/Train/Tune, MLflow, torch | actors' RNGs, Ray Train weights, Tune search, `map_batches` order |
| torch-gpu, tensorflow-gpu, jax-gpu, xgboost-gpu | the framework on CUDA | conv training/grads, scatter/index ops, segment sums, `tf.data`, CUDA RNG |

Each run writes `summary.json` (`train.hash_<component>`: a 48-bit hash prefix, so
reprobench compares it like a metric, plus task accuracies) and `probe.json` (full
hashes, the SDK's profile report) into `--output-dir`.

Expected: from `seeded` on, two runs with the same seed on the same host are bitwise identical
in every CPU component; `run_pinned` is identical on hosts with at least 8 CPUs; GPU components
with atomics need `deterministic`; at `none` the components that use a global RNG differ.

```bash
reprobench run examples/profile_probes_cpu.json            # 4 projects x 5 apps x 2 repeats
reprobench run examples/profile_matrix_torch_cpu.json      # version stacks (pins + Python) x levels x 2
reprobench compare <run-report>
```

The `profile_matrix_*` specs vary whole version stacks with a `stack` factor (dependency
pins and Python together, relocked and recompiled per stack). For quick answers without
Nix, `rf-py/scripts/profile_matrix.py` runs the same probes in uv environments and adds a host
CPU-count factor (`taskset` 1 to 32 CPUs), the case `threads = N` and `serial` are for.

The projects lock rf-py-sdk from the local index (`./dev.sh --start-local-pypi`).
Their `reproflow.spec.json` and `flake.nix` come from `rfpy init && reproflow compile`.

## Results (reproflow 0.0.1)

What the levels promise is in [docs/guide/profiles.md](../../../docs/guide/profiles.md); this is how it was
checked.

### Method

One small probe per framework exercises what typically varies: every global random generator
(shuffles, initialisation, dropout, scikit-learn without `random_state`), threaded reductions
(large sums, dot products, matrix products), hash-ordered iteration, and on the GPU kernels with
atomics or algorithm choice (convolutions and their gradients, `scatter_add`/`index_add`, segment
sums, `tf.data`). Each probe runs hermetically through reproflow at every level, repeated, on
hosts emulated with 1, 8, 16 and 32 CPUs, and twice on a GPU; the outputs are compared component
by component.

### Stacks

| group | versions (Python) |
|---|---|
| classical | numpy 1.26 / scikit-learn 1.3 / xgboost 1.7 / lightgbm 3.3 / onnxruntime 1.19 (3.10); numpy 2.0 / scikit-learn 1.5 / xgboost 2.1 / lightgbm 4.5 / onnxruntime 1.20 (3.11); numpy 2.5 / scikit-learn 1.9 / xgboost 3.4 / lightgbm 4.7 / onnxruntime 1.31 (3.12, 3.13, 3.14) |
| torch | torch 2.4.1 + transformers 4.44 (3.10); 2.6.0 + 4.50 (3.12); 2.9.1 + 5.22 (3.12, 3.13, 3.14) |
| tensorflow | tensorflow-cpu 2.16.2 (3.10); 2.18.1 (3.12); 2.21.0 (3.12, 3.13); Keras 3; no TensorFlow wheels for 3.14 yet |
| jax | 0.4.30 (3.10); 0.5.3 (3.12); 0.12 (3.12, 3.13, 3.14) |
| combined | torch, transformers, tensorflow and jax in one process (3.12) |
| multi-process | Ray 2.60 (Data, Train, Tune) with MLflow 3.18 and torch 2.9.1, on CPU and CUDA |
| GPU | torch 2.6 and 2.9, TensorFlow 2.21, JAX, xgboost with CUDA 12 on a V100 |

### Results

| claim | result |
|---|---|
| `seeded`: same seed, same host → identical | every CPU stack, every component |
| `seeded` + `threads = 8`: identical on hosts with 8, 16 and 32 CPUs | every CPU stack |
| `deterministic`: GPU runs repeat (without fixing the thread count) | torch, TensorFlow, JAX, xgboost: every component |
| `serial`: identical on 1 and 32 CPUs | every CPU stack; on the GPU as `deterministic` |
| the probes are sensitive | at `none`, 61 components vary |
| Ray workers get the profile | seeds, Train weights, Tune samples and MLflow metrics identical from `seeded` on; set iteration order inside a task from `serial` (`PYTHONHASHSEED`) |

The Python 3.14 stacks (classical, torch, jax) were checked on hosts with 8 and 32 CPUs, each case
repeated: from `seeded` on the repeats are identical, with `threads = 8` and at `serial` also
between the two hosts. On 3.14, multiprocessing starts workers with `forkserver` instead of `fork`,
so whatever goes to a worker must be picklable: a torch `DataLoader` with `num_workers > 0` needs a
dataset class defined at module level, not inside a function.

At `seeded` without a fixed thread count, threaded reductions differ between hosts with different
CPU counts; that is what `threads = N` (or `serial`) is for. On the GPU it is the other way round:
kernels with atomics vary at `seeded` and need `deterministic`, but no fixed thread count.

**Not fixed at any level:** `cupyx.scatter_add` (CuPy has no deterministic mode; the runtime
report says so). Results also change with framework versions (torch 2.6 → 2.9, OpenBLAS between
the classical stacks, JAX 0.5 → 0.12), which is what the lock is for; the same versions under
Python 3.12 and 3.13 gave bitwise identical results.
