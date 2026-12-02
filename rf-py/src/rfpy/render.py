"""Render a project's flake.nix from its reproflow spec (reproflow.spec.json).

The spec is the canonical project description a language plugin writes; the
reproflow core reads nothing else. Rendering from it (instead of from
pyproject.toml) means the flake can't disagree with what the core records.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import gpu, snippets as sr
from .gpu import DEFAULT_CUDA_ARCHS
from .common import RUN_SCRIPT_RE

SPEC_FILE = "reproflow.spec.json"


# Lock managers the uv scaffolds read through a lock adapter (uv.lock is read by
# uv2nix itself), and the lock file each reads.
LOCK_ADAPTERS = {"poetry": "poetry.lock", "pylock": "pylock.toml"}


def _applied_by(node: dict) -> str:
    """Who applies the node's profile in-process (older specs: apply_profile)."""
    return node.get("profile_applied_by") or node.get("apply_profile") or ""


def template_data(spec: dict) -> dict:
    """The scaffold templates' data for a project: what its spec says, in the
    templates' keys (spec-mode additions: spec_template_data)."""
    env, source, project = spec["environment"], spec["source"], spec["project"]
    lock = env["lock"]["file"]
    manager = env["lock"]["manager"]
    apps = [(name, node["run"]) for name, node in spec["nodes"].items()]
    # Probe apps (artifact fingerprints): after the nodes, never the default app.
    apps += [(art["probe"]["app"], art["probe"]["run"]) for art in spec["artifacts"].values() if art.get("probe")]
    profiles = []
    for name, node in spec["nodes"].items():
        profile = node.get("profile")
        if profile:
            profiles.append(dict(
                __RF_APP_NAME=name, __RF_PROFILE_NAME=profile["name"],
                __RF_PROFILE_FAMILY=",".join(profile.get("frameworks") or []) or "none",
                __RF_PROFILE_LEVEL=profile["level"],
                __RF_PROFILE_ENV=[{"__RF_ENV_KEY": k, "__RF_ENV_VAR": v} for k, v in profile["env"].items()]))
    default = spec.get("default_node") or (apps[0][0] if apps else None)
    # Launchers are named _rf_<app>.py: an app named like the project's package
    # (app "hello", package "hello") would otherwise shadow it on sys.path.
    return dict(
        __RF_PROJECT_DESCRIPTION=sr._nix_str(project.get("description") or "Reproflow project")[1:-1],  # inside "…", unescaped ({{{ }}})
        __RF_NIXPKGS=env["nixpkgs"],
        __RF_NODE_NAME=project["name"],
        __RF_NODE_VERSION=project.get("version") or "0.0.0",
        __RFPY_PROJECT_PACKAGE_NAME=project["name"],
        __RFPY_DEPS_ADAPTER=manager in LOCK_ADAPTERS,
        __RFPY_DEPS_LOCK=LOCK_ADAPTERS.get(manager, ""),
        __RFPY_DEPS_POETRY=manager == "poetry",
        __RFPY_DEPS_PYLOCK=manager == "pylock",
        __RFPY_TORCH_EXTENSIONS=list(env.get("torch_extensions", [])),
        __RFPY_CUDA_ARCHS=env.get("cuda_archs") or DEFAULT_CUDA_ARCHS,
        __RF_DEFAULT_APP=default,
        __RF_SOURCE_DATE_EPOCH="",
        __RFPY_SOURCE_DIR="." if source.get("layout") == "include" else source["roots"][0],
        # the source roots, plus boundary files outside them (pyproject.toml, the
        # lock, files the lock takes by path such as a vendored wheel)
        __RFPY_SOURCE_INCLUDE=list(dict.fromkeys(list(source["roots"]) + ["pyproject.toml", lock] + [
            f for f in source.get("boundary_files", [])
            if not any(f == r or f.startswith(r.rstrip("/") + "/") for r in source["roots"])])),
        __RFPY_PYTHON=env["python"],
        # [tool.reproflow].extras: the project's extras in the node environment
        __RFPY_EXTRAS=list(env.get("extras") or []),
        __RFPY_HAS_EXTRAS=bool(env.get("extras")),
        # [tool.reproflow].writable_source: nodes run a writable copy of the source
        __RFPY_WRITABLE_SOURCE=bool(env.get("writable_source")),
        __RFPY_EXTRA_BUILD_DEPS=bool(env.get("extra_build_dependencies")),
        # plain uv scaffold with CUDA wheels in the lock (jax, tensorflow, cupy, ...): their
        # libraries go on LD_LIBRARY_PATH (the torch CUDA scaffolds do this themselves)
        __RFPY_NVIDIA_WHEELS=env.get("scaffold") == "uv" and any((gpu.node_driver(n) or {}).get("min_version") for n in spec["nodes"].values()),
        # NVIDIA wheel wiring (reproflowNvidiaWheels) only where a node needs the NVIDIA driver
        __RFPY_CUDA_WHEELS=any(gpu.node_driver(n) for n in spec["nodes"].values()),
        # [tool.reproflow.tools]: nixpkgs packages on the nodes' PATH, optionally built with CUDA
        __RFPY_TOOLS=bool((env.get("tools") or {}).get("packages")),
        __RFPY_TOOL_LIST=list((env.get("tools") or {}).get("packages") or []),
        __RFPY_TOOLS_CUDA=bool((env.get("tools") or {}).get("cuda")),
        __RFPY_TOOLS_CUDA_PACKAGES=(env.get("tools") or {}).get("cuda_packages") or "",
        __RFPY_TOOLS_CUDA_CAPS=[c for c in re.split(r"[;,\s]+", env.get("cuda_archs") or DEFAULT_CUDA_ARCHS) if c],
        __RF_RUNTIME_PROFILES=profiles,
        __RF_APPS_INSTALL=[dict(
            __RF_APP_NAME=name, __RFPY_MODULE_NAME=run.split(":", 1)[0], __RFPY_MODULE_FILENAME=f"_rf_{name}.py",
            __RFPY_FUNC_NAME=run.split(":", 1)[-1], __RFPY_SOURCE_RELPARENT="entrypoints",
            # a script path: run like `python script.py` (runpy) instead of importing a function
            __RFPY_SCRIPT=run if re.fullmatch(RUN_SCRIPT_RE, run) else "",
            # apply_profile = "launcher": the launcher calls rf.apply_profile() before the target
            __RFPY_LAUNCHER_PROFILE=_applied_by(spec["nodes"].get(name) or {}) == "launcher")
        for name, run in apps],
    )


def spec_template_data(spec: dict, data: dict) -> dict:
    """Add what the spec declares to rfpy's template data (the spec-mode sections
    of the uv scaffolds, see _partials/__RF_APP_WRAPPER.mustache)."""
    caller_cwd = spec["environment"].get("wrapper_cwd") != "source"
    probes = {art["probe"]["app"] for art in spec["artifacts"].values() if art.get("probe")}
    remote = sr.remote_inputs(spec)
    for app in data["__RF_APPS_INSTALL"]:
        name = app["__RF_APP_NAME"]
        node = spec["nodes"].get(name) or {}
        # the node's env (profile + seed binding), baked into its wrapper
        extra = " ".join(f"{k}={v}" for k, v in (node.get("env") or {}).items())
        for v in (node.get("env") or {}).values():
            if not SAFE_ENV_VALUE.match(v):
                raise SystemExit(f"rfpy: env value {v!r} is not safe to bake")
        if extra:
            app["__RF_APP_ENV"] = extra
        declared = sr.declared_env(node)
        if declared:
            app["__RF_APP_PASSTHROUGH"] = "\n".join(
                "  " + line for line in [sr.PASSTHROUGH_COMMENT] + [sr.PASSTHROUGH_LINE.format(v=v) for v in declared])
        app["__RF_APP_CALLER_CWD"] = caller_cwd
        pre = ""
        driver = gpu.node_driver(node)
        if driver:
            pre += sr.DRIVER_BRIDGE
            needed_by = driver.get("needed_by", "")
            if re.fullmatch(r"[0-9.]+", driver.get("min_version", "")) and re.fullmatch(r"CUDA [0-9.]+", needed_by):
                pre += sr.DRIVER_CHECK.replace("@MIN@", driver["min_version"]).replace("@CUDA@", needed_by.split()[1])
        pre += sr.NODE_CACHE.replace("@APP@", name)
        if name in remote:
            pre += sr.artifact_env_snippet(spec, name)
        app["__RF_APP_PRE_MODE"] = pre
        app["__RFPY_PROBE"] = name in probes
    labels = {
        "org.opencontainers.image.title": spec["project"]["name"],
        "org.opencontainers.image.version": spec["project"]["version"],
        "dev.reproflow.spec-digest": spec["spec_digest"],
        "dev.reproflow.source-digest": spec["source"]["digest"],
        "dev.reproflow.uv-lock-sha256": spec["environment"]["lock"]["sha256"] or "",
        "dev.reproflow.nodes": ",".join(spec["nodes"]),
    }
    for name, node in spec["nodes"].items():
        if node["profile"]:
            labels[f"dev.reproflow.profile.{name}"] = node["profile"]["name"]
    data.update(
        __RF_ARTIFACTS_LET=(sr.artifacts_nix(spec, "        ") + "\n") if remote else "",
        __RF_IMAGE_TAG=spec["container"]["image"].split(":", 1)[1],
        __RF_IMAGE_FILES="\n" + sr.IMAGE_EXTRA_COMMANDS,
        __RF_IMAGE_LABELS="\n          Labels = {" + "".join(f'\n            "{k}" = "{v}";' for k, v in labels.items())
                          + "\n          };",
    )
    return data


SAFE_ENV_VALUE = re.compile(r"^[A-Za-z0-9_:./,+=-]*$")


def render_from_spec(project_dir: str | Path, out: str | Path | None = None) -> Path:
    """Write flake.nix for the project from its reproflow.spec.json."""
    project_dir = Path(project_dir).resolve()
    spec = json.loads((project_dir / SPEC_FILE).read_text())
    scaffold = spec["environment"]["scaffold"]
    if scaffold not in SPEC_SCAFFOLDS:
        raise SystemExit(f"rfpy: scaffold {scaffold!r} isn't supported (one of {sorted(SPEC_SCAFFOLDS)})")
    out = Path(out or project_dir / "flake.nix")
    render_template(scaffold, spec_template_data(spec, template_data(spec)), out)
    return out


def render_template(scaffold: str, data: dict, out: Path) -> None:
    """Render a scaffold's templates with rf-render (mustache) into out."""
    template_root = os.environ.get("RFPY_TEMPLATE_DIR")
    if not template_root:
        raise SystemExit("rfpy: RFPY_TEMPLATE_DIR is not set (the scaffold templates)")
    # mustache finds partials only next to the template: a scaffold's own files over the shared
    # _partials, joined in a temporary directory (no symlinks in the repository, which don't
    # survive every way of getting it, e.g. a ZIP download)
    root = Path(template_root).resolve()
    with tempfile.TemporaryDirectory(prefix="rfpy-templates-") as tmp:
        for d in (root / "_partials", root / scaffold):
            for f in d.glob("*.mustache"):
                shutil.copyfile(f, Path(tmp) / f.name)
        p = subprocess.run([os.environ.get("RF_RENDER_BIN", "rf-render"), tmp, str(out)],
                           input=json.dumps(data), capture_output=True, text=True)
    if p.returncode != 0:
        raise SystemExit(f"rfpy: rf-render failed ({p.returncode}):\n{p.stderr}")


# The scaffolds whose templates have the spec-mode sections.
SPEC_SCAFFOLDS = {"uv", "uv-torch", "uv-torch-cuda-wheel", "uv-torch-cuda-nixpkgs"}
