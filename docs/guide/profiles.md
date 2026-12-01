# Profiles

A profile controls what varies inside a run: random generators, deterministic algorithms and
thread counts. Each node has a **level** and a **thread setting**; the profile applies both to
every framework in the node's environment.

## Levels

The levels are cumulative. Each one only pays for what it controls.

| level | what it adds | what it gives |
|---|---|---|
| `none` | nothing: the code as it is | the baseline to compare against |
| `seeded` | every random generator seeded from the node's seed, `PYTHONHASHSEED` | same seed, same host: identical results on the CPU; costs nothing |
| `deterministic` | deterministic algorithms and GPU kernels (cuDNN, torch, XLA, TensorFlow ops; no TF32, no oneDNN reordering) | GPU runs repeat; some kernels are slower, and ops without a deterministic version raise an error |
| `serial` | one thread (one slot for a served model) | identical on any number of CPUs; the highest CPU cost |

Set it per node with `rfpy node update train --profile seeded`. The older names `original`,
`exact`, `solid` and `strong` are accepted.

## Threads

Independent of the level, `threads` fixes the number of threads (`[tool.reproflow]` or the node's
`threads`, `rfpy node update train --threads 8`):

- `"host"` (default): the frameworks use the host's CPUs. Full speed, but threaded sums can
  differ between hosts with different CPU counts.
- `N`: a fixed thread count from `seeded` on. Identical on every host with at least N CPUs, and
  still parallel.

`serial` always runs one thread. On a 32-thread matrix product, `threads = 8` costs about 2.4×
and `serial` about 15× the time of the host's own thread count.

## What each level sets

The profile has two parts. Environment variables are baked into the node's wrapper, so they
apply before Python starts. In-process actions run when the node's code calls
`rf.apply_profile()` from rf-py-sdk; call it first, before a framework runs its first operation.

| framework | `seeded` | `deterministic` | `serial` | threads (if fixed) |
|---|---|---|---|---|
| python, numpy | `random.seed`, `np.random.seed`; env `PYTHONHASHSEED=0` | | env `OMP_NUM_THREADS=1` and the other BLAS thread variables | env `OMP_NUM_THREADS=N` etc. |
| torch | `manual_seed` (+ CUDA) | cuDNN deterministic, TF32 and oneDNN off, `use_deterministic_algorithms`; env `CUBLAS_WORKSPACE_CONFIG` | one thread | `set_num_threads(N)`, interop N |
| tensorflow | `tf.random.set_seed` | `enable_op_determinism`; env `TF_DETERMINISTIC_OPS`, `TF_CUDNN_DETERMINISTIC`, `TF_ENABLE_ONEDNN_OPTS=0` | one thread | N intra- and inter-op threads |
| keras | `keras.utils.set_random_seed` | | | |
| transformers | `set_seed` | `set_seed(deterministic=True)` | | |
| scikit-learn | (pass `random_state=rf.seed()`) | | `threadpool_limits(1)` | `threadpool_limits(N)` |
| jax | (keys from `rf.jax_key()`) | env `XLA_FLAGS=--xla_gpu_deterministic_ops=true` | pinned to one CPU | pinned to N CPUs |
| cupy | `cupy.random.seed` | env `CUBLAS_WORKSPACE_CONFIG`; atomics stay nondeterministic (reported) | | |
| ray | the in-process part in every worker | Ray Data `preserve_order` | | |
| xgboost, lightgbm, onnxruntime | parameters: `rf.xgboost_params()`, `rf.lightgbm_params()`, `rf.onnxruntime_session_options()` | | one thread | N threads |
| llama.cpp (served) | `--seed` | no prompt-cache reuse, 4 slots, unified KV cache, fixed batch sizes | one slot | |

Every action is reported in the run's runtime report: applied, skipped with the reason, or
failed. The sources are [rf-py/src/rfpy/profiles.py](../../rf-py/src/rfpy/profiles.py)
(environment) and [rf-py/sdk/src/reproflow/runtime.py](../../rf-py/sdk/src/reproflow/runtime.py)
(in-process).

## Which frameworks

rf-py detects the frameworks from the lock. Adjust per node with
`rfpy node update train --without-framework torch` or `--with-framework NAME`, or list them with
`frameworks = [...]` (`include_frameworks` and `exclude_frameworks` in the spec). If two
frameworks set the same variable to different values, `rfpy check` reports the conflict; thread
counts take the smallest value.

## Caveats

- Results change with framework versions; that is what the lock is for.
- `cupyx.scatter_add` is not deterministic at any level (CuPy has no deterministic mode).
- From Python 3.14 on, multiprocessing starts workers with `forkserver`: whatever goes to a
  worker must be picklable, so a torch `DataLoader` with `num_workers > 0` needs a dataset class
  defined at module level.
- The levels were checked per framework with reprobench, across version stacks, CPU counts and
  a GPU ([profile probes](../../reprobench/subjects/profile-probes)). Whether a lower level is
  already enough for your project is what [reprobench](reprobench.md) answers.
