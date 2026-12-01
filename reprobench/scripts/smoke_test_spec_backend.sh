#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

SPEC="reprobench/examples/object_detection_variation_spec.json"
OUT=".tmp/reprobench_smoke_run.json"

echo "[smoke] inspect"
python3 reprobench/src/reprobench/main.py inspect "$SPEC" > /tmp/reprobench_inspect.txt
grep -q "Backend:         nix_python_workspace" /tmp/reprobench_inspect.txt
grep -q "Runnable kinds:  arg, dependency, env, subject" /tmp/reprobench_inspect.txt

echo "[smoke] run --dry-run"
python3 reprobench/src/reprobench/main.py run "$SPEC" --dry-run --output-json "$OUT"

echo "[smoke] validate report"
PYTHONPATH=reprobench/src python3 - <<'PY'
import json
from pathlib import Path

report = json.loads(Path(".tmp/reprobench_smoke_run.json").read_text())
assert report, "expected at least one expanded case"
first = report[0]
assert first["backend"] == "nix_python_workspace", first
assert first["status"] == "dry-run", first
assert first["executor"]["kind"] == "reproflow", first
assert first["pre_commands"], first
assert first["pre_commands"][0]["command"] == ["uv", "lock"], first
assert ".reprobench-PyTorch-YOLOv3-kitti-" in first["materialized_flake"], first
assert first["command"][0:2] == ["nix", "run"], first
assert "#reproflow" in first["command"][2], first
assert first["command"][4] == "run", first
assert "#train-eval" in first["command"][5], first
print("reprobench smoke test OK")
PY
