"""XGBoost on CUDA (GPU histogram building) and CuPy (device RNG, reductions, atomics)."""
from __future__ import annotations

import numpy as np

import reproflow as rf


def run(args):
    import cupy
    import cupyx
    import xgboost as xgb
    from sklearn.datasets import make_classification

    x, y = make_classification(n_samples=20000, n_features=40, n_informative=12, random_state=0)
    booster = xgb.train(rf.xgboost_params(objective="binary:logistic", device="cuda", tree_method="hist",
                                          max_depth=6, subsample=0.7, colsample_bytree=0.7, eta=0.2),
                        xgb.DMatrix(x, label=y), num_boost_round=50)
    p_xgb = booster.predict(xgb.DMatrix(x[:2000]))

    noise = cupy.random.standard_normal(1 << 16, dtype=cupy.float32)          # global CuPy RNG
    rng = np.random.default_rng(1234)
    vals = cupy.asarray(rng.normal(size=1 << 22).astype("float32"))
    idx = cupy.asarray(rng.integers(0, 1024, size=1 << 22))
    acc = cupy.zeros(1024, dtype=cupy.float32)
    cupyx.scatter_add(acc, idx, vals)                                          # atomics
    a = cupy.asarray(rng.normal(size=(2048, 2048)).astype("float32"))
    red = cupy.stack([cupy.sum(a @ a), cupy.sum(a), cupy.linalg.norm(a @ a.T)])

    return ({"xgboost_cuda": p_xgb.tobytes(), "cupy_rng": cupy.asnumpy(noise).tobytes(),
             "cupy_scatter_add": cupy.asnumpy(acc).tobytes(), "cupy_reductions": cupy.asnumpy(red).tobytes()}, {})
