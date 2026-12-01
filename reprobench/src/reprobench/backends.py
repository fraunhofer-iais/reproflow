"""How a case runs: directly, or (for a compiled project varied by dependency/workspace
factors) as a `reproflow variant` of the subject. Language-agnostic: what a change set means
is the subject's language plugin's business."""
from __future__ import annotations

import hashlib
import json
import tempfile
from contextlib import ExitStack
from pathlib import Path
from typing import Any

class BackendError(RuntimeError):
    pass


SUPPORTED_DIRECT_FACTOR_KINDS = {"service", "arg", "env", "subject"}
# Compiled projects (any language) can also be varied: `reproflow variant` copies the
# project and its language plugin applies the change set (dependency pins, workspace settings).
SUPPORTED_COMPILED_PROJECT_FACTOR_KINDS = {"service", "arg", "env", "subject", "dependency", "workspace", "stack"}
COMPILED_PROJECT = "compiled_project"


def resolve_subject_flake(subject_flake: str, spec_path: Path) -> Path:
    candidate = Path(subject_flake)
    if not candidate.is_absolute():
        candidate = (spec_path.parent / candidate).resolve()
    return candidate


def detect_backend(subject_flake: str, spec_path: Path) -> str:
    """compiled_project: the subject has a reproflow spec (written by any language plugin)."""
    flake_dir = resolve_subject_flake(subject_flake, spec_path)
    if flake_dir.is_dir() and (flake_dir / "reproflow.spec.json").exists():
        return COMPILED_PROJECT
    return "direct"


def supported_factor_kinds_for_backend(backend: str) -> set[str]:
    if backend == COMPILED_PROJECT:
        return SUPPORTED_COMPILED_PROJECT_FACTOR_KINDS
    return SUPPORTED_DIRECT_FACTOR_KINDS


def _case_token(case_name: str) -> str:
    return hashlib.sha256(case_name.encode("utf-8")).hexdigest()[:12]


def variant_pre_commands(case: dict[str, Any], *, spec_path: Path, source_dir: Path, variant_dir: Path,
                         change: dict[str, Any]) -> list[dict[str, Any]]:
    """`reproflow variant`: copy the subject, let its language plugin apply the change set
    (relocking), compile. reproflow comes from the case's reproflow executor (else PATH), the
    language plugin from the executor's `plugins` ([{"flake", "app"}], run with nix like the
    executor itself). reprobench never edits or relocks the subject itself."""
    executor = case.get("executor") or {}
    if executor.get("kind") == "reproflow":
        flake = resolve_subject_flake(executor["subject"]["flake"], spec_path)
        reproflow = ["nix", "run", f"{flake}#{executor['subject']['app']}", "--"]
    else:
        reproflow = ["reproflow"]
    plugins = [
        f"nix run {resolve_subject_flake(p['flake'], spec_path)}#{p['app']} --"
        for p in executor.get("plugins") or []
    ]
    if not plugins:
        raise BackendError(
            f"case {case.get('name')!r} varies the subject (`reproflow variant`), which needs its language plugin: "
            'declare it in executor.plugins, e.g. [{"flake": "../../rf-py", "app": "rfpy"}]'
        )
    return [
        {
            "command": [*reproflow, "variant", str(source_dir), "--out", str(variant_dir),
                        "--set", json.dumps(change, sort_keys=True), "--force"],
            "cwd": str(source_dir),
            "env": {"RF_PLUGINS": ";".join(plugins)},
        },
    ]


def prepare_case_execution(
    case: dict[str, Any],
    *,
    spec_path: Path,
    dry_run: bool,
    exits: ExitStack,
    persist_root: Path | None = None,
) -> dict[str, Any]:
    subject = case["subject"]
    invocation = case["invocation"]
    backend = detect_backend(subject["flake"], spec_path)

    prepared = {
        "backend": backend,
        "subject": dict(subject),
        "invocation": {
            "args": list(invocation.get("args", [])),
            "env": dict(invocation.get("env", {})),
            "artifacts": dict(invocation.get("artifacts", {})),
            "pipeline": dict(invocation.get("pipeline", {})),
            "dependencies": dict(invocation.get("dependencies", {})),
            "workspace": dict(invocation.get("workspace", {})),
            "services": dict(invocation.get("services", {})),
        },
        "pre_commands": [],
        "materialized_flake": subject["flake"],
    }

    if backend != COMPILED_PROJECT or (
        not invocation.get("dependencies") and not invocation.get("workspace")
    ):
        return prepared
    change = {key: prepared["invocation"][key] for key in ("dependencies", "workspace") if prepared["invocation"][key]}

    source_dir = resolve_subject_flake(subject["flake"], spec_path)
    variant_name = f".reprobench-{source_dir.name}-{_case_token(case['name'])}"
    if dry_run:
        planned_variant = source_dir.parent / variant_name
        prepared["materialized_flake"] = str(planned_variant)
        prepared["subject"]["flake"] = str(planned_variant)
        prepared["pre_commands"] = variant_pre_commands(case, spec_path=spec_path, source_dir=source_dir,
                                                        variant_dir=planned_variant, change=change)
        return prepared

    if persist_root is not None:
        persist_root.mkdir(parents=True, exist_ok=True)
        variant_root = persist_root
    else:
        variant_root = Path(exits.enter_context(tempfile.TemporaryDirectory(prefix="reprobench-case-")))

    variant_dir = variant_root / variant_name  # written (or replaced) by `reproflow variant`
    prepared["materialized_flake"] = str(variant_dir)
    prepared["subject"]["flake"] = str(variant_dir)
    prepared["pre_commands"] = variant_pre_commands(case, spec_path=spec_path, source_dir=source_dir,
                                                    variant_dir=variant_dir, change=change)

    return prepared
