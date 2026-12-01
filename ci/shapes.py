#!/usr/bin/env python3
"""Project shapes: reproflow on projects the way users structure them.

The examples (ci/e2e.py) are reproflow's own projects. Real projects differ in layout, CLI style,
Python version, dependency declarations and what the code does at run time. Each shape here is a
minimal project of one such kind, onboarded only with the documented commands (`rfpy init`,
`rfpy node add` with the interface flags, `reproflow compile`), then run and replayed; the replay's
outputs must be identical. A shape can also expect a documented refusal (`refuse`): then the
command must fail with that message, not with something obscure.

    ci/shapes.py [--keep] [NAMES...]

Needs `reproflow` and `rfpy` on PATH, Nix with flakes, uv, and network access to PyPI. The
shapes lock with uv first (the user's step), so uv needs each tested Python: a uv that can download
it, or the interpreter on PATH (e.g. `nix build nixpkgs#python314`).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

PYPROJECT = """\
[project]
name = "{name}"
version = "0.1.0"
requires-python = "{python}"
dependencies = [{deps}]
{extra}
"""
BUILD = """
[build-system]
requires = ["setuptools>=69"]
build-backend = "setuptools.build_meta"
"""

# a training-like computation: seeded, numpy, writes a model and metrics
TRAIN_NUMPY = """
import argparse, json
from pathlib import Path
import numpy as np


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--epochs", type=int, default=50)
    p.add_argument("--out-dir", type=Path, required=True)
    a = p.parse_args()
    rng = np.random.default_rng(a.seed)
    x = rng.normal(size=(200, 4)); y = (x @ np.array([1.0, -2.0, 0.5, 0.0]) > 0).astype(float)
    w = np.zeros(4)
    for _ in range(a.epochs):
        w -= 0.1 * x.T @ (1 / (1 + np.exp(-(x @ w))) - y) / len(y)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    np.save(a.out_dir / "model.npy", w)
    (a.out_dir / "metrics.json").write_text(json.dumps({"w0": float(w[0])}))


if __name__ == "__main__":
    main()
"""

NODE_TRAIN = ("rfpy node add train --run {run} --seed-arg seed --arg epochs:int=50 "
              "--writes model=--out-dir/model.npy --writes metrics=--out-dir/metrics.json")
RUN_TRAIN = "reproflow run .#train --seed 1 -- --out-dir out/a"


def shape(name, files, setup, run, python=">=3.11", deps='"numpy"', build=True, extra="", subdir=None,
          refuse=None, check=None):
    return dict(name=name, files=files, setup=setup, run=run, python=python, deps=deps, build=build,
                extra=extra, subdir=subdir, refuse=refuse, check=check)


SHAPES = [
    # layouts
    shape("src-layout", {"src/srcpkg/__init__.py": "", "src/srcpkg/train.py": TRAIN_NUMPY},
          [NODE_TRAIN.format(run="srcpkg.train:main")], [RUN_TRAIN]),
    shape("flat-layout", {"flatpkg/__init__.py": "", "flatpkg/train.py": TRAIN_NUMPY},
          [NODE_TRAIN.format(run="flatpkg.train:main")], [RUN_TRAIN]),
    shape("scripts-only", {"train.py": TRAIN_NUMPY},
          [NODE_TRAIN.format(run="train.py")], [RUN_TRAIN], build=False, extra="[tool.uv]\npackage = false\n"),
    shape("monorepo-subdir", {"src/subpkg/__init__.py": "", "src/subpkg/train.py": TRAIN_NUMPY},
          [NODE_TRAIN.format(run="subpkg.train:main")], [RUN_TRAIN], subdir="ml/project"),
    shape("path with spaces", {"src/spacepkg/__init__.py": "", "src/spacepkg/train.py": TRAIN_NUMPY},
          [NODE_TRAIN.format(run="spacepkg.train:main")], [RUN_TRAIN]),
    # Python versions
    shape("python-3.10", {"src/py310/__init__.py": "", "src/py310/train.py": TRAIN_NUMPY},
          [NODE_TRAIN.format(run="py310.train:main")], [RUN_TRAIN], python=">=3.10,<3.11"),
    shape("python-3.13", {"src/py313/__init__.py": "", "src/py313/train.py": TRAIN_NUMPY},
          [NODE_TRAIN.format(run="py313.train:main")], [RUN_TRAIN], python=">=3.13,<3.14"),
    shape("python-3.14", {"src/py314/__init__.py": "", "src/py314/train.py": TRAIN_NUMPY},
          [NODE_TRAIN.format(run="py314.train:main")], [RUN_TRAIN], python=">=3.14,<3.15"),
    # dependency declarations
    shape("dependency-groups", {"src/groups/__init__.py": "", "src/groups/train.py": TRAIN_NUMPY},
          [NODE_TRAIN.format(run="groups.train:main")], [RUN_TRAIN],
          extra='[dependency-groups]\ndev = ["pytest"]\n\n[project.optional-dependencies]\nplot = ["matplotlib"]\n'),
    shape("path-dependency",
          {"src/app/__init__.py": "", "src/app/train.py": TRAIN_NUMPY.replace("import numpy as np", "import numpy as np\nimport helper  # the local library"),
           "../helper/pyproject.toml": '[project]\nname = "helper"\nversion = "0.1.0"\n' + BUILD,
           "../helper/src/helper/__init__.py": "VALUE = 1\n"},
          [NODE_TRAIN.format(run="app.train:main")], [RUN_TRAIN],
          deps='"numpy", "helper"', extra='[tool.uv.sources]\nhelper = { path = "../helper" }\n', subdir="repo/app",
          refuse="local path outside the project"),
    # CLI styles
    shape("argparse-subcommands",
          {"src/subcmd/__init__.py": "", "src/subcmd/cli.py": textwrap.dedent('''
            import argparse, json
            from pathlib import Path
            def main():
                p = argparse.ArgumentParser(); sub = p.add_subparsers(dest="cmd", required=True)
                t = sub.add_parser("train"); t.add_argument("--out-dir", type=Path, required=True)
                a = p.parse_args(); a.out_dir.mkdir(parents=True, exist_ok=True)
                (a.out_dir / "metrics.json").write_text(json.dumps({"cmd": a.cmd}))
            ''')},
          ["rfpy node add train --run subcmd.cli:main --writes metrics=--out-dir/metrics.json"],
          ["reproflow run .#train -- train --out-dir out/a"],
          refuse="undeclared: train"),
    shape("argparse-subcommands-open",
          {"src/subcmd2/__init__.py": "", "src/subcmd2/cli.py": textwrap.dedent('''
            import argparse, json
            from pathlib import Path
            def main():
                p = argparse.ArgumentParser(); sub = p.add_subparsers(dest="cmd", required=True)
                t = sub.add_parser("train"); t.add_argument("--out-dir", type=Path, required=True)
                a = p.parse_args(); a.out_dir.mkdir(parents=True, exist_ok=True)
                (a.out_dir / "metrics.json").write_text(json.dumps({"cmd": a.cmd}))
            ''')},
          ["rfpy node add train --run subcmd2.cli:main --interface open --writes metrics=--out-dir/metrics.json"],
          ["reproflow run .#train -- train --out-dir out/a"]),
    shape("click-cli",
          {"src/clickapp/__init__.py": "", "src/clickapp/cli.py": textwrap.dedent('''
            import json
            from pathlib import Path
            import click
            @click.command()
            @click.option("--epochs", type=int, default=3)
            @click.option("--out-dir", type=click.Path(path_type=Path), required=True)
            def main(epochs, out_dir):
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / "metrics.json").write_text(json.dumps({"epochs": epochs}))
            ''')},
          ["rfpy node add train --run clickapp.cli:main --arg epochs:int=3 --writes metrics=--out-dir/metrics.json"],
          ["reproflow run .#train -- --epochs 5 --out-dir out/a"], deps='"click"'),
    # what the code does at run time
    shape("input-outside-project",
          {"src/outside/__init__.py": "", "src/outside/train.py": textwrap.dedent('''
            import argparse, hashlib
            from pathlib import Path
            def main():
                p = argparse.ArgumentParser(); p.add_argument("--data", type=Path); p.add_argument("--out-dir", type=Path)
                a = p.parse_args(); a.out_dir.mkdir(parents=True, exist_ok=True)
                (a.out_dir / "digest.txt").write_text(hashlib.sha256(a.data.read_bytes()).hexdigest())
            '''), "../shared/data.csv": "a,b\n1,2\n"},
          ["rfpy node add train --run outside.train:main --reads data=--data --writes digest=--out-dir/digest.txt"],
          ["reproflow run .#train -- --data ../shared/data.csv --out-dir out/a"], deps="", subdir="work/project"),
    shape("untracked-input",
          {"src/untracked/__init__.py": "", "src/untracked/train.py": textwrap.dedent('''
            import argparse, hashlib
            from pathlib import Path
            def main():
                p = argparse.ArgumentParser(); p.add_argument("--data", type=Path); p.add_argument("--out-dir", type=Path)
                a = p.parse_args(); a.out_dir.mkdir(parents=True, exist_ok=True)
                (a.out_dir / "digest.txt").write_text(hashlib.sha256(a.data.read_bytes()).hexdigest())
            ''')},
          ["rfpy node add train --run untracked.train:main --reads data=--data --writes digest=--out-dir/digest.txt",
           "mkdir -p data && printf 'x,y\\n3,4\\n' > data/local.csv   # created after the commit, never git-added"],
          ["reproflow run .#train -- --data data/local.csv --out-dir out/a"], deps=""),
    shape("env-config",
          {"src/envcfg/__init__.py": "", "src/envcfg/train.py": textwrap.dedent('''
            import json, os
            from pathlib import Path
            def main():
                out = Path(os.environ.get("OUT_DIR", "out/default")); out.mkdir(parents=True, exist_ok=True)
                (out / "cfg.json").write_text(json.dumps({"lr": float(os.environ.get("LEARNING_RATE", "0.1"))}))
            ''')},
          ["rfpy node add train --run envcfg.train:main --var LEARNING_RATE:float=0.1 --writes cfg=env:OUT_DIR/cfg.json"],
          ["reproflow run .#train --env LEARNING_RATE=0.05 --env OUT_DIR=out/a"], deps=""),
    shape("multiprocessing",
          {"src/mp/__init__.py": "", "src/mp/train.py": textwrap.dedent('''
            import argparse, json
            from multiprocessing import Pool
            from pathlib import Path
            def sq(x):
                return x * x
            def main():
                p = argparse.ArgumentParser(); p.add_argument("--out-dir", type=Path, required=True); a = p.parse_args()
                with Pool(4) as pool:
                    r = pool.map(sq, range(100))
                a.out_dir.mkdir(parents=True, exist_ok=True); (a.out_dir / "r.json").write_text(json.dumps(r))
            ''')},
          ["rfpy node add train --run mp.train:main --writes r=--out-dir/r.json"],
          ["reproflow run .#train -- --out-dir out/a"], deps=""),
    shape("home-and-cache",
          {"src/homecache/__init__.py": "", "src/homecache/train.py": textwrap.dedent('''
            import argparse, json, os
            from pathlib import Path
            def main():
                p = argparse.ArgumentParser(); p.add_argument("--out-dir", type=Path, required=True); a = p.parse_args()
                cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "homecache"
                cache.mkdir(parents=True, exist_ok=True); (cache / "seen").write_text("1")
                a.out_dir.mkdir(parents=True, exist_ok=True)
                (a.out_dir / "r.json").write_text(json.dumps({"home_set": bool(os.environ.get("HOME"))}))
            ''')},
          ["rfpy node add train --run homecache.train:main --writes r=--out-dir/r.json"],
          ["reproflow run .#train -- --out-dir out/a"], deps=""),
    shape("undeclared-download",
          {"src/download/__init__.py": "", "src/download/train.py": textwrap.dedent('''
            import argparse, hashlib, urllib.request
            from pathlib import Path
            def main():
                p = argparse.ArgumentParser(); p.add_argument("--out-dir", type=Path, required=True); a = p.parse_args()
                data = urllib.request.urlopen("https://pypi.org/simple/pip/", timeout=30).read()[:100]
                a.out_dir.mkdir(parents=True, exist_ok=True); (a.out_dir / "d.txt").write_text(str(len(data)))
            ''')},
          ["rfpy node add train --run download.train:main --writes d=--out-dir/d.txt"],
          ["reproflow run .#train -- --out-dir out/a"], deps="",
          check="undeclared network"),
    # everyday mistakes: they must give a clear message
    shape("untracked-source",
          {"src/untrsrc/__init__.py": "", "src/untrsrc/train.py": TRAIN_NUMPY.replace("import numpy as np", "import numpy as np\nfrom untrsrc import helper")},
          [NODE_TRAIN.format(run="untrsrc.train:main"),
           "printf 'X = 1\\n' > src/untrsrc/helper.py   # a new module, never git-added"],
          [RUN_TRAIN], refuse="git"),
    shape("stale-compile", {"src/stale/__init__.py": "", "src/stale/train.py": TRAIN_NUMPY},
          [NODE_TRAIN.format(run="stale.train:main"),
           "sed -i 's/dependencies = \\[\"numpy\"\\]/dependencies = [\"numpy\", \"click\"]/' pyproject.toml && uv lock -q"],
          [RUN_TRAIN], refuse="compile"),
]


def sh(cmd: str, cwd: Path, env: dict, log: Path, timeout=3600) -> subprocess.CompletedProcess:
    with log.open("a") as f:
        f.write(f"\n$ {cmd}\n")
    p = subprocess.run(["bash", "-c", "set -eo pipefail\n" + cmd], cwd=cwd, env=env, capture_output=True, text=True,
                       timeout=timeout)
    with log.open("a") as f:
        f.write(p.stdout + p.stderr)
    return p


def build(s: dict, root: Path) -> Path:
    repo = root / "repo-root"
    proj = repo / (s["subdir"] or s["name"])
    proj.mkdir(parents=True)
    name = s["name"].replace(" ", "-").replace(".", "")
    extra = s["extra"] + (BUILD if s["build"] else "")
    (proj / "pyproject.toml").write_text(PYPROJECT.format(name=name, python=s["python"], deps=s["deps"], extra=extra))
    for rel, content in s["files"].items():
        f = (proj / rel).resolve()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content.lstrip("\n"))
    return proj


def run_shape(s: dict, base_env: dict, keep: bool) -> tuple[bool, str]:
    root = Path(tempfile.mkdtemp(prefix="shape-"))
    root.chmod(0o755)
    log = root.parent / f"shape-{s['name'].replace(' ', '_')}.log"
    log.write_text("")
    env = {**base_env, "RF_RUNLOG_DIR": str(root / ".runlogs")}
    proj = build(s, root)
    repo = root / "repo-root"
    problems = []
    try:
        steps = ["uv lock -q", "rfpy init"] + s["setup"][:1]
        after_commit = s["setup"][1:]
        if sh(" && ".join(f"({c})" for c in steps), proj, env, log).returncode != 0:
            return False, f"setup failed (see {log})"
        git = "git init -q . && git add -A && git commit -qm init"
        if sh(git, repo, env, log).returncode != 0:
            return False, "git failed"
        p = sh("reproflow compile --commit", proj, env, log)
        if p.returncode != 0 and s["refuse"] and s["refuse"] in (p.stdout + p.stderr):
            return True, "refused as documented (compile)"
        if p.returncode != 0:
            return False, f"compile failed: {(p.stderr or p.stdout).strip().splitlines()[-1:]}"
        for c in after_commit:
            sh(c, proj, env, log)
        for c in s["run"]:
            p = sh(c, proj, env, log)
            if s["refuse"]:
                ok = p.returncode != 0 and s["refuse"] in (p.stdout + p.stderr)
                return ok, "refused as documented" if ok else f"expected a refusal with {s['refuse']!r}: rc={p.returncode}"
            if p.returncode != 0:
                return False, f"run failed: {(p.stderr or p.stdout).strip().splitlines()[-1:]} (see {log})"
            if s["check"] and s["check"] not in (p.stdout + p.stderr).lower():
                problems.append(f"no {s['check']!r} note in the run's output")
        for rl in sorted(Path(env["RF_RUNLOG_DIR"]).glob("*/*.runlog.json")):
            p = sh(f"reproflow run '{rl}' --outputs-to out/replay", proj, env, log)
            if p.returncode != 0:
                problems.append(f"replay failed: {(p.stderr or p.stdout).strip().splitlines()[-1:]}")
                continue
            new = max(Path(env["RF_RUNLOG_DIR"]).glob("*/*.runlog.json"), key=lambda q: q.stat().st_mtime)
            comparison = json.loads(new.read_text()).get("artifact_comparison") or {}
            if not comparison:
                problems.append("replay compared no outputs")
            problems += [f"{k}: {v}" for k, v in comparison.items() if not v.startswith("identical")]
            break
    except subprocess.TimeoutExpired:
        problems.append("timeout")
    finally:
        if not keep and not problems:
            shutil.rmtree(root, ignore_errors=True)
    return not problems, "; ".join(problems) or "ok"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("names", nargs="*")
    args = ap.parse_args()
    for tool in ("reproflow", "rfpy", "nix", "git", "uv"):
        if shutil.which(tool) is None:
            print(f"shapes: {tool} not on PATH", file=sys.stderr)
            return 2
    shapes = [s for s in SHAPES if not args.names or s["name"] in args.names]
    base = dict(os.environ)
    # a fresh machine (CI) has no git identity; the set-up commits (synthetic identity, temp repos only)
    base.update({k: base.get(k) or val for k, val in (("GIT_AUTHOR_NAME", "reproflow-ci"), ("GIT_AUTHOR_EMAIL", "ci@example.com"),
                                                   ("GIT_COMMITTER_NAME", "reproflow-ci"), ("GIT_COMMITTER_EMAIL", "ci@example.com"))})
    # the plugin `reproflow compile` calls must be the rfpy on PATH (RF_PLUGINS would override it)
    base["RF_PLUGINS"] = shutil.which("rfpy")
    print(f"reproflow: {shutil.which('reproflow')}\nrfpy:      {base['RF_PLUGINS']}\n", flush=True)
    results = []
    for s in shapes:
        t0 = time.time()
        ok, what = run_shape(s, base, args.keep)
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'}  {s['name']:26s} {time.time() - t0:5.0f}s  {what}", flush=True)
        log = Path(tempfile.gettempdir()) / f"shape-{s['name'].replace(' ', '_')}.log"
        if not ok and os.environ.get("CI") and log.exists():  # CI: the reason in the job output
            print("".join(log.read_text(errors="replace").splitlines(keepends=True)[-40:]), flush=True)
    print(f"\n{sum(results)}/{len(results)} shapes passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
