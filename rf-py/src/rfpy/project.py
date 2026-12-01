"""A Python project's authored inputs (pyproject.toml, its lock, the code) -> the canonical
reproflow spec, and compiling it to disk (reproflow.spec.json + flake.nix)."""
from __future__ import annotations

import json
import re
import tempfile
import tomllib
from pathlib import Path

from .render import render_from_spec
from . import gpu, interface
from . import profiles
from . import services
from .common import ARTIFACTS_LOCK, PROFILE_LEVELS, BINDING_KEYS, DECORATORS_ADDON, DEFAULT_SEED_ENV, GEN_HEADER, HF_OFFLINE_ENV, LOCK_FILES, PLUGIN, PROBE_APP, RUNTIME_ADDON, SCHEMA, SDK_MODULE, SDK_PACKAGE, SEEDING_LEVELS, SPEC_FILE, TORCH_EXTENSIONS, canonical, log, normalize_name, project_name_from, sha256_bytes, sha256_file, spec_digest, RUN_SCRIPT_RE
from .source import _cli_flag_default, _env_default
from .decorators import merge_decorated, read_decorators
from .lockfiles import read_requirements
from .artifacts import files_digest, locked_entry, read_artifact_lock, remote_artifacts, url_artifacts


class Project:
    def __init__(self, path: Path):
        self.path = path.resolve()
        self.pyproject_path = self.path / "pyproject.toml"
        # A requirements.txt project may have no pyproject.toml before `init`.
        self.pyproject = tomllib.loads(self.pyproject_path.read_text()) if self.pyproject_path.exists() else {}
        # What pyproject.toml declares, and the merged view with @node decorators
        # (pyproject.toml wins key by key). Everything except the authoring
        # helpers works on the merged view.
        self.authored = self.pyproject.get("tool", {}).get("reproflow", {})
        self.tool = self.authored
        self.origins: dict[str, str] = {}
        self.node_sources: dict[str, dict[str, str]] = {}  # node -> key -> origin (decorator keys)
        self.decorated: dict[str, dict] = {}                 # node -> declaration from a decorator
        self.decorator_problems: list[tuple[str, str]] = []  # (where, message)
        if DECORATORS_ADDON in self.addons():
            self.tool = merge_decorated(self, read_decorators(self))

    def node_frameworks(self, node: dict, origin) -> tuple[list[str], str]:
        """The frameworks a node's profile covers: `frameworks` (on the node, else in
        [tool.reproflow]) replaces what the lock shows; otherwise they are detected. Then
        `include_frameworks` adds and `exclude_frameworks` removes (node and project lists
        together): the opt-out for one framework without listing the others."""
        def known(key, value):
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ValueError(f"{key} must be a list of framework names")
            unknown = sorted(set(value) - set(profiles.FRAMEWORKS))
            if unknown:
                raise ValueError(f"{key}: unknown frameworks {unknown}; known: {profiles.FRAMEWORKS}")
            return set(value)

        base, how = None, ""
        for where, value in (("node", node.get("frameworks")), ("project", self.tool.get("frameworks"))):
            if value is not None:
                base = known("frameworks", value)
                how = origin("frameworks") if where == "node" else "pyproject.toml [tool.reproflow].frameworks"
                break
        if base is None:
            try:
                found = profiles.frameworks_in_lock(self.locked_packages())
            except (ValueError, OSError):
                found = []
            served = profiles.frameworks_in_tools(self.tools()[0])
            base = set(found) | set(served)
            how = f"detected in {self.lock_file}" + (" and [tool.reproflow.tools]" if served else "")
        include = known("include_frameworks", node.get("include_frameworks", [])) | \
            known("include_frameworks", self.tool.get("include_frameworks", []))
        exclude = known("exclude_frameworks", node.get("exclude_frameworks", [])) | \
            known("exclude_frameworks", self.tool.get("exclude_frameworks", []))
        added, removed = sorted(include - base - exclude), sorted((base | include) & exclude)
        if added:
            how += f"; added: {', '.join(added)} (include_frameworks)"
        if removed:
            how += f"; excluded: {', '.join(removed)} (exclude_frameworks)"
        return sorted((base | include) - exclude), how

    def threads(self, node: dict | None = None):
        """The node's thread setting: its `threads`, else [tool.reproflow].threads, else "host".
        Invalid values fall back to "host" here; `rfpy check` reports them."""
        t = (node or {}).get("threads", self.tool.get("threads", profiles.HOST_THREADS))
        try:
            return profiles.normalize_threads(t)
        except ValueError:
            return profiles.HOST_THREADS

    def tools(self) -> tuple[list[str], bool]:
        """[tool.reproflow.tools]: nixpkgs packages on the nodes' PATH, and whether they're built with CUDA."""
        t = self.tool.get("tools") or {}
        if not isinstance(t, dict):
            return [], False
        return [p for p in t.get("packages", []) if isinstance(p, str)], bool(t.get("cuda"))

    def sdk_version(self) -> str | None:
        """The locked version of the rf-py-sdk dependency, if the lock has it."""
        try:
            v = self.locked_packages().get(SDK_PACKAGE)
        except (ValueError, OSError, tomllib.TOMLDecodeError):
            return None
        return v if isinstance(v, str) else (v[-1] if v else None)

    def addons(self) -> dict[str, dict]:
        """Registered addons (project-owned copies), plus what the rf-py-sdk dependency provides."""
        out = dict(self.authored.get("addons") or {})
        sdk = self.sdk_version()
        if sdk:
            for name in (RUNTIME_ADDON, DECORATORS_ADDON):
                out.setdefault(name, {"package": f"{SDK_PACKAGE} {sdk}", "module": SDK_MODULE})
        return out

    def key_origin(self, name: str, key: str) -> str:
        return (self.node_sources.get(name, {}).get(key)
                or f"pyproject.toml [tool.reproflow.nodes.{name}].{key}")

    def declared_where(self, name: str) -> str:
        if name in (self.authored.get("nodes") or {}):
            return "pyproject.toml"
        return self.decorated.get(name, {}).get("_where", "?")

    def at(self, pointer: str, value, origin: str):
        self.origins[pointer] = origin
        return value

    @property
    def flat_layout(self) -> bool:
        """Flat projects: modules are found from the project root. They list their
        files explicitly ([tool.reproflow.source].include), or hatch names
        top-level packages ([tool.hatch.build.targets.wheel].packages = ["pkg"])."""
        src = self.tool.get("source", {})
        if "include" in src or "roots" in src:
            return "include" in src
        return any(Path(p).parent == Path(".") for p in self.hatch_packages())

    def hatch_packages(self) -> list[str]:
        hatch = self.pyproject.get("tool", {}).get("hatch", {}).get("build", {}).get("targets", {}).get("wheel", {})
        return list(hatch.get("packages") or [])

    def script_file(self, target: str) -> Path | None:
        """A script run target, relative to the source dir (the project root for a flat
        layout, else the first source root): where the launcher runs it from."""
        try:
            base = self.path if self.flat_layout else self.path / self.source_roots()[0]
        except (ValueError, IndexError):
            return None
        f = base / target
        return f if f.is_file() else None

    def source_roots(self) -> list[str]:
        src = self.tool.get("source", {})
        if "include" in src:
            return self.at("/source/roots", list(src["include"]), "pyproject.toml [tool.reproflow.source].include")
        if "roots" in src:
            return self.at("/source/roots", list(src["roots"]), "pyproject.toml [tool.reproflow.source].roots")
        if self.hatch_packages():
            # src/pkg -> the root "src"; a top-level pkg is its own root (flat layout)
            roots = sorted({str(Path(p).parent) if Path(p).parent != Path(".") else p for p in self.hatch_packages()})
            return self.at("/source/roots", roots, "inferred from [tool.hatch.build.targets.wheel].packages")
        if (self.path / "src").is_dir():
            return self.at("/source/roots", ["src"], "inferred: ./src exists")
        raise ValueError("cannot infer source roots; set [tool.reproflow.source].roots or .include")

    def module_search_dirs(self, roots: list[str]) -> list[str]:
        return ["."] if self.flat_layout else roots

    def boundary_files(self, roots: list[str]) -> list[str]:
        files = []
        for root in roots:
            p = self.path / root
            if p.is_file():
                files.append(Path(root).as_posix())
            for q in sorted(p.rglob("*")) if p.is_dir() else []:
                if q.is_file() and "__pycache__" not in q.parts:
                    files.append(q.relative_to(self.path).as_posix())
        files += [f for f in ("pyproject.toml", self.lock_file) if (self.path / f).exists()]
        files += self.lock_path_sources()
        return list(dict.fromkeys(files))

    def lock_path_sources_outside(self) -> list[str]:
        """Paths the lock takes from outside the project directory (`../lib`): the flake contains
        only the project, so the build can't see them."""
        lock = self.path / self.lock_file
        try:
            data = tomllib.loads(lock.read_text()) if lock.exists() else {}
        except (tomllib.TOMLDecodeError, ValueError):
            return []
        out = []
        for p in data.get("package", []) + data.get("packages", []):
            src = p.get("source", {}) if "source" in p else {}
            rels = [src.get("path"), src.get("directory"), src.get("editable")]
            rels += [p[k].get("path") for k in ("archive", "directory") if isinstance(p.get(k), dict)]
            for rel in filter(None, rels):
                if not (self.path / rel).resolve().is_relative_to(self.path.resolve()):
                    out.append(f"{p.get('name', '?')} ({rel})")
        return sorted(set(out))

    def lock_path_sources(self) -> list[str]:
        """Files the lock takes from inside the project by path (a vendored wheel,
        a local package): build inputs, so part of the source boundary and the flake."""
        lock = self.path / self.lock_file
        try:
            data = tomllib.loads(lock.read_text()) if lock.exists() else {}
        except (tomllib.TOMLDecodeError, ValueError):
            return []
        paths = []
        for p in data.get("package", []):  # uv.lock
            src = p.get("source", {})
            if "path" in src or "directory" in src:
                paths.append(src.get("path") or src["directory"])
        for p in data.get("packages", []):  # pylock.toml
            for key in ("archive", "directory"):
                if isinstance(p.get(key), dict) and p[key].get("path"):
                    paths.append(p[key]["path"])
        files = []
        for rel in paths:
            q = (self.path / rel).resolve()
            if not q.is_relative_to(self.path.resolve()) or q == self.path.resolve():
                continue  # outside the project (check reports it) or the project itself
            for f in ([q] if q.is_file() else sorted(q.rglob("*")) if q.is_dir() else []):
                if f.is_file() and "__pycache__" not in f.parts:
                    files.append(f.relative_to(self.path.resolve()).as_posix())
        return files

    def dependency_manager(self) -> tuple[str, str]:
        """(manager, origin): the lock the environment is built from. uv is
        native; Poetry goes through the adapter in the flake template, which
        reads poetry.lock directly (no second lock, nothing resolved)."""
        declared = self.tool.get("dependencies")
        if declared is not None:
            if declared not in LOCK_FILES:
                raise ValueError(f"[tool.reproflow].dependencies must be one of {sorted(LOCK_FILES)}, got {declared!r}")
            return declared, "pyproject.toml [tool.reproflow].dependencies"
        found = [m for m, lock in LOCK_FILES.items() if (self.path / lock).exists()]
        if len(found) > 1:
            raise ValueError(f"both {' and '.join(LOCK_FILES[m] for m in found)} exist: "
                             f"set [tool.reproflow] dependencies = \"uv\" or \"poetry\"")
        if found:
            return found[0], f"inferred: {LOCK_FILES[found[0]]} exists"
        if "poetry" in self.pyproject.get("tool", {}):
            return "poetry", "inferred: [tool.poetry] exists"
        if (self.path / "requirements.txt").exists() and not self.pyproject.get("project", {}).get("dependencies"):
            return "pylock", "inferred: requirements.txt exists (pip)"
        return "uv", "default (uv, recommended)"

    @property
    def lock_file(self) -> str:
        return LOCK_FILES[self.dependency_manager()[0]]

    def metadata(self, key: str, default=None):
        """[project] metadata; Poetry 1 projects keep it in [tool.poetry]."""
        proj = self.pyproject.get("project", {})
        if key in proj:
            return proj[key], f"pyproject.toml [project].{key}"
        poetry = self.pyproject.get("tool", {}).get("poetry", {})
        if key in poetry:
            return poetry[key], f"pyproject.toml [tool.poetry].{key}"
        if key == "name" and not proj:
            return project_name_from(self.path), "default (directory name; no [project] table)"
        return default, f"pyproject.toml [project].{key}"

    def declared_dependencies(self) -> list[str]:
        if self.dependency_manager()[0] == "pylock":
            return [r.text for r in read_requirements(self.path / "requirements.txt")]
        proj = self.pyproject.get("project", {})
        if "dependencies" in proj or self.dependency_manager()[0] != "poetry":
            return list(proj.get("dependencies", []))
        deps = self.pyproject.get("tool", {}).get("poetry", {}).get("dependencies", {})
        return [f"{n} {json.dumps(s, sort_keys=True) if not isinstance(s, str) else s}" for n, s in deps.items() if n != "python"]

    def locked_packages(self) -> dict[str, str | list[str]]:
        # uv.lock is universal: one entry per resolution fork (e.g. per Python
        # version), so a package can have several locked versions.
        lock = self.path / self.lock_file
        if not lock.exists():
            return {}
        own = normalize_name(self.metadata("name")[0] or "")
        versions: dict[str, list[str]] = {}
        data = tomllib.loads(lock.read_text())
        for p in data.get("package", data.get("packages", [])):  # uv.lock/poetry.lock: [[package]]; pylock: [[packages]]
            if normalize_name(p["name"]) != own:
                versions.setdefault(normalize_name(p["name"]), []).append(p.get("version", "?"))
        return {k: v[0] if len(v) == 1 else sorted(v) for k, v in sorted(versions.items())}

    def nvidia_driver_requirement(self) -> tuple[dict, str] | None:
        """The host driver the locked CUDA runtime needs, and where its CUDA version comes from."""
        return gpu.cuda_driver_needs(self.locked_packages(), self.lock_file)

    def compile(self) -> dict:
        tool = self.tool
        o = "pyproject.toml"

        project = {key: self.at(f"/project/{key}", *self.metadata(key, default))
                   for key, default in (("name", None), ("version", "0.0.0"), ("description", ""))}

        def tool_or_default(key, default, why):
            if key in tool:
                return self.at(f"/environment/{key}", tool[key], f"{o} [tool.reproflow].{key}")
            return self.at(f"/environment/{key}", default, f"default ({why})")

        manager, manager_origin = self.dependency_manager()
        lock_name = LOCK_FILES[manager]
        lock_path = self.path / lock_name
        lock_origin = {"uv": "uv.lock (resolved by uv)",
                       "poetry": "poetry.lock (resolved by Poetry; the flake reads it through the adapter)",
                       "pylock": "pylock.toml (resolved by its creator, e.g. pip lock; the flake reads it through the adapter)"}[manager]
        environment = {
            "python": tool_or_default("python", "python3", "nixpkgs default python"),
            "nixpkgs": tool_or_default("nixpkgs", "nixos-25.11", "pinned plugin default, never 'latest'"),
            "scaffold": tool_or_default("scaffold", "uv", f"{lock_name} present" if lock_path.exists() else "recommended"),
            "wrapper_cwd": tool_or_default("wrapper_cwd", "caller", "relative paths resolve against the caller's cwd"),
            "dependencies": self.at("/environment/dependencies", self.declared_dependencies(),
                                    "requirements.txt" if manager == "pylock"
                                    else f"{o} [project].dependencies" if manager == "uv" or "dependencies" in self.pyproject.get("project", {})
                                    else f"{o} [tool.poetry.dependencies]"),
            "lock": {
                "manager": self.at("/environment/lock/manager", manager, manager_origin),
                "file": lock_name,
                "sha256": self.at("/environment/lock/sha256", sha256_file(lock_path) if lock_path.exists() else None, lock_origin),
                "packages": self.at("/environment/lock/packages", self.locked_packages(), lock_origin),
            },
        }

        extra_build = (self.pyproject.get("tool", {}).get("uv", {}) or {}).get("extra-build-dependencies")
        if extra_build:
            environment["extra_build_dependencies"] = self.at("/environment/extra_build_dependencies", extra_build,
                                                              f"{o} [tool.uv.extra-build-dependencies]")
        if tool.get("writable_source"):
            # code that writes next to its own files (logs/ under the package): nodes run a copy
            environment["writable_source"] = self.at("/environment/writable_source", True,
                                                     f"{o} [tool.reproflow].writable_source")
        if tool.get("extras"):
            # the project's extras the node environment includes (beyond [project].dependencies)
            environment["extras"] = self.at("/environment/extras", sorted(tool["extras"]),
                                            f"{o} [tool.reproflow].extras")

        tools, tools_cuda = self.tools()
        if tools:
            # nixpkgs packages on the nodes' PATH (e.g. llama-cpp's llama-server for a service node)
            environment["tools"] = self.at("/environment/tools", {"packages": sorted(tools), "cuda": tools_cuda},
                                           f"{o} [tool.reproflow.tools]")
            if tools_cuda:
                environment["cuda_archs"] = tool_or_default("cuda_archs", gpu.DEFAULT_CUDA_ARCHS, "V100 (7.0) to H100 (9.0)")
                cuda_set, why = gpu.tools_cuda_packages(environment["cuda_archs"], (tool.get("tools") or {}).get("cuda_packages"))
                if cuda_set:
                    environment["tools"]["cuda_packages"] = cuda_set
                    self.origins["/environment/tools/cuda_packages"] = why
        if "torch" in environment["scaffold"]:
            environment["torch_extensions"] = self.at(
                "/environment/torch_extensions", sorted(TORCH_EXTENSIONS | set(tool.get("torch_extensions", []))),
                "rf-py's known torch extensions" + (f" + {o} [tool.reproflow].torch_extensions" if tool.get("torch_extensions") else ""))
            environment["cuda_archs"] = tool_or_default("cuda_archs", gpu.DEFAULT_CUDA_ARCHS, "V100 (7.0) to H100 (9.0)")

        roots = self.source_roots()
        files = self.boundary_files(roots)
        source = {
            "layout": "include" if self.flat_layout else "roots",
            "roots": roots,
            "boundary_files": self.at("/source/boundary_files", files, f"source roots + pyproject.toml + {lock_name}"),
            "digest": self.at("/source/digest", sha256_bytes(canonical({f: sha256_file(self.path / f) for f in files}).encode()),
                              "sha256 over (path, sha256) of boundary files"),
        }

        artifacts = {}
        remote, urls, locked = remote_artifacts(tool), url_artifacts(tool), read_artifact_lock(self.path)
        for name, art in (tool.get("artifacts") or {}).items():
            artifacts[name] = {"kind": art.get("kind", "file"), "format": art.get("format"),
                               "fingerprint": art.get("fingerprint", "sha256")}
            if "snapshot" in art:  # state: false keeps only fingerprints, no Nix store snapshots
                artifacts[name]["snapshot"] = art["snapshot"]
            if art.get("ignore"):  # content fingerprints: volatile parts, e.g. "table.column"
                artifacts[name]["ignore"] = list(art["ignore"])
            if art.get("fingerprint") == "probe":  # the project's function says what identifies the content
                artifacts[name]["probe"] = {"run": art.get("probe", ""), "app": PROBE_APP + name}
            self.origins[f"/artifacts/{name}"] = art.get("_where") or f"{o} [tool.reproflow.artifacts.{name}]"
            if name in remote:
                decl, entry = remote[name], locked_entry(locked.get(name), remote[name])
                pinned = {"type": "hf", "repo_type": decl["type"], "repo": decl["repo"], "revision": decl["revision"],
                          "store": decl["store"], "env": decl["env"]}
                if entry:  # unlocked: no ref/digest; check reports it
                    pinned.update(commit=entry["commit"], ref=f"hf:{decl['repo']}@{entry['commit'][:7]}",
                                  digest=files_digest(entry["files"]), files=entry["files"])
                artifacts[name] = {"kind": "dir", "format": None, "fingerprint": "source", "source": pinned}
                self.origins[f"/artifacts/{name}/source"] = f"{ARTIFACTS_LOCK} (rfpy lock)"
            elif name in urls:
                decl, entry = urls[name], locked_entry(locked.get(name), urls[name])
                pinned = {"type": "url", "url": decl["url"], "store": decl["store"], "env": decl["env"]}
                if entry:  # unlocked: no ref/digest; check reports it
                    f = entry["files"][0]
                    pinned.update(ref=f"url:{f['path']}@sha256:{f['sha256'][:12]}",
                                  digest=files_digest(entry["files"]), files=entry["files"])
                artifacts[name] = {"kind": decl["kind"], "format": art.get("format"), "fingerprint": "source", "source": pinned}
                self.origins[f"/artifacts/{name}/source"] = f"{ARTIFACTS_LOCK} (rfpy lock)"

        nodes = {}
        driver = self.nvidia_driver_requirement()  # None unless the lock has CUDA (torch +cuXYZ or CUDA runtime wheels)
        # The node writes an in-process report if its level has in-process actions (seeds, framework
        # flags) and the runtime addon that performs them (and writes the report) is registered.
        runtime_registered = RUNTIME_ADDON in self.addons()
        shm_sizes = {}
        for name, node in (tool.get("nodes") or {}).items():
            origin = lambda key, name=name: self.key_origin(name, key)
            ptr = f"/nodes/{name}"
            template, declared = node.get("template"), node.get("profile")
            level = profiles.canonical_level(declared)  # old names (rf-py <= 0.0.4) are aliases
            frameworks, fw_origin = self.node_frameworks(node, origin)
            if shm := profiles.container_shm(frameworks):
                shm_sizes[name] = shm
            try:
                resolved = profiles.resolve(frameworks, level, self.threads(node)) if level in PROFILE_LEVELS else None
            except profiles.ProfileConflict as e:
                raise ValueError(f"node {name}: profile '{level}' over {frameworks}: {e}") from None
            if resolved:
                self.origins[f"{ptr}/profile/level"] = origin("profile") + (
                    f" ('{declared}', the name before rf-py 0.0.5)" if declared != level else "")
                self.origins[f"{ptr}/profile/frameworks"] = fw_origin
                self.origins[f"{ptr}/profile/in_process_report"] = (
                    f"derived: level '{level}' {'has' if level in SEEDING_LEVELS else 'has no'} in-process actions; "
                    f"runtime addon {'registered' if runtime_registered else 'not registered'}")
                self.origins[f"{ptr}/profile/env"] = (
                    f"rf-py profiles: level '{level}' over {', '.join(frameworks) or 'no framework'}"
                    + "".join(f"; {fw}: {', '.join(k for k, o in resolved['origin'].items() if o == fw)}"
                              for fw in dict.fromkeys(resolved["origin"].values())))
            nodes[name] = {
                "run": self.at(f"{ptr}/run", node.get("run"), origin("run")),
                "summary": self.at(f"{ptr}/summary", node.get("summary", ""), origin("summary") if "summary" in node else "default"),
                "template": self.at(f"{ptr}/template", template, origin("template") if template else "default (generic)"),
                "profile": None if resolved is None else {
                    "level": level, "threads": resolved["threads"], "name": resolved["name"],
                    "frameworks": resolved["frameworks"], "env": resolved["env"],
                    "in_process_report": level in SEEDING_LEVELS and runtime_registered,
                },
                "seed": self.node_seed(node, origin("seed"), ptr),
                "options": self.at(f"{ptr}/options", {"env": list(node["options"].get("env", []))}
                                   if isinstance(node.get("options"), dict) else None,
                                   origin("options") if "options" in node else "default (none)"),
            }
            if node.get("network"):  # its HTTP(S) traffic goes through reproflow's recorder
                nodes[name]["network"] = self.at(f"{ptr}/network", {"mode": node["network"]}, origin("network"))
            if node.get("apply_profile") == "launcher":
                nodes[name]["profile_applied_by"] = self.at(f"{ptr}/profile_applied_by", "launcher", origin("apply_profile"))
            svc = services.service_spec(node, frameworks, level)
            if svc is not None:  # a service node: `reproflow serve` runs it behind a gateway
                nodes[name]["service"] = self.at(f"{ptr}/service", svc, origin("service")
                                                 + "; volatile fields and determinism: rf-py protocol and engine tables")
            uses = services.uses_spec(node)
            if uses:  # services it calls: the core connects, records and replays them
                nodes[name]["uses"] = self.at(f"{ptr}/uses", uses, origin("uses"))
            nodes[name].update(self.node_io(node, origin, ptr))
            iface = interface.merged(node)
            if interface.is_new_style(node):
                # The interface tables: they give the bindings, the seed and the option variables.
                self.apply_interface(nodes[name], node, iface, origin, ptr)
            iface_spec = interface.spec(iface)
            seed = nodes[name].get("seed")
            if isinstance(seed, dict) and seed.get("env") and not any(
                    p.get("role") == "seed" for p in iface_spec["args"] + iface_spec["env"]):
                # the seeding profile's default variable: the node reads it too
                iface_spec["env"].append({"name": seed["env"], "type": "int", "role": "seed",
                                          **({"default": seed["default"]} if "default" in seed else {})})
            nodes[name]["interface"] = self.at(f"{ptr}/interface", iface_spec,
                                               (origin("args") + " / env / files / streams" if interface.is_new_style(node)
                                                else "derived: the older inputs/outputs, seed and options (open)")
                                               + ("; seed variable from the profile" if iface_spec["env"] and
                                                  iface_spec["env"][-1].get("role") == "seed" and not iface["env"].get(iface_spec["env"][-1]["name"]) else ""))
            env, why = node_env(nodes[name]), "derived: profile env + seed binding (baked into the node's wrapper)"
            if any(a in remote for a in nodes[name]["inputs"]):
                # Pinned Hugging Face inputs are in the node's cache layout: nothing else may come from the Hub.
                env = dict(sorted({**env, **HF_OFFLINE_ENV}.items()))
                why += " + Hugging Face offline (the node reads pinned remote artifacts)"
            nodes[name]["env"] = self.at(f"{ptr}/env", env, why)
            needs_driver = "cuda" in environment["scaffold"] or driver is not None or tools_cuda
            tools_driver = gpu.tools_driver_needs((environment.get("tools") or {}).get("cuda_packages")) if tools_cuda else None
            requirements = [gpu.driver_requirement(driver[0] if driver else tools_driver)] if needs_driver else []
            nodes[name]["host_requirements"] = self.at(f"{ptr}/host_requirements", requirements,
                                                       f"derived from scaffold '{environment['scaffold']}'"
                                                       + (" and CUDA tools ([tool.reproflow.tools].cuda)" if tools_cuda else "")
                                                       + (f" and CUDA {driver[0]['cuda']} in the lock ({driver[1]}); "
                                                          "driver versions: rf-py's CUDA driver table" if driver else ""))

        addons = {}
        for aname, addon in self.addons().items():
            if addon.get("package"):  # provided by a dependency in the lock, not a file in the project
                addons[aname] = {"version": 0, "path": None, "sha256": None, "package": addon["package"]}
            else:
                addons[aname] = {"version": addon.get("version"), "path": addon.get("path"), "sha256": addon.get("sha256")}
            self.origins[f"/addons/{aname}"] = (f"{self.lock_file} ({SDK_PACKAGE} dependency)" if addons[aname].get("package")
                                                else f'{o} [tool.reproflow.addons."{aname}"]')
        default_node = tool.get("default") or (next(iter(nodes)) if nodes else None)
        self.origins["/default_node"] = f"{o} [tool.reproflow].default" if "default" in tool else "default (first node)"

        inputs = {"pyproject.toml": sha256_file(self.pyproject_path)}
        if lock_path.exists():
            inputs[lock_name] = sha256_file(lock_path)
        if (remote or urls) and (self.path / ARTIFACTS_LOCK).exists():
            inputs[ARTIFACTS_LOCK] = sha256_file(self.path / ARTIFACTS_LOCK)
        if manager == "pylock":  # what the lock was made from (and the declared dependencies)
            read = set()
            read_requirements(self.path / "requirements.txt", read)
            for f in sorted(read):
                inputs[Path(f).relative_to(self.path).as_posix()] = sha256_file(Path(f))

        spec = {
            "schema_version": SCHEMA,
            "generated": "DERIVED FILE - do not edit. Regenerate with `reproflow compile`.",
            "plugin": {k: PLUGIN[k] for k in ("name", "language", "version")},
            "inputs": inputs,
            "project": project,
            "environment": environment,
            "source": source,
            "artifacts": artifacts,
            "nodes": nodes,
            "default_node": default_node,
            "addons": addons,
            "origins": dict(sorted(self.origins.items())),
        }
        if "runlog_dir" in tool:
            spec["runlog_dir"] = self.at("/runlog_dir", tool["runlog_dir"], f"{o} [tool.reproflow].runlog_dir")
        # The image tag carries a digest of everything else in the spec, so each
        # compiled state gets its own image instead of overwriting name:version.
        content = spec_digest(spec)[:12]
        spec["container"] = {"image": f"{project['name']}:{project['version']}-{content}", "workdir": "/work",
                             "entrypoints": {n: f"/bin/{n}" for n in nodes}}
        if shm_sizes:
            spec["container"]["shm_size"] = dict(sorted(shm_sizes.items()))
            self.origins["/container/shm_size"] = "derived: frameworks that hand data over shared memory (rfpy profiles.CONTAINER_SHM)"
        self.origins["/container/image"] = "derived: name:version-<digest of the rest of the spec>"
        spec["origins"] = dict(sorted(self.origins.items()))
        spec["spec_digest"] = spec_digest(spec)
        return spec

    def node_seed(self, node: dict, seed_origin: str, ptr: str):
        raw = node.get("seed")
        if raw is None:
            # Only nodes that use a seed get one: those whose profile seeds RNGs.
            if profiles.canonical_level(node.get("profile")) not in SEEDING_LEVELS:
                return self.at(f"{ptr}/seed", None, "none (no seeding profile; declare `seed = …` to add one)")
            return self.at(f"{ptr}/seed", {"env": DEFAULT_SEED_ENV, "default": 0},
                           f"default for profile '{node.get('profile')}' (env {DEFAULT_SEED_ENV}, default 0)")
        if not isinstance(raw, dict):
            return self.at(f"{ptr}/seed", raw, seed_origin)  # invalid; `check` reports it
        return self.at(f"{ptr}/seed", {k: raw[k] for k in ("env", "arg", "default") if k in raw}, seed_origin)

    def apply_interface(self, spec_node: dict, node: dict, iface: dict, origin, ptr: str) -> None:
        """Bindings, inputs, outputs, seed and option variables from a node's interface tables."""
        fields = interface.legacy_fields(iface)
        module = self.module_file(node.get("run"))
        bindings = {}
        for art, binding in fields["bindings"].items():
            where = origin("args") + f" ({art})"
            if (binding.get("arg") or binding.get("env")) and "default" not in binding:
                found = self.code_default(binding, module)
                if found:
                    binding["default"], found_at = found
                    where += f"; default from {found_at}"
            bindings[art] = self.at(f"{ptr}/bindings/{art}", binding, where)
        spec_node["bindings"] = dict(sorted(bindings.items()))
        # artifacts listed without a place (older inputs/outputs lists): reproflow provides remote ones
        for role, key in (("inputs", "inputs"), ("outputs", "outputs")):
            for art in spec_node.get(key, []):
                if art not in fields[role] and art not in bindings:
                    fields[role].append(art)
        spec_node["inputs"], spec_node["outputs"] = fields["inputs"], fields["outputs"]
        seeded = {**node, "seed": fields["seed"]} if fields["seed"] else {k: v for k, v in node.items() if k != "seed"}
        spec_node["seed"] = self.node_seed(seeded, origin("args") + " (role = \"seed\")", ptr)
        spec_node["options"] = self.at(f"{ptr}/options", {"env": fields["option_env"]} if fields["option_env"] else None,
                                       origin("env") if fields["option_env"] else "default (none)")

    def node_io(self, node: dict, origin, ptr: str) -> dict:
        """inputs/outputs: a list of artifact names (declared, not bound), or a
        table name -> binding ({ arg | env | path, file, default }). Bound
        artifacts are located and fingerprinted by reproflow at run time."""
        io: dict = {"inputs": [], "outputs": [], "bindings": {}}
        module = self.module_file(node.get("run"))
        for role in ("inputs", "outputs"):
            raw = node.get(role) or []
            if isinstance(raw, list):
                io[role] = [a for a in raw if isinstance(a, str)]
                continue
            if not isinstance(raw, dict):
                continue  # invalid; `check` reports it
            io[role] = list(raw)
            for art, b in raw.items():
                if not isinstance(b, dict) or not b:
                    continue
                binding = {k: b[k] for k in BINDING_KEYS if k in b}  # kind/format/fingerprint describe the artifact
                where = f"{origin(role)}.{art}"
                if (binding.get("arg") or binding.get("env")) and "default" not in binding:
                    found = self.code_default(binding, module)
                    if found:
                        binding["default"], found_at = found
                        where += f"; default from {found_at}"
                io["bindings"][art] = self.at(f"{ptr}/bindings/{art}", binding, where)
        io["bindings"] = dict(sorted(io["bindings"].items()))
        return io

    def module_file(self, target: str | None) -> Path | None:
        """The source file of a node's run target ('pkg.mod:func' or a script path), if it exists."""
        if re.fullmatch(RUN_SCRIPT_RE, target or ""):
            return self.script_file(target)
        if not re.fullmatch(r"[\w.]+:\w+", target or ""):
            return None
        module = target.split(":")[0].replace(".", "/")
        try:
            dirs = self.module_search_dirs(self.source_roots())
        except ValueError:
            return None
        return next((c for r in dirs for c in (self.path / r / (module + ".py"), self.path / r / module / "__init__.py")
                     if c.exists()), None)

    def code_default(self, binding: dict, prefer: Path | None) -> tuple[str, str] | None:
        """The string default the code itself gives a binding's argument
        (add_argument(flag, default=...)) or variable (os.environ.get(VAR, ...),
        os.getenv(VAR, ...)), from the node's module, else any source file."""
        try:
            files = [self.path / f for f in self.boundary_files(self.source_roots()) if f.endswith(".py")]
        except ValueError:
            return None
        if prefer is not None:
            files = [prefer] + [f for f in files if f != prefer]
        for f in files:
            if binding.get("arg"):
                found, what = _cli_flag_default(f, binding["arg"]), f"add_argument('{binding['arg']}')"
            else:
                found, what = _env_default(f, binding["env"]), f"os.environ.get('{binding['env']}', …)"
            if found is not None:
                return found[0], f"{what} in {f.relative_to(self.path).as_posix()}:{found[1]}"
        return None

    def package_dir(self, package: str | None = None) -> Path:
        """The directory of the project's (first) Python package."""
        if package is None:
            runs = [n.get("run", "") for n in (self.tool.get("nodes") or {}).values()
                    if not re.fullmatch(RUN_SCRIPT_RE, n.get("run", "") or "")]
            package = runs[0].split(".")[0].split(":")[0] if runs and runs[0] else None
        if not package:  # no nodes yet: the only package under the source roots
            found = sorted({d.name for r in self.module_search_dirs(self.source_roots())
                            for d in (self.path / r).glob("*/") if (d / "__init__.py").exists()})
            package = found[0] if len(found) == 1 else None
        if not package:
            raise ValueError("cannot tell the project's package; pass --package")
        for root in self.module_search_dirs(self.source_roots()):
            d = self.path / root / package
            if (d / "__init__.py").exists():
                return d
        if self.flat_layout and (self.path / f"{package}.py").exists():
            return self.path  # flat layout: top-level modules, no package
        raise ValueError(f"package '{package}' not found under {self.source_roots()}; pass --package")


def _toml_str(s: str) -> str:
    return json.dumps(s)


SAFE_ENV_VALUE = re.compile(r"^[A-Za-z0-9_:./,+=-]*$")


def node_env(node: dict) -> dict[str, str]:
    """Env baked into a node's wrapper: its profile env plus its seed binding."""
    env = dict((node.get("profile") or {}).get("env", {}))
    seed = node.get("seed")
    if isinstance(seed, dict) and (seed.get("arg") or seed.get("env")):
        env["RF_SEED_SOURCE"] = f"arg:{seed['arg']}" if seed.get("arg") else f"env:{seed['env']}"
        if seed.get("default") is not None:
            env["RF_SEED_DEFAULT"] = str(seed["default"])
    for v in env.values():
        if not SAFE_ENV_VALUE.match(v):
            raise SystemExit(f"rf-py: env value {v!r} is not safe to bake")
    return dict(sorted(env.items()))


def compile_to_disk(project: Project) -> dict:
    spec = project.compile()
    (project.path / SPEC_FILE).write_text(json.dumps(spec, indent=2) + "\n")
    log(f"wrote {SPEC_FILE} (spec_digest {spec['spec_digest'][:16]})")
    # The flake comes from the spec alone (rfpy render-spec), so it can't
    # disagree with what the reproflow core reads.
    with tempfile.TemporaryDirectory(prefix="rfpy-compile-") as tmp:
        text = render_from_spec(project.path, out=Path(tmp) / "flake.nix").read_text()
    lock = spec["environment"]["lock"]["file"]
    header = (GEN_HEADER + f"# spec_digest: {spec['spec_digest']}\n"
              f"# by: {PLUGIN['name']} {PLUGIN['version']} from pyproject.toml, {lock}, source roots\n")
    (project.path / "flake.nix").write_text(header + text)
    log("wrote flake.nix")
    return spec
