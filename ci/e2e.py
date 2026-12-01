#!/usr/bin/env python3
"""End-to-end tests of the supported scenarios (docs/overview.md, "Supported").

Each scenario is an rf-py example, used as its README says: in a fresh git copy, the "Set up"
block runs (rfpy authoring, check, compile), then the "Run" block. Then every run is replayed
(`reproflow run RUNLOG --restore-state --outputs-to …`), and every output must be identical to
the recorded run. Scenario extras test containers and services on top.

    ci/e2e.py [--set core|containers|services|gpu|all] [--keep] [NAMES...]

Needs `reproflow` and `rfpy` on PATH, Nix with flakes, the local SDK index (started here if
nothing serves it; build it with ./dev.sh --update-local-pypi), Docker for `containers`, a GPU
for `gpu` (GPU_DEVICE selects it, default 0). Exit code 0: every scenario passed.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "rf-py" / "examples"
LOCAL_INDEX, INDEX_PORT = ROOT / "local" / "pypi", 8025

# name -> sets it belongs to. "core" needs Nix only; the others need Docker, llama.cpp, a GPU.
SCENARIOS = {
    "hello": {"core"},
    "toyclf": {"core", "containers"},
    "statetoy": {"core", "containers"},
    "nettoy": {"core"},
    "piptoy": {"core"},
    "poetrytoy": {"core"},
    "hftoy": {"core"},
    "parmatoy": {"core", "containers"},
    "imdb": {"core"},
    "servedllm": {"services"},
    "cudademo": {"gpu"},
}


def block(readme: str, heading: str) -> list[str]:
    """The commands of the first bash block under `## heading`, continuation lines joined."""
    m = re.search(rf"^## {heading}\b.*?^```bash\n(.*?)^```", readme, re.M | re.S)
    if not m:
        return []
    lines, cur = [], ""
    for raw in m.group(1).splitlines():
        line = raw.rstrip()
        if cur:
            line = cur + " " + line.lstrip()
            cur = ""
        if line.endswith("\\"):
            cur = line[:-1].rstrip()
            continue
        if line.strip() and not line.lstrip().startswith("#"):
            lines.append(line)
    return lines


def runnable(lines: list[str], gpu: str) -> list[str]:
    """Run-block lines a script can execute: no placeholders, no foreground services; the GPU
    the examples name becomes the one this machine has."""
    out = []
    for line in lines:
        if "RUNLOG" in line or re.search(r"\breproflow serve\b", line):
            continue
        out.append(line.replace("CUDA_VISIBLE_DEVICES=1", f"CUDA_VISIBLE_DEVICES={gpu}"))
    return out


def sh(script: str, cwd: Path, env: dict, log: Path, timeout: int = 3600) -> int:
    with log.open("a") as f:
        f.write(f"\n$ ({cwd.name})\n{script}\n")
        f.flush()
        p = subprocess.run(["bash", "-c", "set -eo pipefail\ntrap 'kill $(jobs -p) 2>/dev/null || true' EXIT\n" + script],
                           cwd=cwd, env=env, stdout=f, stderr=subprocess.STDOUT, timeout=timeout)
    return p.returncode


def docker_images() -> set[str]:
    if shutil.which("docker") is None:
        return set()
    out = subprocess.run(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"], capture_output=True, text=True)
    return set(out.stdout.split())


def runlogs(env: dict) -> list[Path]:
    return sorted(Path(env["RF_RUNLOG_DIR"]).glob("*/*.runlog.json"))


def replay_all(work: Path, env: dict, log: Path, skip: set[str] = frozenset()) -> list[str]:
    """Replays every successful run that has outputs; returns the problems."""
    problems = []
    for rl in list(runlogs(env)):
        data = json.loads(rl.read_text())
        if data.get("status") != "success" or data.get("rerun_of") or data.get("service"):
            continue
        if not any(a.get("role") in ("output", "state") for a in (data.get("artifacts") or {}).values()):
            continue
        out = work / ".e2e-replay" / rl.stem
        before = set(runlogs(env))
        if sh(f"reproflow run {rl} --restore-state --outputs-to {out}", work, env, log) != 0:
            problems.append(f"replay of {rl.name} failed")
            continue
        new = [p for p in runlogs(env) if p not in before]
        if not new:
            problems.append(f"replay of {rl.name} wrote no runlog")
            continue
        comparison = json.loads(new[-1].read_text()).get("artifact_comparison") or {}
        for name, verdict in comparison.items():
            if name in skip:
                continue
            if not verdict.startswith("identical"):
                problems.append(f"replay of {rl.name}: {name} {verdict}")
    return problems


def scenario(name: str, sets: set[str], base_env: dict, gpu: str, keep: bool) -> tuple[bool, str]:
    work = Path(tempfile.mkdtemp(prefix=f"e2e-{name}-"))
    work.chmod(0o755)  # mkdtemp makes it private; the Docker daemon must be able to enter it
    log = work.parent / f"e2e-{name}.log"
    log.write_text("")
    env = {**base_env, "RF_RUNLOG_DIR": str(work / ".runlogs")}
    proj = work / name
    shutil.copytree(EXAMPLES / name, proj)
    readme = (proj / "README.md").read_text()
    problems: list[str] = []
    images_before = docker_images()
    try:
        setup = block(readme, "Set up")
        # servedllm's Run block needs two terminals; its extra starts the service itself
        run = [] if name in OWN_RUN else runnable(block(readme, "Run"), gpu)
        if not setup:
            return False, "no Set up block"
        script = "git init -q && git add -A && git commit -qm plain\n" + "\n".join(setup)
        if sh(script, proj, env, log) != 0:
            return False, f"Set up failed (see {log})"
        if run and sh("\n".join(run), proj, env, log) != 0:
            return False, f"Run failed (see {log})"
        problems += replay_all(proj, env, log)
        extra = EXTRAS.get(name)
        if extra:
            problems += extra(proj, env, log, sets, gpu)
    except subprocess.TimeoutExpired as e:
        problems.append(f"timeout: {e.cmd!r:.80}")
    finally:
        # images this scenario built (the spec's tag, if it didn't exist before)
        spec = proj / "reproflow.spec.json"
        if spec.exists() and not keep:
            image = json.loads(spec.read_text()).get("container", {}).get("image")
            if image and image in docker_images() - images_before:
                subprocess.run(["docker", "image", "rm", image], capture_output=True)
        if not keep and not problems:
            shutil.rmtree(work, ignore_errors=True)
    return not problems, "; ".join(problems) or f"ok ({len(runlogs(env)) if work.exists() else 'cleaned'} runlogs)"


# --- scenario extras ---------------------------------------------------------------------

def extra_toyclf(proj: Path, env: dict, log: Path, sets: set[str], gpu: str) -> list[str]:
    problems = []
    # a closed interface refuses an undeclared flag before the run
    if sh("reproflow run .#train -- --out-dir out/x --no-such-flag 1", proj, env, log) == 0:
        problems.append("an undeclared flag was not refused")
    if "containers" in sets:
        before = set(runlogs(env))
        if sh("reproflow ship --quiet && reproflow sail --seed 3 -- --out-dir out/s3", proj, env, log) != 0:
            return problems + ["ship/sail failed"]
        problems += replay_all(proj, {**env}, log) if [p for p in runlogs(env) if p not in before] else ["sail wrote no runlog"]
    return problems


def extra_statetoy(proj: Path, env: dict, log: Path, sets: set[str], gpu: str) -> list[str]:
    if "containers" not in sets:
        return []
    script = ("reproflow ship --quiet\n"
              "reproflow sail --node ingest -- --db data/notes.db --batch 3\n")
    if sh(script, proj, env, log) != 0:
        return ["ship/sail with a state mount failed"]
    return []


def extra_parmatoy(proj: Path, env: dict, log: Path, sets: set[str], gpu: str) -> list[str]:
    script = "reproflow export parma --spec-only > parma.out"
    if "containers" in sets:
        script = "reproflow ship --quiet && reproflow export parma > parma.out"
    if sh(script, proj, env, log) != 0 or "node {" not in (proj / "parma.out").read_text():
        return ["export parma failed"]
    return []


def extra_servedllm(proj: Path, env: dict, log: Path, sets: set[str], gpu: str) -> list[str]:
    script = """
reproflow serve .#llm > serve.log 2>&1 &
for _ in $(seq 900); do grep -q 'Service ready' serve.log && break; sleep 1; done
grep -q 'Service ready' serve.log
reproflow run .#answer -- --out out/a.json
reproflow run .#answer -- --out out/b.json
cmp out/a.json out/b.json
"""
    if sh(script, proj, env, log, timeout=5400) != 0:
        return ["serve and answer failed, or two answers differ"]
    return replay_all(proj, env, log)


OWN_RUN = {"servedllm"}
EXTRAS = {"toyclf": extra_toyclf, "statetoy": extra_statetoy, "parmatoy": extra_parmatoy,
          "servedllm": extra_servedllm}


@contextlib.contextmanager
def local_index():
    with socket.socket() as s:
        busy = s.connect_ex(("127.0.0.1", INDEX_PORT)) == 0
    if busy or not LOCAL_INDEX.exists():
        yield
        return
    p = subprocess.Popen([sys.executable, "-m", "http.server", str(INDEX_PORT), "--bind", "127.0.0.1"],
                         cwd=LOCAL_INDEX, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1)
    try:
        yield
    finally:
        p.terminate()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--set", default="core", choices=["core", "containers", "services", "gpu", "all"])
    ap.add_argument("--keep", action="store_true", help="keep the working copies of passed scenarios too")
    ap.add_argument("names", nargs="*")
    args = ap.parse_args()
    sets = {"core", "containers", "services", "gpu"} if args.set == "all" else {"core", args.set}
    names = args.names or [n for n, s in SCENARIOS.items() if s & sets and (args.set != "core" or "core" in s)]
    if args.set in ("containers", "services", "gpu") and not args.names:
        names = [n for n, s in SCENARIOS.items() if args.set in s]
    for tool in ("reproflow", "rfpy", "nix", "git"):
        if shutil.which(tool) is None:
            print(f"e2e: {tool} not on PATH", file=sys.stderr)
            return 2
    env = {**os.environ}
    # a fresh machine (CI) has no git identity; the set-up commits (synthetic identity, temp repos only)
    env.update({k: env.get(k) or val for k, val in (("GIT_AUTHOR_NAME", "reproflow-ci"), ("GIT_AUTHOR_EMAIL", "ci@example.com"),
                                                   ("GIT_COMMITTER_NAME", "reproflow-ci"), ("GIT_COMMITTER_EMAIL", "ci@example.com"))})
    # the plugin `reproflow compile` calls must be the rfpy on PATH (RF_PLUGINS would override it)
    env["RF_PLUGINS"] = shutil.which("rfpy")
    print(f"reproflow: {shutil.which('reproflow')}\nrfpy:      {env['RF_PLUGINS']}\n", flush=True)
    gpu = os.environ.get("GPU_DEVICE", "0")
    results = []
    with local_index():
        for name in names:
            t0 = time.time()
            ok, what = scenario(name, sets, env, gpu, args.keep)
            results.append(ok)
            print(f"{'PASS' if ok else 'FAIL'}  {name:12s} {time.time() - t0:6.0f}s  {what}", flush=True)
            log = Path(tempfile.gettempdir()) / f"e2e-{name}.log"
            if not ok and os.environ.get("CI") and log.exists():  # CI: the reason in the job output
                print("".join(log.read_text(errors="replace").splitlines(keepends=True)[-40:]), flush=True)
    print(f"\n{sum(results)}/{len(results)} scenarios passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
