# rf-py-sdk

What a reproflow node's own code calls (directory [rf-py/sdk/](../../rf-py/sdk)), as a normal
dependency (`rfpy addon add reproflow`; until rf-py-sdk is published on PyPI it is locked from the
repository's local package index, see [getting started](../getting-started.md#the-sdk-index)):

```python
import reproflow as rf

def main():
    args = parser.parse_args()
    rf.apply_profile()       # the node's profile, for every framework of the node; runtime report
    loader = DataLoader(dataset, **rf.dataloader_kwargs())
```

and node declarations in code (`@rf.node(...)` with `rf.arg`, `rf.env`, `rf.path`).
No dependencies; frameworks are used if installed.

## Profiles: `apply_profile()`

`apply_profile()` runs one adapter per framework the node declares
(`RF_RUNTIME_FRAMEWORKS`, baked by rf-py from the lock) at the node's level.

Levels: `none < seeded < deterministic < serial` (the names before 0.4.0, `original`, `exact`,
`solid`, `strong`, are accepted). Independent of the level, the profile may fix a thread count
(`RF_RUNTIME_THREADS`, baked by rf-py from `threads = N`; `host` leaves it to the host, `serial`
is one thread): the "threads" column applies only then.

| framework | `seeded` | `deterministic` | `serial` | threads (if fixed) |
|---|---|---|---|---|
| python, numpy | `random.seed`, `np.random.seed` (`PYTHONHASHSEED` in the env) | | | `OMP_NUM_THREADS` etc. in the env |
| torch | `manual_seed` (+ CUDA) | cuDNN deterministic, TF32 and oneDNN off, `use_deterministic_algorithms` | one thread | `set_num_threads(N)`, interop N |
| tensorflow | `tf.random.set_seed` | `enable_op_determinism` | one thread | N intra-/inter-op threads |
| keras | `keras.utils.set_random_seed` | | | |
| transformers | `set_seed` | `set_seed(deterministic=True)` | | |
| scikit-learn | | | `threadpool_limits(1)` | `threadpool_limits(N)` |
| jax | (keys: `rf.jax_key()`) | (`XLA_FLAGS` deterministic ops, env) | pinned to one CPU | pinned to N CPUs (XLA:CPU sizes its pool from the CPUs) |
| cupy | `cupy.random.seed` | (atomics stay nondeterministic: reported) | | |
| ray | the in-process part in every worker | Ray Data `preserve_order` | | |
| xgboost, lightgbm, onnxruntime | parameters: `rf.xgboost_params()`, `rf.lightgbm_params()`, `rf.onnxruntime_session_options()` | | |

Call it first, before a framework runs its first operation (TensorFlow's thread
settings and JAX's CPU pinning only take effect then). Every action is reported
(applied, skipped with the reason, or failed) in the runtime report.

What the levels give, measured per framework: [profiles and verified results](../profile-results.md).
The environment side of the profiles (variables per framework) is rf-py's
[src/rfpy/profiles.py](../../rf-py/src/rfpy/profiles.py); the in-process adapters are
[sdk/src/reproflow/runtime.py](../../rf-py/sdk/src/reproflow/runtime.py).

## A copy instead of a dependency

`rfpy addon add reproflow/runtime` (or `reproflow/decorators`) copies these
modules into a project instead, for projects that want the code in their own
source tree. rf-py (the `rfpy` command) is the authoring tool; node code never
imports it.
