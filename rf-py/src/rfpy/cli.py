"""rfpy - the Python language plugin for reproflow (the `rfpy` command).

Everything here is Python-specific: reading pyproject.toml, uv.lock, checking
`module:function` targets, the Python runtime-profile tables, and generating
the Nix flake from an rf-py scaffold.

It implements the plugin contract that the language-agnostic reproflow core
relies on:

  info                        {"name", "language", "version", "init"} on stdout
  detect  <path>              exit 0 if this plugin handles the project
  check   <path>              JSON findings on stdout (language-level only)
  compile <path> --dry-run    canonical spec JSON on stdout, writes nothing
  compile <path>              writes reproflow.spec.json + flake.nix
  vary    <path> --set JSON   (optional) apply a change set to a project copy, relock
                              (`reproflow variant`; the change set: see rfpy.vary)

Developer commands (explicit actions, not part of the contract):

  init         [path]             write a minimal [tool.reproflow] inferred from the project
  node add     <name> [path] ...  add a node (--run, --profile, --seed-arg/--seed-env, --input/--output, ...)
  node update  <name> [path] ...  change only the given options (--remove-input/--remove-output, --no-seed, ...)
  node remove  <name> [path]
  artifact add|update|remove <name> [path] ...   (--kind, --format, --fingerprint)
  artifact add <name> --hf ORG/NAME [--dataset] [--revision R] [--include G] [--exclude G] [--no-store]
                                  a Hugging Face repo as a pinned input (locked right away)
  artifact add <name> --url URL [--sha256 H] [--no-store]
                                  one file from a URL as a pinned input
  lock [names] [--update]         pin remote artifacts (commit + sha256 of every file) in reproflow.lock.json

  Every command that changes pyproject.toml takes --commit [-m MSG]: commit
  exactly the files it changed.

  addon add reproflow [path]      rf-py-sdk as a dependency (`import reproflow as rf`): pyproject.toml + uv lock
  addon add    <name> --copy      copy an rf-py-sdk module (reproflow/runtime, reproflow/decorators) into the project
  addon update <name> [path]      show the diff to the current SDK version; --yes applies
  addon list   [path]             registered addons and their state

Modules: project (spec), check, render (flake), authoring, artifacts, addons.
"""
from __future__ import annotations

import argparse
import json
import sys
import tomllib
from pathlib import Path

from .common import ARTIFACTS_LOCK, DECORATORS_ADDON, FINGERPRINTS, KNOWN_TEMPLATES, NETWORK_MODES, PLUGIN, PROFILE_LEVELS, RUNTIME_ADDON, SPEC_FILE
from .artifacts import cmd_lock
from .addons import SDK_ADDON, addon_add, addon_list, addon_update, sdk_add
from .project import Project, compile_to_disk
from .check import check
from .authoring import cmd_artifact_add, cmd_artifact_remove, cmd_artifact_update, cmd_init, cmd_node_add, cmd_node_remove, cmd_node_update, git_commit


def authoring(args, path: Path) -> int:
    project = Project(path)
    if args.cmd == "init":
        return cmd_init(project, args.dry_run, args.with_scripts, args.keep_requirements)
    if args.cmd == "node":
        if args.node_cmd in ("arg", "var", "file", "stream"):
            return node_element(args)
        return {"add": cmd_node_add, "update": cmd_node_update, "remove": cmd_node_remove}[args.node_cmd](project, args)
    if args.cmd == "artifact":
        return {"add": cmd_artifact_add, "update": cmd_artifact_update, "remove": cmd_artifact_remove}[args.artifact_cmd](project, args)
    if args.addon_cmd == "add":
        if args.copy:
            return addon_add(project, args.name, args.package)
        if args.name in (SDK_ADDON, RUNTIME_ADDON, DECORATORS_ADDON):
            return sdk_add(project, args.name)
        return addon_add(project, args.name, args.package)
    if args.addon_cmd == "update":
        return addon_update(project, args.name, args.yes)
    return addon_list(project)


def node_element(args) -> int:
    """`node arg|var|file|stream`: one interface element, applied like `node update`."""
    from . import interface as itf
    update = main(["node", "update", args.name, args.path], parse_only=True)
    update.commit, update.message = args.commit, args.message

    def edit(iface: dict) -> None:
        if args.node_cmd == "stream":
            if args.reads or args.writes:
                itf.add_data(iface, "reads" if args.reads else "writes", args.reads or args.writes, args.stream)
            elif args.log or args.none:
                iface["streams"][args.stream] = "log" if args.log else "none"
            return
        if args.node_cmd == "file":
            role = next((r for r in ("reads", "writes", "updates") if getattr(args, r)), None)
            if role is None:
                raise ValueError("say what the node does with it: --reads, --writes or --updates ARTIFACT")
            itf.add_data(iface, role, getattr(args, role), args.file)
            return
        channel = "arg" if args.node_cmd == "arg" else "env"
        ident = itf.normalize_flag(args.flag) if channel == "arg" else args.var
        table = iface["args" if channel == "arg" else "env"]
        key = itf.find_arg(iface, ident) if channel == "arg" else (ident if ident in table else None)
        if args.remove:
            if key is None:
                raise ValueError(f"{ident} is not declared")
            del table[key]
            return
        key = itf.ensure_param(iface, channel, ident, args.type or "str")
        entry = table[key]
        if args.type:
            entry["type"] = args.type
        if args.default is not None:
            entry["default"] = itf._typed(args.default, entry.get("type", "str"))
        if args.required:
            entry["required"] = True
        if args.optional:
            entry.pop("required", None)
        role = "secret" if getattr(args, "secret", False) else args.role
        if role == "none":
            entry.pop("role", None)
        elif role:
            entry["role"] = role
        if args.summary:
            entry["summary"] = args.summary
        for data_role in ("reads", "writes", "updates"):
            for item in getattr(args, data_role) or []:
                art, _, file = item.partition("=")
                itf.add_data(iface, data_role, art, ident + ("/" + file if file else "") if channel == "arg"
                             else f"env:{ident}" + ("/" + file if file else ""))

    update.iface_edit = edit
    return cmd_node_update(Project(Path(args.path)), update)


def main(argv=None, parse_only: bool = False):
    p = argparse.ArgumentParser(prog="rfpy", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info")
    for name in ("detect", "check", "compile"):
        sp = sub.add_parser(name)
        sp.add_argument("path", nargs="?", default=".")
        if name == "compile":
            sp.add_argument("--dry-run", action="store_true", help="print the spec, write nothing")
    sp = sub.add_parser("vary", help="(plugin verb, used by `reproflow variant`) apply a change set to a project copy and relock")
    sp.add_argument("path")
    sp.add_argument("--set", required=True, help='JSON: {"dependencies": {name: version}, "workspace": {...}} (see rfpy.vary)')

    # Not part of the plugin contract: explicit developer actions on the project.
    def committable(sp):
        sp.add_argument("--commit", action="store_true",
                        help="git-commit the files this command changed (only those)")
        sp.add_argument("-m", "--message", help="commit message for --commit")
        return sp

    io_help = ("artifact the node {}, optionally with where it is: NAME=--flag[/file] (a CLI argument, "
               "e.g. model=--out-dir/model.npy), NAME=env:VAR[/file], or NAME=path; repeatable or comma-separated")

    def node_args(sp, update: bool):
        sp.add_argument("name")
        sp.add_argument("path", nargs="?", default=".")
        sp.add_argument("--run", help="module:function, or a script path (train.py) run like `python train.py`" + ("" if update else " (default: [project.scripts] entry of the same name)"))
        sp.add_argument("--summary")
        sp.add_argument("--template", help=f"one of {KNOWN_TEMPLATES}" + ("" if update else " (guessed from the name and dependencies)"))
        sp.add_argument("--profile", help=f"one of {PROFILE_LEVELS} (weakest first: the stronger, the more runtime it may cost)")
        if update:
            sp.add_argument("--no-profile", action="store_true", help="remove the node's profile")
        sp.add_argument("--no-declare", action="store_true",
                        help="don't declare artifacts the bindings name but [tool.reproflow.artifacts] lacks")
        sp.add_argument("--frameworks", metavar="A,B|detect",
                        help="the frameworks the profile covers, replacing detection; 'detect' goes back to the lock")
        sp.add_argument("--with-framework", action="append", metavar="NAME",
                        help="add a framework the lock doesn't show (repeatable)")
        sp.add_argument("--without-framework", action="append", metavar="NAME",
                        help="leave a detected framework out of the profile (repeatable)")
        sp.add_argument("--threads", metavar="host|N", help="thread count: 'host' (the host's CPUs) or a fixed N "
                                                           "(identical results on hosts with >= N CPUs)")
        seed = sp.add_mutually_exclusive_group()
        seed.add_argument("--seed-arg", metavar="FLAG",
                          help="the CLI flag the code reads its seed from: `--seed-arg seed` or `--seed-arg=--seed`")
        seed.add_argument("--seed-env", help="the env var the code reads its seed from")
        if update:
            seed.add_argument("--no-seed", action="store_true", help="remove the seed binding")
        sp.add_argument("--seed-default", type=int)
        sp.add_argument("--option-env", action="append", help="env var that is a run-time choice (repeatable)")
        sp.add_argument("--network", choices=list(NETWORK_MODES) + (["none"] if update else []),
                        help="record: the node's HTTP(S) traffic is recorded (replays answer from it); "
                             "audit: only what it contacts; off: not even observed (without a declaration the "
                             "core notes which hosts a run contacts)" + ("; none: remove the declaration" if update else ""))
        sp.add_argument("--apply-profile", choices=["code", "launcher"],
                        help="who calls rf.apply_profile(): the node's code (default) or its launcher, before "
                             "the run target (for code that is not to be edited; needs rf-py-sdk)")
        if update:
            sp.add_argument("--remove-option-env", action="append", metavar="VAR")
        svc = sp.add_argument_group("service node (`reproflow serve`)")
        svc.add_argument("--service", action="store_true", help="the node is a service: it listens on the port the core passes")
        svc.add_argument("--port-env", help="the variable that gets the port (default RF_SERVICE_PORT)")
        svc.add_argument("--ready-http", metavar="PATH", help="ready when PATH answers 200 (e.g. /health)")
        svc.add_argument("--ready-tcp", action="store_true", help="ready when the port accepts connections")
        svc.add_argument("--ready-log", metavar="REGEX", help="ready when a line of its output matches")
        svc.add_argument("--start-timeout", type=int, metavar="S", help="seconds until it must be ready")
        svc.add_argument("--protocol", help="e.g. openai-chat (selects the volatile fields of answers)")
        if update:
            svc.add_argument("--no-service", action="store_true", help="the node is no longer a service")
        sp.add_argument("--uses", nargs="+", action="append", metavar="ARG",
                        help="a service the node calls: NAME env=VAR [node=SERVICE_NODE | endpoint=URL] [path=/v1] "
                             "[identity=sha256:...|off] [record=false] (repeatable)")
        if update:
            sp.add_argument("--remove-uses", action="append", metavar="NAME")
        itf = sp.add_argument_group("interface (what the node takes and reads/writes; docs/node_interface.md)")
        itf.add_argument("--arg", action="append", metavar="FLAG[:TYPE][=DEFAULT][!]",
                         help="a command-line flag the node takes, e.g. --epochs:int=200, --out-dir:dir! (! = required); "
                              "types: str int float bool path file dir (repeatable)")
        itf.add_argument("--var", action="append", metavar="NAME[:TYPE][=DEFAULT][!]",
                         help="an environment variable the node reads (repeatable)")
        itf.add_argument("--secret", action="append", metavar="NAME",
                         help="an environment variable holding a secret: masked, never recorded (repeatable)")
        for role, what in (("reads", "reads"), ("writes", "writes"), ("updates", "reads and writes (state)")):
            itf.add_argument(f"--{role}", action="append", metavar="ARTIFACT=WHERE",
                             help=f"an artifact the node {what}: WHERE is --flag (its value), --flag/file (a file in it), "
                                  "env:VAR[/file], or a fixed path; declares the flag/variable if needed (repeatable)")
        itf.add_argument("--interface", choices=["closed", "open"],
                         help="closed (default for new nodes): calls are checked against the declared flags; "
                              "open: extra arguments allowed (recorded)")
        itf.add_argument("--args-from-code", action="store_true",
                         help="declare the flags the node's module defines with argparse (a starting point to review)")
        if update:
            itf.add_argument("--remove-arg", action="append", metavar="FLAG")
            itf.add_argument("--remove-var", action="append", metavar="NAME")
            itf.add_argument("--remove-data", action="append", metavar="ARTIFACT")
        sp.add_argument("--input", "--inputs", dest="input", action="append", metavar="NAME[=WHERE]",
                        help=io_help.format("reads") + ("; replaces an existing binding of NAME" if update else ""))
        sp.add_argument("--output", "--outputs", dest="output", action="append", metavar="NAME[=WHERE]",
                        help=io_help.format("writes") + ("; replaces an existing binding of NAME" if update else ""))
        if update:
            sp.add_argument("--remove-input", action="append", metavar="NAME")
            sp.add_argument("--remove-output", action="append", metavar="NAME")
        committable(sp)

    sp = committable(sub.add_parser("init", help="write a minimal [tool.reproflow] inferred from the project"))
    sp.add_argument("path", nargs="?", default=".")
    sp.add_argument("--dry-run", action="store_true", help="print what would be written")
    sp.add_argument("--with-scripts", action="store_true", help="also add every [project.scripts] entry as a node")
    sp.add_argument("--keep-requirements", action="store_true",
                    help="requirements.txt projects: lock requirements.txt with pip (pylock.toml) instead of "
                         "converting it to [project].dependencies + uv.lock")
    node_p = sub.add_parser("node", help="add, update or remove a node in pyproject.toml")
    node_sub = node_p.add_subparsers(dest="node_cmd", required=True)
    node_args(node_sub.add_parser("add", help="add [tool.reproflow.nodes.NAME]"), update=False)
    node_args(node_sub.add_parser("update", help="change an existing node; only the given options change"), update=True)
    # One interface element at a time (the same as `node update` with the matching flag).
    sp = committable(node_sub.add_parser("arg", help="declare, change or remove one flag of a node"))
    sp.add_argument("name")
    sp.add_argument("flag")
    sp.add_argument("--type", choices=["str", "int", "float", "bool", "path", "file", "dir"])
    sp.add_argument("--default")
    sp.add_argument("--required", action="store_true")
    sp.add_argument("--optional", action="store_true")
    sp.add_argument("--role", choices=["seed", "secret", "none"])
    sp.add_argument("--summary")
    for role in ("reads", "writes", "updates"):
        sp.add_argument(f"--{role}", action="append", metavar="ARTIFACT[=FILE]",
                        help="the flag's value is ARTIFACT's path; with =FILE: a file inside it (repeatable)")
    sp.add_argument("--remove", action="store_true")
    sp.add_argument("--path", default=".")
    sp = committable(node_sub.add_parser("var", help="declare, change or remove one environment variable of a node"))
    sp.add_argument("name")
    sp.add_argument("var")
    sp.add_argument("--type", choices=["str", "int", "float", "bool", "path", "file", "dir"])
    sp.add_argument("--default")
    sp.add_argument("--required", action="store_true")
    sp.add_argument("--optional", action="store_true")
    sp.add_argument("--role", choices=["seed", "secret", "none"])
    sp.add_argument("--secret", action="store_true", help="same as --role secret")
    sp.add_argument("--summary")
    for role in ("reads", "writes", "updates"):
        sp.add_argument(f"--{role}", action="append", metavar="ARTIFACT[=FILE]")
    sp.add_argument("--remove", action="store_true")
    sp.add_argument("--path", default=".")
    sp = committable(node_sub.add_parser("file", help="a fixed path the node's code reads or writes"))
    sp.add_argument("name")
    sp.add_argument("file")
    for role in ("reads", "writes", "updates"):
        sp.add_argument(f"--{role}", metavar="ARTIFACT")
    sp.add_argument("--path", default=".")
    sp = committable(node_sub.add_parser("stream", help="how the node uses stdin, stdout, stderr"))
    sp.add_argument("name")
    sp.add_argument("stream", choices=["stdin", "stdout", "stderr"])
    sp.add_argument("--reads", metavar="ARTIFACT", help=argparse.SUPPRESS)   # not supported yet (phase 2)
    sp.add_argument("--writes", metavar="ARTIFACT", help=argparse.SUPPRESS)
    sp.add_argument("--log", action="store_true", help="captured in the runlog (default for stdout/stderr)")
    sp.add_argument("--none", action="store_true", help="not used (default for stdin)")
    sp.add_argument("--path", default=".")
    sp = committable(node_sub.add_parser("remove", help="remove a node's tables"))
    sp.add_argument("name")
    sp.add_argument("path", nargs="?", default=".")

    art_p = sub.add_parser("artifact", help="add, update or remove an artifact in pyproject.toml")
    art_sub = art_p.add_subparsers(dest="artifact_cmd", required=True)
    fp_help = ("sha256 (file bytes), canonical_json (parsed JSON; default for --format json), "
               "manifest (every file of a dir; default for --kind dir), metadata (paths + sizes: cheap, weak), "
               "sqlite (a database's schema and rows, sorted; --ignore table.column for volatile columns)")
    for verb, help_ in (("add", "add an entry to [tool.reproflow.artifacts]"), ("update", "change an artifact's kind, format or fingerprint")):
        sp = committable(art_sub.add_parser(verb, help=help_))
        sp.add_argument("name")
        sp.add_argument("path", nargs="?", default=".")
        sp.add_argument("--kind", choices=["file", "dir"], default="file" if verb == "add" else None)
        sp.add_argument("--format")
        sp.add_argument("--fingerprint", choices=FINGERPRINTS, help=fp_help)
        sp.add_argument("--probe", metavar="MODULE:FUNCTION",
                        help="probe fingerprint: a function that takes the artifact's path and returns what identifies its content")
        sp.add_argument("--ignore", action="append", metavar="TABLE.COLUMN",
                        help="sqlite fingerprint: a volatile column to leave out (repeatable)")
        sp.add_argument("--no-snapshot", action="store_true",
                        help="state (an artifact a node reads and writes): no Nix store snapshots, fingerprints only")
        if verb == "add":
            sp.add_argument("--hf", metavar="REPO", help="a Hugging Face repo (org/name), pinned by `rfpy lock`")
            sp.add_argument("--url", help="a file from a URL, pinned by its sha256 (`rfpy lock` downloads it once to "
                                          "hash it, unless --sha256 gives it)")
            sp.add_argument("--sha256", help="--url: the file's sha256, if you know it")
            sp.add_argument("--dataset", action="store_true", help="--hf names a dataset repo (default: a model)")
            sp.add_argument("--revision", help="branch, tag or commit to lock (default: main)")
            sp.add_argument("--include", action="append", metavar="GLOB", help="only these files (repeatable)")
            sp.add_argument("--exclude", action="append", metavar="GLOB", help="not these files (repeatable)")
            sp.add_argument("--no-store", action="store_true",
                            help="keep it out of the Nix store: the node fetches it into a verified cache")
            sp.add_argument("--env", help="variable that gets the folder (default: RF_ARTIFACT_<NAME>)")
    sp = committable(art_sub.add_parser("remove", help="remove an artifact no node uses"))
    sp.add_argument("name")
    sp.add_argument("path", nargs="?", default=".")

    sp = committable(sub.add_parser("lock", help=f"pin remote artifacts (Hugging Face repos) in {ARTIFACTS_LOCK}"))
    sp.add_argument("names", nargs="*", help="only these artifacts (default: all)")
    sp.add_argument("--path", default=".")
    sp.add_argument("--update", action="store_true", help="resolve revisions again (e.g. main moved); default: "
                                                          "only new or changed declarations")

    addon_p = sub.add_parser("addon", help="add rf-py-sdk (`import reproflow as rf`), or manage project-owned copies")
    addon_sub = addon_p.add_subparsers(dest="addon_cmd", required=True)
    sp = committable(addon_sub.add_parser("add", help=f"`{SDK_ADDON}`: the rf-py-sdk dependency (pyproject.toml + uv lock); "
                                                      "with --copy, a module copied into the project"))
    sp.add_argument("name", help=f"{SDK_ADDON} (or reproflow/runtime, reproflow/decorators: both come with it)")
    sp.add_argument("path", nargs="?", default=".")
    sp.add_argument("--copy", action="store_true",
                    help="copy reproflow/runtime or reproflow/decorators into the project instead (explicit glue code)")
    sp.add_argument("--package", help="with --copy: package to put it in (default: the package of the first node)")
    sp = committable(addon_sub.add_parser("update", help="show the diff to the current builtin version; --yes applies it"))
    sp.add_argument("name")
    sp.add_argument("path", nargs="?", default=".")
    sp.add_argument("--yes", action="store_true")
    sp = addon_sub.add_parser("list", help="registered addons and their state")
    sp.add_argument("path", nargs="?", default=".")
    args = p.parse_args(argv)
    if parse_only:
        return args

    if args.cmd == "info":
        print(json.dumps(PLUGIN))
        return 0
    path = Path(args.path).resolve()
    if args.cmd == "vary":
        from .vary import VaryError, vary
        try:
            for line in vary(path, json.loads(args.set)):
                print(f"  {line}", file=sys.stderr)
        except (VaryError, json.JSONDecodeError) as e:
            print(f"rfpy vary: {e}", file=sys.stderr)
            return 1
        return 0
    if args.cmd == "lock":
        rc = cmd_lock(Project(path), args.names, args.update)
        if rc != 0 or not args.commit:
            return rc
        return git_commit(path, [ARTIFACTS_LOCK], args.message or "rfpy lock")
    if args.cmd in ("init", "node", "artifact", "addon"):
        rc = authoring(args, path)
        if rc != 0 or not getattr(args, "commit", False) or getattr(args, "dry_run", False):
            return rc
        if args.cmd == "addon" and args.addon_cmd == "update" and not args.yes:
            return rc  # nothing was applied
        files = ["pyproject.toml"]
        if args.cmd == "artifact" and (getattr(args, "hf", None) or getattr(args, "url", None)):
            files.append(ARTIFACTS_LOCK)
        if args.cmd == "addon" and args.addon_cmd == "add" and not args.copy and args.name in (SDK_ADDON, RUNTIME_ADDON, DECORATORS_ADDON):
            files.append(Project(path).lock_file)
        elif args.cmd == "addon":
            files.append((Project(path).tool.get("addons") or {}).get(args.name, {}).get("path", ""))
        verb = getattr(args, f"{args.cmd}_cmd", "")
        what = " ".join(x for x in (args.cmd, verb, getattr(args, "name", "")) if x)
        return git_commit(path, [f for f in files if f], args.message or f"rfpy {what}")
    if args.cmd == "detect":
        # Claim only projects that opted in to reproflow, not every pyproject.toml.
        pyproject = path / "pyproject.toml"
        if not pyproject.exists():
            return 1
        try:
            data = tomllib.loads(pyproject.read_text())
        except tomllib.TOMLDecodeError as e:
            print(f"pyproject.toml is not valid TOML: {e}", file=sys.stderr)  # shown by the core
            return 1
        return 0 if "reproflow" in data.get("tool", {}) else 1
    project = Project(path)
    if args.cmd == "check":
        print(json.dumps({"plugin": PLUGIN, "findings": check(project)}, indent=2))
        return 0
    if args.cmd == "compile":
        spec = project.compile() if args.dry_run else compile_to_disk(project)
        print(json.dumps(spec, indent=2) if args.dry_run else
              json.dumps({"wrote": [SPEC_FILE, "flake.nix"], "spec_digest": spec["spec_digest"]}))
        return 0
    return 2
