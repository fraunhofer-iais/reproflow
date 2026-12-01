# hftoy

A k-nearest-neighbour review classifier: a Hugging Face model and dataset as pinned inputs (Nix store or verified cache), offline runs, node caches.

Tour: [part 5](../../../docs/tour/huggingface.md), which explains every step and its output.

## Set up

In a copy of this directory, as a git repository (`git init -q && git add -A && git commit -qm plain`):

```bash
rfpy init
rfpy node add classify --outputs metrics=--out-dir/metrics.json
rfpy artifact add metrics --format json
rfpy artifact add embedder --hf sentence-transformers-testing/stsb-bert-tiny-safetensors --exclude "*.bin" --exclude README.md
rfpy artifact add reviews --hf cornell-movie-review-data/rotten_tomatoes --dataset --env REVIEWS_DIR --no-store
rfpy node update classify --input embedder --input reviews
sed -i 's|load_dataset("cornell-movie-review-data/rotten_tomatoes")|load_dataset(os.environ["REVIEWS_DIR"])|' src/hftoy/classify.py
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
```

## Run

```bash
reproflow run .#classify -- --out-dir out/a
```

rf-py's example tests run the Set up block (the commands before `git add`) and
compare the resulting reproflow.spec.json and flake.nix with a stored reference.
