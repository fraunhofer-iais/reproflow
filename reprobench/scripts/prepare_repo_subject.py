"""Set up an existing repository as a reproflow subject, from subjects/repos/repos.json.

    prepare_repo_subject.py NAME

1. clone the repository into subjects/repos/NAME at the pinned commit (its own git repo;
   upstream code is not committed anywhere and stays unmodified)
2. copy the overlay (subjects/repos/overlays/NAME: the files reproflow needs, e.g.
   pyproject.toml with [tool.reproflow] and uv.lock) and `git add` them in the clone
   (flakes only see tracked files)
3. run the repository's own data preparation (with uv, outside the node)

Then: `reproflow check && reproflow compile` in the clone (RF_PLUGINS -> rf-py).
Needs git and uv; the local rf-py-sdk index (./dev.sh --start-local-pypi) for locking.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1] / "subjects" / "repos"


def run(cmd: list[str], cwd: Path) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=cwd, check=True)


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    name = sys.argv[1]
    entry = json.loads((HERE / "repos.json").read_text())[name]
    clone = HERE / name
    if not clone.exists():
        if entry.get("sparse"):  # large repositories: only the example's directory, at exactly the commit
            clone.mkdir()
            run(["git", "init", "-q"], clone)
            run(["git", "remote", "add", "origin", entry["url"]], clone)
            run(["git", "sparse-checkout", "set", *entry["sparse"]], clone)
            run(["git", "fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", entry["commit"]], clone)
            run(["git", "checkout", "-q", "FETCH_HEAD"], clone)
        else:
            run(["git", "clone", "-q", entry["url"], name], HERE)
    if not entry.get("sparse"):
        run(["git", "checkout", "-q", entry["commit"]], clone)
    for f in entry["overlay"]:
        shutil.copy2(HERE / "overlays" / name / f, clone / f)
    # some repositories ignore lock files (.gitignore); flakes only see tracked files
    run(["git", "add", *[f for f in entry["overlay"] if f not in entry.get("force_add", [])]], clone)
    if entry.get("force_add"):
        run(["git", "add", "-f", *entry["force_add"]], clone)
    project = clone / entry.get("project", ".")
    for cmd in entry.get("prepare", []):
        with_ = [a for pkg in entry.get("prepare_with", []) for a in ("--with", pkg)]
        run(["uv", "run", "-q", "--no-project", *with_, *cmd], project)
    print(f"ready: cd {project} && reproflow check && reproflow compile")
    return 0


if __name__ == "__main__":
    sys.exit(main())
