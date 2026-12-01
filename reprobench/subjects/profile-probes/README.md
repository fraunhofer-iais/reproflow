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
CPU-count factor (`taskset` 1 to 32 CPUs), the case `threads = N` and `serial` are for. Findings: [docs/profile-results.md](../../../docs/profile-results.md).

The projects lock rf-py-sdk from the local index (`./dev.sh --start-local-pypi`).
Their `reproflow.spec.json` and `flake.nix` come from `rfpy init && reproflow compile`.
