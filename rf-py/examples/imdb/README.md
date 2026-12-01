# imdb

A two-node pipeline on the IMDB reviews: `convert` combines the pinned dataset
(stanfordnlp/imdb from the Hugging Face Hub, a remote artifact) into one
Parquet file, `train` fits a TF-IDF + logistic regression classifier on it
with a config file and evaluates it on a held-out split. The two configs show
what seeds do: `configs/configA.json` sets none on purpose, `configB.json`
seeds the split and the model.

(It replaces the former `imdb` and `text_classification` examples of
`rfpy refresh`; the raw archive they downloaded from ai.stanford.edu isn't
reachable from every network, the Hub's copy of the same data is.)

Tour: [part 6](../../../docs/tour/sklearn-pipeline.md), which explains every step and its output.

## Set up

In a copy of this directory, as a git repository (`git init -q && git add -A && git commit -qm plain`):

```bash
rfpy init
rfpy artifact add imdb --hf stanfordnlp/imdb --dataset --include "plain_text/train-*" --include "plain_text/test-*" --env IMDB_DIR
rfpy artifact add reviews --format parquet
rfpy artifact add config --fingerprint sha256
rfpy artifact add model --format pkl --probe imdb.probes:model   # the learned state, not the pickle bytes
rfpy artifact add metrics --format json
rfpy node add convert --template dataset_preparation --input imdb --output reviews=--out
rfpy node add train --template sklearn_training --profile seeded --seed-arg seed \
    --input reviews=--data --input config=--config --output model=--out-model --output metrics=--out-metrics
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
```

## Run

```bash
reproflow run .#convert -- --out data/reviews.parquet
#   wrote 50000 reviews to data/reviews.parquet
#   [reproflow]   input  imdb      hf:stanfordnlp/imdb@e628166 (nix store) sha256:9de25db03b2ea240 (pinned)
#   [reproflow]   output reviews   data/reviews.parquet   sha256:45e664808da30f81 (sha256)
reproflow run .#train -- --data data/reviews.parquet --config configs/configB.json \
    --out-model out/B/model.pkl --out-metrics out/B/metrics.json
#   acc=0.9102  prec=0.9000  rec=0.9221  f1=0.9109  rocauc=0.9705  seed=12345  split_seed=98765
#   (again: the same, sha256:9f08f15864d62dbf for metrics.json; with configA.json every run differs)
```

rf-py's example tests run the Set up block (the commands before `git add`) and
compare the resulting reproflow.spec.json and flake.nix with a stored reference.
