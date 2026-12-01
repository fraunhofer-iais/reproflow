"""Addons: rf-py-sdk as a dependency of the project (`rfpy addon add reproflow`, the
canonical way: `import reproflow as rf`), or its modules copied into the project
(`--copy`), for projects that want explicit glue code in their own tree."""
from __future__ import annotations

import difflib
import json
import re
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .common import BUILTIN_ADDONS, DECORATORS_ADDON, RUNTIME_ADDON, SDK_MODULE, SDK_PACKAGE, _toml_value, addon_source, builtin_addon_version, sha256_file
from .check import check_addons
from . import profiles

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .project import Project


SDK_ADDON = "reproflow"       # `rfpy addon add reproflow`: rf-py-sdk as a dependency
SDK_INDEX_NAME = "reproflow"  # its [[tool.uv.index]] in the project
# Where rf-py-sdk is locked from until it is published: the repository's local
# index (`./dev.sh --update-local-pypi && ./dev.sh --start-local-pypi`).
DEFAULT_SDK_INDEX = "http://127.0.0.1:8025/"


def sdk_index() -> str:
    return os.environ.get("RFPY_SDK_INDEX", DEFAULT_SDK_INDEX)


def _add_dependency(text: str, requirement: str) -> str:
    """Append a requirement to [project].dependencies (created if missing)."""
    project = re.search(r"(?ms)^\[project\]\s*\n(.*?)(?=^\[|\Z)", text)
    if not project:
        raise SystemExit("rfpy: pyproject.toml has no [project] table")
    body_start = project.start(1)
    deps = re.compile(r"(?ms)^dependencies\s*=\s*\[(.*?)\]").search(text, body_start, project.end(1))
    if not deps:
        return text[:body_start] + f'dependencies = ["{requirement}"]\n' + text[body_start:]
    inner = deps.group(1)
    if not inner.strip():
        new = f'"{requirement}"'
    elif inner.rstrip(" ").endswith("\n"):  # one requirement per line
        indent = re.search(r"\n([ \t]*)\S", inner)
        sep = "" if inner.rstrip().endswith(",") else ","
        new = inner.rstrip() + sep + "\n" + (indent.group(1) if indent else "    ") + f'"{requirement}",\n'
    else:
        new = inner.rstrip().rstrip(",") + f', "{requirement}"'
    return text[:deps.start(1)] + new + text[deps.end(1):]


def _add_uv_source(text: str, package: str, index_name: str, index_url: str) -> str:
    """[[tool.uv.index]] for the index (explicit: only for packages that name it)
    and [tool.uv.sources] package = { index = ... }."""
    if not re.search(r'(?m)^\[\[tool\.uv\.index\]\]\s*\nname\s*=\s*"' + re.escape(index_name) + '"', text):
        text = text.rstrip("\n") + f'\n\n[[tool.uv.index]]\nname = "{index_name}"\nurl = "{index_url}"\nexplicit = true\n'
    line = f'{package} = {{ index = "{index_name}" }}\n'
    if re.search(r"(?m)^" + re.escape(package) + r"\s*=", text):
        return text
    m = re.search(r"(?m)^\[tool\.uv\.sources\]\s*\n", text)
    if m:
        return text[:m.end()] + line + text[m.end():]
    return text.rstrip("\n") + "\n\n[tool.uv.sources]\n" + line


def sdk_add(project: Project, name: str) -> int:
    """rf-py-sdk as a dependency: pyproject.toml + uv lock."""
    if name != SDK_ADDON:
        print(f"note: {name} comes with {SDK_PACKAGE}; adding the dependency "
              f"(`rfpy addon add {name} --copy` for a project-owned copy instead)", file=sys.stderr)
    if project.sdk_version():
        print(f"{SDK_PACKAGE} {project.sdk_version()} is already in {project.lock_file}")
        return 0
    manager = project.dependency_manager()[0]
    if manager != "uv":
        print(f"rfpy addon add {SDK_ADDON} edits uv projects; add {SDK_PACKAGE} with {manager} "
              f"(index {sdk_index()}), or use `rfpy addon add reproflow/runtime --copy`", file=sys.stderr)
        return 2
    from .authoring import write_pyproject
    text = project.pyproject_path.read_text()
    new = _add_uv_source(_add_dependency(text, SDK_PACKAGE), SDK_PACKAGE, SDK_INDEX_NAME, sdk_index())
    write_pyproject(project.pyproject_path, new)
    print(f"updated   pyproject.toml: {SDK_PACKAGE} in [project].dependencies, "
          f"from the index {SDK_INDEX_NAME!r} ({sdk_index()})")
    uv = shutil.which("uv")
    if uv is None:
        print("next: uv lock", file=sys.stderr)
        return 1
    r = subprocess.run([uv, "lock"], cwd=project.path, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr.strip(), file=sys.stderr)
        print(f"uv lock failed; is the index up? (`./dev.sh --start-local-pypi` in the reproflow repository "
              f"serves {DEFAULT_SDK_INDEX}; RFPY_SDK_INDEX sets another)", file=sys.stderr)
        return 1
    print(f"updated   {project.lock_file}")
    print("next: in your code")
    print(f"    import {SDK_MODULE} as rf")
    print('    @rf.node(profile="strong", seed=rf.arg("--seed"))   # optional: nodes declared in code')
    print("    def main():")
    print("        args = parser.parse_args()")
    print("        rf.apply_profile()                              # seeds + determinism of the node's profile")
    print("then: reproflow check && reproflow compile")
    return 0


def register_addon(pyproject: Path, name: str, table: dict) -> str:
    """Write [tool.reproflow.addons."<name>"] into pyproject.toml; returns the block."""
    header = f'[tool.reproflow.addons."{name}"]'
    block = header + "\n" + "".join(f"{k} = {_toml_value(v)}\n" for k, v in table.items())
    text = pyproject.read_text()
    pattern = re.compile(r"^" + re.escape(header) + r"\n(?:(?!\[).*\n?)*", re.M)
    if pattern.search(text):
        text = pattern.sub(lambda _: block + "\n", text, count=1).rstrip("\n") + "\n"
    else:
        text = text.rstrip("\n") + "\n\n" + block
    pyproject.write_text(text)
    return block


def add_to_source_include(pyproject: Path, rel: str) -> None:
    """Append a path to the include list of [tool.reproflow.source]."""
    text = pyproject.read_text()
    section = re.search(r"^\[tool\.reproflow\.source\]\n(?:(?!\[).*\n?)*", text, re.M)
    include = re.search(r"^include\s*=\s*\[(.*?)\]", section.group(0), re.M | re.S) if section else None
    if include is None:
        raise SystemExit("rf-py: could not find [tool.reproflow.source].include to extend")
    items = include.group(1).rstrip().rstrip(",")
    new_section = section.group(0).replace(include.group(0), f"include = [{items}, {json.dumps(rel)}]", 1)
    pyproject.write_text(text.replace(section.group(0), new_section, 1))


def addon_add(project: Project, name: str, package: str | None) -> int:
    if name not in BUILTIN_ADDONS:
        print(f"unknown addon {name!r}; available: {', '.join(BUILTIN_ADDONS)}", file=sys.stderr)
        return 2
    if name in (project.tool.get("addons") or {}):
        print(f"{name} is already registered; use `rfpy addon update {name}`", file=sys.stderr)
        return 1
    if project.sdk_version() and name in (RUNTIME_ADDON, DECORATORS_ADDON):
        print(f"note: {SDK_PACKAGE} {project.sdk_version()} in the lock already provides {name} "
              f"(from {SDK_MODULE} import ...); adding a project-owned copy as well", file=sys.stderr)
    pkg_dir = project.package_dir(package)
    dest = pkg_dir / BUILTIN_ADDONS[name]["target"]
    if dest.exists():
        print(f"{dest.relative_to(project.path)} already exists; not overwriting it", file=sys.stderr)
        return 1
    shutil.copyfile(addon_source(name), dest)  # contents only: the source is a read-only Nix store file
    dest.chmod(0o644)
    rel = dest.relative_to(project.path).as_posix()
    if pkg_dir == project.path:  # flat layout: a top-level module
        module = dest.stem
    else:
        module = ".".join(dest.relative_to(pkg_dir.parent).with_suffix("").parts)
    block = register_addon(project.pyproject_path, name, {
        "version": builtin_addon_version(name), "path": rel, "module": module, "sha256": sha256_file(dest)})

    print(f"created   {rel}  (project-owned copy of {name} v{builtin_addon_version(name)}; read it, it's yours)")
    print(f"updated   pyproject.toml:\n\n{block}")
    if project.flat_layout and rel not in project.boundary_files(project.source_roots()):
        add_to_source_include(project.pyproject_path, rel)
        print(f'updated   pyproject.toml: added "{rel}" to [tool.reproflow.source].include\n')
    if name == DECORATORS_ADDON:
        print("next:")
        print("  1. declare nodes on your entrypoint functions:")
        print(f"       from {module} import node, arg, env, path")
        print('       @node("train", profile="strong", seed=arg("--seed"),')
        print('             outputs={"model": arg("--out-dir", file="model.npy", format="npy")})')
        print("       def main(): ...")
        print(f"     (`{rel}` documents every argument; pyproject.toml still wins where it declares the same node)")
        print("  2. reproflow check && reproflow compile --commit")
        return 0
    funcs = list(dict.fromkeys(n.get("run") for n in (project.tool.get("nodes") or {}).values()
                               if profiles.canonical_level(n.get("profile")) not in (None, "none")))
    print("next:")
    print(f"  1. call it at the start of each entrypoint ({', '.join(f for f in funcs if f) or 'your main functions'}):")
    print(f"       from {module} import apply_profile")
    print("       apply_profile()")
    print(f"  2. git add {rel} pyproject.toml")
    print("  3. reproflow check && reproflow compile")
    return 0


def addon_update(project: Project, name: str, yes: bool) -> int:
    registered = (project.tool.get("addons") or {}).get(name)
    if registered is None or name not in BUILTIN_ADDONS:
        print(f"{name} is not a registered builtin addon; use `rfpy addon add {name}`", file=sys.stderr)
        return 1
    dest = project.path / registered["path"]
    new = addon_source(name).read_text()
    current = dest.read_text() if dest.exists() else ""
    local_edits = dest.exists() and registered.get("sha256") and sha256_file(dest) != registered["sha256"]
    new_version = builtin_addon_version(name)
    if current == new:
        print(f"{name}: {registered['path']} already matches v{new_version}")
    else:
        diff = difflib.unified_diff(current.splitlines(True), new.splitlines(True),
                                    f"{registered['path']} (yours)", f"{registered['path']} (v{new_version})")
        sys.stdout.writelines(diff)
        if local_edits:
            print("\nnote: your copy has local edits; applying replaces them (the diff above shows what you would lose)")
        if not yes:
            print("\nnothing changed; re-run with --yes to apply")
            return 0
        if dest.exists() and not os.access(dest, os.W_OK):  # copied by an older rfpy (read-only, from the store)
            dest.chmod(0o644)
        dest.write_text(new)
    register_addon(project.pyproject_path, name, {
        "version": new_version, "path": registered["path"],
        "module": registered.get("module", ""), "sha256": sha256_file(dest)})
    print(f"\n{name}: now v{new_version}; review `git diff`, then `reproflow compile`")
    return 0


def addon_list(project: Project) -> int:
    out: list[tuple[str, str, str]] = []
    check_addons(project, {}, {}, [], lambda level, where, msg: out.append((level, where, msg)))
    for level, where, msg in out:
        print(f"{level:<5} {where:<28} {msg}")
    if not out:
        print(f"no addons registered; available: {', '.join(BUILTIN_ADDONS)}")
    return 0
