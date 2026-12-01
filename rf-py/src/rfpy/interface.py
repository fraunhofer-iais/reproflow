"""A node's interface: the channels it uses (args, env, files, streams), the parameters on them,
and the data (artifacts) each one reads, writes or updates. See docs/node_interface.md.

pyproject form, per node:

    interface = "closed" | "open"
    [tool.reproflow.nodes.N.args]     name = { flag, type, default, required, role, reads|writes|updates }
    [tool.reproflow.nodes.N.env]      VAR  = { type, default, required, role, reads|writes|updates }
    [tool.reproflow.nodes.N.files]    reads|writes|updates = { artifact = "path" }
    [tool.reproflow.nodes.N.streams]  stdin|stdout|stderr = "log" | "none" | { reads|writes = "artifact" }

On a parameter, `reads = "a"` means the parameter's value is the artifact's path; `writes =
{ a = "a.json" }` a file inside it (a directory parameter). Older nodes (inputs/outputs tables,
seed, options) are read as an open interface; both forms can be mixed, the new one wins.
"""
from __future__ import annotations

import copy

TYPES = ("str", "int", "float", "bool", "path", "file", "dir")
ROLES = ("seed", "secret")
DATA_ROLES = ("reads", "writes", "updates")
STREAMS = ("stdin", "stdout", "stderr")
MODES = ("closed", "open")
NEW_KEYS = ("interface", "args", "env", "files", "streams")
PARAM_KEYS = ("flag", "type", "default", "required", "role", "summary") + DATA_ROLES


def is_new_style(node: dict) -> bool:
    return any(k in node for k in NEW_KEYS)


def param_name(flag: str) -> str:
    return flag.lstrip("-").replace("-", "_")


def normalize_flag(flag: str) -> str:
    return flag if flag.startswith("-") else "--" + flag


def _typed(value: str, type_: str):
    if type_ == "int":
        return int(value)
    if type_ == "float":
        return float(value)
    if type_ == "bool":
        if value.lower() not in ("true", "false"):
            raise ValueError(f"a bool default is true or false, got {value!r}")
        return value.lower() == "true"
    return value


def parse_param(text: str, flag: bool) -> tuple[str, dict]:
    """`--epochs:int=200`, `--out-dir:dir!`, `DATA_DIR:dir` -> (key, entry). Key: the parameter
    name for a flag (`epochs`), the variable for env."""
    head, has_default, default = text.partition("=")
    required = head.endswith("!")
    head = head.rstrip("!")
    ident, _, type_ = head.partition(":")
    if type_ and type_ not in TYPES:
        raise ValueError(f"{text}: unknown type {type_!r}; one of {TYPES}")
    entry: dict = {}
    if flag:
        ident = normalize_flag(ident)
        entry["flag"] = ident
    entry["type"] = type_ or "str"
    if has_default:
        entry["default"] = _typed(default, entry["type"])
    if required:
        entry["required"] = True
    return (param_name(ident) if flag else ident), entry


def parse_where(where: str) -> tuple[str, str, str]:
    """WHERE of --reads/--writes/--updates -> (channel, key, file): ("arg", "--out-dir", "model.npy"),
    ("env", "DATA_DIR", "in/x.json"), ("path", "data/notes.db", ""), ("stream", "stdout", "")."""
    if where in STREAMS:
        return "stream", where, ""
    if where.startswith("--"):
        key, _, file = where.partition("/")
        return "arg", key, file
    if where.startswith(("env:", "$")):
        rest = where.split(":", 1)[1] if where.startswith("env:") else where[1:]
        key, _, file = rest.partition("/")
        return "env", key, file
    return "path", where, ""


def extract(node: dict) -> dict:
    """The node's interface tables (a copy), with empty defaults."""
    return {"interface": node.get("interface"),
            "args": copy.deepcopy(node.get("args") or {}),
            "env": copy.deepcopy(node.get("env") or {}),
            "files": copy.deepcopy(node.get("files") or {}),
            "streams": copy.deepcopy(node.get("streams") or {})}


def find_arg(iface: dict, flag: str) -> str | None:
    return next((n for n, a in iface["args"].items() if a.get("flag") == flag), None)


def set_param(iface: dict, channel: str, key: str, entry: dict) -> str:
    """Adds or updates an arg (key: its name) or env entry; returns its key."""
    table = iface["args" if channel == "arg" else "env"]
    if channel == "arg":
        key = find_arg(iface, entry["flag"]) or key
    current = table.setdefault(key, {})
    for k, v in entry.items():
        current[k] = v
    return key


def ensure_param(iface: dict, channel: str, ident: str, type_: str) -> str:
    if channel == "arg":
        name = find_arg(iface, ident)
        if name is None:
            name = set_param(iface, "arg", param_name(ident), {"flag": ident, "type": type_})
        return name
    if ident not in iface["env"]:
        iface["env"][ident] = {"type": type_}
    return ident


def remove_data(iface: dict, artifact: str) -> bool:
    found = False
    for table in (iface["args"], iface["env"]):
        for entry in table.values():
            for role in DATA_ROLES:
                v = entry.get(role)
                if v == artifact:
                    del entry[role]
                    found = True
                elif isinstance(v, dict) and artifact in v:
                    del v[artifact]
                    found = True
                    if not v:
                        del entry[role]
    for role in DATA_ROLES:
        if artifact in (iface["files"].get(role) or {}):
            del iface["files"][role][artifact]
            found = True
            if not iface["files"][role]:
                del iface["files"][role]
    for s, v in list(iface["streams"].items()):
        if isinstance(v, dict) and artifact in v.values():
            del iface["streams"][s]
            found = True
    return found


def add_data(iface: dict, role: str, artifact: str, where: str) -> None:
    """--reads/--writes/--updates ARTIFACT=WHERE: the artifact at that place (declaring the
    parameter if it isn't yet: `file`, or `dir` when a file inside it is named)."""
    remove_data(iface, artifact)
    channel, key, file = parse_where(where)
    if channel == "stream":
        # Not in 0.1: the core captures stdout/stderr into the runlog but doesn't yet turn a
        # stream into a fingerprinted file (docs/node_interface.md, phase 2).
        raise ValueError(f"{artifact}={key}: artifacts on stdin/stdout/stderr are not supported yet; "
                         "let the node read or write a file and declare that (e.g. --writes "
                         f"{artifact}=--out/{artifact}.jsonl)")
    if channel == "path":
        iface["files"].setdefault(role, {})[artifact] = key
        return
    name = ensure_param(iface, channel, key, "dir" if file else "file")
    entry = iface["args" if channel == "arg" else "env"][name]
    if file:
        if entry.get("type") in ("file", "str", None) and not any(isinstance(entry.get(r), str) for r in DATA_ROLES):
            entry["type"] = "dir"
        current = entry.get(role)
        if isinstance(current, str):
            raise ValueError(f"{where}: {key} already is the path of {current!r} ({role}); a file inside it can't also be")
        entry.setdefault(role, {})[artifact] = file
    else:
        if any(entry.get(r) for r in DATA_ROLES):
            raise ValueError(f"{where}: {key} already carries {[entry.get(r) for r in DATA_ROLES if entry.get(r)]}")
        entry[role] = artifact


def data_items(iface: dict):
    """(role, artifact, binding) for every data item: binding as the core's bindings use it."""
    for channel, table in (("arg", iface["args"]), ("env", iface["env"])):
        for key, entry in table.items():
            base = {"arg": entry.get("flag")} if channel == "arg" else {"env": key}
            default = entry.get("default")
            for role in DATA_ROLES:
                v = entry.get(role)
                if isinstance(v, str):
                    yield role, v, {**base, **({"default": str(default)} if default is not None else {})}
                elif isinstance(v, dict):
                    for art, file in v.items():
                        yield role, art, {**base, "file": file, **({"default": str(default)} if default is not None else {})}
    for role in DATA_ROLES:
        for art, path in (iface["files"].get(role) or {}).items():
            yield role, art, {"path": path}


def legacy_fields(iface: dict) -> dict:
    """What the core's older fields need: inputs, outputs, bindings, seed, option env vars."""
    inputs, outputs, bindings = [], [], {}
    for role, art, binding in data_items(iface):
        if role in ("reads", "updates") and art not in inputs:
            inputs.append(art)
        if role in ("writes", "updates") and art not in outputs:
            outputs.append(art)
        bindings[art] = binding
    seed = None
    for name, a in iface["args"].items():
        if a.get("role") == "seed":
            seed = {"arg": a["flag"], **({"default": a["default"]} if "default" in a else {})}
    for var, e in iface["env"].items():
        if e.get("role") == "seed":
            seed = {"env": var, **({"default": e["default"]} if "default" in e else {})}
    option_env = [v for v, e in iface["env"].items() if e.get("role") != "seed"]
    return {"inputs": inputs, "outputs": outputs, "bindings": bindings, "seed": seed, "option_env": option_env}


def from_legacy(node: dict) -> dict:
    """An older node's interface: its bindings, seed and option variables (open)."""
    iface = {"interface": "open", "args": {}, "env": {}, "files": {}, "streams": {}}
    for role_key, role in (("inputs", "reads"), ("outputs", "writes")):
        raw = node.get(role_key)
        if not isinstance(raw, dict):
            continue
        for art, b in raw.items():
            if not isinstance(b, dict) or not b:
                continue
            where = (b["arg"] if "arg" in b else f"env:{b['env']}" if "env" in b else b.get("path", ""))
            if not where:
                continue
            if b.get("file") and "path" not in b:
                where += "/" + b["file"]
            reads_too = role == "writes" and art in (node.get("inputs") or {})
            try:
                add_data(iface, "updates" if reads_too else role, art, where)
            except ValueError:
                pass  # two artifacts at one place: `check` reports bindings that conflict
    seed = node.get("seed")
    if isinstance(seed, dict):
        if seed.get("arg"):
            set_param(iface, "arg", param_name(seed["arg"]), {"flag": normalize_flag(seed["arg"]), "type": "int", "role": "seed",
                                                             **({"default": seed["default"]} if "default" in seed else {})})
        elif seed.get("env"):
            iface["env"].setdefault(seed["env"], {"type": "int"})["role"] = "seed"
    for var in ((node.get("options") or {}).get("env") or []) if isinstance(node.get("options"), dict) else []:
        iface["env"].setdefault(var, {"type": "str"})
    return iface


def merged(node: dict) -> dict:
    """The node's effective interface: the new tables over what the older keys say."""
    legacy = from_legacy(node)
    if not is_new_style(node):
        return legacy
    new = extract(node)
    claimed = {art for _, art, _ in data_items(new)}
    for art in list({a for _, a, _ in data_items(legacy)}):
        if art in claimed:
            remove_data(legacy, art)
    out = {"interface": new["interface"] or "closed",
           "args": {**legacy["args"], **new["args"]}, "env": {**legacy["env"], **new["env"]},
           "files": {**legacy["files"], **new["files"]}, "streams": new["streams"]}
    return out


def spec(iface: dict) -> dict:
    """The language-neutral interface for reproflow.spec.json."""
    def entry(e: dict, ident: dict) -> dict:
        out = {**ident, "type": e.get("type", "str")}
        for k in ("default", "required", "role", "summary"):
            if k in e:
                out[k] = e[k]
        for role in DATA_ROLES:
            v = e.get(role)
            if isinstance(v, str):
                out[role] = [{"artifact": v}]
            elif isinstance(v, dict):
                out[role] = [{"artifact": a, "file": f} for a, f in v.items()]
        return out
    streams = {s: iface["streams"].get(s, "log" if s != "stdin" else "none") for s in STREAMS}
    return {
        "mode": iface.get("interface") or "open",
        "args": [entry(a, {"name": n, "flag": a.get("flag", "")}) for n, a in iface["args"].items()],
        "env": [entry(e, {"name": v}) for v, e in iface["env"].items()],
        "files": {r: dict(iface["files"][r]) for r in DATA_ROLES if iface["files"].get(r)},
        "streams": streams,
    }


def problems(iface: dict) -> list[str]:
    """What `check` reports about an interface's own consistency."""
    out = []
    if iface.get("interface") not in (None,) + MODES:
        out.append(f"interface must be one of {MODES} (got {iface.get('interface')!r})")
    flags = {}
    for n, a in iface["args"].items():
        if not isinstance(a, dict):
            out.append(f"args.{n}: must be a table")
            continue
        if unknown := sorted(set(a) - set(PARAM_KEYS)):
            out.append(f"args.{n}: unknown keys {unknown} (known: {list(PARAM_KEYS)})")
        if not str(a.get("flag", "")).startswith("-"):
            out.append(f"args.{n}: flag must start with '-' (got {a.get('flag')!r})")
        elif a["flag"] in flags:
            out.append(f"args.{n}: flag {a['flag']} is also args.{flags[a['flag']]}")
        else:
            flags[a["flag"]] = n
    for n, e in list(iface["args"].items()) + list(iface["env"].items()):
        if not isinstance(e, dict):
            continue
        if e.get("type", "str") not in TYPES:
            out.append(f"{n}: type must be one of {TYPES} (got {e.get('type')!r})")
        if e.get("role") not in (None,) + ROLES:
            out.append(f"{n}: role must be one of {ROLES} (got {e.get('role')!r})")
    for s, v in iface["streams"].items():
        if s not in STREAMS:
            out.append(f"streams.{s}: one of {STREAMS}")
    return out
