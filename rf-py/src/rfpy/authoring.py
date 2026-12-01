"""Authoring commands that edit pyproject.toml: init, node add|update|remove, artifact add|update|remove."""
from __future__ import annotations

import difflib
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

from .snippets import _version_key
from .common import ARTIFACTS_LOCK, DEFAULT_NIXPKGS, LOCK_COMMANDS, LOCK_FILES, NODE_KEYS, PROFILE_LEVELS, _io_table, _toml_value, normalize_name, project_name_from
from .lockfiles import read_requirements
from . import onboard
from .profiles import canonical_level
from .artifacts import cmd_lock, hf_decl, url_decl
from .wheels import lock_graph, python_choices
from .project import Project
from .check import check


def write_pyproject(path: Path, new_text: str) -> None:
    """Write pyproject.toml only if the result still parses."""
    try:
        tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as e:
        raise SystemExit(f"rf-py: refusing to write an invalid pyproject.toml ({e}); nothing changed")
    path.write_text(new_text)


def git_commit(project_path: Path, files: list[str], message: str) -> int:
    """`--commit`: commit exactly these files (relative to the project), leaving
    other staged or modified files alone."""
    def git(*a):
        return subprocess.run(["git", "-C", str(project_path), *a], capture_output=True, text=True)
    if git("rev-parse", "--git-dir").returncode != 0:
        print(f"--commit: {project_path} is not in a git repository", file=sys.stderr)
        return 1
    files = [f for f in dict.fromkeys(files) if (project_path / f).exists()]
    git("add", "--", *files)
    if git("diff", "--cached", "--quiet", "--", *files).returncode == 0:
        print("--commit: nothing to commit, the files are unchanged since the last commit")
        return 0
    res = git("commit", "-q", "-m", message, "--", *files)
    if res.returncode != 0:
        print(f"--commit: git commit failed: {res.stderr.strip() or res.stdout.strip()}", file=sys.stderr)
        return 1
    head = git("rev-parse", "--short", "HEAD").stdout.strip()
    print(f"committed {head}: {message}  ({', '.join(files)})")
    return 0


# [table] and [[array.of.tables]]: either ends the table before it
TABLE_HEADER = re.compile(r"^\s*\[\[?([^\[\]]+)\]\]?\s*(#.*)?$")


def _table_spans(text: str, belongs) -> tuple[list[str], list[tuple[int, int]]]:
    """Line ranges [start, end) of the tables whose dotted name satisfies `belongs`
    (a table runs from its header to the next header; trailing blank lines stay outside)."""
    lines = text.splitlines(keepends=True)
    headers = [(i, m.group(1).strip()) for i, line in enumerate(lines) if (m := TABLE_HEADER.match(line))]
    spans = []
    for k, (i, name) in enumerate(headers):
        if belongs(name):
            end = headers[k + 1][0] if k + 1 < len(headers) else len(lines)
            while end > i + 1 and not lines[end - 1].strip():
                end -= 1
            spans.append((i, end))
    return lines, spans


def _node_spans(text: str, name: str):
    prefix = f"tool.reproflow.nodes.{name}"
    return _table_spans(text, lambda t: t == prefix or t.startswith(prefix + "."))


def _show_diff(old: str, new: str) -> None:
    sys.stdout.writelines(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                               "pyproject.toml", "pyproject.toml (new)", n=1))


def _dep_names(pyproject: dict) -> set[str]:
    names = set()
    for dep in pyproject.get("project", {}).get("dependencies", []):
        m = re.match(r"\s*([A-Za-z0-9_.\-]+)", dep)
        if m:
            names.add(normalize_name(m.group(1)))
    poetry = pyproject.get("tool", {}).get("poetry", {}).get("dependencies", {})
    return names | {normalize_name(n) for n in poetry if n != "python"}


def _requirement_names(path: Path) -> set[str]:
    return {r.name for r in read_requirements(path / "requirements.txt") if r.name}


def _guess_template(node_name: str, deps: set[str]) -> str | None:
    family = "pytorch" if deps & {"torch", "torchvision"} else "sklearn" if "scikit-learn" in deps else None
    if family is None:
        return None
    if any(k in node_name for k in ("train", "fit")):
        return f"{family}_training"
    if any(k in node_name for k in ("eval", "infer", "predict", "test")):
        return f"{family}_inference"
    return None


def _toml_key(k: str) -> str:
    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k)


def _toml_inline(values: dict) -> str:
    def value(v):
        if isinstance(v, dict):
            return _toml_inline(v)
        if isinstance(v, list):
            return "[" + ", ".join(value(x) for x in v) + "]"
        return _toml_value(v)
    return "{ " + ", ".join(f"{_toml_key(k)} = {value(v)}" for k, v in values.items()) + " }"


def interface_lines(name: str, iface: dict | None) -> list[str]:
    """The interface tables of a node (args, env, files, streams)."""
    if not iface:
        return []
    lines = []
    for table in ("args", "env", "files", "streams"):
        entries = iface.get(table) or {}
        if not entries:
            continue
        lines += ["", f"[tool.reproflow.nodes.{name}.{table}]"]
        lines += [f"{_toml_key(k)} = {_toml_inline(v) if isinstance(v, dict) else _toml_value(v)}" for k, v in entries.items()]
    return lines


def node_block(name: str, run: str, summary: str | None, template: str | None, profile: str | None,
               seed: dict | None, option_env: list[str], inputs: dict[str, dict], outputs: dict[str, dict],
               network: str | None = None, apply_profile: str | None = None,
               service: dict | None = None, uses: dict | None = None, threads=None, iface: dict | None = None) -> str:
    lines = ["", f"[tool.reproflow.nodes.{name}]", f"run = {json.dumps(run)}"]
    if iface and iface.get("interface"):
        lines.append(f"interface = {json.dumps(iface['interface'])}    # closed: every call is checked against the tables below")
    if summary:
        lines.append(f"summary = {json.dumps(summary)}")
    if template:
        lines.append(f"template = {json.dumps(template)}")
    lines.append(f"profile = {json.dumps(profile)}" if profile else
                 '# profile = "seeded"    # none < seeded < deterministic < serial (stronger may cost runtime)')
    if threads is not None:
        lines.append(f"threads = {json.dumps(threads)}    # \"host\" or N: a fixed thread count (identical on hosts with >= N CPUs)")
    if seed:
        lines.append(f"seed = {_toml_inline(seed)}")
    if option_env:
        lines.append(f"options = {{ env = {json.dumps(option_env)} }}")
    if network:
        lines.append(f"network = {json.dumps(network)}")
    if apply_profile == "launcher":
        lines.append('apply_profile = "launcher"    # the launcher calls rf.apply_profile() before the run target')
    for role, io in (("inputs", inputs), ("outputs", outputs)):
        if io and not any(io.values()):
            lines.append(f"{role} = {json.dumps(list(io))}")
    for role, io in (("inputs", inputs), ("outputs", outputs)):
        if any(io.values()):
            lines += ["", f"[tool.reproflow.nodes.{name}.{role}]"]
            lines += [f"{a} = {_toml_inline(b or {})}" for a, b in io.items()]
    if service is not None:  # `reproflow serve .#NAME` runs it behind a gateway
        lines += ["", f"[tool.reproflow.nodes.{name}.service]"]
        lines += [f"{k} = {_toml_inline(v) if isinstance(v, dict) else _toml_value(v)}" for k, v in service.items()]
    for sname, u in (uses or {}).items():  # services it calls: connected, recorded, replayed by the core
        lines += ["", f"[tool.reproflow.nodes.{name}.uses.{sname}]"]
        lines += [f"{k} = {_toml_value(v)}" for k, v in u.items()]
    lines += interface_lines(name, iface)
    return "\n".join(lines) + "\n"


def apply_interface_flags(project: Project, iface: dict, args, aliases: bool) -> str | None:
    """The interface flags of node add/update on a node's interface tables (in place).
    aliases: --input/--output/--seed-*/--option-env go here too (new-style nodes)."""
    from . import interface as itf
    try:
        if getattr(args, "interface", None):
            iface["interface"] = args.interface
        if getattr(args, "args_from_code", False):
            for name, entry in code_args(project, args).items():
                if itf.find_arg(iface, entry["flag"]) is None:
                    itf.set_param(iface, "arg", name, entry)
        for text in getattr(args, "arg", None) or []:
            name, entry = itf.parse_param(text, flag=True)
            itf.set_param(iface, "arg", name, entry)
        for text in getattr(args, "var", None) or []:
            var, entry = itf.parse_param(text, flag=False)
            itf.set_param(iface, "env", var, entry)
        for var in getattr(args, "secret", None) or []:
            iface["env"].setdefault(var, {"type": "str"})["role"] = "secret"
        if aliases:
            for var in args.option_env or []:
                iface["env"].setdefault(var, {"type": "str"})
            if args.seed_arg:
                flag = itf.normalize_flag(args.seed_arg)
                itf.set_param(iface, "arg", itf.param_name(flag), {"flag": flag, "type": "int", "role": "seed",
                              **({"default": args.seed_default} if args.seed_default is not None else {})})
            elif args.seed_env:
                iface["env"].setdefault(args.seed_env, {"type": "int"}).update(
                    {"role": "seed", **({"default": args.seed_default} if args.seed_default is not None else {})})
            if getattr(args, "no_seed", False):
                for e in list(iface["args"].values()) + list(iface["env"].values()):
                    if e.get("role") == "seed":
                        del e["role"]
        roles = [("reads", getattr(args, "reads", None)), ("writes", getattr(args, "writes", None)),
                 ("updates", getattr(args, "updates", None))]
        if aliases:
            roles += [("reads", args.input), ("writes", args.output)]
        for role, items in roles:
            for item in (x for v in items or [] for x in v.split(",") if x):
                art, _, where = item.partition("=")
                if not where:  # no place on the interface: reproflow provides it (remote artifacts), or untracked
                    for r in (["reads", "writes"] if role == "updates" else [role]):
                        iface.setdefault("unbound", {}).setdefault(r, []).append(art)
                    continue
                itf.add_data(iface, role, art, where)
        removals = (getattr(args, "remove_input", None) or []) + (getattr(args, "remove_output", None) or []) \
            + (getattr(args, "remove_data", None) or [])
        for art in removals:
            if not itf.remove_data(iface, art):
                print(f"note: {art!r} is not in the node's interface")
        for flag in getattr(args, "remove_arg", None) or []:
            name = itf.find_arg(iface, itf.normalize_flag(flag))
            if name is None:
                print(f"note: {flag} is not declared")
            else:
                del iface["args"][name]
        for var in (getattr(args, "remove_var", None) or []) + (getattr(args, "remove_option_env", None) or [] if aliases else []):
            iface["env"].pop(var, None)
        if edit := getattr(args, "iface_edit", None):
            edit(iface)
    except ValueError as e:
        return str(e)
    for p in itf.problems(iface):
        return p
    return None


def code_args(project: Project, args) -> dict[str, dict]:
    """--args-from-code: the flags the node's module defines with argparse's add_argument."""
    from .source import argparse_flags
    run = args.run or (project.authored.get("nodes") or {}).get(args.name, {}).get("run") \
        or project.metadata("scripts", {})[0].get(args.name)
    module = project.module_file(run)
    if module is None:
        raise ValueError(f"--args-from-code: can't find the source of {run!r}")
    found = argparse_flags(module)
    if not found:
        raise ValueError(f"--args-from-code: no add_argument('--…') calls in {module.relative_to(project.path)}")
    print(f"from {module.relative_to(project.path)}: {', '.join(e['flag'] for e in found.values())} (review the types and defaults)")
    return found


def apply_framework_flags(project: Project, node: dict, args) -> str | None:
    """--frameworks / --with-framework / --without-framework on a node's table (changed in
    place: the keys frameworks, include_frameworks, exclude_frameworks). Returns an error."""
    from . import profiles
    names = [args.frameworks] if args.frameworks and args.frameworks != "detect" else []
    for value in names + (args.with_framework or []) + (args.without_framework or []):
        for n in value.split(","):
            if n.strip() and n.strip() not in profiles.FRAMEWORKS:
                return f"unknown framework {n.strip()!r}; known: {profiles.FRAMEWORKS}"
    if args.frameworks == "detect":
        for key in ("frameworks", "include_frameworks", "exclude_frameworks"):
            node.pop(key, None)
    elif args.frameworks:
        node["frameworks"] = sorted({n.strip() for n in args.frameworks.split(",") if n.strip()})
    def edit_list(key, add=(), remove=()):
        values = [v for v in node.get(key, []) if v not in remove]
        values += [v for v in add if v not in values]
        if values:
            node[key] = sorted(values)
        else:
            node.pop(key, None)
    for fw in args.with_framework or []:
        edit_list("exclude_frameworks", remove=[fw])
        if "frameworks" in node:
            edit_list("frameworks", add=[fw])
        elif fw not in project.node_frameworks(node, lambda key: key)[0]:
            edit_list("include_frameworks", add=[fw])
    for fw in args.without_framework or []:
        edit_list("include_frameworks", remove=[fw])
        if "frameworks" in node:
            edit_list("frameworks", remove=[fw])
        else:
            edit_list("exclude_frameworks", add=[fw])
    return None


def parse_threads(value: str | None):
    """--threads host|N -> "host" or N (None: not given)."""
    if value is None:
        return None
    if value == "host":
        return value
    if value.isdigit() and int(value) > 0:
        return int(value)
    raise SystemExit(f"--threads must be 'host' or a positive number (got {value!r})")


def service_table(current: dict | None, args) -> dict | None:
    """[tool.reproflow.nodes.NAME.service] from --service/--port-env/--ready-*/... (None: not a service)."""
    if getattr(args, "no_service", False):
        return None
    given = any(getattr(args, k, None) for k in ("service", "port_env", "ready_http", "ready_tcp", "ready_log",
                                                 "start_timeout", "protocol"))
    if not given:
        return current
    out = dict(current or {})
    if args.port_env:
        out["port_env"] = args.port_env
    out.setdefault("port_env", "RF_SERVICE_PORT")
    if args.ready_http:
        out["ready"] = {"http": args.ready_http}
    elif args.ready_tcp:
        out["ready"] = {"tcp": True}
    elif args.ready_log:
        out["ready"] = {"log": args.ready_log}
    out.setdefault("ready", {"tcp": True})
    if args.start_timeout:
        out["start_timeout_s"] = args.start_timeout
    if args.protocol:
        out["protocol"] = args.protocol
    return out


def uses_tables(current: dict | None, add: list[list[str]] | None, remove: list[str] | None) -> dict:
    """--uses NAME env=VAR [node=N | endpoint=URL] [path=/v1] [identity=sha256:..|off] [record=false]."""
    out = {k: dict(v) for k, v in (current or {}).items()}
    for name in remove or []:
        if out.pop(name, None) is None:
            print(f"note: the node uses no service {name!r}")
    for item in add or []:
        name, *pairs = item
        u = dict(out.get(name) or {})
        for pair in pairs:
            k, sep, v = pair.partition("=")
            if not sep or k not in ("env", "node", "endpoint", "path", "identity", "record"):
                raise SystemExit(f"--uses {name}: {pair!r} is not one of env=, node=, endpoint=, path=, identity=, record=")
            u[k] = (v.lower() != "false") if k == "record" else v
        if "env" not in u:
            raise SystemExit(f"--uses {name}: env=VAR is required (the variable that gets the service's base URL)")
        out[name] = u
    return out


def parse_io(values: list[str] | None) -> dict[str, dict]:
    """`NAME`, `NAME=--flag[/file]`, `NAME=env:VAR[/file]` (or `$VAR`), `NAME=path`."""
    out: dict[str, dict] = {}
    for item in (x for v in values or [] for x in v.split(",") if x):
        name, _, spec = item.partition("=")
        if not spec:
            out[name] = {}
            continue
        kind, rest = "path", spec
        if spec.startswith("--"):
            kind = "arg"
        elif spec.startswith(("env:", "$")):
            kind, rest = "env", spec.split(":", 1)[1] if spec.startswith("env:") else spec[1:]
        if kind == "path":
            out[name] = {"path": spec}
            continue
        key, _, file = rest.partition("/")
        out[name] = {kind: key, **({"file": file} if file else {})}
    return out


SKIP_DIRS = {"__pycache__", "node_modules", "build", "dist", "out", "outputs", "venv"}


def project_files(path: Path) -> list[str]:
    """The project's files, relative: tracked and untracked-but-not-ignored ones in a git
    repository (a project not committed yet counts too), else every file outside hidden and
    build directories."""
    git = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "."],
                         cwd=path, capture_output=True, text=True)
    if git.returncode == 0 and git.stdout.strip("\0"):
        return sorted({f for f in git.stdout.split("\0") if f})
    # not a repository, or the project lies in a directory its repository ignores
    files = []
    for f in sorted(path.rglob("*")):
        rel = f.relative_to(path)
        if f.is_file() and not any(part.startswith(".") or part in SKIP_DIRS for part in rel.parts[:-1]) \
                and not rel.name.startswith("."):
            files.append(rel.as_posix())
    return files


def cmd_init(project: Project, dry_run: bool, with_scripts: bool = False, keep_requirements: bool = False) -> int:
    if "reproflow" in project.pyproject.get("tool", {}):
        print("pyproject.toml already has [tool.reproflow]; add nodes with `rfpy node add`", file=sys.stderr)
        return 1
    # A requirements.txt project gets [project].dependencies and a uv.lock (the native uv path);
    # --keep-requirements locks requirements.txt with pip instead (pylock.toml).
    try:
        manager = project.dependency_manager()[0]
    except ValueError:
        manager = None
    # only when nothing is locked yet: an existing pylock.toml means pip was chosen
    planned_uv = (manager == "pylock" and not keep_requirements and "dependencies" not in project.tool
                  and not any((project.path / lock).exists() for lock in LOCK_FILES.values()))
    if planned_uv:
        ok, lines = onboard.convert(project.path, dry_run)
        print("\n".join(lines))
        if not ok:
            return 1
        if not dry_run:
            project = Project(project.path)
    deps = _dep_names(project.pyproject) | _requirement_names(project.path)
    notes: list[str] = []
    lines = ["", "# --- reproflow (written by `rfpy init`; edit freely) ---", "[tool.reproflow]",
             f'nixpkgs = "{DEFAULT_NIXPKGS}"    # pinned; change deliberately']

    # Python: the newest minor version requires-python allows below an upper bound.
    rp = project.pyproject.get("project", {}).get("requires-python", "")
    upper = re.search(r"<\s*3\.(\d+)", rp)
    if upper:
        lines.append(f'python = "python3{int(upper.group(1)) - 1}"    # from requires-python "{rp}"')
    # Dependencies: uv is native; Poetry projects keep poetry.lock (read by the adapter in the flake).
    try:
        manager, _ = project.dependency_manager()
    except ValueError as e:
        print(f"rfpy init: {e}", file=sys.stderr)
        return 1
    if manager != "uv" and not planned_uv:
        lines.append(f'dependencies = "{manager}"    # the flake reads {LOCK_FILES[manager]} directly; nothing is re-resolved')
    graph = lock_graph(project, manager)
    choices = python_choices(graph, DEFAULT_NIXPKGS) if graph else []
    if choices:
        # The Python the lock installs best on: fewest packages not installable, then built from source, then newest.
        best = min(choices, key=lambda c: (len(c[2]), len(c[1]), -_version_key(c[0])[1]))
        lines = [line for line in lines if not line.startswith("python = ")]
        why = "all packages from wheels" if not best[1] and not best[2] else f"{len(best[1])} built from source"
        lines.append(f'python = "python{best[0].replace(".", "")}"    # {LOCK_FILES[manager]}: {why} '
                     f'(compared {", ".join(c[0] for c in choices)})')
    # Scaffold: torch/CUDA from the dependencies and the index configuration (uv or Poetry sources).
    tool_tables = project.pyproject.get("tool", {})
    sources = json.dumps([tool_tables.get("uv", {}), tool_tables.get("poetry", {}).get("source", [])]).lower()
    lock_path = project.path / LOCK_FILES[manager]
    lock = lock_path.read_text() if lock_path.exists() else ""
    if deps & {"torch", "torchvision"}:
        # +cuXYZ builds from the PyTorch index, or a PyPI torch with NVIDIA's CUDA runtime wheels
        cuda = "+cu" in lock or re.search(r"whl/cu\d+", sources) or re.search(r'name = "nvidia-cuda-runtime', lock)
        scaffold = "uv-torch-cuda-wheel" if cuda else "uv-torch"
        lines.append(f'scaffold = "{scaffold}"    # torch{" with CUDA wheels" if cuda else ""} in the dependencies')
    if not lock:
        notes.append(f"no {LOCK_FILES[manager]} yet: run `{LOCK_COMMANDS[manager]}` before `reproflow compile`")

    # Source: inferred from the hatch config or ./src; flat projects list their files.
    try:
        project.source_roots()
    except ValueError:
        # -z: paths may contain spaces (lm-evaluation-harness has task dirs like "anli prompt/")
        tracked = project_files(project.path)
        # the code: top-level modules and packages (a directory with __init__.py); not hidden
        # directories, tests, notebooks or scripts dirs, which a node rarely needs
        packages = {f.split("/")[0] for f in tracked if f.count("/") == 1 and f.endswith("/__init__.py")}
        modules = {f for f in tracked if "/" not in f and f.endswith(".py") and f not in ("setup.py", "conftest.py")}
        top = sorted((packages | modules) - {"tests", "test"}) or sorted(
            {f.split("/")[0] for f in tracked if f.endswith(".py") and not f.startswith(".")})
        # setuptools says which top-level packages make up the code: use it when given
        find = (project.pyproject.get("tool", {}).get("setuptools", {}).get("packages", {}) or {})
        patterns = find.get("find", {}).get("include") if isinstance(find, dict) else None
        if patterns:
            import fnmatch
            top = [t for t in top if any(fnmatch.fnmatch(t, pat) for pat in patterns)] or top
        lines += ["", "[tool.reproflow.source]", "# flat layout: the files and directories that make up the code",
                  "include = [" + ", ".join(json.dumps(t) for t in top) + "]"]
        notes.append("flat layout: check [tool.reproflow.source].include")

    # Nodes are added explicitly (`node add`); scripts are only suggested,
    # unless --with-scripts asks to add them as they are.
    scripts = project.metadata("scripts", {})[0]
    suggestions = []
    for name, target in scripts.items():
        if with_scripts:
            lines.append(node_block(name, target, None, _guess_template(name, deps), None, None, [], {}, {}).rstrip("\n"))
        else:
            suggestions.append(f"rfpy node add {name} --run {target} --profile seeded")
    block = "\n".join(lines) + "\n"

    print(block)
    for n in notes:
        print(f"note: {n}")
    if suggestions:
        print("found [project.scripts]; add them as nodes, e.g.:")
        for s_ in suggestions:
            print(f"  {s_}")
    elif not scripts:
        print("add nodes with: rfpy node add NAME --run module:function [--profile seeded]")
    if dry_run:
        print("(dry run: nothing written)")
        return 0
    created = not project.pyproject_path.exists()
    existing = "" if created else project.pyproject_path.read_text().rstrip("\n") + "\n"
    if created:  # e.g. a requirements.txt project: name it explicitly, not by its directory
        name = project_name_from(project.path)
        existing = (f'[project]\nname = "{name}"    # the project (and image) name; from the directory name\n'
                    f'version = "0.1.0"\n')
        print(f"pyproject.toml: [project] name = \"{name}\", version = \"0.1.0\"")
    write_pyproject(project.pyproject_path, existing + block)
    print(f"{'created' if created else 'appended to'} pyproject.toml; next: `reproflow check`, then `reproflow compile`")
    return 0


def cmd_node_add(project: Project, args) -> int:
    if "reproflow" not in project.pyproject.get("tool", {}):
        print("no [tool.reproflow] yet: run `rfpy init` first", file=sys.stderr)
        return 1
    if args.name in (project.tool.get("nodes") or {}):
        where = project.declared_where(args.name)
        hint = ("`rfpy node update`" if where == "pyproject.toml"
                else "change the decorator; keys set in [tool.reproflow.nodes.NAME] by hand override it")
        print(f"node {args.name!r} already exists ({where}): {hint}", file=sys.stderr)
        return 1
    run = args.run or project.metadata("scripts", {})[0].get(args.name)
    if not run:
        print(f"--run module:function is required ([project.scripts] has no {args.name!r})", file=sys.stderr)
        return 2
    if args.profile and canonical_level(args.profile) not in PROFILE_LEVELS:
        print(f"unknown profile {args.profile!r}; one of {PROFILE_LEVELS}", file=sys.stderr)
        return 2
    template = args.template or _guess_template(args.name, _dep_names(project.pyproject))
    # The node's interface: every flag and variable it takes, and what it reads and writes where.
    from . import interface as itf
    iface = {"interface": "closed", "args": {}, "env": {}, "files": {}, "streams": {}}
    args.run = run
    if err := apply_interface_flags(project, iface, args, aliases=True):
        print(err, file=sys.stderr)
        return 2
    unbound = iface.pop("unbound", {})
    block = node_block(args.name, run, args.summary, template, args.profile, None,
                       [], {a: {} for a in unbound.get("reads", [])}, {a: {} for a in unbound.get("writes", [])},
                       args.network, args.apply_profile,
                       service_table(None, args), uses_tables(None, args.uses, None), parse_threads(args.threads),
                       iface=iface)
    fw_keys: dict = {}
    if err := apply_framework_flags(project, fw_keys, args):
        print(err, file=sys.stderr)
        return 2
    if fw_keys:
        block = block.replace(f'run = {json.dumps(run)}\n', f'run = {json.dumps(run)}\n' +
                              "".join(f"{k} = {_toml_value(v)}\n" for k, v in fw_keys.items()), 1)
    write_pyproject(project.pyproject_path, project.pyproject_path.read_text().rstrip("\n") + "\n" + block)
    print(block)
    declare_implied(project, {**{art: b for _, art, b in itf.data_items(iface)},
                              **{a: {} for r in unbound.values() for a in r}}, not args.no_declare)
    findings = [f for f in check(Project(project.path)) if f["where"] == f"nodes.{args.name}" and f["level"] in ("ERROR", "WARN")]
    for f in findings:
        print(f"{f['level']}: {f['msg']}")
    return 0


def cmd_node_update(project: Project, args) -> int:
    nodes = project.authored.get("nodes") or {}
    if args.name in project.decorated and args.name not in nodes:
        print(f"node {args.name!r} is declared by {project.decorated[args.name]['_where']}: change it there", file=sys.stderr)
        return 1
    if args.name not in nodes:
        print(f"no node {args.name!r} in pyproject.toml; add it with `rfpy node add {args.name}`", file=sys.stderr)
        return 1
    if args.profile and canonical_level(args.profile) not in PROFILE_LEVELS:
        print(f"unknown profile {args.profile!r}; one of {PROFILE_LEVELS} (--no-profile removes it)", file=sys.stderr)
        return 2
    node = dict(nodes[args.name])
    for key in ("run", "summary", "template"):
        if getattr(args, key):
            node[key] = getattr(args, key)
    if args.profile:
        node["profile"] = args.profile
    if getattr(args, "no_profile", False):
        node.pop("profile", None)
    seed = dict(node["seed"]) if isinstance(node.get("seed"), dict) else None
    if args.no_seed:
        seed = None
    if args.seed_arg:
        seed = {"arg": args.seed_arg if args.seed_arg.startswith("-") else "--" + args.seed_arg,
                **({"default": seed["default"]} if seed and "default" in seed else {})}
    if args.seed_env:
        seed = {"env": args.seed_env, **({"default": seed["default"]} if seed and "default" in seed else {})}
    if args.seed_default is not None:
        if seed is None:
            print("--seed-default needs a seed binding (--seed-arg or --seed-env)", file=sys.stderr)
            return 2
        seed["default"] = args.seed_default
    option_env = list((node.get("options") or {}).get("env", []))
    option_env = [v for v in option_env if v not in (args.remove_option_env or [])]
    option_env += [v for v in (args.option_env or []) if v not in option_env]
    io = {}
    for role, add_, remove in (("inputs", args.input, args.remove_input), ("outputs", args.output, args.remove_output)):
        table = _io_table(node.get(role))
        for a in remove or []:
            if table.pop(a, None) is None:
                print(f"note: {a!r} is not in the node's {role}")
        table.update(parse_io(add_))
        io[role] = table
    if err := apply_framework_flags(project, node, args):
        print(err, file=sys.stderr)
        return 2
    from . import interface as itf
    new_flags = any(getattr(args, k, None) for k in ("arg", "var", "secret", "reads", "writes", "updates", "interface",
                                                       "args_from_code", "remove_arg", "remove_var", "remove_data", "iface_edit"))
    iface = None
    if itf.is_new_style(node) or new_flags:
        iface = itf.extract(node)
        if err := apply_interface_flags(project, iface, args, aliases=itf.is_new_style(node)):
            print(err, file=sys.stderr)
            return 2
        if itf.is_new_style(node):  # the older keys' flags went into the interface
            seed, option_env = node.get("seed") if isinstance(node.get("seed"), dict) else None, \
                list((node.get("options") or {}).get("env", [])) if isinstance(node.get("options"), dict) else []
            io = {"inputs": _io_table(node.get("inputs")), "outputs": _io_table(node.get("outputs"))}
        unbound = iface.pop("unbound", {})
        for role, key in (("reads", "inputs"), ("writes", "outputs")):
            for art in unbound.get(role, []):
                io[key].setdefault(art, {})
    extra = {k: v for k, v in node.items() if k not in NODE_KEYS}
    network = node.get("network") if args.network is None else (None if args.network == "none" else args.network)
    apply_profile = node.get("apply_profile") if args.apply_profile is None else args.apply_profile
    block = node_block(args.name, node["run"], node.get("summary"), node.get("template"), node.get("profile"),
                       seed, option_env, io["inputs"], io["outputs"], network, apply_profile,
                       service_table(node.get("service"), args), uses_tables(node.get("uses"), args.uses, args.remove_uses),
                       node.get("threads") if args.threads is None else parse_threads(args.threads), iface=iface)
    if extra:  # keys this helper doesn't manage are carried over as they are
        block = block.replace(f'run = {json.dumps(node["run"])}\n',
                              f'run = {json.dumps(node["run"])}\n' +
                              "".join(f"{k} = {_toml_inline(v) if isinstance(v, dict) else _toml_value(v)}\n"
                                      for k, v in extra.items()), 1)
    text = project.pyproject_path.read_text()
    lines, spans = _node_spans(text, args.name)
    if not spans:
        print(f"[tool.reproflow.nodes.{args.name}] is not a table header in pyproject.toml; edit it by hand", file=sys.stderr)
        return 1
    first = spans[0][0]
    keep = [line for i, line in enumerate(lines) if not any(a <= i < b for a, b in spans)]
    before = sum(1 for i in range(first) if not any(a <= i < b for a, b in spans))
    new = "".join(keep[:before]) + block.strip("\n") + "\n" + "".join(keep[before:])
    new = re.sub(r"\n{3,}", "\n\n", new).rstrip("\n") + "\n"
    if new == text:
        print("nothing changed")
        return 0
    write_pyproject(project.pyproject_path, new)
    _show_diff(text, new)
    declare_implied(project, {**io["inputs"], **io["outputs"],
                              **({art: b for _, art, b in itf.data_items(iface)} if iface else {})}, not args.no_declare)
    if any(line.lstrip().startswith("#") and line.strip() not in block for a, b in spans for line in lines[a:b]):
        print("note: the node's tables were rewritten; comments inside them were dropped (see the diff)")
    return 0


def cmd_node_remove(project: Project, args) -> int:
    text = project.pyproject_path.read_text()
    lines, spans = _node_spans(text, args.name)
    if not spans:
        print(f"no [tool.reproflow.nodes.{args.name}] table in pyproject.toml", file=sys.stderr)
        return 1
    new = "".join(line for i, line in enumerate(lines) if not any(a <= i < b for a, b in spans))
    new = re.sub(r"\n{3,}", "\n\n", new).rstrip("\n") + "\n"
    write_pyproject(project.pyproject_path, new)
    _show_diff(text, new)
    if (project.tool.get("default") or None) == args.name:
        print(f"note: [tool.reproflow].default is {args.name!r}; change it")
    return 0


def _artifact_line(text: str, name: str) -> re.Match | None:
    lines, spans = _table_spans(text, lambda t: t == "tool.reproflow.artifacts")
    if not spans:
        return None
    start = sum(len(line) for line in lines[:spans[0][0]])
    end = sum(len(line) for line in lines[:spans[0][1]])
    pattern = re.compile(rf"^[ \t]*{re.escape(name)}[ \t]*=.*\n?", re.M)
    m = pattern.search(text, start, end)
    return m


def cmd_artifact_update(project: Project, args) -> int:
    current = (project.authored.get("artifacts") or {}).get(args.name)
    if current is None and args.name in (project.tool.get("artifacts") or {}):
        print(f"artifact {args.name!r} is declared by {project.tool['artifacts'][args.name].get('_where')}: change it there, "
              f"or `rfpy artifact add {args.name}` to declare it in pyproject.toml (which wins)", file=sys.stderr)
        return 1
    if current is None:
        print(f"no artifact {args.name!r}; add it with `rfpy artifact add {args.name}`", file=sys.stderr)
        return 1
    values = dict(current)
    for key in ("kind", "format", "fingerprint"):
        if getattr(args, key):
            values[key] = getattr(args, key)
    if args.no_snapshot:
        values["snapshot"] = False
    if args.ignore:
        values["ignore"] = args.ignore
    if args.probe:
        values["fingerprint"], values["probe"] = "probe", args.probe
    text = project.pyproject_path.read_text()
    m = _artifact_line(text, args.name)
    if m is None:
        print(f"artifact {args.name!r} is not a one-line entry in [tool.reproflow.artifacts]; edit it by hand", file=sys.stderr)
        return 1
    new = text[:m.start()] + f"{args.name} = {_toml_inline(values)}\n" + text[m.end():]
    if new == text:
        print("nothing changed")
        return 0
    write_pyproject(project.pyproject_path, new)
    _show_diff(text, new)
    return 0


def cmd_artifact_remove(project: Project, args) -> int:
    users = [n for n, node in (project.tool.get("nodes") or {}).items()
             if args.name in _io_table(node.get("inputs")) or args.name in _io_table(node.get("outputs"))]
    if users:
        print(f"artifact {args.name!r} is used by node(s) {users}; remove it there first "
              f"(`rfpy node update NODE --remove-input/--remove-output {args.name}`)", file=sys.stderr)
        return 1
    text = project.pyproject_path.read_text()
    m = _artifact_line(text, args.name)
    if m is None:
        print(f"artifact {args.name!r} is not a one-line entry in [tool.reproflow.artifacts]", file=sys.stderr)
        return 1
    new = text[:m.start()] + text[m.end():]
    write_pyproject(project.pyproject_path, new)
    _show_diff(text, new)
    return 0


IMPLIED_MARK = "# implied by a node binding"


def _implied_line(text: str, name: str) -> re.Match | None:
    """The line of an artifact `node add` declared (marked), which `artifact add` may replace."""
    return re.search(rf"^{re.escape(name)} = .*{re.escape(IMPLIED_MARK)}.*\n?", text, re.M)


def _add_artifact_line(project: Project, name: str, values: dict, implied: bool = False) -> str:
    line = f"{name} = {_toml_inline(values)}" + (f"    {IMPLIED_MARK}" if implied else "")
    text = project.pyproject_path.read_text()
    if old := _implied_line(text, name):  # an explicit declaration replaces the guessed one
        write_pyproject(project.pyproject_path, text[:old.start()] + line + "\n" + text[old.end():])
        return line
    section = re.search(r"^\[tool\.reproflow\.artifacts\]\n(?:(?!\[).*\n?)*", text, re.M)
    if section:  # insert into the existing table, before its trailing blank lines
        body = section.group(0).rstrip("\n")
        new = text.replace(section.group(0), body + "\n" + line + "\n" + section.group(0)[len(body) + 1:], 1)
    else:
        new = text.rstrip("\n") + "\n\n[tool.reproflow.artifacts]\n" + line + "\n"
    write_pyproject(project.pyproject_path, new)
    return line


# Artifacts a node binds but nobody declared: declared from the binding's file name.
IMPLIED_FORMATS = {".json": ("json", "canonical_json"), ".npy": ("npy", "sha256"), ".csv": ("csv", "sha256"),
                   ".parquet": ("parquet", "sha256"), ".pt": ("pt", "sha256"), ".pkl": ("pickle", "sha256")}


def implied_artifact(binding: dict) -> dict:
    """What a binding implies: `--out-dir/model.npy` a file (format from the suffix),
    `--db notes.db` a SQLite file, `--data-dir` (a flag ending in dir, no file) a directory."""
    file = binding.get("file") or binding.get("path") or ""
    suffix = Path(file).suffix.lower()
    if suffix in (".db", ".sqlite", ".sqlite3"):
        return {"kind": "file", "fingerprint": "sqlite"}
    if suffix in IMPLIED_FORMATS:
        fmt, fp = IMPLIED_FORMATS[suffix]
        return {"kind": "file", "format": fmt, "fingerprint": fp}
    key = (binding.get("arg") or binding.get("env") or "").lower().rstrip("_-")
    if not file and key.endswith("dir"):
        return {"kind": "dir", "fingerprint": "manifest"}
    return {"kind": "file", "fingerprint": "sha256"}


def declare_implied(project: Project, io: dict[str, dict], declare: bool) -> None:
    """Declares the node's undeclared artifacts (or, with --no-declare, says which are missing)."""
    declared = set((Project(project.path).tool.get("artifacts") or {}).keys())
    for name, binding in io.items():
        if name in declared:
            continue
        if not declare:
            print(f"note: artifact {name!r} is not declared yet: `rfpy artifact add {name}`")
            continue
        line = _add_artifact_line(project, name, implied_artifact(binding or {}), implied=True)
        print(f"declared [tool.reproflow.artifacts] {line}\n  (`rfpy artifact add {name} ...` replaces it, e.g. with another format)")
        declared.add(name)


def cmd_artifact_add(project: Project, args) -> int:
    if "reproflow" not in project.pyproject.get("tool", {}):
        print("no [tool.reproflow] yet: run `rfpy init` first", file=sys.stderr)
        return 1
    if args.name in (project.authored.get("artifacts") or {}) and not _implied_line(project.pyproject_path.read_text(), args.name):
        print(f"artifact {args.name!r} already exists in pyproject.toml: `rfpy artifact update {args.name}`", file=sys.stderr)
        return 1
    if args.url:
        values = {"kind": "file", "source": "url", "url": args.url}
        values.update({k: v for k, v in (("sha256", args.sha256), ("env", args.env)) if v})
        if args.no_store:
            values["store"] = False
    elif args.hf:
        values = {"kind": "dir", "source": "hf", "type": "dataset" if args.dataset else "model", "repo": args.hf,
                  "revision": args.revision or "main"}
        values.update({k: v for k, v in (("include", args.include), ("exclude", args.exclude), ("env", args.env)) if v})
        if args.no_store:
            values["store"] = False
    else:
        if args.dataset or args.revision or args.include or args.exclude or args.no_store or args.env or args.sha256:
            print("--dataset, --revision, --include, --exclude, --no-store, --env and --sha256 go with --hf or --url",
                  file=sys.stderr)
            return 2
        values = {"kind": args.kind}
        if args.format:
            values["format"] = args.format
        values["fingerprint"] = args.fingerprint or (
            "manifest" if args.kind == "dir" else "canonical_json" if args.format == "json" else "sha256")
        if args.no_snapshot:
            values["snapshot"] = False
        if args.ignore:
            values["ignore"] = args.ignore
        if args.probe:
            values["fingerprint"], values["probe"] = "probe", args.probe
    line = _add_artifact_line(project, args.name, values)
    print(f"[tool.reproflow.artifacts]\n{line}")
    if args.url:
        print(f"\nlocking {args.name} ({ARTIFACTS_LOCK}):")
        rc = cmd_lock(Project(project.path), [args.name], update=False)
        print(f"next: list it in the inputs of the nodes that read it; they get the file's path in ${url_decl(args.name, values)['env']}")
        return rc
    if args.hf:
        print(f"\nlocking {args.name} ({ARTIFACTS_LOCK}):")
        rc = cmd_lock(Project(project.path), [args.name], update=False)
        print(f"next: list it in the inputs of the nodes that load it; they get its folder in ${hf_decl(args.name, values)['env']}"
              + (" and find it under its Hub name" if values["type"] == "model" else
                 ' (load it with load_dataset(os.environ["' + hf_decl(args.name, values)["env"] + '"]))'))
        return rc
    return 0
