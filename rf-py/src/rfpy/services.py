"""Service nodes and the services a node uses (rf-py side of docs/guide/services.md).

pyproject.toml:

    [tool.reproflow.nodes.llm.service]          # this node is a service (`reproflow serve .#llm`)
    port_env = "RF_SERVICE_PORT"                # the core passes its port here (default)
    ready = { http = "/health" }                # or { tcp = true } or { log = "listening" }
    start_timeout_s = 900
    protocol = "openai-chat"                    # selects the volatile fields of answers

    [tool.reproflow.nodes.answer.uses.llm]      # this node calls the service "llm"
    env = "LLM_BASE_URL"                        # gets the base URL
    node = "llm"                                # a service node of this project (found while served)
    # endpoint = "https://llm.example.org"      # or a fixed endpoint
    path = "/v1"
    # identity = "sha256:..."                   # pin what must answer; "off" to skip the check
    # record = false                            # opt out of recording (no replay)

The core knows no protocol or engine: rf-py states the volatile fields (ids, timestamps,
timings) per protocol and engine, and what the node's profile claims about determinism.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from . import profiles

DEFAULT_PORT_ENV = "RF_SERVICE_PORT"

# protocol -> response fields that differ between identical requests by design
PROTOCOL_VOLATILE = {
    "openai-chat": ["created", "id"],
    "openai-completions": ["created", "id"],
    "openai-embeddings": [],
    "http-json": [],
}

SERVICE_KEYS = {"port_env", "ready", "start_timeout_s", "protocol", "volatile_fields", "determinism"}
USES_KEYS = {"env", "node", "endpoint", "path", "identity", "record"}


def service_spec(node: dict, frameworks: list[str], level: str | None) -> dict | None:
    """The spec's nodes.<n>.service, from [tool.reproflow.nodes.<n>.service]."""
    raw = node.get("service")
    if not isinstance(raw, dict):
        return None
    protocol = raw.get("protocol", "")
    volatile = raw.get("volatile_fields")
    if volatile is None:
        volatile = sorted(set(PROTOCOL_VOLATILE.get(protocol, [])) | set(profiles.engine_volatile(frameworks)))
    out = {
        "port": {"env": raw.get("port_env", DEFAULT_PORT_ENV)},
        "ready": raw.get("ready", {"tcp": True}),
    }
    if "start_timeout_s" in raw:
        out["start_timeout_s"] = raw["start_timeout_s"]
    if protocol:
        out["protocol"] = protocol
    if volatile:
        out["volatile_fields"] = list(volatile)
    claim = raw.get("determinism") or profiles.determinism_claim(frameworks, level)
    if claim:
        out["determinism"] = claim
    return out


def uses_spec(node: dict) -> dict | None:
    """The spec's nodes.<n>.uses, from [tool.reproflow.nodes.<n>.uses.<name>]."""
    raw = node.get("uses")
    if not isinstance(raw, dict) or not raw:
        return None
    return {name: {k: u[k] for k in ("env", "node", "endpoint", "path", "identity", "record") if k in u}
            for name, u in sorted(raw.items()) if isinstance(u, dict)}


def _env_reads(path: Path) -> set[str]:
    """Env var names a module reads (os.environ[...], os.environ.get(...), os.getenv(...))."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return set()
    names = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, str):
            if ast.unparse(n.value).endswith("environ"):
                names.add(n.slice.value)
        if isinstance(n, ast.Call) and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
            f = ast.unparse(n.func)
            if f.endswith(("environ.get", "getenv", "environ.setdefault")):
                names.add(n.args[0].value)
    return names


LOCAL_URL = re.compile(r"""["'](https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0)(?::\d+)?[^"']*)["']""")
FIXED_PORT = re.compile(r"""(?:port\s*=\s*|["']--port["']\s*,\s*["']?)(\d{2,5})\b""")


def check_service_node(project, name: str, node: dict, nodes: dict, target, add) -> None:
    """Python-side checks of a service node and of the services a node uses."""
    where = f"nodes.{name}"
    module = target[0] if target else None
    reads = _env_reads(module) if module else set()
    raw = node.get("service")
    if raw is not None:
        if not isinstance(raw, dict):
            add("ERROR", where, "service must be a table ([tool.reproflow.nodes.NAME.service])")
        else:
            unknown = sorted(set(raw) - SERVICE_KEYS)
            if unknown:
                add("ERROR", f"{where}.service", f"unknown keys {unknown} (known: {sorted(SERVICE_KEYS)})")
            port_env = raw.get("port_env", DEFAULT_PORT_ENV)
            if "ready" not in raw:
                add("WARN", f"{where}.service", "no ready check: the gateway forwards once the port accepts connections "
                                                "(ready = { tcp = true }); declare { http = PATH } if the service opens its "
                                                "port before it can answer (e.g. while loading a model)")
            protocol = raw.get("protocol")
            if protocol and protocol not in PROTOCOL_VOLATILE and "volatile_fields" not in raw:
                add("INFO", f"{where}.service", f"protocol {protocol!r} is unknown to rf-py ({sorted(PROTOCOL_VOLATILE)}): "
                                                "declare volatile_fields if answers carry ids or timestamps")
            if module:
                rel = module.relative_to(project.path)
                if port_env not in reads:
                    add("ERROR", f"{where}.service", f"{rel} doesn't read {port_env}: the service must bind the port "
                                                     f"the core passes there (os.environ[{port_env!r}])")
                else:
                    add("OK", f"{where}.service", f"binds the port from {port_env}; serve it with `reproflow serve .#{name}`")
                text = module.read_text(encoding="utf-8", errors="replace")
                for m in FIXED_PORT.finditer(text):
                    add("WARN", f"{where}.service", f"{rel}: a fixed port {m.group(1)}; the core chooses the port "
                                                    f"(parallel runs would collide)")
    uses = node.get("uses")
    if uses is None:
        return
    if not isinstance(uses, dict):
        add("ERROR", where, "uses must be a table of services ([tool.reproflow.nodes.NAME.uses.SERVICE])")
        return
    for sname, u in uses.items():
        at = f"{where}.uses.{sname}"
        if not isinstance(u, dict):
            add("ERROR", at, 'must be a table like { env = "LLM_BASE_URL", node = "llm" }')
            continue
        unknown = sorted(set(u) - USES_KEYS)
        if unknown:
            add("ERROR", at, f"unknown keys {unknown} (known: {sorted(USES_KEYS)})")
        if not u.get("env"):
            add("ERROR", at, "env is required: the variable that gets the service's base URL")
        elif module and u["env"] not in reads:
            add("WARN", at, f"{module.relative_to(project.path)} doesn't read {u['env']}: the node must take the "
                            "service's URL from there (recording and replay depend on it)")
        if u.get("node") and not isinstance((nodes.get(u["node"]) or {}).get("service"), dict):
            add("ERROR", at, f"node {u['node']!r} is not a service node of this project")
        if not u.get("node") and not u.get("endpoint"):
            add("INFO", at, f"no node or endpoint: runs need --service {sname}=URL")
        if u.get("record") is False:
            add("WARN", at, "record = false: runs can't be replayed without the service")
        if u.get("identity") == "off":
            add("INFO", at, "identity = off: runs don't record which service answered")
    if module:
        for m in LOCAL_URL.finditer(module.read_text(encoding="utf-8", errors="replace")):
            add("WARN", where, f"{module.relative_to(project.path)}: hardcoded URL {m.group(1)}; take it from the "
                               "uses env var so runs connect, record and replay the declared service")
