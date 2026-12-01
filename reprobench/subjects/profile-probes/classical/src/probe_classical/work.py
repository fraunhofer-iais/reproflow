"""Classical ML: the global numpy RNG (shuffle, sklearn without random_state), boosted trees
with row/column subsampling, an onnxruntime session."""
from __future__ import annotations

import numpy as np

import reproflow as rf


def run(args):
    import lightgbm as lgb
    import onnxruntime as ort
    import xgboost as xgb
    from onnx import TensorProto, helper
    from sklearn.datasets import make_classification
    from sklearn.ensemble import RandomForestClassifier

    # fixed task; everything below draws from RNGs the profile is responsible for
    x, y = make_classification(n_samples=3000, n_features=20, n_informative=8, random_state=0)

    # each component uses only its own RNG, so a difference points at one framework
    perm = np.random.permutation(len(x))                     # global numpy RNG
    split = 2400
    xtr, ytr, xte, yte = x[:split], y[:split], x[split:], y[split:]

    forest = RandomForestClassifier(n_estimators=40, max_features="sqrt", n_jobs=2)   # random_state=None
    forest.fit(xtr, ytr)
    p_forest = forest.predict_proba(xte)

    booster = xgb.train(rf.xgboost_params(objective="binary:logistic", max_depth=4, subsample=0.7,
                                          colsample_bytree=0.7, eta=0.2),
                        xgb.DMatrix(xtr, label=ytr), num_boost_round=40)
    p_xgb = booster.predict(xgb.DMatrix(xte))

    gbm = lgb.train(rf.lightgbm_params(objective="binary", bagging_fraction=0.7, bagging_freq=1,
                                       feature_fraction=0.7, verbose=-1),
                    lgb.Dataset(xtr, label=ytr), num_boost_round=40)
    p_lgb = gbm.predict(xte)

    # onnxruntime: a linear layer with weights from the global RNG
    w = np.random.randn(20, 2).astype(np.float32)
    graph = helper.make_graph(
        [helper.make_node("MatMul", ["x", "w"], ["y"])], "probe",
        [helper.make_tensor_value_info("x", TensorProto.FLOAT, [None, 20])],
        [helper.make_tensor_value_info("y", TensorProto.FLOAT, [None, 2])],
        [helper.make_tensor("w", TensorProto.FLOAT, w.shape, w.flatten().tolist())])
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
    model.ir_version = 9
    session = ort.InferenceSession(model.SerializeToString(), rf.onnxruntime_session_options(),
                                   providers=["CPUExecutionProvider"])
    p_ort = session.run(None, {"x": xte.astype(np.float32)})[0]

    # BLAS work large enough to be split across threads (OpenBLAS / OpenMP)
    a = np.random.default_rng(7).normal(size=(1536, 1536))
    threaded = np.array([(a @ a.T).sum(), np.linalg.norm(a @ a), a.sum()])

    components = {"threaded_sum": threaded.tobytes(), "shuffle": perm.tobytes(), "sklearn_forest": p_forest.tobytes(),
                  "xgboost": p_xgb.tobytes(), "lightgbm": p_lgb.tobytes(), "onnxruntime": p_ort.tobytes()}
    metrics = {"acc_forest": float(((p_forest[:, 1] > 0.5) == yte).mean()),
               "acc_xgboost": float(((p_xgb > 0.5) == yte).mean()),
               "acc_lightgbm": float(((p_lgb > 0.5) == yte).mean())}
    return components, metrics
