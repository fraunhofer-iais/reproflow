"""Remote artifacts (Hugging Face repos, URLs) pinned in reproflow.lock.json."""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

from .snippets import HF_ENDPOINT, HF_TYPES, hf_file_url
from .common import ARTIFACTS_LOCK, HF_FILE_PATH, _size, canonical, sha256_bytes

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .project import Project


#
# Declared in [tool.reproflow.artifacts] with source = "hf", resolved by
# `rfpy lock` to a commit and the sha256 of every file. The flake fetches
# each file as a fixed-output derivation (store = true, the default) or the
# node's wrapper fetches them into a verified cache (store = false).

def hf_decl(name: str, art: dict) -> dict:
    """A remote artifact's declaration with defaults."""
    return {
        "type": art.get("type", "model"),
        "repo": art.get("repo", ""),
        "revision": art.get("revision", "main"),
        "include": list(art.get("include", [])),
        "exclude": list(art.get("exclude", [])),
        "store": art.get("store", True),
        "env": art.get("env") or "RF_ARTIFACT_" + re.sub(r"[^A-Za-z0-9]", "_", name).upper(),
    }


def remote_artifacts(tool: dict) -> dict[str, dict]:
    return {n: hf_decl(n, a) for n, a in (tool.get("artifacts") or {}).items()
            if isinstance(a, dict) and a.get("source") == "hf"}


def url_decl(name: str, art: dict) -> dict:
    """A url artifact's declaration with defaults: one file, from a URL, pinned by sha256."""
    return {
        "source": "url",
        "url": art.get("url", ""),
        "sha256": art.get("sha256"),
        "kind": art.get("kind", "file"),
        "store": art.get("store", True),
        "env": art.get("env") or "RF_ARTIFACT_" + re.sub(r"[^A-Za-z0-9]", "_", name).upper(),
    }


def url_artifacts(tool: dict) -> dict[str, dict]:
    return {n: url_decl(n, a) for n, a in (tool.get("artifacts") or {}).items()
            if isinstance(a, dict) and a.get("source") == "url"}


def pinned_artifacts(tool: dict) -> dict[str, dict]:
    """Every remote artifact (Hugging Face repos and url files): pinned in the lock, provided by reproflow."""
    return {**remote_artifacts(tool), **url_artifacts(tool)}


def url_file_name(url: str) -> str:
    name = urllib.parse.unquote(urllib.parse.urlparse(url).path.rsplit("/", 1)[-1])
    return name if name and HF_FILE_PATH.match(name) and "/" not in name else "download"


def url_resolve(decl: dict) -> dict:
    """The lock entry of a url artifact. A declared sha256 is taken as it is (it is checked when the
    file is fetched); else the file is downloaded once and hashed."""
    url, sha = decl["url"], decl["sha256"]
    size = None
    if not sha:
        h, size = hashlib.sha256(), 0
        req = urllib.request.Request(url, headers={"User-Agent": "reproflow"})
        with urllib.request.urlopen(req, timeout=120) as r:
            while chunk := r.read(1 << 20):
                h.update(chunk)
                size += len(chunk)
        sha = h.hexdigest()
    return {"source": "url", "url": url, "sha256": decl["sha256"],
            "files": [{"path": url_file_name(url), "size": size, "sha256": sha, "url": url}]}


def resolution_key(decl: dict) -> dict:
    """What the lock was resolved from: a change in any of these needs a new lock."""
    if decl.get("source") == "url":
        return {"url": decl["url"], "sha256": decl["sha256"]}
    return hf_resolution_key(decl)


def hf_resolution_key(decl: dict) -> dict:
    """What the lock was resolved from: a change in any of these needs a new lock."""
    return {k: decl[k] for k in ("type", "repo", "revision", "include", "exclude")}


def hf_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "reproflow"})
    if os.environ.get("HF_TOKEN"):  # gated or private repos; never written anywhere
        req.add_header("Authorization", f"Bearer {os.environ['HF_TOKEN']}")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise ValueError(f"{url}: HTTP {e.code}" + (" (gated or private: set HF_TOKEN)" if e.code in (401, 403) else "")) from e


def hf_resolve(decl: dict) -> dict:
    """The lock entry of a declaration: the commit its revision points to now,
    and every selected file with its size and sha256."""
    repo_type, repo, revision = decl["type"], decl["repo"], decl["revision"]
    info = json.loads(hf_get(f"{HF_ENDPOINT}/api/{HF_TYPES[repo_type]}/{repo}/revision/"
                             f"{urllib.parse.quote(revision, safe='')}?blobs=true"))
    commit = info["sha"]
    include, exclude = decl["include"] or ["*"], decl["exclude"]
    files = []
    for s in info.get("siblings", []):
        path = s["rfilename"]
        if not any(fnmatch.fnmatch(path, p) for p in include) or any(fnmatch.fnmatch(path, p) for p in exclude):
            continue
        if not HF_FILE_PATH.match(path):
            raise ValueError(f"{repo}: file name {path!r} has characters reproflow doesn't handle; exclude it")
        lfs = s.get("lfs") or {}
        if lfs.get("sha256"):  # large files: the Hub knows their sha256
            files.append({"path": path, "size": lfs.get("size", s.get("size")), "sha256": lfs["sha256"]})
        else:  # small files (git blobs): the Hub has only a sha1 of the blob, so hash them here
            data = hf_get(hf_file_url(repo_type, repo, commit, path))
            files.append({"path": path, "size": len(data), "sha256": sha256_bytes(data)})
    if not files:
        raise ValueError(f"{repo}@{commit[:7]}: no files match include {include} / exclude {exclude}")
    return {"source": "hf", **hf_resolution_key(decl), "commit": commit, "gated": bool(info.get("gated")),
            "files": sorted(files, key=lambda f: f["path"])}


def read_artifact_lock(path: Path) -> dict:
    lock = path / ARTIFACTS_LOCK
    return json.loads(lock.read_text()).get("artifacts", {}) if lock.exists() else {}


def locked_entry(locked: dict, decl: dict) -> dict | None:
    """The lock entry if it was resolved from exactly this declaration."""
    if locked and {k: locked.get(k) for k in resolution_key(decl)} == resolution_key(decl):
        return locked
    return None


def files_digest(files: list[dict]) -> str:
    """Content identity of a pinned artifact: its files and their hashes (not where they came from)."""
    return "sha256:" + sha256_bytes(canonical({f["path"]: f["sha256"] for f in files}).encode())


def cmd_lock(project: Project, names: list[str], update: bool) -> int:
    remote = pinned_artifacts(project.tool)
    unknown = [n for n in names if n not in remote]
    if unknown:
        print(f"not remote artifacts: {unknown} (remote: {sorted(remote)})", file=sys.stderr)
        return 1
    old = read_artifact_lock(project.path)
    new, failed = {}, False
    for name, decl in sorted(remote.items()):
        entry = locked_entry(old.get(name), decl)
        is_url = decl.get("source") == "url"
        if entry and not (update and (not names or name in names)):
            new[name] = entry
            print(f"  {name:16} " + (f"{decl['url']}  sha256:{entry['files'][0]['sha256'][:12]}" if is_url
                                     else f"{decl['repo']}@{entry['commit'][:7]}") + "  unchanged")
            continue
        try:
            entry = url_resolve(decl) if is_url else hf_resolve(decl)
        except (ValueError, OSError, KeyError) as e:
            failed = True
            print(f"  {name:16} {decl['url'] if is_url else decl['repo']}: {e}", file=sys.stderr)
            if old.get(name):
                new[name] = old[name]
            continue
        new[name] = entry
        if is_url:
            f = entry["files"][0]
            print(f"  {name:16} url {decl['url']}  sha256:{f['sha256'][:12]}" + (f"  ({_size(f['size'])})" if f["size"] else ""))
            continue
        was = (old.get(name) or {}).get("commit")
        size = sum(f["size"] or 0 for f in entry["files"])
        print(f"  {name:16} hf {decl['type']} {decl['repo']}  {decl['revision']} -> {entry['commit'][:7]}"
              f"  ({len(entry['files'])} files, {_size(size)})" + (f"  (was {was[:7]})" if was and was != entry["commit"] else ""))
        if entry["gated"] and decl["store"]:
            print(f"  {name:16} gated: the Nix store can't fetch it with your token; set store = false "
                  f"(the node fetches it with HF_TOKEN)", file=sys.stderr)
    dropped = sorted(set(old) - set(remote))
    for name in dropped:
        print(f"  {name:16} removed (no longer declared)")
    (project.path / ARTIFACTS_LOCK).write_text(json.dumps({"version": 1, "artifacts": new}, indent=2) + "\n")
    print(f"wrote {ARTIFACTS_LOCK}")
    return 1 if failed else 0
