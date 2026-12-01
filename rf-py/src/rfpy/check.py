"""`rfpy check`: language-level findings (the core adds spec, git and derived-file checks)."""
from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
from pathlib import Path

from .snippets import DATASETS_FOLLOWS_SYMLINKS, HF_TYPES, LEGACY_SENTENCE_TRANSFORMERS, _version_key
from . import profiles, services
from .common import APPLY_PROFILE_CHOICES, RUN_SCRIPT_RE, ARTIFACTS_LOCK, KNOWN_TEMPLATES, BINDING_KEYS, BUILTIN_ADDONS, DATASET_BUILDERS, DECORATORS_ADDON, HF_REPO, HF_REVISION, LEGACY_TOOL_KEYS, LOCK_COMMANDS, NETWORK_MODES, PROFILE_LEVELS, RUNTIME_ADDON, RUNTIME_ENTRY_POINTS, SDK_MODULE, SDK_PACKAGE, WRAPPER_CWD_CHOICES, _dotted, _io_table, _size, builtin_addon_version, sha256_file
from .source import _call_name, _calls, _defines_cli_flag, _imports, _mentions_string, _unseeded_dataloaders, _writes_next_to_code, find_function
from .lockfiles import check_poetry_lock, check_pylock
from .artifacts import locked_entry, pinned_artifacts, read_artifact_lock, remote_artifacts, url_artifacts
from .wheels import check_python_wheels
from . import gpu

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .project import Project


def check(project: Project) -> list[dict]:
    out: list[dict] = []

    def add(level, where, msg):
        out.append({"level": level, "where": where, "msg": msg})

    tool = project.tool
    nodes = tool.get("nodes") or {}
    for where, msg in project.decorator_problems:
        add("ERROR", where, msg)
    for name, decl in project.decorated.items():
        add("OK" if name not in (project.authored.get("nodes") or {}) else "INFO", f"nodes.{name}",
            f"declared by {decl['_where']}" + ("" if name not in (project.authored.get("nodes") or {})
                                               else "; pyproject.toml overrides it key by key"))
    if not nodes:
        add("ERROR", "[tool.reproflow.nodes]", "no nodes declared - nothing to run")
    try:
        roots = project.source_roots()
    except ValueError as e:
        add("ERROR", "[tool.reproflow.source]", str(e))
        return out
    boundary = set(project.boundary_files(roots))
    missing = [r for r in roots if not (project.path / r).exists()]
    if missing:
        add("ERROR", "[tool.reproflow.source]", f"listed but missing: {missing}")
    cwd = tool.get("wrapper_cwd", "caller")
    if cwd not in WRAPPER_CWD_CHOICES:
        add("ERROR", "[tool.reproflow].wrapper_cwd", f"must be one of {WRAPPER_CWD_CHOICES}, got {cwd!r}")
    elif cwd == "source":
        add("INFO", "[tool.reproflow].wrapper_cwd", "'source': apps run in their source directory, relative paths "
                                                    "resolve there (outputs need absolute paths)")

    # Only checks that need Python knowledge live here. Anything visible in the
    # canonical spec (e.g. artifact references) is checked by the reproflow core.
    targets: dict[str, tuple[Path, str]] = {}  # node -> (module file, function)
    for name, node in nodes.items():
        where = f"nodes.{name}"
        target = node.get("run", "")
        hit = None
        if re.fullmatch(RUN_SCRIPT_RE, target or ""):
            hit = project.script_file(target)
            if hit is None:
                add("ERROR", where, f"script {target!r} not found in the source dir "
                                    f"({'the project root' if project.flat_layout else roots[0] if roots else '?'})")
            elif hit.relative_to(project.path).as_posix() not in boundary:
                add("ERROR", where, f"{hit.relative_to(project.path)} is not in the source boundary {roots}")
            else:
                add("OK", where, f"run target: script {target} (run like `python {target}`)")
                targets[name] = (hit, None)
        elif not re.fullmatch(r"[\w.]+:\w+", target or ""):
            add("ERROR", where, f"run must look like 'module.path:function' or a script path 'dir/script.py' (got {target!r})")
        else:
            module, func = target.split(":")
            candidates = [project.path / r / (module.replace(".", "/") + ext)
                          for r in project.module_search_dirs(roots) for ext in (".py", "/__init__.py")]
            hit = next((c for c in candidates if c.exists()), None)
            locked = project.locked_packages()
            dist = next((d for d in locked if d.replace("-", "_").lower() == module.split(".")[0].lower()), None)
            if hit is None and dist:
                # a tool from a dependency (e.g. `lm_eval.__main__:cli_evaluate` from lm-eval): it runs
                # from the node environment, its code is pinned by the lock, not the source boundary
                add("INFO", where, f"run target {target} comes from the locked package {dist} "
                                   f"{locked[dist] if isinstance(locked[dist], str) else ''}".rstrip()
                                   + " (not from the project's source)")
            elif hit is None:
                add("ERROR", where, f"module '{module}' not found under {project.module_search_dirs(roots)}")
            elif hit.relative_to(project.path).as_posix() not in boundary:
                add("ERROR", where, f"{hit.relative_to(project.path)} is not in the source boundary {roots}")
                hit = None
            elif not find_function(hit, func):
                add("ERROR", where, f"function '{func}' not defined in {hit.relative_to(project.path)}")
                hit = None
            else:
                add("OK", where, f"run target {target} found")
                targets[name] = (hit, func)
        how = node.get("apply_profile", "code")
        if how not in APPLY_PROFILE_CHOICES:
            add("ERROR", where, f"apply_profile must be one of {list(APPLY_PROFILE_CHOICES)} (got {how!r})")
        declared = node.get("profile")
        level = profiles.canonical_level(declared)
        if level is None:
            add("INFO", where, "no profile - runs with the scaffold baseline env only")
        elif level not in PROFILE_LEVELS:
            add("ERROR", where, f"unknown profile {declared!r}; expected one of {PROFILE_LEVELS} (today's rfpy ignores this silently)")
        elif declared != level:
            add("INFO", where, f"profile '{declared}' is the name before rf-py 0.0.5; it means '{level}' "
                               f"(levels: {' < '.join(PROFILE_LEVELS)})")
        template = node.get("template")
        if template and template not in KNOWN_TEMPLATES:
            add("WARN", where, f"unknown template {template!r}; one of {KNOWN_TEMPLATES} (a description of the node's role)")
        if level in PROFILE_LEVELS:
            try:
                frameworks, how = project.node_frameworks(node, lambda key: f"[tool.reproflow.nodes.{name}].{key}")
                raw_threads = node.get("threads", tool.get("threads", profiles.HOST_THREADS))
                threads = profiles.normalize_threads(raw_threads)
                profiles.env_for(frameworks, level, threads)
                add("INFO", where, f"profile '{level}' over {', '.join(frameworks) or 'no framework'} ({how})")
                eff = profiles.effective_threads(level, threads)
                if eff == profiles.HOST_THREADS and level in profiles.SEEDING_LEVELS and \
                        any(f in profiles._BLAS for f in frameworks):
                    add("INFO", where, "threads = \"host\": threaded sums can differ between hosts with different CPU "
                                       "counts; if reprobench shows that, set threads = N ([tool.reproflow] or the node: "
                                       "identical on hosts with >= N CPUs, at the cost of capping parallelism)")
                elif isinstance(eff, int):
                    add("INFO", where, f"{eff} thread(s)" + (" (serial)" if level == "serial" else
                                                             f": identical on hosts with >= {eff} CPUs"))
                for fw, what in parameter_frameworks(project, frameworks, level):
                    add("INFO", where, what)
                for severity, what in framework_integrations(project, node, frameworks, level, tool):
                    add(severity, where, what)
            except (ValueError, profiles.ProfileConflict) as e:
                add("ERROR", where, f"profile '{level}': {e}")

        seed = node.get("seed")
        if seed is not None and not isinstance(seed, dict):
            add("ERROR", where, 'seed must be a table: { env = "RF_SEED" } or { arg = "--seed" }')
        elif isinstance(seed, dict):
            if bool(seed.get("env")) == bool(seed.get("arg")):
                add("ERROR", where, "seed needs exactly one of 'env' or 'arg'")
            elif seed.get("arg") and hit and not any(
                    _defines_cli_flag(project.path / f, seed["arg"]) for f in boundary if f.endswith(".py")):
                add("WARN", where, f"seed is bound to {seed['arg']}, but no source file defines add_argument('{seed['arg']}')")
        options = node.get("options")
        if options is not None and not (isinstance(options, dict) and isinstance(options.get("env", []), list)):
            add("ERROR", where, 'options must be a table like { env = ["CUDA_VISIBLE_DEVICES"] }')
        if "network" in node:
            if node["network"] not in NETWORK_MODES:
                add("ERROR", where, f"network must be one of {list(NETWORK_MODES)} (replays answer from a recording: "
                                    f"`reproflow run RUNLOG`), got {node['network']!r}")
            elif node["network"] == "off":
                add("INFO", where, "network = 'off': runs don't observe which hosts the node contacts")
            else:
                add("INFO", where, f"network = {node['network']!r}: its HTTP(S) traffic goes through reproflow's proxy"
                                   + (" and is recorded next to the runlog (prompts and answers included; credentials never)"
                                      if node["network"] == "record" else ", which notes what it contacts"))
        check_node_io(project, node, where, boundary, add)
        check_interface(project, node, where, hit, add)
        services.check_service_node(project, name, node, nodes, targets.get(name), add)

    check_undeclared_artifacts(project, nodes, add)
    check_copied_decorators(project, add)
    check_addons(project, nodes, targets, roots, add)
    check_source_writes(project, add)
    check_remote_artifacts(project, boundary, add)

    scripts = project.metadata("scripts", {})[0]
    if scripts:
        expected = {n: node.get("run") for n, node in nodes.items()}
        if dict(scripts) == expected:
            add("INFO", "[project.scripts]", "mirrors the nodes exactly (optional pip export) - OK")
        else:
            add("WARN", "[project.scripts]", f"differs from [tool.reproflow.nodes]: {dict(scripts)} vs {expected}")
    for key in LEGACY_TOOL_KEYS:
        if key in tool:
            add("WARN", f"[tool.reproflow.{key}]", "legacy rfpy key - a second source of truth; nodes replace it")
    if (project.path / "reproflow.ux.json").exists():
        add("WARN", "reproflow.ux.json", "second authoring surface; move node metadata into [tool.reproflow.nodes]")
    if (project.path / "spec.json").exists():
        add("WARN", "spec.json", "old rfpy spec (read back as input by rfpy); superseded by reproflow.spec.json")

    if tool.get("scaffold") == "pip":
        add("ERROR", "[tool.reproflow].scaffold", "'pip' installs the versions nixpkgs has, not the ones you pinned: "
                                                  "remove it and lock with pip instead (dependencies = \"pylock\", "
                                                  f"`{LOCK_COMMANDS['pylock']}`)")
    try:
        manager, origin = project.dependency_manager()
    except ValueError as e:
        add("ERROR", "[tool.reproflow].dependencies", str(e))
        return out
    if manager in ("poetry", "pylock"):
        (check_poetry_lock if manager == "poetry" else check_pylock)(project, origin, add)
        check_python_wheels(project, manager, add)
        return out
    for dep in project.lock_path_sources_outside():
        add("ERROR", project.lock_file, f"{dep} is a local path outside the project; the build only sees the project "
                                       "directory. Move it into the project (or make the project the uv workspace "
                                       "root that contains both), or depend on a built wheel or a git URL instead")
    lock = project.path / "uv.lock"
    if not lock.exists():
        add("ERROR", "uv.lock", "missing - run `uv lock`")
    elif shutil.which("uv"):
        res = subprocess.run(["uv", "lock", "--check"], cwd=project.path, capture_output=True, text=True, timeout=120)
        if res.returncode == 0:
            add("OK", "uv.lock", "up to date with pyproject.toml")
            check_lock_conflicts(lock, add)
        else:
            add("ERROR", "uv.lock", "out of date with pyproject.toml - run `uv lock`")
    else:
        add("WARN", "uv.lock", "uv not found; cannot verify the lock is up to date")
    check_python_wheels(project, manager, add)
    check_gpu_arch(project, nodes, add)
    return out


def check_lock_conflicts(lock: Path, add) -> None:
    """uv.lock with declared conflicts (extras that need different versions of one package):
    uv resolves them into forks, which uv2nix (the flake's lock reader) can't build."""
    text = lock.read_text()
    if not re.search(r"^conflicts = \[", text, re.M):
        return
    names = re.findall(r'^name = "([^"]+)"', text, re.M)
    forked = sorted({n for n in names if names.count(n) > 1})
    add("ERROR", "uv.lock", "declares conflicting extras ([tool.uv] conflicts), so packages are locked in several versions"
                            + (f" ({', '.join(forked[:6])}{', ...' if len(forked) > 6 else ''})" if forked else "")
                            + ": the flake's lock reader (uv2nix) can't build such a lock ('Conflict resolution selected "
                            "more than one conflict specifier'). Fix: a node project that depends on the package with the "
                            "extras it needs (e.g. `pkg[hf]` from PyPI), or drop the conflicting extras from this project")


def check_gpu_arch(project: Project, nodes: dict, add) -> None:
    """Locked GPU libraries without kernels for this host's GPUs: the run would fail at the first kernel."""
    gpus = gpu.host_gpus()
    if not gpus:
        return
    try:
        locked = project.locked_packages()
    except Exception:
        return
    cc = min(g["cc"] for g in gpus)
    seen = set()
    for name, version, why, fix in gpu.lock_conflicts(locked, cc):
        if why in seen:
            continue
        seen.add(why)
        remedy = (f'add `[tool.uv] constraint-dependencies = ["{fix}"]` to pyproject.toml, then `uv lock`' if fix else
                  'take the CUDA 12 builds: e.g. PyTorch from https://download.pytorch.org/whl/cu126 '
                  '([tool.uv.sources] torch = { index = "pytorch-cu126" } plus the [[tool.uv.index]]), then `uv lock`')
        # NVIDIA's libraries only run on the GPU; xgboost etc. may well run on the CPU
        severity, when = ("ERROR", "") if name.startswith("nvidia-") else ("WARN", " if the node uses the GPU")
        add(severity, "uv.lock", f"{name} {version} has no kernels for this host's GPUs ({gpu.describe(gpus)}){when}: "
                                 f"{why}. Fix: {remedy}")


def check_source_writes(project: Project, add) -> None:
    """Code that writes next to itself at import: the node's code is read-only (Nix store)."""
    if project.tool.get("writable_source"):
        return
    for f in _project_py_files(project):
        for line, what in _writes_next_to_code(f):
            add("WARN", f"{f.relative_to(project.path)}:{line}",
                f"{what} writes next to the code at import; a node's code is a read-only copy, so this fails "
                "(Read-only file system). Set writable_source = true in [tool.reproflow] (nodes run a fresh writable "
                "copy), or write to a declared output")


def hub_downloads(path: Path) -> list[tuple[int, str, str, str]]:
    """(line, call, repo type, repo) for every call that downloads a Hugging Face
    repo named by a string literal (or a module-level string constant).
    Hints for `check` only: what they miss, an offline run still catches."""
    try:
        tree = ast.parse(path.read_text(), str(path))
    except (SyntaxError, UnicodeDecodeError):
        return []
    consts = {t.id: n.value.value for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
              and isinstance(n.value.value, str) for t in n.targets if isinstance(t, ast.Name)}

    def text(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            return n.value
        return consts.get(n.id) if isinstance(n, ast.Name) else None

    def arg(call, pos, *names):
        for kw in call.keywords:
            if kw.arg in names:
                return text(kw.value)
        return text(call.args[pos]) if pos is not None and len(call.args) > pos else None

    # from_pretrained only counts on classes from Hugging Face libraries: a project's own
    # `GPT.from_pretrained(...)` (nanoGPT) is not a Hub download
    hf_modules = ("transformers", "diffusers", "peft", "sentence_transformers", "huggingface_hub", "optimum", "timm")
    hf_names = set()
    for imp in ast.walk(tree):
        if isinstance(imp, ast.ImportFrom) and (imp.module or "").split(".")[0] in hf_modules:
            hf_names.update(a.asname or a.name for a in imp.names)
        elif isinstance(imp, ast.Import):
            hf_names.update((a.asname or a.name).split(".")[0] for a in imp.names if a.name.split(".")[0] in hf_modules)

    found = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        func = _dotted(n.func)
        last = func.rsplit(".", 1)[-1]
        repo_type, repo = "model", None
        if last == "from_pretrained":
            if func.split(".")[0] not in hf_names:
                continue
            repo = arg(n, 0, "pretrained_model_name_or_path")
        elif last in ("SentenceTransformer", "CrossEncoder", "SparseEncoder"):
            repo = arg(n, 0, "model_name_or_path", "model_name")
        elif last.endswith("Embeddings") and "HuggingFace" in last:  # LangChain
            repo = arg(n, None, "model_name", "model")
        elif last == "pipeline":
            repo = arg(n, None, "model")
        elif last == "load_dataset":
            repo_type, repo = "dataset", arg(n, 0, "path")
            if repo in DATASET_BUILDERS:
                repo = None
        elif last in ("hf_hub_download", "snapshot_download"):
            repo = arg(n, 0, "repo_id")
            repo_type = arg(n, None, "repo_type") or "model"
        if repo and HF_REPO.match(repo) and not (path.parent / repo).exists():
            found.append((n.lineno, func, repo_type, repo))
    return found


def check_remote_artifacts(project: Project, boundary: set, add) -> None:
    tool, nodes = project.tool, project.tool.get("nodes") or {}
    remote = remote_artifacts(tool)
    locked = read_artifact_lock(project.path)
    packages = project.locked_packages()
    below = lambda pkg, v: any(_version_key(x) < _version_key(v)
                               for x in ([packages[pkg]] if isinstance(packages.get(pkg), str) else packages.get(pkg) or []))
    for name, decl in sorted(remote.items()):
        where = f"artifacts.{name}"
        problems = []
        if decl["type"] not in HF_TYPES:
            problems.append(f"type must be one of {sorted(HF_TYPES)}, got {decl['type']!r}")
        if not HF_REPO.match(decl["repo"]):
            problems.append(f"repo must look like 'org/name', got {decl['repo']!r}")
        if not HF_REVISION.match(decl["revision"]):
            problems.append(f"revision {decl['revision']!r}: a branch, tag or commit")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", decl["env"]):
            problems.append(f"env {decl['env']!r} must be a variable name")
        if not isinstance(decl["store"], bool):
            problems.append("store must be true or false")
        for p in problems:
            add("ERROR", where, p)
        if problems:
            continue
        entry = locked_entry(locked.get(name), decl)
        if entry is None:
            add("ERROR", where, f"{'not locked' if name not in locked else 'changed since it was locked'}: "
                                f"run `rfpy lock` ({ARTIFACTS_LOCK})")
            continue
        size = sum(f["size"] or 0 for f in entry["files"])
        pinned = "" if decl["revision"] == entry["commit"] else f" ({decl['revision']} when locked)"
        add("OK", where, f"hf {decl['type']} {decl['repo']}@{entry['commit'][:7]}{pinned}: {len(entry['files'])} files, "
                         f"{_size(size)}, " + ("in the Nix store" if decl["store"] else "verified cache (store = false)"))
        if entry["gated"] and decl["store"]:
            add("ERROR", where, "gated repo: the Nix store can't fetch it with your token; set store = false "
                                "(the node's wrapper fetches it with HF_TOKEN)")
        elif decl["store"] and size > 20e9:
            add("INFO", where, f"{_size(size)} in the Nix store (also in images you ship); store = false keeps it "
                               "in a verified cache instead")
        if decl["type"] == "model" and {"model.safetensors", "pytorch_model.bin"} <= {f["path"] for f in entry["files"]}:
            add("INFO", where, 'both model.safetensors and pytorch_model.bin are pinned; exclude = ["*.bin"] fetches half')
        users = [n for n, node in nodes.items() if name in _io_table(node.get("inputs"))]
        if not users:
            add("WARN", where, "no node lists it in its inputs, so no node gets it")
        for n, node in nodes.items():
            if name in _io_table(node.get("outputs")):
                add("ERROR", f"nodes.{n}", f"{name} is a remote artifact: it can only be an input")
            if _io_table(node.get("inputs")).get(name):
                add("ERROR", f"nodes.{n}", f"{name} is provided by reproflow (in ${decl['env']}): list it without a binding "
                                           f"(set env on the artifact to rename the variable)")
        if decl["type"] == "dataset" and below("datasets", DATASETS_FOLLOWS_SYMLINKS) and decl["store"]:
            add("INFO", where, f"datasets {packages['datasets']} skips symlinked files: the snapshot is built from copies")
    if any(remote) and below("sentence-transformers", LEGACY_SENTENCE_TRANSFORMERS):
        add("INFO", "artifacts", f"sentence-transformers {packages['sentence-transformers']} keeps its own cache: "
                                 "reproflow also sets SENTENCE_TRANSFORMERS_HOME")
    for name, decl in sorted(url_artifacts(tool).items()):
        where = f"artifacts.{name}"
        problems = []
        if not re.fullmatch(r"https?://\S+", decl["url"]):
            problems.append(f"url must be an http(s) URL, got {decl['url']!r}")
        if decl["sha256"] is not None and not re.fullmatch(r"[0-9a-f]{64}", str(decl["sha256"])):
            problems.append("sha256 must be 64 hex characters (or leave it out: `rfpy lock` computes it)")
        if decl["kind"] != "file":
            problems.append('a url artifact is one file: kind = "file" (a node unpacks an archive itself)')
        for p in problems:
            add("ERROR", where, p)
        if problems:
            continue
        entry = locked_entry(locked.get(name), decl)
        if entry is None:
            add("ERROR", where, f"{'not locked' if name not in locked else 'changed since it was locked'}: "
                                f"run `rfpy lock` ({ARTIFACTS_LOCK})")
            continue
        f = entry["files"][0]
        add("OK", where, f"url {f['path']} sha256:{f['sha256'][:12]}" + (f", {_size(f['size'])}" if f["size"] else "")
                         + (", in the Nix store" if decl["store"] else ", verified cache (store = false)"))
        if not any(name in _io_table(node.get("inputs")) for node in nodes.values()):
            add("WARN", where, "no node lists it in its inputs, so no node gets it")
        for n, node in nodes.items():
            if name in _io_table(node.get("outputs")):
                add("ERROR", f"nodes.{n}", f"{name} is a remote artifact: it can only be an input")
            if _io_table(node.get("inputs")).get(name):
                add("ERROR", f"nodes.{n}", f"{name} is provided by reproflow (in ${decl['env']}): list it without a binding")
    for name in sorted(set(locked) - set(pinned_artifacts(tool))):
        add("WARN", ARTIFACTS_LOCK, f"{name} is locked but no longer declared: run `rfpy lock`")

    declared = {(d["type"], d["repo"]): n for n, d in remote.items()}
    for rel in sorted(f for f in boundary if f.endswith(".py")):
        for line, call, repo_type, repo in hub_downloads(project.path / rel):
            name = declared.get((repo_type, repo))
            if name is None:
                suggestion = re.sub(r"[^a-z0-9]+", "_", repo.rsplit("/", 1)[-1].lower()).strip("_")
                add("WARN", f"{rel}:{line}", f'{call}("{repo}") downloads from the Hugging Face Hub at run time, unpinned '
                                             f"-> rfpy artifact add {suggestion} --hf {repo}"
                                             + (" --dataset" if repo_type == "dataset" else ""))
            elif call.rsplit(".", 1)[-1] == "load_dataset":
                add("WARN", f"{rel}:{line}", f'load_dataset("{repo}") can\'t load a Hub name offline (no datasets version can): '
                                             f'load the pinned folder: load_dataset(os.environ["{remote[name]["env"]}"])')


def _binding_text(b) -> str:
    if not isinstance(b, dict) or not b:
        return "unbound"
    where = b.get("arg") or (f"env {b['env']}" if b.get("env") else b.get("path", "?"))
    return where + (f"/{b['file']}" if b.get("file") else "")


def check_undeclared_artifacts(project: Project, nodes: dict, add) -> None:
    """Artifacts that nodes bind but nothing declares: one finding per artifact, with the
    nodes that use it and the fix that fits how those nodes are declared."""
    declared = set(project.tool.get("artifacts") or {}) | set(pinned_artifacts(project.tool))
    users: dict[str, list[str]] = {}
    for name, node in nodes.items():
        for role, verb in (("inputs", "input"), ("outputs", "output")):
            for art, b in _io_table(node.get(role)).items():
                if art not in declared:
                    users.setdefault(art, []).append(f"{name} ({verb} via {_binding_text(b)})")
    for art, used in sorted(users.items()):
        in_code = [n.split(" ")[0] for n in used if n.split(" ")[0] in project.decorated]
        if in_code:
            fix = (f'declare it where a node writes it: format="…" (or kind=, fingerprint=) on its binding in @rf.node, '
                   f'e.g. outputs={{"{art}": rf.arg("--out-dir", file="{art}.npy", format="npy")}}; '
                   f"or `rfpy artifact add {art}`")
        else:
            fix = f"`rfpy artifact add {art}` (or [tool.reproflow.artifacts.{art}])"
        add("ERROR", f"artifacts.{art}", f"used by {', '.join(used)}, but declared nowhere: {fix}")


# Frameworks without a global RNG / thread switch: apply_profile() cannot reach them, the
# code passes seed and threads as parameters. framework -> (from level, rf-py-sdk helper, why)
PARAMETER_FRAMEWORKS = {
    "xgboost": ("seeded", "xgboost_params", "takes its seed (and from `pinned` its thread count) as parameters"),
    "lightgbm": ("seeded", "lightgbm_params", "takes its seed, thread count and determinism switches as parameters"),
    "jax": ("seeded", "jax_key", "has no global RNG: keys are passed explicitly"),
    "onnxruntime": ("seeded", "onnxruntime_session_options", "takes its thread counts as session options"),
}


def parameter_frameworks(project: Project, frameworks: list[str], level: str):
    """(framework, hint) for each framework of the node whose level needs parameters the
    project's code doesn't visibly pass (no rf-py-sdk helper, no rf.seed() anywhere)."""
    wanted = [fw for fw in frameworks if fw in PARAMETER_FRAMEWORKS
              and PROFILE_LEVELS.index(level) >= PROFILE_LEVELS.index(PARAMETER_FRAMEWORKS[fw][0])]
    if not wanted:
        return []
    if not hasattr(project, "_source_text"):
        try:
            files = [project.path / f for f in project.boundary_files(project.source_roots()) if f.endswith(".py")]
        except ValueError:
            files = []
        project._source_text = "\n".join(f.read_text(errors="replace") for f in files if f.is_file())
    text = project._source_text
    out = []
    for fw in wanted:
        _, helper, why = PARAMETER_FRAMEWORKS[fw]
        if helper in text or (fw != "onnxruntime" and re.search(r"\bseed\(\s*\)", text)):
            continue
        out.append((fw, f"{fw} {why}; profile '{level}' only holds if the code passes them: "
                        f"rf.{helper}(...) from rf-py-sdk does (no use of it found)"))
    return out


def _project_py_files(project: Project) -> list[Path]:
    try:
        return [project.path / f for f in project.boundary_files(project.source_roots()) if f.endswith(".py")]
    except ValueError:
        return []


def _project_imports(project: Project, module: str) -> bool:
    pattern = re.compile(rf"^\s*(import|from)\s+{re.escape(module)}\b", re.M)
    return any(pattern.search(f.read_text(errors="replace")) for f in _project_py_files(project) if f.is_file())


RAY_RANDOM_METHODS = {"random_shuffle", "randomize_block_order", "random_sample"}


def _unseeded_ray_calls(path: Path) -> list[tuple[int, str]]:
    """Ray Data calls whose randomness only a `seed=` argument fixes (no global seed exists)."""
    try:
        tree = ast.parse(path.read_text(), str(path))
    except (SyntaxError, UnicodeDecodeError):
        return []
    out = []
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)):
            continue
        kws = {k.arg for k in n.keywords}
        name = n.func.attr
        shuffled = name == "train_test_split" and any(
            k.arg == "shuffle" and isinstance(k.value, ast.Constant) and k.value.value is True for k in n.keywords)
        if (name in RAY_RANDOM_METHODS or shuffled) and "seed" not in kws:
            out.append((n.lineno, name))
    return out


def framework_integrations(project: Project, node: dict, frameworks: list[str], level: str, tool: dict):
    """(severity, message) for frameworks whose behaviour depends on how the node is declared:
    where MLflow's store goes, how Ray's worker processes find the code, seeds Ray Data only
    takes per call. Only for frameworks the code imports itself (not ones in the lock only)."""
    out = []
    tables = [node.get(kind) for kind in ("inputs", "outputs")]
    bindings = [b for t in tables if isinstance(t, dict) for b in t.values() if isinstance(b, dict)]
    envs = {b.get("env") for b in bindings} | set((node.get("options") or {}).get("env", []))
    if "mlflow" in frameworks and _project_imports(project, "mlflow"):
        if "RF_MLFLOW_DIR" not in envs and "MLFLOW_TRACKING_URI" not in envs:
            out.append(("WARN", "MLflow writes its store (./mlflow.db, ./mlruns) into the working directory, outside "
                                "the node's outputs: declare an output directory bound to RF_MLFLOW_DIR (rf-py-sdk puts "
                                "the database and artifacts there), e.g. outputs = { mlflow = { env = \"RF_MLFLOW_DIR\", "
                                "kind = \"directory\" } }, or pass MLFLOW_TRACKING_URI as an option"))
        elif "RF_MLFLOW_DIR" in envs and level == "none":
            out.append(("INFO", "RF_MLFLOW_DIR is applied by rf.apply_profile(), at every level including 'none'"))
    if "ray" in frameworks and _project_imports(project, "ray"):
        top = str(node.get("run", "")).split(":")[0].split(".")[0]
        flat = bool(top) and ((project.path / top).is_dir() or (project.path / f"{top}.py").is_file())
        if tool.get("wrapper_cwd", "caller") == "caller" and flat:
            out.append(("WARN", f"Ray workers are new processes that import the node's modules again, with the working "
                                f"directory on their path: run from this checkout, they import ./{top} instead of the node's copy "
                                "(reproflow reports the checkout's writes as undeclared)"
                                "; set wrapper_cwd = \"source\" ([tool.reproflow]) so they find the node's code"))
        if PROFILE_LEVELS.index(level) >= PROFILE_LEVELS.index("seeded"):
            for f in _project_py_files(project):
                for line, name in _unseeded_ray_calls(f):
                    out.append(("INFO", f"{f.relative_to(project.path)}:{line}: Ray Data {name}() without seed=: "
                                        f"Ray has no global seed, so profile '{level}' can't fix it; pass seed=rf.seed()"))
    return out


def check_copied_decorators(project: Project, add) -> None:
    """Two @rf.node declarations with the same arguments: almost always one copied onto the wrong function."""
    seen: dict[str, str] = {}
    for name, decl in project.decorated.items():
        key = json.dumps({k: v for k, v in decl.items() if k not in ("_where", "run", "name")}, sort_keys=True, default=str)
        if key in seen:
            other = seen[key]
            add("WARN", f"nodes.{name}", f"{decl.get('_where', '?')} has the same arguments as node {other!r} "
                                        f"({project.decorated[other].get('_where', '?')}): copied onto the wrong function?")
        else:
            seen[key] = name


def check_node_io(project: Project, node: dict, where: str, boundary: set, add) -> None:
    sources = [project.path / f for f in boundary if f.endswith(".py")]
    unbound = []
    for role in ("inputs", "outputs"):
        raw = node.get(role)
        if raw is None:
            continue
        if isinstance(raw, list):
            unbound += [a for a in raw if isinstance(a, str)]
            continue
        if not isinstance(raw, dict):
            add("ERROR", where, f'{role} must be a list of artifact names or a table like '
                                f'{{ model = {{ arg = "--out-dir", file = "model.npy" }} }}')
            continue
        for art, b in raw.items():
            w = f"{where}.{role}.{art}"
            if not isinstance(b, dict):
                add("ERROR", w, 'binding must be a table: { arg = "--flag" }, { env = "VAR" } or { path = "…" }')
                continue
            if not b:
                unbound.append(art)
                continue
            if unknown := sorted(set(b) - set(BINDING_KEYS)):
                add("ERROR", w, f"unknown keys {unknown}; allowed: {list(BINDING_KEYS)}")
            if sum(bool(b.get(k)) for k in ("arg", "env", "path")) != 1:
                add("ERROR", w, "needs exactly one of 'arg', 'env' or 'path'")
                continue
            if b.get("file") and b.get("path"):
                add("ERROR", w, "'file' goes with 'arg' or 'env'; put it into 'path'")
            if b.get("arg") and not any(_defines_cli_flag(f, b["arg"]) for f in sources):
                add("WARN", w, f"bound to {b['arg']}, but no source file defines add_argument('{b['arg']}')")
            if b.get("env") and not any(_mentions_string(f, b["env"]) for f in sources):
                add("WARN", w, f"bound to env {b['env']}, but no source file mentions {b['env']!r}")
    unbound = [a for a in unbound if a not in pinned_artifacts(project.tool)]  # pinned, provided by reproflow
    for art in set(_io_table(node.get("inputs"))) | set(_io_table(node.get("outputs"))):
        decl = (project.tool.get("artifacts") or {}).get(art) or {}
        if decl.get("fingerprint") == "sqlite" and decl.get("kind", "file") != "file":
            add("ERROR", f"artifacts.{art}", "fingerprint = \"sqlite\" fingerprints one database file: kind = \"file\"")
        bad = [c for c in decl.get("ignore", []) if not re.fullmatch(r"[^.\s]+\.[^.\s]+", c)]
        if bad:
            add("ERROR", f"artifacts.{art}", f"ignore entries look like \"table.column\", got {bad}")
    for art in set(_io_table(node.get("inputs"))) | set(_io_table(node.get("outputs"))):
        decl = (project.tool.get("artifacts") or {}).get(art) or {}
        if decl.get("fingerprint") == "probe":
            target = decl.get("probe", "")
            if not re.fullmatch(r"[\w.]+:\w+", target):
                add("ERROR", f"artifacts.{art}", 'fingerprint = "probe" needs probe = "module:function" (a function '
                                                 "that takes the artifact's path and returns what identifies its content)")
            elif not any(find_function(project.path / r / (target.split(":")[0].replace(".", "/") + ".py"), target.split(":")[1])
                         for r in project.module_search_dirs(project.source_roots())
                         if (project.path / r / (target.split(":")[0].replace(".", "/") + ".py")).exists()):
                add("ERROR", f"artifacts.{art}", f"probe {target}: function not found in the source")
    state = sorted(set(_io_table(node.get("inputs"))) & set(_io_table(node.get("outputs"))))
    for art in state:
        decl = (project.tool.get("artifacts") or {}).get(art) or {}
        if art in unbound:
            add("WARN", where, f"{art} is state (read and written): bind it, or reproflow can't record it before and after")
        else:
            add("INFO", where, f"{art} is state (read and written): fingerprinted before and after each run"
                               + (", both snapshotted in the Nix store (snapshot = false to skip)" if decl.get("snapshot", True)
                                  else " (snapshot = false: no snapshots, so replays can't restore it)"))
    if unbound:
        add("INFO", where, f"{', '.join(unbound)}: declared without a binding, so reproflow can't locate or fingerprint "
                           f'them; bind e.g. {{ arg = "--out-dir", file = "model.npy" }}')


def check_addons(project: Project, nodes: dict, targets: dict, roots: list[str], add) -> None:
    addons = project.tool.get("addons") or {}
    for aname, addon in addons.items():
        where = f"addon {aname}"
        builtin = BUILTIN_ADDONS.get(aname)
        rel = addon.get("path")
        version = addon.get("version") or 0
        if not rel or not (project.path / rel).exists():
            add("ERROR", where, f"registered, but its file {rel!r} is missing")
            continue
        if addon.get("sha256") and sha256_file(project.path / rel) != addon["sha256"]:
            add("INFO", where, f"v{version}, modified locally since it was added (project-owned, that's fine)")
        else:
            add("OK", where, f"v{version}, unmodified ({rel})")
        if builtin is None:
            add("WARN", where, "not an addon shipped by rf-py; `check` cannot tell if it is current")
        elif version < builtin_addon_version(aname):
            add("INFO", where, f"v{builtin_addon_version(aname)} available: `rfpy addon update {aname}` shows the diff first")

    extras = project.tool.get("extras") or []
    declared_extras = set((project.pyproject.get("project", {}).get("optional-dependencies") or {}))
    if not isinstance(extras, list) or not all(isinstance(e, str) for e in extras):
        add("ERROR", "[tool.reproflow].extras", "must be a list of extra names, e.g. [\"hf\"]")
    else:
        for e in extras:
            if e not in declared_extras:
                add("ERROR", "[tool.reproflow].extras", f"{e!r} is not in [project.optional-dependencies] ({sorted(declared_extras)})")
    sdk = project.sdk_version()
    sdk_locked = bool(sdk)
    for name, node in nodes.items():
        if node.get("apply_profile") == "launcher" and not sdk_locked:
            add("ERROR", f"nodes.{name}", "apply_profile = \"launcher\" needs rf-py-sdk in the lock: `rfpy addon add reproflow`")
    if sdk:
        add("OK", "addons", f"{SDK_PACKAGE} {sdk} in the lock: runtime and decorators from {SDK_MODULE}")
        # rf-py-sdk before 0.4.0 knows only the old level names (original, exact, solid, strong):
        # given `seeded` & co. it applies nothing, silently
        try:
            old_sdk = tuple(int(x) for x in sdk.split(".")[:2]) < (0, 4)
        except ValueError:
            old_sdk = False
        new_names = sorted({n for n, node in nodes.items() if node.get("profile") in PROFILE_LEVELS and node.get("profile") != "none"})
        if old_sdk and new_names:
            add("ERROR", "addons", f"{SDK_PACKAGE} {sdk} doesn't know the level names of {', '.join(new_names)} "
                                   f"(they came with 0.4.0): its apply_profile() would apply nothing. "
                                   "`rfpy addon add reproflow` updates the lock")
        both = [a for a in (RUNTIME_ADDON, DECORATORS_ADDON) if a in addons]
        if both:
            add("INFO", "addons", f"{', '.join(both)} also as a project-owned copy: your imports decide which one runs")
    else:
        for rel in project.boundary_files(roots):
            if rel.endswith(".py") and _imports(project.path / rel, SDK_MODULE):
                add("ERROR", rel, f"imports {SDK_MODULE}, but {SDK_PACKAGE} is not in the lock: `rfpy addon add reproflow` "
                                  "adds the dependency and locks")
                break

    # served engines (llama-cpp's server) are configured by env only: no in-process actions
    engine_only = lambda node: (lambda fws: bool(fws) and set(fws) <= set(profiles.FRAMEWORK_TOOLS.values()))(
        project.node_frameworks(node, lambda key: key)[0])
    profiled = {n: node["profile"] for n, node in nodes.items()
                if profiles.canonical_level(node.get("profile")) in profiles.SEEDING_LEVELS and not engine_only(node)}
    runtime = project.addons().get(RUNTIME_ADDON)
    if profiled and runtime is None:
        level = "WARN" if "strong" in profiled.values() else "INFO"
        add(level, "addons", f"profiles of {sorted(profiled)} include in-process actions (seeds, torch determinism) "
                             "that only run if the code calls rf.apply_profile(): `rfpy addon add reproflow` adds "
                             f"{SDK_PACKAGE} (`import reproflow as rf`)")
    if runtime is not None:
        module = runtime.get("module", "<package>.reproflow_runtime")
        # Calls anywhere in the source (e.g. deep in a training function) count too;
        # record_external_profile is for projects that keep their own implementation.
        callers = {}
        for rel in project.boundary_files(roots):
            if rel.endswith(".py") and rel != runtime.get("path"):
                for n in ast.walk(ast.parse((project.path / rel).read_text())):
                    if isinstance(n, ast.Call) and _call_name(n) in RUNTIME_ENTRY_POINTS:
                        callers.setdefault(_call_name(n), f"{rel}:{n.lineno}")
        for name in profiled:
            if name not in targets:
                continue
            path, func = targets[name]
            if nodes[name].get("apply_profile") == "launcher":
                if sdk_locked:
                    add("OK", f"nodes.{name}", "the launcher calls apply_profile() before the run target (apply_profile = \"launcher\")")
                continue
            if func is None:
                if callers:
                    found = ", ".join(f"{fn}() at {where}" for fn, where in sorted(callers.items()))
                    add("OK", f"nodes.{name}", f"runtime addon called from the source: {found}")
                else:
                    add("WARN", f"nodes.{name}", f"script {path.relative_to(project.path)} never calls apply_profile(): call it "
                                                 "at the start, or set apply_profile = \"launcher\" to leave the code as it is")
                continue
            if _calls(path, func, "apply_profile"):
                add("OK", f"nodes.{name}", f"{func}() calls apply_profile()")
            elif callers:
                found = ", ".join(f"{fn}() at {where}" for fn, where in sorted(callers.items()))
                add("OK", f"nodes.{name}", f"runtime addon called from the source: {found}")
            else:
                add("WARN", f"nodes.{name}", f"{func}() in {path.relative_to(project.path)} never calls apply_profile(): "
                                             f"add `from {module} import apply_profile` and call it at the start of {func}()")

    if "strong" in profiled.values():
        skip = runtime.get("path") if runtime else None
        for rel in project.boundary_files(roots):
            if rel.endswith(".py") and rel != skip:
                for line, workers in _unseeded_dataloaders(project.path / rel):
                    if workers:
                        add("WARN", f"{rel}:{line}", "DataLoader with worker processes but without generator/worker_init_fn: "
                                                     "numpy/random in the workers are not seeded per worker; "
                                                     "use DataLoader(..., **rf.dataloader_kwargs())")
                    else:
                        add("INFO", f"{rel}:{line}", "single-process DataLoader: shuffling follows torch's global RNG, which "
                                                     "apply_profile() seeds; with num_workers > 0 add **rf.dataloader_kwargs()")


def check_interface(project: Project, node: dict, where: str, module, add) -> None:
    """The interface tables: their own consistency, the declared artifacts, and (closed) flags
    the code defines that the interface lacks."""
    from . import interface as itf
    from .source import argparse_flags
    if not itf.is_new_style(node):
        if node.get("inputs") or node.get("outputs") or node.get("seed") or node.get("options"):
            add("INFO", where, "inputs/outputs/seed/options: the older form (an open interface); "
                               "the interface tables declare every flag and variable (docs/node_interface.md)")
        return
    iface = itf.extract(node)
    for problem in itf.problems(iface):
        add("ERROR", where, problem)
    declared = set((project.tool.get("artifacts") or {}).keys()) | set(pinned_artifacts(project.tool))
    for role, art, _ in itf.data_items(iface):
        if art not in declared:
            add("ERROR", where, f"{role} {art!r}, which [tool.reproflow.artifacts] doesn't declare: `rfpy artifact add {art}`")
    mode = iface.get("interface") or "closed"
    add("INFO", where, f"interface {mode}: {len(iface['args'])} flag(s), {len(iface['env'])} variable(s)"
                       + (" - every call is checked against them" if mode == "closed" else " - extra arguments allowed (recorded)"))
    if mode == "closed" and module is not None and str(module).endswith(".py"):
        try:
            in_code = argparse_flags(module)
        except (OSError, SyntaxError):
            return
        missing = sorted(e["flag"] for e in in_code.values() if itf.find_arg(iface, e["flag"]) is None)
        if missing:
            add("WARN", where, f"the code defines {', '.join(missing)}, which the closed interface doesn't declare: "
                               "calls using them will be refused (`rfpy node arg NODE FLAG`, or --args-from-code)")
