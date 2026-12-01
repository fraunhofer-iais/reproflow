"""Which locked packages install from wheels, for which Python (and which build from source)."""
from __future__ import annotations

import re
import tomllib
import urllib.request

from .snippets import _version_key
from .gpu import DEFAULT_CUDA_ARCHS
from .common import DEFAULT_NIXPKGS, LOCK_FILES, TORCH_EXTENSIONS, _python_minor, normalize_name

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .project import Project


# --- which locked packages install from wheels, for which Python -------------

# Python versions per pinned nixpkgs: what `python3` is, and which pythonXY exist.
NIXPKGS_PYTHONS = {"nixos-25.11": ("3.13", ["3.10", "3.11", "3.12", "3.13", "3.14"])}


LINUX_X86_64 = {"sys_platform": "linux", "platform_system": "Linux", "platform_machine": "x86_64", "os_name": "posix",
                "implementation_name": "cpython", "platform_python_implementation": "CPython", "extra": ""}


def _compare_version(left: str, op: str, right: str) -> bool:
    if right.endswith(".*") and op in ("==", "!="):
        match = (left + ".").startswith(right[:-1])
        return match if op == "==" else not match
    a, b = _version_key(left), _version_key(right)
    n = max(len(a), len(b))
    a, b = a + (0,) * (n - len(a)), b + (0,) * (n - len(b))
    if op == "~=":
        return a >= b and a[:len(_version_key(right)) - 1] == b[:len(_version_key(right)) - 1]
    return {"==": a == b, "===": a == b, "!=": a != b, "<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]


def version_in(version: str, spec: str) -> bool:
    """version against a PEP 440 specifier (">=3.10, <3.13"), or a Poetry one ("^3.11", "~3.10", "||")."""
    for alt in spec.split("||"):
        ok = True
        for part in [p.strip() for p in alt.split(",") if p.strip() and p.strip() != "*"]:
            m = re.match(r"(\^|~=|~|===|==|!=|<=|>=|<|>|=)?\s*(.+)", part)
            op, v = m.group(1) or "==", m.group(2)
            nums = [int(x) for x in re.findall(r"\d+", v)]
            if op in ("^", "~"):
                i = next((i for i, x in enumerate(nums) if x != 0), len(nums) - 1) if op == "^" else min(1, len(nums) - 1)
                upper = ".".join(map(str, nums[:i] + [nums[i] + 1]))
                ok = ok and _compare_version(version, ">=", v) and _compare_version(version, "<", upper)
            else:
                ok = ok and _compare_version(version, "==" if op == "=" else op, v)
        if ok:
            return True
    return False


def eval_marker(marker: str | None, env: dict) -> bool:
    """A PEP 508 environment marker (no `packaging` on the host). Unknown parts count as true."""
    if not marker:
        return True
    tokens = re.findall(r"""\(|\)|'[^']*'|"[^"]*"|===|==|!=|<=|>=|~=|<|>|\bnot\s+in\b|\bin\b|\band\b|\bor\b|[A-Za-z_][A-Za-z0-9_.]*""", marker)
    pos = 0

    def peek():
        return tokens[pos] if pos < len(tokens) else None

    def take():
        nonlocal pos
        pos += 1
        return tokens[pos - 1]

    def value(t):
        return t[1:-1] if t[:1] in "'\"" else env.get(t)

    def atom():
        if peek() == "(":
            take()
            r = expr()
            take()
            return r
        left_tok, op, right_tok = take(), take(), take()
        left, right = value(left_tok), value(right_tok)
        if left is None or right is None:
            return True
        op = re.sub(r"\s+", " ", op)
        if op in ("in", "not in"):
            return (left in right) == (op == "in")
        versionish = {"python_version", "python_full_version", "platform_release", "implementation_version"}
        if left_tok in versionish or right_tok in versionish:
            return _compare_version(left, op, right)
        return {"==": left == right, "!=": left != right, "<": left < right, "<=": left <= right,
                ">": left > right, ">=": left >= right, "===": left == right, "~=": left == right}[op]

    def conj():
        r = atom()
        while peek() == "and":
            take()
            r = atom() and r
        return r

    def expr():
        r = conj()
        while peek() == "or":
            take()
            r = conj() or r
        return r

    try:
        return expr()
    except Exception:
        return True


def wheel_fits(filename: str, minor: str) -> bool:
    """Does a wheel install on CPython `minor` ("3.13"), Linux x86_64?"""
    m = re.match(r"^.+?-.+?(-\d[^-]*)?-([^-]+)-([^-]+)-([^-]+)\.whl$", filename)
    if not m:
        return False
    pys, abis, plats = m.group(2).split("."), m.group(3).split("."), m.group(4).split(".")
    if not any(p == "any" or (p.endswith("x86_64") and "linux" in p and not p.startswith("musllinux")) for p in plats):
        return False
    xy = minor.replace(".", "")
    for t in pys:
        for a in abis:
            if t in ("py3", f"py{xy}", "py2.py3") and a in ("none", "abi3"):
                return True
            if t == f"cp{xy}" and (a.startswith(f"cp{xy}") or a in ("abi3", "none")):
                return True
            if a == "abi3" and re.fullmatch(r"cp3\d+", t) and int(t[3:]) <= int(minor.split(".")[1]):
                return True
    return False


def _req_parts(req: str) -> tuple[str, list[str], str | None]:
    """'Foo[bar] (>=1) ; marker' -> ('foo', ['bar'], 'marker')."""
    spec, _, marker = req.partition(";")
    m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[([^\]]*)\])?", spec)
    extras = [e.strip() for e in (m.group(3) or "").split(",") if e.strip()] if m else []
    return (normalize_name(m.group(1)) if m else "", extras, marker.strip() or None)


def lock_graph(project: Project, manager: str) -> dict | None:
    """The lock as a graph: {'packages': {name: [entry]}, 'roots': [edge], 'requires_python': str}.
    entry: {'version', 'wheels': [filename], 'sdist': bool, 'source': str, 'deps': [edge], 'extras': {x: [edge]},
            'unhashed': [filename, or 'sdist']};
    edge: (name, marker, extras, version or None, python constraint or None)."""
    lock = project.path / LOCK_FILES[manager]
    if not lock.exists():
        return None
    data = tomllib.loads(lock.read_text())
    pkgs: dict[str, list[dict]] = {}
    roots: list[tuple] = []
    if manager == "uv":
        def edges(lst):
            return [(normalize_name(d["name"]), d.get("marker"), d.get("extra", []), d.get("version"), None) for d in lst]
        for p in data.get("package", []):
            src = p.get("source", {})
            if "editable" in src or "virtual" in src:
                roots += edges(p.get("dependencies", []))
                continue
            pkgs.setdefault(normalize_name(p["name"]), []).append({
                "version": p.get("version", "?"), "source": next(iter(src), "?"),
                "wheels": [(w.get("url") or w.get("filename") or w.get("path", "")).rsplit("/", 1)[-1] for w in p.get("wheels", [])],
                "sdist": "sdist" in p, "deps": edges(p.get("dependencies", [])),
                "extras": {x: edges(ds) for x, ds in p.get("optional-dependencies", {}).items()},
                "unhashed": [(w.get("url") or w.get("filename") or w.get("path", "")).rsplit("/", 1)[-1]
                             for w in p.get("wheels", []) if not w.get("hash")]
                            + (["sdist"] if "sdist" in p and not p["sdist"].get("hash") else [])})
        return {"packages": pkgs, "roots": roots, "requires_python": data.get("requires-python", "")}
    if manager == "pylock":
        for p in data.get("packages", []):
            name = normalize_name(p["name"])
            roots.append((name, p.get("marker"), [], None, None))
            pkgs.setdefault(name, []).append({
                "version": p.get("version", "?"), "source": "git" if "vcs" in p else "directory" if "directory" in p else "registry",
                "wheels": [(w.get("name") or w.get("url") or w.get("path", "")).rsplit("/", 1)[-1] for w in p.get("wheels", [])],
                "sdist": "sdist" in p, "deps": [], "extras": {},
                "unhashed": [(w.get("name") or w.get("url") or w.get("path", "")).rsplit("/", 1)[-1]
                             for w in p.get("wheels", []) if not (w.get("hashes") or {}).get("sha256")]
                            + (["sdist"] if "sdist" in p and not (p["sdist"].get("hashes") or {}).get("sha256") else [])})
        return {"packages": pkgs, "roots": roots, "requires_python": data.get("requires-python", "")}
    # poetry
    def poetry_edges(deps: dict, keep_optional: bool = False):
        out = []
        for n, spec in deps.items():
            specs = spec if isinstance(spec, list) else [spec]
            for s in specs:
                s = s if isinstance(s, dict) else {}
                if s.get("optional") and not keep_optional:
                    continue
                out.append((normalize_name(n), s.get("markers"), s.get("extras", []), None, s.get("python")))
        return out
    for p in data.get("package", []):
        files = [f["file"] for f in p.get("files", [])]
        deps = p.get("dependencies", {})
        optional = {e[0]: e for e in poetry_edges(deps, keep_optional=True)}
        extras = {x: [optional.get(_req_parts(r)[0], (_req_parts(r)[0], None, [], None, None)) for r in reqs]
                  for x, reqs in p.get("extras", {}).items()}
        pkgs.setdefault(normalize_name(p["name"]), []).append({
            "version": p.get("version", "?"), "source": (p.get("source") or {}).get("type", "registry"),
            "wheels": [f for f in files if f.endswith(".whl")], "sdist": any(not f.endswith(".whl") for f in files),
            "deps": poetry_edges(deps), "extras": extras})
    proj = project.pyproject.get("project", {})
    if "dependencies" in proj:
        roots = [(n, mk, ex, None, None) for n, ex, mk in map(_req_parts, proj["dependencies"])]
    else:
        roots = poetry_edges({k: v for k, v in project.pyproject.get("tool", {}).get("poetry", {}).get("dependencies", {}).items() if k != "python"})
    return {"packages": pkgs, "roots": roots, "requires_python": data.get("metadata", {}).get("python-versions", "")}


def needed_packages(graph: dict, minor: str) -> dict[str, dict]:
    """The locked packages the node's environment installs on Linux x86_64 with CPython `minor`."""
    env = dict(LINUX_X86_64, python_version=minor, python_full_version=f"{minor}.0")

    def applies(marker, python):  # python: Poetry's per-dependency constraint
        return (python is None or version_in(env["python_full_version"], python)) and eval_marker(marker, env)

    needed: dict[str, dict] = {}
    todo = list(graph["roots"])
    seen_extras: set = set()
    while todo:
        name, marker, extras, version, python = todo.pop()
        if not applies(marker, python):
            continue
        entries = graph["packages"].get(name, [])
        entry = next((e for e in entries if version is None or e["version"] == version), entries[0] if entries else None)
        if entry is None:
            continue
        if name not in needed:
            needed[name] = entry
            todo += entry["deps"]
        for x in extras:
            if (name, x) not in seen_extras:
                seen_extras.add((name, x))
                todo += entry["extras"].get(x, [])
    return needed


def source_builds(graph: dict, minor: str) -> tuple[list[str], list[str]]:
    """(built from source, not installable at all) for CPython `minor`."""
    source, impossible = [], []
    for name, e in sorted(needed_packages(graph, minor).items()):
        if any(wheel_fits(w, minor) for w in e["wheels"]):
            continue
        if e["sdist"] or e["source"] in ("git", "directory", "editable"):
            source.append(name)
        else:
            impossible.append(name)
    return source, impossible


def python_choices(graph: dict, nixpkgs: str) -> list[tuple[str, list[str], list[str]]]:
    """Per Python the pinned nixpkgs has and the lock allows: (minor, source builds, not installable)."""
    _, available = NIXPKGS_PYTHONS.get(nixpkgs, (None, []))
    rp = graph["requires_python"]
    return [(m, *source_builds(graph, m)) for m in available if not rp or version_in(f"{m}.0", rp) or version_in(f"{m}.99", rp)]


def target_python(project: Project) -> tuple[str | None, str]:
    """(minor, how): the Python the flake will use."""
    tool = project.tool
    minor = _python_minor(tool.get("python", ""))
    if minor:
        return minor, f'[tool.reproflow].python = "{tool["python"]}"'
    nixpkgs = tool.get("nixpkgs", DEFAULT_NIXPKGS)
    default = NIXPKGS_PYTHONS.get(nixpkgs, (None, []))[0]
    return default, f"python3 of {nixpkgs} (no [tool.reproflow].python)"


def check_python_wheels(project: Project, manager: str, add) -> None:
    """Which locked packages install from wheels for the flake's Python, and whether another would need fewer builds."""
    graph = lock_graph(project, manager)
    minor, how = target_python(project)
    if graph is None or minor is None:
        return
    rp = graph["requires_python"]
    if rp and not (version_in(f"{minor}.0", rp) or version_in(f"{minor}.99", rp)):
        add("ERROR", "python", f"{LOCK_FILES[manager]} is for Python {rp}, the flake uses {minor} ({how}): "
                               f"set [tool.reproflow].python")
        return
    source, impossible = source_builds(graph, minor)
    n = len(needed_packages(graph, minor))
    for name, e in sorted(needed_packages(graph, minor).items()):
        # uv2nix fetches a file without a hash with builtins.fetchurl, which pure evaluation refuses
        fitting = [w for w in e["wheels"] if wheel_fits(w, minor)]
        missing = [w for w in fitting if w in e.get("unhashed", [])] or (
            ["sdist"] if not fitting and "sdist" in e.get("unhashed", []) else [])
        if missing:
            add("ERROR", LOCK_FILES[manager], f"{name} {e['version']}: no hash for {', '.join(urllib.parse.unquote(w) for w in missing)}, so Nix can't "
                                              "fetch it reproducibly (indexes sometimes publish hashes late); lock "
                                              "another version or lock again later")

    def outcome(src, imp):
        if not src and not imp:
            return "everything installs from wheels"
        parts = [f"{len(src)} built from source"] if src else []
        return ", ".join(parts + ([f"{len(imp)} not installable"] if imp else []))

    if impossible:
        add("ERROR", "python", f"Python {minor}: no wheel for Linux x86_64 and no source for {', '.join(impossible)}")
    if source:
        ext = TORCH_EXTENSIONS | set(project.tool.get("torch_extensions", []))
        torch_scaffold = "torch" in project.tool.get("scaffold", "")
        add("INFO", "python", f"Python {minor}: {len(source)} of {n} packages are built from source: "
                              + ", ".join(s + (" (torch extension)" if s in ext else "") for s in source)
                              + " (setuptools is added; other compiled code may need more)")
        if any(s in ext for s in source) and not torch_scaffold:
            add("ERROR", "[tool.reproflow].scaffold", f"{', '.join(s for s in source if s in ext)}: torch extensions are "
                                                      f"built only by the uv-torch scaffolds")
        archs = project.tool.get("cuda_archs", DEFAULT_CUDA_ARCHS)
        if "flash-attn" in source and not any(_version_key(a)[:1] >= (8,) for a in archs.split(";")):
            add("ERROR", "[tool.reproflow].cuda_archs", f'"{archs}": flash-attn 2 needs Ampere (8.0) or newer; add e.g. "8.0"')
    if not source and not impossible:
        add("OK", "python", f"Python {minor}: all {n} packages install from wheels")
    cuda_wheels = sorted(p for p in needed_packages(graph, minor) if re.fullmatch(r"nvidia-.*-cu1\d|nvidia-cuda-runtime", p))
    if cuda_wheels and project.tool.get("scaffold") in ("uv", "uv-torch"):
        add("WARN", "[tool.reproflow].scaffold", f"the lock installs NVIDIA's CUDA wheels ({', '.join(cuda_wheels[:3])}"
                                                 f"{', …' if len(cuda_wheels) > 3 else ''}), but scaffold "
                                                 f"'{project.tool['scaffold']}' doesn't expose their libraries: use "
                                                 "scaffold = \"uv-torch-cuda-wheel\" (or the PyTorch CPU index for a CPU-only torch)")
    choices = python_choices(graph, project.tool.get("nixpkgs", DEFAULT_NIXPKGS))
    better = [c for c in choices if (len(c[2]), len(c[1])) < (len(impossible), len(source))]
    if better:
        best = min(better, key=lambda c: (len(c[2]), len(c[1]), -_version_key(c[0])[1]))
        add("WARN", "python", f'with python = "python{best[0].replace(".", "")}" {outcome(best[1], best[2])} '
                              f"(Python {minor}: {outcome(source, impossible)}); set [tool.reproflow].python")
