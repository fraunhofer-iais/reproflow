"""`rfpy vary`: apply a change set to a copy of a project, then relock it (plugin verb).

`reproflow variant` copies a compiled project and calls this; experiments (reprobench) vary
projects that way without knowing their language. The change set is rf-py's vocabulary:

    {"dependencies": {"torch": "2.4.1", "numpy": "<2"},          # pins (== or a specifier)
     "workspace": {"requires_python": ">=3.10,<3.11",             # [project].requires-python
                   "reproflow_python": "python310",               # [tool.reproflow].python
                   "reproflow_nixpkgs": "nixos-24.05"}}           # [tool.reproflow].nixpkgs

Edits are textual (comments and layout stay); the lock is then re-resolved with the project's
lock manager.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .common import normalize_name
from .onboard import _uv, _why

KNOWN_KEYS = {"dependencies", "workspace"}
WORKSPACE_KEYS = {
    "requires_python": ("requires-python", "[project].requires-python"),
    "reproflow_python": ("python", "[tool.reproflow].python"),
    "reproflow_nixpkgs": ("nixpkgs", "[tool.reproflow].nixpkgs"),
}


class VaryError(RuntimeError):
    pass


def _dependency_name(requirement: str) -> str:
    return normalize_name(re.split(r"[<>=!~;\s\[]", requirement, maxsplit=1)[0].strip())


def _pin(name: str, version: str) -> str:
    """name==version, or name + a specifier given as is ("<2", ">=2.4,<2.6", "~=1.5")."""
    return f"{name}{version}" if re.match(r"\s*[<>=!~]", version) else f"{name}=={version}"


def set_dependencies(text: str, pins: dict[str, str]) -> str:
    """Replace or add pins in [project].dependencies."""
    if not pins:
        return text
    match = re.search(r"(?ms)^dependencies\s*=\s*\[(.*?)\]", text)
    if not match:
        raise VaryError("pyproject.toml has no [project].dependencies list")
    entries = re.findall(r'"([^"]+)"', match.group(1))
    wanted = {normalize_name(k): str(v) for k, v in pins.items()}
    out, seen = [], set()
    for req in entries:
        name = _dependency_name(req)
        if name in wanted:
            out.append(_pin(name, wanted[name]))
            seen.add(name)
        else:
            out.append(req)
    out += [_pin(n, v) for n, v in wanted.items() if n not in seen]
    block = "dependencies = [\n" + ",\n".join(f'    "{r}"' for r in out) + "\n]"
    return text.replace(match.group(0), block, 1)


def set_workspace(text: str, settings: dict[str, str]) -> str:
    """Set requires-python and [tool.reproflow] python/nixpkgs, keeping trailing comments."""
    for key, value in settings.items():
        if key not in WORKSPACE_KEYS:
            raise VaryError(f"unknown workspace setting {key!r} (known: {', '.join(sorted(WORKSPACE_KEYS))})")
        toml_key, where = WORKSPACE_KEYS[key]
        pattern = re.compile(r'(?m)^(' + re.escape(toml_key) + r'\s*=\s*)"[^"]*"')
        if not pattern.search(text):
            raise VaryError(f"pyproject.toml has no {where} to set")
        text = pattern.sub(lambda m: f'{m.group(1)}"{value}"', text, count=1)
    return text


def vary(path: Path, change: dict) -> list[str]:
    """Apply `change` to the project at `path` and relock. Returns lines to print."""
    unknown = set(change) - KNOWN_KEYS
    if unknown:
        raise VaryError(f"unknown change keys {sorted(unknown)} (rf-py understands: {sorted(KNOWN_KEYS)})")
    pyproject = path / "pyproject.toml"
    text = pyproject.read_text(encoding="utf-8")
    text = set_dependencies(text, change.get("dependencies") or {})
    text = set_workspace(text, change.get("workspace") or {})
    pyproject.write_text(text, encoding="utf-8")
    out = [f"pyproject.toml: {json.dumps(change, sort_keys=True)}"]
    if (path / "uv.lock").exists():
        res = _uv(["uv", "lock"], path)
        if res.returncode != 0:
            raise VaryError(f"uv lock failed for the changed pins: {_why(res.stderr)}")
        out.append("uv.lock: relocked")
    else:
        raise VaryError("variants need a uv-locked project (uv.lock); other lock managers can't be relocked here yet")
    return out
