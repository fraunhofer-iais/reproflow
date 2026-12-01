# What the profiles guarantee: verified results

The profile levels make claims ("same seed, same host: identical"). This page shows how they were
checked and on what. The probes and the specs are in the repository, so the checks can be rerun:
[reprobench/subjects/profile-probes](../reprobench/subjects/profile-probes) and
`reprobench/examples/profile_*.json`.

## Method

One small probe per framework exercises what typically varies: every global random generator
(shuffles, initialisation, dropout, scikit-learn without `random_state`), threaded reductions
(large sums, dot products, matrix products), hash-ordered iteration, and on the GPU kernels with
atomics or algorithm choice (convolutions and their gradients, `scatter_add`/`index_add`, segment
sums, `tf.data`). Each probe runs hermetically through reproflow at every level, repeated, on
hosts emulated with 1, 8, 16 and 32 CPUs, and twice on a GPU; the outputs are compared component
by component.

## Stacks

| group | versions (Python) |
|---|---|
| classical | numpy 1.26 / scikit-learn 1.3 / xgboost 1.7 / lightgbm 3.3 / onnxruntime 1.19 (3.10); numpy 2.0 / scikit-learn 1.5 / xgboost 2.1 / lightgbm 4.5 / onnxruntime 1.20 (3.11); numpy 2.5 / scikit-learn 1.9 / xgboost 3.4 / lightgbm 4.7 / onnxruntime 1.31 (3.12, 3.13, 3.14) |
| torch | torch 2.4.1 + transformers 4.44 (3.10); 2.6.0 + 4.50 (3.12); 2.9.1 + 5.22 (3.12, 3.13, 3.14) |
| tensorflow | tensorflow-cpu 2.16.2 (3.10); 2.18.1 (3.12); 2.21.0 (3.12, 3.13); Keras 3; no TensorFlow wheels for 3.14 yet |
| jax | 0.4.30 (3.10); 0.5.3 (3.12); 0.12 (3.12, 3.13, 3.14) |
| combined | torch, transformers, tensorflow and jax in one process (3.12) |
| multi-process | Ray 2.60 (Data, Train, Tune) with MLflow 3.18 and torch 2.9.1, on CPU and CUDA |
| GPU | torch 2.6 and 2.9, TensorFlow 2.21, JAX, xgboost with CUDA 12 on a V100 |

## Results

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

## Cost

On a 32-thread matrix product, `threads = 8` costs about 2.4× and `serial` about 15× the time of
the host's own thread count. `seeded` and `deterministic` cost little on the CPU; on the GPU,
deterministic kernels cost what the framework's deterministic algorithms cost (workload-dependent).
