# Part 5: Models and datasets from the Hugging Face Hub

**The situation.** An assessment report says "we assessed model X on dataset Y". Most code loads
both from the Hugging Face Hub by name, and a name points to whatever its `main` branch holds that
day. Months later nobody can say which weights and which data the assessment saw. "The model we
assessed" has to mean one exact set of files.

**The project.** [hftoy](../../rf-py/examples/hftoy), an existing project: it classifies movie
reviews with k nearest neighbours on sentence embeddings, loading a model and a dataset from the Hub
the way most code does:

```python
reviews = load_dataset("cornell-movie-review-data/rotten_tomatoes")
model = SentenceTransformer("sentence-transformers-testing/stsb-bert-tiny-safetensors", device="cpu")
```

## Set up, and what `check` finds

```bash
cp -r $RF_ROOT/rf-py/examples/hftoy $TOUR/hftoy && cd $TOUR/hftoy
git init -q && git add -A && git commit -qm "plain python project"
rfpy init                                         # scaffold = "uv-torch" (CPU torch from the PyTorch index)
rfpy node add classify --outputs metrics=--out-dir/metrics.json
#   WARN: the code defines --k, --test, --train, which the closed interface doesn't declare:
#         calls using them will be refused (`rfpy node arg NODE FLAG`, or --args-from-code)
rfpy artifact add metrics --format json
reproflow check
#   ! WARN  src/hftoy/classify.py:22   load_dataset("cornell-movie-review-data/rotten_tomatoes") downloads from the Hugging Face Hub
#                                      at run time, unpinned -> rfpy artifact add rotten_tomatoes --hf cornell-movie-review-data/rotten_tomatoes --dataset
#   ! WARN  src/hftoy/classify.py:26   SentenceTransformer("sentence-transformers-testing/stsb-bert-tiny-safetensors") downloads from
#                                      the Hugging Face Hub at run time, unpinned -> rfpy artifact add stsb_bert_tiny_safetensors --hf …
```

The interface declares only `--out-dir` (with `--outputs`, the older spelling of `--writes`), and
rfpy points out the flags the code defines beyond it: the node runs with their defaults, and a call
that passes them is refused until they are declared. `check` finds Hub names given as string
literals or module-level constants (`from_pretrained`, `SentenceTransformer`, `pipeline(model=…)`,
`load_dataset`, `hf_hub_download`, …). These are hints; what they miss, the offline run catches.

## Pin the model and the dataset

```bash
rfpy artifact add embedder --hf sentence-transformers-testing/stsb-bert-tiny-safetensors --exclude "*.bin" --exclude README.md
#   embedder         hf model sentence-transformers-testing/stsb-bert-tiny-safetensors  main -> f3cb857  (11 files, 18.5 MB)
#   wrote reproflow.lock.json
rfpy artifact add reviews --hf cornell-movie-review-data/rotten_tomatoes --dataset --env REVIEWS_DIR --no-store
#   wrote reproflow.lock.json
#   next: … they get its folder in $REVIEWS_DIR (load it with load_dataset(os.environ["REVIEWS_DIR"]))
rfpy node update classify --input embedder --input reviews
```

`artifact add --hf` declares and locks in one step: the revision (`main` unless `--revision`) is
resolved to a commit, and every file gets its sha256 (large files from the Hub's metadata, without a
download). The result goes into `reproflow.lock.json`, a resolved file like `uv.lock`, committed.

One code change remains. `datasets` can't load a Hub *name* offline, in any version; it loads the
pinned folder in every version, so the node reads its path from the variable the artifact declared:

```bash
sed -i 's|load_dataset("cornell-movie-review-data/rotten_tomatoes")|load_dataset(os.environ["REVIEWS_DIR"])|' src/hftoy/classify.py
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
#   ✓ OK    artifacts.embedder   hf model sentence-transformers-testing/stsb-bert-tiny-safetensors@f3cb857 (main when locked): 11 files, 18.5 MB, in the Nix store
#   ✓ OK    artifacts.reviews    hf dataset cornell-movie-review-data/rotten_tomatoes@aa13bc2 (main when locked): 5 files, 889.7 KB, verified cache (store = false)
```

The model code is unchanged: `SentenceTransformer("…/stsb-bert-tiny-safetensors")` finds the pinned
commit under its Hub name.

## Run offline, and replay

```bash
reproflow run .#classify -- --out-dir out/a
#   reproflow: fetching reviews/… (…)                 <- store = false: fetched into the verified cache, once
#   accuracy=0.6800 embeddings_sha256=dfa097fbb2ca46c7
#   [reproflow]   input  embedder   hf:sentence-transformers-testing/stsb-bert-tiny-safetensors@f3cb857 (nix store) sha256:138327c06a8f4c1d (pinned)
#   [reproflow]   input  reviews    hf:cornell-movie-review-data/rotten_tomatoes@aa13bc2 (verified cache) sha256:c1f14bc1549f9506 (pinned)
#   [reproflow]   output metrics    out/a/metrics.json   sha256:ac64de6e9de79401 (canonical_json)
reproflow run "$(reproflow runs --last)" --outputs-to out/replay
#   [reproflow]   input  embedder   …  (pinned)  identical vs. replayed run
#   [reproflow]   input  reviews    …  (pinned)  identical vs. replayed run
#   [reproflow]   output metrics    out/replay/out/a/metrics.json   sha256:ac64de6e9de79401 (canonical_json)  identical vs. replayed run
```

How the pinned inputs reach the node:

- **In the Nix store** (`store = true`, the default): every file is a fixed-output derivation,
  fetched by its sha256; each node gets a Hugging Face cache layout of its inputs (`HF_HUB_CACHE`,
  `refs/main` pointing to the pinned commit). The files are part of the node's closure, so also of
  its image.
- **In a verified cache** (`--no-store`): same lock and hashes, but the node's wrapper fetches the
  files into `~/.cache/reproflow/artifacts` (`RF_ARTIFACT_CACHE` moves it, e.g. to a shared group
  directory), each file once, checked by sha256 and made read-only. Later runs check size and
  modification time of each file (`RF_ARTIFACT_VERIFY=1` hashes everything again); a changed file
  stops the run. Use it for large inputs, and for gated repositories (the token stays in your shell,
  and is never stored or passed to the node).
- **Offline**: the node gets each folder in `$RF_ARTIFACT_<NAME>` (or the artifact's `--env`) and
  runs with `HF_HUB_OFFLINE=1`, `HF_DATASETS_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1`: anything it
  didn't declare fails instead of being downloaded.
- **In the runlog**, each pinned input is recorded with `status: "pinned"`, its source and a digest
  over its files.

## Node caches

Libraries keep caches (datasets' Arrow files, compiled kernels), and a cache is state a later run
reads back. Every node has its own cache (its `XDG_CACHE_HOME`), one per node and environment: code
changes keep it, a different lock, Python or nixpkgs gets a new one. The runlog records whether a
run started cold or warm, and `--cold` runs with an empty, temporary cache, which tests that the
cache doesn't change the results:

```bash
reproflow run .#classify --cold -- --out-dir out/c
#   [reproflow] Cache: …/reproflow-cold-cache-… (cold)
#   [reproflow]   output metrics    out/c/metrics.json   sha256:ac64de6e9de79401 (canonical_json)   <- the same as warm
```

## In a container

```bash
reproflow onboard
reproflow sail -- --out-dir out/s
#   accuracy=0.6800 embeddings_sha256=dfa097fbb2ca46c7
```

The model in the Nix store is inside the image. The dataset in the verified cache isn't: `sail`
mounts the host's verified cache into the container (fetched once, shared with host runs). A plain
`docker run` without that mount fetches into a temporary cache in the container. The node's own
cache is shared with host runs too.

## Pinning matters

Pin the model to an older commit instead of `main`, by editing `revision` in its declaration:

```bash
sed -i 's/revision = "main", exclude/revision = "ba33022fdf0b0fc2643263f0726f44d0a07d0e24", exclude/' pyproject.toml
reproflow check                                   # ✗ ERROR artifacts.embedder  changed since it was locked: run `rfpy lock`
rfpy lock --commit
reproflow compile --commit && reproflow run .#classify -- --out-dir out/b
#   accuracy=0.6000 embeddings_sha256=87804f8bd55cc435             <- same name in the code, other weights
```

The code is the same, the name is the same, and the accuracy moved from 0.68 to 0.60. That is what
an unpinned name hides. `rfpy lock --update` moves a branch like `main` to today's commit,
deliberately.

## Files from a URL

Any file with a fixed address is pinned the same way, by its sha256 (`--sha256` gives it; otherwise
it is downloaded once to hash it). The node gets the file's path:

```bash
rfpy artifact add card --url https://huggingface.co/datasets/cornell-movie-review-data/rotten_tomatoes/resolve/aa13bc287fa6fcab6daf52f0dfb9994269ffea28/README.md --env CARD_FILE
#   card   url https://huggingface.co/…/README.md  sha256:a17e53a069db  (7.5 KB)
```

A URL artifact is one file; an archive is unpacked by the node.

## And PARMA-light?

A classification on pinned data can be an assessment step, and pinned inputs fit PARMA-light well:
they need no channel at all, because they are built into the image (or fetched into its verified
cache). `reproflow export parma --spec-only` writes a declaration with a
single channel, the output `metrics` at `/work/out/metrics.json` (the default of `--out-dir`, found
in the code), and notes both pinned inputs as "built into the image; no channel". After
`reproflow onboard`, `reproflow export parma` writes the same for the loaded image, as in
[part 2](classifier.md#export-to-parma-light). The flags the interface leaves undeclared (`--k`,
`--train`, `--test`) would have to be declared first to become parameters.

## What you have now

- A model and a dataset pinned to exact commits and file hashes in `reproflow.lock.json`, used
  offline, recorded in every runlog.
- Proof that the pin matters: the same name gave another accuracy at another commit.

Further reading: the [supported range](../overview.md#supported-tested-in-001) (gated repositories
are not tested), [part 6](sklearn-pipeline.md) for a pipeline on a pinned dataset.
