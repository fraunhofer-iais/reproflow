from __future__ import annotations

import itertools
import json
import re
from pathlib import Path
from typing import Any


class SpecError(ValueError):
    pass


def load_spec(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise SpecError("top-level spec must be a JSON object")
    if data.get("kind") != "reprobench_spec":
        raise SpecError("spec must set kind='reprobench_spec'")
    return data


def _normalize_reference(reference: dict[str, Any]) -> dict[str, Any]:
    subject = reference.get("subject")
    if not isinstance(subject, dict):
        raise SpecError("reference.subject must be an object")
    flake = subject.get("flake")
    app = subject.get("app")
    if not flake or not app:
        raise SpecError("reference.subject requires both 'flake' and 'app'")

    executor = reference.get("executor")
    normalized_executor = None
    if executor is not None:
        if not isinstance(executor, dict):
            raise SpecError("reference.executor must be an object when present")
        executor_kind = executor.get("kind") or "reproflow"
        executor_subject = executor.get("subject")
        if not isinstance(executor_subject, dict):
            raise SpecError("reference.executor.subject must be an object")
        executor_flake = executor_subject.get("flake")
        executor_app = executor_subject.get("app")
        if not executor_flake or not executor_app:
            raise SpecError("reference.executor.subject requires both 'flake' and 'app'")
        normalized_executor = {
            "kind": str(executor_kind),
            "subject": {
                "flake": str(executor_flake),
                "app": str(executor_app),
            },
        }
        plugins = executor.get("plugins")
        if plugins is not None:
            if not isinstance(plugins, list) or not all(
                isinstance(p, dict) and p.get("flake") and p.get("app") for p in plugins
            ):
                raise SpecError("reference.executor.plugins must be a list of {'flake', 'app'} objects")
            normalized_executor["plugins"] = [{"flake": str(p["flake"]), "app": str(p["app"])} for p in plugins]

    invocation = reference.get("invocation") or {}
    if not isinstance(invocation, dict):
        raise SpecError("reference.invocation must be an object when present")

    args = invocation.get("args") or []
    env = invocation.get("env") or {}
    artifacts = invocation.get("artifacts") or {}
    pipeline = invocation.get("pipeline") or {}
    dependencies = invocation.get("dependencies") or {}
    workspace = invocation.get("workspace") or {}
    services = _normalize_services(invocation.get("services") or {})
    if not isinstance(args, list):
        raise SpecError("reference.invocation.args must be a list")
    if not isinstance(env, dict):
        raise SpecError("reference.invocation.env must be an object")
    if not isinstance(artifacts, dict):
        raise SpecError("reference.invocation.artifacts must be an object")
    if not isinstance(pipeline, dict):
        raise SpecError("reference.invocation.pipeline must be an object")
    if not isinstance(dependencies, dict):
        raise SpecError("reference.invocation.dependencies must be an object")
    if not isinstance(workspace, dict):
        raise SpecError("reference.invocation.workspace must be an object")

    return {
        "subject": {"flake": flake, "app": app},
        "executor": normalized_executor,
        "invocation": {
            "args": list(args),
            "env": dict(env),
            "artifacts": dict(artifacts),
            "pipeline": dict(pipeline),
            "dependencies": dict(dependencies),
            "workspace": dict(workspace),
            "services": services,
        },
    }


SERVICE_KEYS = {"app", "flake", "args", "env", "url"}


def _normalize_services(services: Any) -> dict[str, Any]:
    """invocation.services: {name: {app, flake?, args?, env?} | {url}}. A service with an app is
    started with `reproflow serve FLAKE#APP` (flake: the subject's by default) and shared by the
    cases that need the same one; a url is an endpoint someone else runs. Each case run gets
    `--service NAME=URL`."""
    if not isinstance(services, dict):
        raise SpecError("reference.invocation.services must be an object")
    out = {}
    for name, svc in services.items():
        if not isinstance(svc, dict) or not (svc.get("app") or svc.get("url")):
            raise SpecError(f"service {name!r}: needs 'app' (started with reproflow serve) or 'url' (an endpoint)")
        unknown = set(svc) - SERVICE_KEYS
        if unknown:
            raise SpecError(f"service {name!r}: unknown keys {sorted(unknown)}; allowed: {sorted(SERVICE_KEYS)}")
        out[str(name)] = {"args": list(svc.get("args") or []), "env": dict(svc.get("env") or {}),
                          **{k: str(svc[k]) for k in ("app", "flake", "url") if svc.get(k)}}
    return out


# A stack factor sets several parts of a case at once (a consistent version stack:
# dependency pins + Python + env), so they vary together instead of as a product.
STACK_PARTS = {"dependencies", "workspace", "env"}


def factor_label(value: Any) -> str:
    """How a factor value appears in case names and reports."""
    return str(value["label"]) if isinstance(value, dict) and "label" in value else str(value)


def _normalize_factors(spec: dict[str, Any]) -> list[dict[str, Any]]:
    factors = spec.get("factors") or []
    if not isinstance(factors, list):
        raise SpecError("factors must be a list when present")

    normalized = []
    for item in factors:
        if not isinstance(item, dict):
            raise SpecError("factor entries must be objects")
        name = item.get("name")
        kind = item.get("kind")
        values = item.get("values")
        if not name or not kind or not isinstance(values, list) or not values:
            raise SpecError("each factor requires name, kind, and a non-empty values list")
        if kind not in {"arg", "env", "subject", "artifact", "pipeline", "dependency", "workspace", "stack", "service"}:
            raise SpecError(f"unsupported factor kind: {kind}")
        if kind == "stack":
            for value in values:
                if not isinstance(value, dict) or not value.get("label"):
                    raise SpecError(f"stack factor {name!r}: every value is an object with a 'label'")
                unknown = set(value) - {"label"} - STACK_PARTS
                if unknown:
                    raise SpecError(f"stack factor {name!r}, value {value['label']!r}: unknown keys {sorted(unknown)}; "
                                    f"allowed: label, {', '.join(sorted(STACK_PARTS))}")
        normalized.append(
            {
                "name": name,
                "kind": kind,
                "target": item.get("target"),
                "values": values,
            }
        )
    return normalized


def _apply_factor(case: dict[str, Any], factor: dict[str, Any], value: Any) -> None:
    kind = factor["kind"]
    target = factor.get("target")

    if kind == "arg":
        if not target:
            raise SpecError(f"arg factor {factor['name']!r} requires a target like '--epochs'")
        args = case["invocation"]["args"]
        updated = []
        i = 0
        replaced = False
        while i < len(args):
            current = args[i]
            if current == target:
                updated.extend([target, str(value)])
                replaced = True
                i += 2
                continue
            updated.append(current)
            i += 1
        if not replaced:
            updated.extend([target, str(value)])
        case["invocation"]["args"] = updated
        return

    if kind == "env":
        if not target:
            raise SpecError(f"env factor {factor['name']!r} requires an environment variable target")
        case["invocation"]["env"][str(target)] = str(value)
        return

    if kind == "artifact":
        if not target:
            raise SpecError(f"artifact factor {factor['name']!r} requires an artifact target")
        case["invocation"]["artifacts"][str(target)] = value
        return

    if kind == "pipeline":
        if not target:
            raise SpecError(f"pipeline factor {factor['name']!r} requires a pipeline target")
        case["invocation"]["pipeline"][str(target)] = value
        return

    if kind == "dependency":
        if not target:
            raise SpecError(f"dependency factor {factor['name']!r} requires a dependency target")
        case["invocation"]["dependencies"][str(target)] = value
        return

    if kind == "workspace":
        if not target:
            raise SpecError(f"workspace factor {factor['name']!r} requires a workspace target")
        case["invocation"]["workspace"][str(target)] = value
        return

    if kind == "stack":
        for part in STACK_PARTS:
            for key, item in (value.get(part) or {}).items():
                case["invocation"][part][str(key)] = str(item) if part == "env" else item
        return

    if kind == "service":
        # target "NAME.app", "NAME.flake", "NAME.url" or "NAME.env.VAR"
        name, _, key = str(target or "").partition(".")
        services = case["invocation"]["services"]
        if name not in services or not key:
            raise SpecError(f"service factor {factor['name']!r}: target must be '<service>.app|flake|url|env.VAR' "
                            f"for a service in reference.invocation.services (got {target!r})")
        svc = services[name] = dict(services[name], env=dict(services[name].get("env") or {}))
        if key.startswith("env."):
            svc["env"][key[4:]] = str(value)
        elif key in {"app", "flake", "url"}:
            svc[key] = str(value)
            if key == "url":
                svc.pop("app", None)
        else:
            raise SpecError(f"service factor {factor['name']!r}: unknown service key {key!r}")
        return

    if kind == "subject":
        if target not in {"flake", "app"}:
            raise SpecError(
                f"subject factor {factor['name']!r} requires target 'flake' or 'app'"
            )
        case["subject"][target] = str(value)
        return

    raise SpecError(f"unsupported factor kind: {kind}")


def _slugify(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip())
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    return slug or "case"


def _interpolate_string(template: str, context: dict[str, str]) -> str:
    rendered = template
    for key, value in context.items():
        rendered = rendered.replace("{" + key + "}", value)
    return rendered


def _interpolate_value(value: Any, context: dict[str, str]) -> Any:
    if isinstance(value, str):
        return _interpolate_string(value, context)
    if isinstance(value, list):
        return [_interpolate_value(item, context) for item in value]
    if isinstance(value, dict):
        return {
            str(key): _interpolate_value(item, context)
            for key, item in value.items()
        }
    return value


def expand_cases(spec: dict[str, Any]) -> list[dict[str, Any]]:
    reference = _normalize_reference(spec.get("reference") or {})
    factors = _normalize_factors(spec)

    if not factors:
        return [{"name": "reference", **reference}]

    names = [factor["name"] for factor in factors]
    values_product = itertools.product(*(factor["values"] for factor in factors))

    cases: list[dict[str, Any]] = []
    for combo in values_product:
        case = {
            "subject": {
                "flake": reference["subject"]["flake"],
                "app": reference["subject"]["app"],
            },
            "executor": reference.get("executor"),
            "invocation": {
                "args": list(reference["invocation"]["args"]),
                "env": dict(reference["invocation"]["env"]),
                "artifacts": dict(reference["invocation"]["artifacts"]),
                "pipeline": dict(reference["invocation"]["pipeline"]),
                "dependencies": dict(reference["invocation"]["dependencies"]),
                "workspace": dict(reference["invocation"]["workspace"]),
                "services": {k: dict(v) for k, v in reference["invocation"]["services"].items()},
            },
            "factors": {name: factor_label(value) for name, value in zip(names, combo)},
        }
        for factor, value in zip(factors, combo):
            _apply_factor(case, factor, value)
        suffix = ",".join(f"{name}={case['factors'][name]}" for name in names)
        case["name"] = suffix or "reference"
        interpolation_context = {
            str(name): str(case["factors"][name])
            for name in names
        }
        interpolation_context["case_name"] = case["name"]
        interpolation_context["case_slug"] = _slugify(case["name"])
        case = _interpolate_value(case, interpolation_context)
        cases.append(case)
    return cases


def summarize_spec(spec: dict[str, Any]) -> dict[str, Any]:
    cases = expand_cases(spec)
    return {
        "name": spec.get("name"),
        "description": spec.get("description"),
        "case_count": len(cases),
        "reference": _normalize_reference(spec.get("reference") or {}),
        "factors": _normalize_factors(spec),
        "cases": cases,
    }
