"""Train a TF-IDF + logistic regression sentiment classifier on the Parquet file, evaluate it on a held-out split.

The config (JSON, `//` comment lines allowed) sets the TF-IDF and logistic
regression parameters, the split, and the seeds: "seed" for the model and
"split_config.seed" for the split. Leave them out and the run isn't seeded
(configs/configA.json does that on purpose); --seed overrides the config's "seed".
"""
import argparse
import json
import pickle
import re
from pathlib import Path

import pandas as pd
from sklearn import metrics as skm
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline


def load_config(path: str | None) -> dict:
    if not path:
        return {}
    text = re.sub(r"^\s*//.*$", "", Path(path).read_text(), flags=re.M)
    return json.loads(re.sub(r",(\s*[}\]])", r"\1", text))  # a comma left before a removed comment


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", required=True, help="the Parquet file from `convert`")
    parser.add_argument("--config", help="training config (JSON)")
    parser.add_argument("--seed", type=int, help="overrides the config's seed")
    parser.add_argument("--out-model", default="out/model.pkl")
    parser.add_argument("--out-metrics", default="out/metrics.json")
    args = parser.parse_args()

    config = load_config(args.config)
    seed = args.seed if args.seed is not None else config.get("seed")
    split = config.get("split_config", {})
    df = pd.read_parquet(args.data)
    train, test = train_test_split(df, train_size=split.get("train_size", 0.5), random_state=split.get("seed"),
                                   shuffle=True)

    logreg = dict(config.get("logreg_conf", {}))
    tfidf = dict(config.get("tfidf_conf", {}))
    if "ngram_range" in tfidf:
        tfidf["ngram_range"] = tuple(tfidf["ngram_range"])
    model = Pipeline([("tfidf", TfidfVectorizer(**tfidf)), ("logreg", LogisticRegression(random_state=seed, **logreg))])
    model.fit(train["text"].values, train["label"].values)

    positive = list(model.classes_).index("pos")
    score = model.predict_proba(test["text"].values)[:, positive]
    y_true, y_pred = (test["label"].values == "pos").astype(int), (score >= 0.5).astype(int)
    result = {"acc": skm.accuracy_score(y_true, y_pred), "prec": skm.precision_score(y_true, y_pred),
              "rec": skm.recall_score(y_true, y_pred), "f1": skm.f1_score(y_true, y_pred),
              "rocauc": skm.roc_auc_score(y_true, score), "seed": seed, "split_seed": split.get("seed")}

    for path in (args.out_model, args.out_metrics):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(args.out_model, "wb") as f:
        pickle.dump(model, f)
    Path(args.out_metrics).write_text(json.dumps(result, indent=2) + "\n")
    print("  ".join(f"{k}={v:.4f}" if isinstance(v, float) else f"{k}={v}" for k, v in result.items()))
    return 0
