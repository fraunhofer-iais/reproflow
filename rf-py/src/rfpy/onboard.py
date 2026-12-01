"""Onboarding a requirements.txt project to uv: `rfpy init` turns the requirements into
[project].dependencies and a uv.lock (`uv add -r`), so the project gets the native uv path.
requirements.txt itself stays as it is (it may belong to upstream).

On a host with GPUs that newer CUDA libraries dropped (e.g. V100, sm70), it also writes what
keeps the lock on releases that still have kernels for them: PyTorch from the CUDA 12.6 index
and uv constraints from rfpy.gpu.ARCH_LIMITS. The Python version is the first of 3.12, 3.11,
3.10, 3.13 that the requirements resolve for (old stacks often stop at 3.10 or 3.11).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import gpu
from .common import normalize_name, project_name_from
from .lockfiles import read_requirements

PYTHON_ORDER = ["3.12", "3.11", "3.10", "3.13"]
GPU_LIBRARIES = {"torch", "tensorflow", "jax", "cupy-cuda12x", "torchvision"}


def plan(path: Path, pyproject_text: str | None) -> dict:
    """What the conversion would do, without doing it."""
    reqs = read_requirements(path / "requirements.txt")
    name = project_name_from(path)
    keep, skipped, notes, cuda_lines = [], [], [], set()
    for r in reqs:
        if not r.name or r.name == name:
            skipped.append(f"{r.where}: {r.text} (not a package requirement)")
            continue
        text = r.text
        local = re.search(r"\+(cu\d+)", text) if r.name in gpu.TORCH_PACKAGES else None
        if local:
            cuda_lines.add(local.group(1))
            text = text.replace(local.group(0), "")
            notes.append(f"{r.where}: {r.text} -> {text} from the PyTorch {local.group(1)} index (uv takes local "
                         "versions from the index, not the requirement)")
        keep.append(text)
    names = {normalize_name(re.match(r"[A-Za-z0-9._-]+", t).group(0)) for t in keep}
    gpus = gpu.host_gpus()
    cc = min((g["cc"] for g in gpus), default=None)
    legacy = cc is not None and cc < 7.5
    # the CUDA line the requirements name (e.g. torch==2.0.0+cu118); on GPUs CUDA 13 dropped,
    # never a CUDA 13 line. Without a named line the lock decides (review_lock).
    torch = names & set(gpu.TORCH_PACKAGES)
    index = None
    if torch and len(cuda_lines) == 1:
        line = next(iter(cuda_lines))
        index = (f"pytorch-{line}", f"https://download.pytorch.org/whl/{line}")
        notes.append(f"index {line}: the CUDA line requirements.txt names")
        if legacy and int(line[2:4]) >= 13:
            notes.append(f"PyTorch {line} builds have no kernels for {gpu.describe(gpus)}: using CUDA 12.6 instead")
            index = gpu.TORCH_LEGACY_INDEX
    constraints = [gpu.ARCH_CONSTRAINTS[r"xgboost"]] if legacy and "xgboost" in names else []
    has_uv_tables = bool(pyproject_text and re.search(r"^\[+tool\.uv[.\]]", pyproject_text, re.M))
    if has_uv_tables and (index or constraints):
        notes.append("pyproject.toml already has [tool.uv] tables: GPU index and constraints are not written; add them by hand")
        index, constraints = None, []
    return {"requirements": keep, "skipped": skipped, "notes": notes, "name": name, "gpus": gpus,
            "torch_index": index, "torch_packages": sorted(names & set(gpu.TORCH_PACKAGES)), "constraints": constraints,
            "has_project": bool(pyproject_text and re.search(r"^\[project\]", pyproject_text, re.M))}


def _pyproject(p: dict, existing: str | None, python: str) -> str:
    minor = int(python.split(".")[1])
    head = ""
    if not p["has_project"]:
        head = (f'[project]\nname = "{p["name"]}"    # the project (and image) name; from the directory name\n'
                f'version = "0.1.0"\nrequires-python = ">={python},<3.{minor + 1}"    # rfpy init: the first of '
                f'{", ".join(PYTHON_ORDER)} the requirements resolve for\n')
    tail = ""
    if p["constraints"] or p["torch_index"]:
        why = f"this host's GPUs: {gpu.describe(p['gpus'])}" if p["gpus"] else "PyTorch CUDA builds"
        tail += f"\n# rfpy init, from requirements.txt ({why})\n"
    if p["constraints"]:
        tail += ("[tool.uv]\n# releases that still have kernels for these GPUs (rfpy.gpu.ARCH_LIMITS)\n"
                 "constraint-dependencies = [" + ", ".join(f'"{c}"' for c in p["constraints"]) + "]\n")
    if p["torch_index"]:
        idx, url = p["torch_index"]
        why_index = p.get("index_why") or (
            "CUDA 12.6 builds: the last CUDA line with kernels for these GPUs" if idx == gpu.TORCH_LEGACY_INDEX[0]
            else f"the CUDA line requirements.txt names ({idx.split('-')[-1]})")
        tail += (f"\n[tool.uv.sources]\n# {why_index}\n"
                 + "".join(f'{t} = {{ index = "{idx}" }}\n' for t in p["torch_packages"])
                 + f'\n[[tool.uv.index]]\nname = "{idx}"\nurl = "{url}"\nexplicit = true\n')
    body = (existing or "").rstrip("\n")
    return head + ("\n" + body + "\n" if body else "") + tail


def _locked(lock: Path) -> dict[str, str]:
    return dict(re.findall(r'^\[\[package\]\]\nname = "([^"]+)"\nversion = "([^"]+)"', lock.read_text(), re.M))


def review_lock(p: dict, locked: dict[str, str]) -> str | None:
    """Change the plan if the lock can't run on this host's GPUs; returns why (None: lock is fine).
      * GPU libraries without kernels for the GPUs (rfpy.gpu.ARCH_LIMITS): constraints, and
        PyTorch from the CUDA 12.6 index
      * torch without any CUDA runtime: a CPU build, or uv read the metadata of another platform's
        wheel (torch 2.0's aarch64 wheel lists no CUDA libraries): PyTorch's CUDA index for it"""
    cuda_libs = [n for n in locked if re.match(r"nvidia-(cuda-runtime|cudnn|cublas)", n)]
    if not p["gpus"] or "torch" not in locked and not cuda_libs:
        return None
    cc = min(g["cc"] for g in p["gpus"])
    conflicts = gpu.lock_conflicts(locked, cc)
    if conflicts:
        new = sorted({fix for *_, fix in conflicts if fix} - set(p["constraints"]))
        p["constraints"] += new
        if p["torch_packages"] and p["torch_index"] != gpu.TORCH_LEGACY_INDEX:
            p["torch_index"] = gpu.TORCH_LEGACY_INDEX
        elif not new:
            return None  # nothing left to change; check reports it
        p["index_why"] = "CUDA 12.6 builds: the last CUDA line with kernels for these GPUs"
        return "; ".join(sorted({f"{n} {v}: {why}" for n, v, why, _ in conflicts}))
    torch = locked.get("torch")
    if torch and "+cu" not in torch and not cuda_libs and not p["torch_index"]:
        major, minor = (int(x) for x in re.findall(r"\d+", torch)[:2])
        line = "cu118" if (major, minor) < (2, 5) else "cu126"  # both still have Volta kernels
        p["torch_index"] = (f"pytorch-{line}", f"https://download.pytorch.org/whl/{line}")
        p["index_why"] = (f"torch {torch} from PyPI was locked without CUDA libraries; {line} builds bundle them "
                          "(and have Volta kernels)")
        return f"torch {torch} was locked without CUDA libraries (CPU build, or another platform's metadata)"
    return None


def _uv(cmd: list[str], path: Path) -> subprocess.CompletedProcess:
    """uv, with a timeout for large wheels (PyTorch's index serves GBs) and one retry on network errors."""
    env = {**os.environ, "UV_HTTP_TIMEOUT": os.environ.get("UV_HTTP_TIMEOUT", "300")}
    res = subprocess.run(cmd, cwd=path, capture_output=True, text=True, env=env)
    if res.returncode != 0 and re.search(r"timed out|Connection reset|error sending request|dns error", res.stderr):
        res = subprocess.run(cmd, cwd=path, capture_output=True, text=True, env=env)
    return res


def _why(stderr: str) -> str:
    """The reason in uv's resolver output (the 'Because ...' chain), shortened."""
    lines = [line.strip(" ╰─▶×") for line in stderr.splitlines()]
    reason = [line for line in lines if line.startswith(("Because", "And because", "No solution"))]
    text = " ".join(reason[1:3] or reason[:1] or [line for line in lines if line][-1:] or ["?"])
    return text[:300] + ("..." if len(text) > 300 else "")


def convert(path: Path, dry_run: bool) -> tuple[bool, list[str]]:
    """requirements.txt -> [project].dependencies + uv.lock. (ok, lines to print)."""
    pyproject = path / "pyproject.toml"
    existing = pyproject.read_text() if pyproject.exists() else None
    p = plan(path, existing)
    out = [f"requirements.txt -> pyproject.toml [project].dependencies + uv.lock ({len(p['requirements'])} requirements; "
           "requirements.txt stays as it is; `rfpy init --keep-requirements` locks it with pip instead)"]
    out += [f"  skipped {s}" for s in p["skipped"]] + [f"  note: {n}" for n in p["notes"]]
    if p["gpus"]:
        out.append(f"  GPUs: {gpu.describe(p['gpus'])}"
                   + (f"; constraints {p['constraints']}" if p["constraints"] else "")
                   + (f"; {', '.join(p['torch_packages'])} from {p['torch_index'][1]}" if p["torch_index"] else ""))
    if dry_run:
        return True, out + ["  (dry run: uv not run)"]
    if not shutil.which("uv"):
        return False, out + ["  uv not found: install uv, or keep requirements.txt (`rfpy init --keep-requirements`)"]
    lock = path / "uv.lock"
    lock_existed = lock.exists()
    with tempfile.TemporaryDirectory() as tmp:
        reqs = Path(tmp) / "requirements.txt"
        reqs.write_text("\n".join(p["requirements"]) + "\n")
        pythons = PYTHON_ORDER if not p["has_project"] else [None]
        for python in pythons:
            pyproject.write_text(_pyproject(p, existing, python or "3.12"))
            cmd = ["uv", "add", "-r", str(reqs), "--no-sync"] + (["--python", python] if python else [])
            res = _uv(cmd, path)
            for _ in range(2):  # the lock decides what the GPUs need; at most two corrections
                if res.returncode != 0:
                    break
                why = review_lock(p, _locked(lock))
                if not why:
                    break
                fixes = ([f"constraints {p['constraints']}"] if p["constraints"] else []) + (
                    [f"{', '.join(p['torch_packages'])} from {p['torch_index'][1]}"] if p["torch_index"] else [])
                out.append(f"  lock does not fit the GPUs ({why}): {'; '.join(fixes)}; resolving again")
                pyproject.write_text(_pyproject(p, existing, python or "3.12"))
                res = _uv(cmd, path)
            if res.returncode == 0:
                out.append(f"  resolved{f' for Python {python}' if python else ''}: pyproject.toml and uv.lock written")
                return True, out
            out.append(f"  Python {python or '(requires-python)'}: does not resolve: {_why(res.stderr)}")
        # nothing resolved: leave the project as it was
        if existing is None:
            pyproject.unlink()
        else:
            pyproject.write_text(existing)
        if lock.exists() and not lock_existed:
            lock.unlink()
    return False, out + ["  no Python version resolves the requirements: pin the conflicting ones in requirements.txt, "
                         "or keep them with pip (`rfpy init --keep-requirements`)"]
