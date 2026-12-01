"""Locks besides uv.lock: Poetry (poetry.lock) and pylock.toml / requirements files."""
from __future__ import annotations

import re
import shutil
import subprocess
import tomllib
from pathlib import Path

from .common import LOCK_COMMANDS, _python_minor, normalize_name

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .project import Project


POETRY_SOURCES = {"legacy", "git", "directory"}  # besides PyPI; what the flake's Poetry adapter can fetch


def poetry_declared(pyproject: dict) -> set[str]:
    """Names of every dependency pyproject.toml declares (main, extras, groups),
    in Poetry 1 ([tool.poetry]) or Poetry 2 ([project]) form."""
    poetry = pyproject.get("tool", {}).get("poetry", {})
    proj = pyproject.get("project", {})
    strings = list(proj.get("dependencies", []))
    for reqs in list(proj.get("optional-dependencies", {}).values()) + list(pyproject.get("dependency-groups", {}).values()):
        strings += [r for r in reqs if isinstance(r, str)]
    names = {normalize_name(m.group(1)) for s in strings if (m := re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", s))}
    tables = [poetry.get("dependencies", {}), poetry.get("dev-dependencies", {})]
    tables += [g.get("dependencies", {}) for g in poetry.get("group", {}).values()]
    names |= {normalize_name(n) for t in tables for n in t if n != "python"}
    return names


def check_poetry_lock(project: Project, origin: str, add) -> None:
    """What the flake's Poetry adapter would refuse, found without Nix."""
    add("INFO", "dependencies", f"poetry ({origin}): the flake reads poetry.lock through the Poetry adapter; nothing is resolved")
    lock = project.path / "poetry.lock"
    if not lock.exists():
        add("ERROR", "poetry.lock", "missing - run `poetry lock`")
        return
    packages = tomllib.loads(lock.read_text()).get("package", [])
    names = [normalize_name(p["name"]) for p in packages]
    multi = sorted({n for n in names if names.count(n) > 1})
    if multi:
        add("ERROR", "poetry.lock", f"locks {', '.join(multi)} in more than one version; the Poetry adapter doesn't support that yet")
    for p in packages:
        kind = (p.get("source") or {}).get("type")
        if kind is not None and kind not in POETRY_SOURCES:
            add("ERROR", "poetry.lock", f"{p['name']}: '{kind}' sources are not supported by the Poetry adapter yet")
    own = normalize_name(project.metadata("name")[0] or "")
    unlocked = sorted(poetry_declared(project.pyproject) - set(names) - {own})
    if unlocked:
        add("ERROR", "poetry.lock", f"out of date: pyproject.toml declares {', '.join(unlocked)}, which it doesn't lock - run `poetry lock`")
    elif not shutil.which("poetry"):
        add("WARN", "poetry.lock", "poetry not found: only checked that every declared dependency is locked")
    else:
        res = subprocess.run(["poetry", "check", "--lock"], cwd=project.path, capture_output=True, text=True, timeout=120)
        if res.returncode == 0:
            add("OK", "poetry.lock", "up to date with pyproject.toml (poetry check --lock)")
        else:
            add("ERROR", "poetry.lock", f"out of date with pyproject.toml - run `poetry lock` ({(res.stdout + res.stderr).strip().splitlines()[-1:]})")


class Requirement:
    """One requirement line of a requirements file, as far as check needs it."""

    def __init__(self, text: str, where: str):
        self.text, self.where = text, where
        m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", text)
        self.name = normalize_name(m.group(1)) if m else None
        spec = text.split(";", 1)[0]
        self.has_marker = ";" in text
        pin = re.fullmatch(r"\s*[A-Za-z0-9][A-Za-z0-9._-]*(\[[^\]]*\])?\s*===?\s*([^\s,;]+)\s*", spec)
        self.pin = pin.group(2) if pin and "*" not in pin.group(2) else None
        rev = re.search(r"@\s*git\+\S+@([0-9A-Za-z._/-]+)", spec)
        self.git_rev = rev.group(1) if rev else None


def read_requirements(path: Path, seen: set | None = None) -> list[Requirement]:
    """Requirement lines of a pip requirements file and the files it includes
    (-r); options (-c, --index-url, --hash, -e, ...) are skipped."""
    seen = seen if seen is not None else set()
    if not path.exists() or path.resolve() in seen:
        return []
    seen.add(path.resolve())
    reqs: list[Requirement] = []
    text = re.sub(r"\\\n", " ", path.read_text())
    for n, raw in enumerate(text.splitlines(), 1):
        line = re.sub(r"(^|\s)#.*", "", raw).strip()
        line = re.sub(r"\s--hash[= ]\S+", "", line).strip()
        if not line:
            continue
        inc = re.match(r"(-r|--requirement)[= ]?\s*(\S+)", line)
        if inc:
            reqs += read_requirements(path.parent / inc.group(2), seen)
        elif not line.startswith("-"):
            reqs.append(Requirement(line, f"{path.name}:{n}"))
    return reqs


def check_pylock(project: Project, origin: str, add) -> None:
    """What the flake's pylock adapter would refuse, and a stale lock, found without Nix."""
    add("INFO", "dependencies", f"pylock ({origin}): the flake reads pylock.toml through the pylock adapter; nothing is resolved")
    lock = project.path / "pylock.toml"
    python = _python_minor(project.tool.get("python", ""))
    if not lock.exists():
        add("ERROR", "pylock.toml", f"missing - run `{LOCK_COMMANDS['pylock']}`"
            + (f" with Python {python}" if python else " with the Python the node uses"))
        return
    data = tomllib.loads(lock.read_text())
    packages = data.get("packages", [])
    if data.get("lock-version") != "1.0":
        add("ERROR", "pylock.toml", f"lock-version {data.get('lock-version')!r}, expected '1.0'")
    names = [normalize_name(p["name"]) for p in packages]
    multi = sorted({n for n in names if names.count(n) > 1})
    if multi:
        add("ERROR", "pylock.toml", f"locks {', '.join(multi)} in more than one version; the pylock adapter doesn't support that yet")
    own = normalize_name(project.metadata("name")[0] or "")
    if own in names:
        add("ERROR", "pylock.toml", f"contains the project itself ({own}); lock its dependencies only (no `-e .`)")
    for p in packages:
        what = []
        if any(k in (p.get("marker") or "") for k in ("extras", "dependency_groups")):
            what.append("selected by extras/dependency groups")
        if "archive" in p:
            what.append("an archive source")
        if "vcs" in p and p["vcs"].get("type") != "git":
            what.append(f"a {p['vcs'].get('type')} repository")
        files = p.get("wheels", []) + ([p["sdist"]] if "sdist" in p else [])
        if any("path" in f for f in files):
            what.append("a local file")
        if any("sha256" not in (f.get("hashes") or {}) for f in files):
            what.append("a file without a sha256 hash")
        if what:
            add("ERROR", "pylock.toml", f"{p['name']}: {', '.join(what)} - not supported by the pylock adapter yet")
    # A pylock doesn't record what it was locked from; compare with requirements.txt.
    reqs = read_requirements(project.path / "requirements.txt")
    if not reqs:
        add("INFO", "pylock.toml", "no requirements.txt to compare with")
        return
    locked = {normalize_name(p["name"]): p for p in packages}
    stale = []
    for r in reqs:
        p = locked.get(r.name or "")
        if p is None:
            if not r.has_marker and r.name:  # with a marker it may not apply where the lock was made
                stale.append(f"{r.name} ({r.where}) is not locked")
        elif r.pin and p.get("version") != r.pin:
            stale.append(f"{r.name}=={r.pin} ({r.where}) is locked as {p.get('version')}")
        elif r.git_rev and not str(p.get("vcs", {}).get("commit-id", "")).startswith(r.git_rev) \
                and p.get("vcs", {}).get("requested-revision") != r.git_rev:
            stale.append(f"{r.name}@{r.git_rev} ({r.where}) is locked at another revision")
    if stale:
        add("ERROR", "pylock.toml", f"out of date with requirements.txt: {'; '.join(stale)} - run `{LOCK_COMMANDS['pylock']}`")
    else:
        add("OK", "pylock.toml", f"locks every requirement of requirements.txt ({len(reqs)}; pins match)")
