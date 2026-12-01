#!/usr/bin/env bash
# Prepares a live presentation of the tour (docs/tour/index.md, "Presenting the tour"): builds
# the current tools, copies the examples to $TOUR and runs every step once, so the live tour only
# hits caches (Nix store, node caches, downloads, images). Afterwards toyclf, statetoy and nettoy
# are back at their plain state; servedllm and parmatoy stay set up. Takes a while on the first call.
#
#   source docs/tour-env.sh        # in the shell you present from (same variables and functions)
#   bash docs/tour-prepare.sh
set -euo pipefail
RF_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$RF_ROOT/docs/tour-env.sh"

if [ -e "$TOUR" ]; then
  echo "$TOUR exists: remove it first (docs/tour/index.md, "Cleaning up")" >&2
  exit 1
fi

echo "== tools: reproflow and rfpy into $RF_TOOLS"
nixc nix build "$RF_ROOT/reproflow" -o "$RF_TOOLS/reproflow"
nixc nix build "$RF_ROOT/rf-py" -o "$RF_TOOLS/rfpy"
nixc nix build "$RF_ROOT/reprobench#node" -o "$RF_TOOLS/reprobench"
(cd "$RF_ROOT" && ./dev.sh --update-local-pypi)
if ! curl -s -o /dev/null http://127.0.0.1:8025/; then
  (cd "$RF_ROOT" && nohup ./dev.sh --start-local-pypi >/dev/null 2>&1 &)
  sleep 1
fi

echo "== examples into $TOUR"
mkdir -p "$TOUR"
for ex in toyclf statetoy nettoy servedllm parmatoy; do
  cp -r "$RF_ROOT/rf-py/examples/$ex" "$TOUR/$ex"
  (cd "$TOUR/$ex" && git init -q && git add -A && git commit -qm plain)
done
reset_plain() { git reset -q --hard "$(git rev-list --max-parents=0 HEAD)" && git clean -fdxq; }

echo "== toyclf: steps 1-4"
cd "$TOUR/toyclf"
rfpy init
rfpy node add train --seed-arg seed --arg epochs:int=200 --arg lr:float=0.1 \
    --reads train_config=--config \
    --writes model=--out-dir/model.npy --writes train_metrics=--out-dir/train_metrics.json
rfpy node arg train out-dir --required
rfpy node add evaluate --arg threshold:float=0.5 \
    --reads model=--model --writes eval_metrics=--out-dir/eval_metrics.json
git add -A && git commit -qm reproflow
reproflow compile --commit
reproflow run .#train --seed 3 -- --config configs/train.json --out-dir out/t3
reproflow run .#evaluate -- --model out/t3/model.npy --out-dir out/t3
reproflow onboard                                  # step 3 runs before the profiles
reproflow sail --seed 3 -- --config configs/train.json --out-dir out/s3
reproflow sail --node evaluate -- --model out/s3/model.npy --out-dir out/s3
rfpy node update train --writes runtime_probe=--out-dir/runtime_probe.json
git add -A && git commit -qm probe && reproflow compile --commit
reproflow run .#train --seed 3 -- --config configs/train.json --out-dir out/q3
rfpy node update train --profile serial
rfpy node update evaluate --profile seeded
rfpy addon add reproflow
sed -i -e 's/^import numpy as np$/&\nimport reproflow as rf/' \
       -e 's/^\(    \)args = parser.parse_args()$/&\n\1rf.apply_profile()/' \
       src/toyclf/train.py src/toyclf/evaluate.py
git add -A && git commit -qm profiles
reproflow compile --commit
reproflow run .#train --seed 3 -- --config configs/train.json --out-dir out/p3
rfpy node update evaluate --threads 8
reproflow compile
reproflow run .#evaluate -- --model out/p3/model.npy --out-dir out/p3
reset_plain

echo "== statetoy: step 5"
cd "$TOUR/statetoy"
rfpy init --with-scripts
rfpy artifact add notes --fingerprint sqlite --ignore notes.created_at
rfpy node update ingest --input notes=--db --output notes=--db
git add -A && git commit -qm reproflow && reproflow compile --commit
reproflow run .#ingest -- --db data/notes.db --batch 1
reset_plain

echo "== nettoy: step 6"
cd "$TOUR/nettoy"
rfpy init --with-scripts
rfpy artifact add answers --format json
rfpy node update ask --network record --option-env OPENAI_API_KEY --option-env OPENAI_BASE_URL \
    --output answers=--out-dir/answers.json
git add -A && git commit -qm reproflow && reproflow compile --commit
python3 fake_openai.py 18471 & api=$!
sleep 1
reproflow run .#ask --env OPENAI_API_KEY=sk-dummy OPENAI_BASE_URL=http://127.0.0.1:18471/v1 -- --out-dir out/rec
kill "$api"
reset_plain

echo "== servedllm: step 7 (set up as in its README; downloads the model)"
cd "$TOUR/servedllm"
rfpy init
sed -i 's/^nixpkgs = .*/nixpkgs = "nixos-unstable"    # llama.cpp with a server-side prompt-cache switch/' pyproject.toml
sed -i 's/^\[tool.reproflow\]$/[tool.reproflow.tools]\npackages = ["llama-cpp"]\n\n[tool.reproflow]/' pyproject.toml
rfpy artifact add model --hf Qwen/Qwen2.5-0.5B-Instruct-GGUF --include qwen2.5-0.5b-instruct-q4_k_m.gguf --no-store
rfpy node add llm --run servedllm.llm:serve --profile serial --input model --service --ready-http /health --start-timeout 600 --protocol openai-chat
rfpy node add answer --run servedllm.answer:main --outputs answers=--out --uses llm env=LLM_BASE_URL node=llm path=/v1
rfpy artifact add answers --format json
git add -A && git commit -qm reproflow
reproflow compile --commit
# job control: the service gets its own process group, so a signal reaches `reproflow serve`
# (a non-interactive shell's background jobs ignore SIGINT, and $! is only the wrapper shell)
set -m
reproflow serve .#llm > "$TOUR/serve.log" 2>&1 & srv=$!
set +m
for _ in $(seq 600); do grep -q 'Service ready' "$TOUR/serve.log" && break; sleep 1; done
reproflow run .#answer -- --out out/warm.json
kill -TERM -- -"$srv"; wait "$srv" || true
rm -f "$TOUR/serve.log"; rm -rf out

echo "== parmatoy: step 3 (set up as in its README)"
cd "$TOUR/parmatoy"
rfpy init
rfpy artifact add model --format json
rfpy artifact add train_metrics --format json
rfpy artifact add eval_metrics --format json
rfpy node add train --seed-env RF_SEED \
    --output model=env:DATA_DIR/out/model.json --output train_metrics=env:DATA_DIR/out/train_metrics.json
rfpy node add evaluate --option-env EVAL_SEED \
    --input model=env:DATA_DIR/in/model.json --output eval_metrics=env:DATA_DIR/out/eval_metrics.json
git add -A && git commit -qm reproflow
reproflow compile --commit
reproflow ship                                     # export parma reads the image's labels
reproflow export parma >/dev/null

echo "== reprobench: step 8"
(cd "$RF_ROOT/reprobench" && reprobench inspect examples/rag_served_cpu.json >/dev/null)

# the preparation's runlogs would show up in `reproflow runs` during the tour
rm -rf "$TOUR/.runlogs"
echo "== ready: $TOUR"
