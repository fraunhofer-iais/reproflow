# Part 6: A scikit-learn pipeline

**The situation.** A sentiment classifier's reported F1 can't be reproduced: every run of the
developer's training script gives slightly different metrics. Is it the data, the environment, or
the code? The assessor needs to separate these causes, fix what can be fixed without rewriting the
developer's code, and compare models by what they learned, not by the bytes of a pickle.

**The project.** [imdb](../../rf-py/examples/imdb), an existing two-step pipeline on the IMDB
reviews: `convert` combines the dataset's Parquet files (stanfordnlp/imdb from the Hugging Face
Hub) into one file; `train` fits a TF-IDF and logistic-regression pipeline with scikit-learn from a
JSON config, evaluates it on a held-out split and pickles the model. The two configs differ in one
way that matters: `configs/configA.json` sets no seeds, on purpose; `configs/configB.json` seeds the
split and the model.

## Set up

```bash
cp -r $RF_ROOT/rf-py/examples/imdb $TOUR/imdb && cd $TOUR/imdb
git init -q && git add -A && git commit -qm "plain python project"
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
#   · INFO  nodes.train    profile 'seeded' over numpy, sklearn (detected in uv.lock)
#   · INFO  addons         profiles of ['train'] include in-process actions (seeds, torch determinism) that only run if
#                          the code calls rf.apply_profile(): `rfpy addon add reproflow` adds rf-py-sdk (`import reproflow as rf`)
```

- `imdb` is a pinned dataset ([part 5](huggingface.md)), only the train and test files
  (`--include`). The node gets its folder in `IMDB_DIR`, which the code already reads.
- `reviews` connects the two nodes: `convert` writes it, `train` reads it. The config file is an
  input like the data, fingerprinted with every run.
- `model` is fingerprinted by a **probe**, `imdb.probes:model`: a function of the project that
  loads the pickle and returns what the model learned (vocabulary, idf weights, coefficients). A
  pickle's bytes can't serve: scikit-learn's `TfidfVectorizer` pickles a memory address, so two
  identical models never have identical bytes.
- `check` notes that the `seeded` profile's in-process seeding needs `rf.apply_profile()`, which
  this code doesn't call. We come back to that.

## Run the pipeline, and replay

```bash
reproflow run .#convert -- --out data/reviews.parquet
#   wrote 50000 reviews to data/reviews.parquet
#   [reproflow]   input  imdb      hf:stanfordnlp/imdb@e628166 (nix store) sha256:9de25db03b2ea240 (pinned)
#   [reproflow]   output reviews   data/reviews.parquet   sha256:45e664808da30f81 (sha256)
reproflow run .#train -- --data data/reviews.parquet --config configs/configB.json \
    --out-model out/B/model.pkl --out-metrics out/B/metrics.json
#   acc=0.9102  prec=0.9000  rec=0.9221  f1=0.9109  rocauc=0.9705  seed=12345  split_seed=98765
#   [reproflow]   input  config    configs/configB.json   sha256:3276174563e7e8ac (sha256)
#   [reproflow]   input  reviews   data/reviews.parquet   sha256:45e664808da30f81 (sha256)
#   [reproflow]   output metrics   out/B/metrics.json     sha256:9f08f15864d62dbf (canonical_json)
#   [reproflow]   output model     out/B/model.pkl        sha256:33c186a95ee29665 (probe)
reproflow run "$(reproflow runs --node train --last)" --outputs-to out/replayB
#   [reproflow]   output metrics   out/replayB/out/B/metrics.json   sha256:9f08f15864d62dbf (canonical_json)  identical vs. replayed run
#   [reproflow]   output model     out/replayB/out/B/model.pkl      sha256:33c186a95ee29665 (probe)  identical vs. replayed run
```

With configB, the run repeats: the same data (the `reviews` fingerprint), the same config, the same
learned model.

## The unseeded config

```bash
reproflow run .#train -- --data data/reviews.parquet --config configs/configA.json \
    --out-model out/A/model.pkl --out-metrics out/A/metrics.json
#   acc=0.8845  prec=0.8772  rec=0.8948  f1=0.8859  rocauc=0.9548  seed=None  split_seed=None
reproflow run "$(reproflow runs --node train --last)" --outputs-to out/replayA
#   acc=0.8881  prec=0.8796  rec=0.9003  f1=0.8898  rocauc=0.9556  seed=None  split_seed=None
#   [reproflow]   input  config    configs/configA.json             sha256:72a71530e3214a21 (sha256)  identical vs. replayed run
#   [reproflow]   input  reviews   data/reviews.parquet             sha256:45e664808da30f81 (sha256)  identical vs. replayed run
#   [reproflow]   output metrics   out/replayA/out/A/metrics.json   sha256:e80dbadaf40d62bd (canonical_json)  differs vs. replayed run
#   [reproflow]   output model     out/replayA/out/A/model.pkl      sha256:53b5ead61d2379f6 (probe)  differs vs. replayed run
```

The replay separates the causes: data and config are identical, the environment is the pinned
one, so the difference comes from inside the process. With no seed in the config,
`train_test_split` and the logistic regression draw from numpy's global generator, which nothing
seeds.

## Seed it without editing the code

The fix in the code would be a seed in every call. The profile can do it from outside: the node's
launcher calls `rf.apply_profile()` before the entry point, which seeds every global generator from
the node's seed.

```bash
rfpy addon add reproflow
rfpy node update train --apply-profile launcher
#   +apply_profile = "launcher"    # the launcher calls rf.apply_profile() before the run target
git add -A && git commit -qm "profile applied by the launcher"
reproflow check
#   ✓ OK    nodes.train   the launcher calls apply_profile() before the run target (apply_profile = "launcher")
reproflow compile --commit
reproflow run .#train --seed 7 -- --data data/reviews.parquet --config configs/configA.json \
    --out-model out/A7/model.pkl --out-metrics out/A7/metrics.json
#   [reproflow] Seed for node train: 7 from reproflow --seed (arg:--seed)
#   acc=0.8880  prec=0.8849  rec=0.8937  f1=0.8892  rocauc=0.9571  seed=7  split_seed=None
#   [reproflow] In-process runtime report: applied
reproflow run "$(reproflow runs --node train --last)" --outputs-to out/replayA7
#   [reproflow]   output metrics   out/replayA7/out/A7/metrics.json   sha256:3b814acd3019e29f (canonical_json)  identical vs. replayed run
#   [reproflow]   output model     out/replayA7/out/A7/model.pkl      sha256:5ead47bb8eee96ac (probe)  identical vs. replayed run
```

`--seed 7` goes to the code's own `--seed` flag (the seed binding), which the code passes to the
logistic regression; the split, which the config leaves unseeded, now draws from a seeded global
generator. The same config, unchanged code, and the run repeats. For APIs that take a seed as a
parameter, rf-py-sdk also offers `rf.seed()` (for any `random_state=`).

## The pipeline in a container

```bash
reproflow onboard --commit
reproflow sail --node train --seed 7 -- --data data/reviews.parquet --config configs/configA.json \
    --out-model out/C7/model.pkl --out-metrics out/C7/metrics.json
#   acc=0.8880  prec=0.8849  rec=0.8937  f1=0.8892  rocauc=0.9571  seed=7  split_seed=None
#   [reproflow]   output metrics   out/C7/metrics.json   sha256:3b814acd3019e29f (canonical_json)   <- as on the host
#   [reproflow]   output model     out/C7/model.pkl      sha256:5ead47bb8eee96ac (probe)
```

The pinned dataset is in the Nix store, so inside the image. The declared inputs outside the output
directory (`data/reviews.parquet`, `configs/configA.json`) are mounted read-only.

A training pipeline is no PARMA-light step. And as declared, `train` couldn't be exported anyway:
its data file comes from `--data`, a flag without a default path, and PARMA-light passes files only
as mounts at fixed paths ([part 2](classifier.md#prepare-the-evaluation-for-parma-light) shows how a
node is made exportable).

## What you have now

- A two-node pipeline on a pinned dataset, whose model is compared by what it learned.
- A diagnosis by replay: data and environment held fixed, the variation located in unseeded code,
  and fixed from outside the code.

Further reading: [rf-py-sdk](../reference/rf-py-sdk.md) (`apply_profile`, `rf.seed()`),
[part 7](state.md) for probes on state.
