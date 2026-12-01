"""Questions about a project's code, answered from its AST (never imported)."""
from __future__ import annotations

import ast
from pathlib import Path

from .common import _dotted


def find_function(path: Path, func: str) -> bool:
    return _function_def(path, func) is not None


def _function_def(path: Path, func: str):
    tree = ast.parse(path.read_text())
    return next((n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func), None)


def _call_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


def _calls(path: Path, func: str, callee: str) -> bool:
    """Does `func` in `path` call `callee` (directly, by name or attribute)?"""
    fn = _function_def(path, func)
    return fn is not None and any(isinstance(n, ast.Call) and _call_name(n) == callee for n in ast.walk(fn))


def _defines_cli_flag(path: Path, flag: str) -> bool:
    tree = ast.parse(path.read_text())
    return any(isinstance(n, ast.Call) and _call_name(n) == "add_argument"
               and any(isinstance(a, ast.Constant) and a.value == flag for a in n.args)
               for n in ast.walk(tree))


def _cli_flag_default(path: Path, flag: str) -> tuple[str, int] | None:
    """(default, line) of add_argument(flag, ..., default="x" or Path("x"))."""
    for n in ast.walk(ast.parse(path.read_text())):
        if not (isinstance(n, ast.Call) and _call_name(n) == "add_argument"
                and any(isinstance(a, ast.Constant) and a.value == flag for a in n.args)):
            continue
        for k in n.keywords:
            v = k.value
            if k.arg == "default" and isinstance(v, ast.Call) and _call_name(v) == "Path" and len(v.args) == 1:
                v = v.args[0]
            if k.arg == "default" and isinstance(v, ast.Constant) and isinstance(v.value, str):
                return v.value, n.lineno
    return None


def _env_default(path: Path, var: str) -> tuple[str, int] | None:
    """(default, line) of os.environ.get(var, "x") or os.getenv(var, "x")."""
    for n in ast.walk(ast.parse(path.read_text())):
        if (isinstance(n, ast.Call) and _dotted(n.func) in ("os.environ.get", "environ.get", "os.getenv", "getenv")
                and len(n.args) == 2 and all(isinstance(a, ast.Constant) for a in n.args)
                and n.args[0].value == var and isinstance(n.args[1].value, str)):
            return n.args[1].value, n.lineno
    return None


def _mentions_string(path: Path, value: str) -> bool:
    return any(isinstance(n, ast.Constant) and n.value == value for n in ast.walk(ast.parse(path.read_text())))


def _unseeded_dataloaders(path: Path) -> list[tuple[int, bool]]:
    """(line, uses worker processes) of DataLoader(...) calls without generator/worker_init_fn
    (and without **kwargs). Workers: num_workers given and not a literal 0."""
    out = []
    for n in ast.walk(ast.parse(path.read_text())):
        if isinstance(n, ast.Call) and _call_name(n) == "DataLoader":
            kws = {k.arg: k.value for k in n.keywords}
            if None not in kws and not ({"generator", "worker_init_fn"} <= set(kws)):
                w = kws.get("num_workers")
                out.append((n.lineno, w is not None and not (isinstance(w, ast.Constant) and w.value == 0)))
    return out


def _imports(path: Path, module: str) -> bool:
    try:
        tree = ast.parse(path.read_text())
    except (SyntaxError, UnicodeDecodeError):
        return False
    return any((isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[0] == module) or
               (isinstance(n, ast.Import) and any(a.name.split(".")[0] == module for a in n.names))
               for n in ast.walk(tree))


_WRITE_METHODS = {"mkdir", "write_text", "write_bytes", "touch"}


def _writes_next_to_code(path: Path) -> list[tuple[int, str]]:
    """(line, what) for module-level writes to paths derived from __file__ (e.g.
    `ROOT = Path(__file__).parent; LOGS = Path(ROOT, "logs"); LOGS.mkdir()`). In a node the
    code is a read-only copy in the Nix store, so these fail at import."""
    try:
        tree = ast.parse(path.read_text(), str(path))
    except (SyntaxError, UnicodeDecodeError):
        return []
    derived: set[str] = set()

    def from_file(node) -> bool:
        return any((isinstance(n, ast.Name) and (n.id == "__file__" or n.id in derived)) for n in ast.walk(node))

    out = []
    for stmt in tree.body:  # module level only: what runs at import (not function or class bodies)
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(stmt, ast.Assign) and from_file(stmt.value):
            derived.update(t.id for t in stmt.targets if isinstance(t, ast.Name))
        for n in ast.walk(stmt):
            if not isinstance(n, ast.Call):
                continue
            f = n.func
            if isinstance(f, ast.Attribute) and f.attr in _WRITE_METHODS and from_file(f.value):
                out.append((n.lineno, f"{ast.unparse(f.value)}.{f.attr}()"))
            elif isinstance(f, ast.Attribute) and f.attr == "makedirs" and n.args and from_file(n.args[0]):
                out.append((n.lineno, f"os.makedirs({ast.unparse(n.args[0])})"))
            elif isinstance(f, ast.Name) and f.id == "open" and len(n.args) >= 2 and from_file(n.args[0]) \
                    and isinstance(n.args[1], ast.Constant) and str(n.args[1].value)[:1] in "wax":
                out.append((n.lineno, f"open({ast.unparse(n.args[0])}, {n.args[1].value!r})"))
    return out


def argparse_flags(path: Path) -> dict[str, dict]:
    """The long flags `path` defines with add_argument(...): name -> {flag, type, default, required}.
    A starting point only: what argparse does at run time (subparsers, computed defaults, other
    CLI libraries) isn't visible here."""
    types = {"int": "int", "float": "float", "str": "str", "Path": "path", "bool": "bool"}
    out: dict[str, dict] = {}
    for n in ast.walk(ast.parse(path.read_text())):
        if not (isinstance(n, ast.Call) and _call_name(n) == "add_argument"):
            continue
        flags = [a.value for a in n.args if isinstance(a, ast.Constant) and isinstance(a.value, str) and a.value.startswith("--")]
        if not flags:
            continue
        flag = flags[0]
        entry: dict = {"flag": flag, "type": "str"}
        for k in n.keywords:
            v = k.value
            if k.arg == "type" and isinstance(v, (ast.Name, ast.Attribute)):
                entry["type"] = types.get(v.id if isinstance(v, ast.Name) else v.attr, "str")
            elif k.arg == "action" and isinstance(v, ast.Constant) and v.value in ("store_true", "store_false"):
                entry["type"] = "bool"
            elif k.arg == "required" and isinstance(v, ast.Constant) and v.value is True:
                entry["required"] = True
            elif k.arg == "default":
                if isinstance(v, ast.Call) and _call_name(v) == "Path" and len(v.args) == 1:
                    v = v.args[0]
                if isinstance(v, ast.Constant) and v.value is not None:
                    entry["default"] = v.value
        out[flag.lstrip("-").replace("-", "_")] = entry
    return out
