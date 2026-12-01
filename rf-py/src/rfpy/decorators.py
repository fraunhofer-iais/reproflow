"""@node declarations in code (reproflow.node / the reproflow/decorators addon), read from the
source without importing it."""
from __future__ import annotations

import ast

from .common import ARTIFACT_KEYS, DECORATORS_ADDON, NODE_KEYS, NotLiteral, _dotted, _literal

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .project import Project


def _decorator_names(tree: ast.Module, module: str) -> tuple[set[str], dict[str, str]]:
    """Names under which this file can call the addon's node() and helpers."""
    node_names, helpers = set(), {}
    short = module.rsplit(".", 1)[-1]
    for st in tree.body:
        if isinstance(st, ast.ImportFrom) and st.module and (st.module == module or st.module.endswith("." + short) or st.module == short):
            for a in st.names:
                if a.name == "node":
                    node_names.add(a.asname or a.name)
                elif a.name in ("arg", "env", "path"):
                    helpers[a.asname or a.name] = a.name
        elif isinstance(st, ast.Import):
            for a in st.names:
                if a.name == module or a.name.endswith("." + short):
                    alias = a.asname or a.name
                    node_names.add(f"{alias}.node")
                    helpers.update({f"{alias}.{h}": h for h in ("arg", "env", "path")})
    return node_names, helpers


def read_decorators(project: "Project") -> dict[str, dict]:
    module = project.addons()[DECORATORS_ADDON].get("module", "reproflow_decorators")
    try:
        roots = project.source_roots()
        files = [f for f in project.boundary_files(roots) if f.endswith(".py")]
        dirs = project.module_search_dirs(roots)
    except ValueError:
        return {}
    found: dict[str, dict] = {}
    for rel in files:
        tree = ast.parse((project.path / rel).read_text())
        node_names, helpers = _decorator_names(tree, module)
        if not node_names:
            continue
        mod = _module_of(rel, dirs)
        for fn in tree.body:
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in fn.decorator_list:
                if not (isinstance(dec, ast.Call) and _dotted(dec.func) in node_names):
                    continue
                where = f"@node in {rel}:{dec.lineno}"
                try:
                    if len(dec.args) > 1 or any(k.arg is None for k in dec.keywords):
                        raise NotLiteral("positional arguments other than the name, or **kwargs")
                    name = _literal(dec.args[0], helpers) if dec.args else None
                    decl = {k.arg: _literal(k.value, helpers) for k in dec.keywords}
                except NotLiteral as e:
                    project.decorator_problems.append((where, f"arguments must be literals (read without importing "
                                                             f"your code); not a literal: {e}"))
                    continue
                if unknown := sorted(set(decl) - set(NODE_KEYS) - {"name"}):
                    project.decorator_problems.append((where, f"unknown arguments {unknown}; allowed: {list(NODE_KEYS)}"))
                name = name or decl.pop("name", None) or (mod.rsplit(".", 1)[-1] if fn.name == "main" else fn.name)
                decl.pop("name", None)
                if mod is None:
                    project.decorator_problems.append((where, f"{rel} is not importable from the source roots {dirs}"))
                    continue
                if name in found:
                    project.decorator_problems.append((where, f"node {name!r} is also declared at {found[name]['_where']}"))
                    continue
                found[name] = {**decl, "run": f"{mod}:{fn.name}", "_where": where}
    return found


def _module_of(rel: str, dirs: list[str]) -> str | None:
    for d in dirs:
        base = "" if d in (".", "") else d.rstrip("/") + "/"
        if rel.startswith(base):
            parts = rel[len(base):].removesuffix(".py").split("/")
            if parts[-1] == "__init__":
                parts = parts[:-1]
            return ".".join(parts) or None
    return None


def merge_decorated(project: "Project", decorated: dict[str, dict]) -> dict:
    """The [tool.reproflow] view with decorator nodes merged in (pyproject wins
    key by key) and artifacts declared inline by binding helpers."""
    # Order: [project.scripts] order where it lists the entrypoint, else by file.
    scripts = list(project.metadata("scripts", {})[0].values())
    rank = lambda item: (scripts.index(item[1]["run"]) if item[1]["run"] in scripts else len(scripts), item[1]["_where"])
    decorated = dict(sorted(decorated.items(), key=rank))
    project.decorated = decorated
    tool = dict(project.authored)
    nodes = {n: dict(v) for n, v in (tool.get("nodes") or {}).items()}
    artifacts = {n: dict(v) for n, v in (tool.get("artifacts") or {}).items()}
    inline: dict[str, tuple[dict, str]] = {}
    for name, decl in decorated.items():
        where = decl["_where"]
        authored = nodes.get(name, {})
        merged = {k: v for k, v in decl.items() if k != "_where"}
        for key in merged:
            if key not in authored:
                project.node_sources.setdefault(name, {})[key] = f"{where}: {key}"
        if "run" in authored and authored["run"] != merged["run"]:
            project.decorator_problems.append((where, f"pyproject.toml sets run = {authored['run']!r} for node {name!r}, "
                                                      f"the decorator is on {merged['run']}; pyproject.toml wins"))
        merged.update(authored)
        for role in ("inputs", "outputs"):
            raw = merged.get(role)
            if isinstance(raw, dict):
                table = {}
                for art, b in raw.items():
                    b = dict(b) if isinstance(b, dict) else {}
                    attrs = {k: b.pop(k) for k in ARTIFACT_KEYS if k in b}
                    if attrs:
                        prev = inline.get(art)
                        if prev and prev[0] != attrs:
                            project.decorator_problems.append((where, f"artifact {art!r} is declared as {attrs} here and as "
                                                                      f"{prev[0]} at {prev[1]}"))
                        inline.setdefault(art, (attrs, f"{where}: {role}.{art}"))
                    table[art] = b
                merged[role] = table
        nodes[name] = merged
    for art, (attrs, where) in inline.items():
        if art not in artifacts:
            fmt = attrs.get("format")
            artifacts[art] = {"kind": attrs.get("kind", "file"), **({"format": fmt} if fmt else {}),
                              "fingerprint": attrs.get("fingerprint") or ("manifest" if attrs.get("kind") == "dir"
                                                                          else "canonical_json" if fmt == "json" else "sha256"),
                              "_where": where}
    tool["nodes"], tool["artifacts"] = nodes, artifacts
    return tool
