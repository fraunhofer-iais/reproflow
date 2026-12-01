"""What `rfpy render-spec` adds to a flake from the reproflow spec.

Text the app wrappers and the flake's let get in spec mode (see
templates/python/_partials/__RF_APP_WRAPPER.mustache): the host NVIDIA driver
bridge, the node's cache, pinned remote artifacts (Hugging Face repos as
fixed-output derivations, or a verified cache), declared inputs passed through
by name, and the container's files and labels.
"""

from __future__ import annotations

import base64
import os
import re
import urllib.parse

HF_ENDPOINT = "https://huggingface.co"
HF_TYPES = {"model": "models", "dataset": "datasets"}
# Library versions that need another delivery (tested offline): sentence-transformers
# before 2.3 keep their own cache instead of the Hub's; datasets before 3.6 skip
# symlinked files when loading a directory.
LEGACY_SENTENCE_TRANSFORMERS = "2.3"
DATASETS_FOLLOWS_SYMLINKS = "3.6"

def _version_key(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v.split("+")[0])[:4])

def hf_file_url(repo_type: str, repo: str, commit: str, path: str) -> str:
    prefix = "" if repo_type == "model" else "datasets/"
    return f"{HF_ENDPOINT}/{prefix}{repo}/resolve/{commit}/{urllib.parse.quote(path)}"

# Host NVIDIA driver bridge, inserted into the wrappers of nodes that declare
# the "nvidia-driver" host requirement (gpu.NVIDIA_DRIVER). It is part of the node (pinned with it),
# not of the executor. It links only the driver libraries into a private
# directory, so no other host library (glibc, libstdc++, ...) becomes visible.
# Written as Nix '' string + unquoted heredoc: runtime `$` is `\$`, `${` is `\''${`.
DRIVER_BRIDGE = r'''# reproflow: host NVIDIA driver bridge (node-owned; links only driver libraries)
rf_drv_dir=""
for d in "\''${RF_HOST_DRIVER_DIR:-}" /run/opengl-driver/lib /usr/lib/x86_64-linux-gnu /usr/lib64 /usr/local/nvidia/lib64 /usr/lib/wsl/lib; do
  if [ -n "\$d" ] && [ -e "\$d/libcuda.so.1" ]; then rf_drv_dir="\$d"; break; fi
done
if [ -n "\$rf_drv_dir" ]; then
  rf_drv_shim="\''${TMPDIR:-/tmp}/reproflow-driver-\$(${pkgs.coreutils}/bin/id -u)/\$(printf %s "\$rf_drv_dir" | ${pkgs.coreutils}/bin/tr / _)"
  ${pkgs.coreutils}/bin/mkdir -p "\$rf_drv_shim"
  for f in "\$rf_drv_dir"/libcuda.so* "\$rf_drv_dir"/libnvidia-ml.so* "\$rf_drv_dir"/libnvidia-ptxjitcompiler.so* "\$rf_drv_dir"/libnvidia-nvvm.so* "\$rf_drv_dir"/libnvidia-gpucomp.so*; do
    if [ -e "\$f" ]; then ${pkgs.coreutils}/bin/ln -sfn "\$f" "\$rf_drv_shim/"; fi
  done
  rf_drv_version=""
  for f in "\$rf_drv_dir"/libcuda.so.*.*; do if [ -e "\$f" ]; then rf_drv_version="\''${f##*/libcuda.so.}"; fi; done
  rf_ld=""
  for kv in \$base_env_args; do case "\$kv" in LD_LIBRARY_PATH=*) rf_ld="\''${kv#LD_LIBRARY_PATH=}";; esac; done
  pre_env_args="\$pre_env_args LD_LIBRARY_PATH=\''${rf_ld:+\$rf_ld:}\$rf_drv_shim RF_HOST_DRIVER_DIR_USED=\$rf_drv_dir RF_HOST_DRIVER_VERSION=\$rf_drv_version"
else
  pre_env_args="\$pre_env_args RF_HOST_DRIVER_DIR_USED=none"
fi
'''

# Appended to the bridge when the spec states the driver the node's CUDA needs
# (its host requirement's min_version, see gpu.driver_requirement). Warns only: the node may still run on the CPU.
DRIVER_CHECK = r'''# reproflow: CUDA @CUDA@ needs a host NVIDIA driver >= @MIN@
if [ -n "\''${rf_drv_version:-}" ] && [ "\$(printf '%s\n' @MIN@ "\$rf_drv_version" | ${pkgs.coreutils}/bin/sort -V | ${pkgs.coreutils}/bin/head -n 1)" != "@MIN@" ]; then
  echo "reproflow: host NVIDIA driver \$rf_drv_version is older than @MIN@, the minimum for CUDA @CUDA@: CUDA calls will fail (frameworks fall back to the CPU)" >&2
fi
'''

# Files a minimal image lacks but programs expect: a user database (libraries
# look up the current user) and a world-writable /tmp.
IMAGE_EXTRA_COMMANDS = """        extraCommands = ''
          mkdir -p -m 1777 tmp
          mkdir -p etc
          echo 'root:x:0:0:root:/root:/bin/sh' > etc/passwd
          echo 'nobody:x:65534:65534:nobody:/nonexistent:/bin/sh' >> etc/passwd
          echo 'root:x:0:' > etc/group
          echo 'nogroup:x:65534:' >> etc/group
        '';"""

def declared_env(node: dict) -> list[str]:
    """Env vars a node declares as inputs: its seed variable, env options and
    env bindings. The wrapper takes exactly these from its environment (e.g.
    `docker run -e RF_SEED=3`); everything else stays hermetic."""
    names = []
    if isinstance(node.get("seed"), dict) and node["seed"].get("env"):
        names.append(node["seed"]["env"])
    names += (node.get("options") or {}).get("env", [])
    names += [b["env"] for b in (node.get("bindings") or {}).values() if b.get("env")]
    return list(dict.fromkeys(n for n in names if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", n)))

PASSTHROUGH_COMMENT = "# reproflow: the node's declared inputs pass through by name (seed, options, env bindings)"

# Inside the generated heredoc: \$ is a runtime $, ''${ a literal ${ in the nix string.
PASSTHROUGH_LINE = 'if [ -n "\\\'\'${{{v}+x}}" ]; then user_env+=("{v}=\\${v}"); fi'

# Remote artifacts with store = false: the node's wrapper runs this before the
# node, with the cache root and the node's manifest (tab-separated):
#   F name sha256 size path url          a file, fetched once into blobs/<sha256>
#   A name hubdir commit revision snap st  an artifact: its Hugging Face cache entry
# It builds a view (snap/<name>/... as hardlinks to the blobs, hub/ and st/
# layouts) per manifest, moves it into place atomically and prints its path;
# a view whose files aren't the current blobs any more is rebuilt.
# Blobs are checked by sha256 when fetched; their modification time is then
# set to 1, so every run checks size and modification time (any later write
# changes them) and RF_ARTIFACT_VERIFY=1 the sha256 again.
ARTIFACT_FETCH = r'''set -euo pipefail
PATH=@PATH@
cache=$1 manifest=$2
key=$(basename "$manifest"); key=${key%%-*}
view="$cache/views/$key"
mkdir -p "$cache/blobs" "$cache/tmp" "$cache/views"
stale=0
[ -e "$view/.complete" ] || stale=1
# 1) every blob present and unchanged (fetched and checked if missing)
while IFS=$'\t' read -r kind name sha size rel url; do
  [ "$kind" = F ] || continue
  blob="$cache/blobs/$sha"
  if [ ! -e "$blob" ]; then
    echo "reproflow: fetching $name/$rel ($size bytes)" >&2
    tmp=$(mktemp "$cache/tmp/blob.XXXXXX")
    auth=()
    if [ -n "${HF_TOKEN:-}" ]; then auth=(-H "Authorization: Bearer $HF_TOKEN"); fi
    if ! curl -fsSL --retry 3 --cacert @CACERT@ "${auth[@]}" -o "$tmp" "$url"; then
      rm -f "$tmp"; echo "reproflow: download failed: $url" >&2; exit 3
    fi
    got=$(sha256sum "$tmp" | cut -c1-64)
    if [ "$got" != "$sha" ]; then
      rm -f "$tmp"; echo "reproflow: $name/$rel: sha256 $got, the lock says $sha" >&2; exit 3
    fi
    touch -d @1 "$tmp"; chmod 0444 "$tmp"; mv -f "$tmp" "$blob"
  elif [ "$(stat -c %s:%Y "$blob")" != "$size:1" ] ||
       { [ "${RF_ARTIFACT_VERIFY:-0}" = 1 ] && [ "$(sha256sum "$blob" | cut -c1-64)" != "$sha" ]; }; then
    echo "reproflow: cached $name/$rel ($blob) does not match the lock; delete it to fetch it again" >&2; exit 3
  fi
  # the view links this very blob (a refetched blob is a new file)
  [ "$view/snap/$name/$rel" -ef "$blob" ] || stale=1
done < "$manifest"
# 2) the view: snap/<name>/... linked to the blobs, hub/ and st/ layouts
if [ "$stale" = 1 ]; then
  build=$(mktemp -d "$cache/tmp/view.XXXXXX")
  mkdir -p "$build/hub" "$build/st" "$build/snap"
  while IFS=$'\t' read -r kind f1 f2 f3 f4 f5 f6; do
    case "$kind" in
      F)
        name=$f1 blob="$cache/blobs/$f2" rel=$f4
        mkdir -p "$build/snap/$name/$(dirname "$rel")"
        ln "$blob" "$build/snap/$name/$rel" 2>/dev/null || ln -s "$blob" "$build/snap/$name/$rel" ;;
      A)
        name=$f1 dir=$f2 commit=$f3 rev=$f4 snap=$f5 st=$f6
        target=$snap stTarget=$snap
        if [ "$snap" = - ]; then target="../../../snap/$name" stTarget="../snap/$name"; fi
        # code that names only the repo asks for main: it gets the pinned commit too
        mkdir -p "$build/hub/$dir/snapshots" "$build/hub/$dir/refs/$(dirname "$rev")"
        printf %s "$commit" > "$build/hub/$dir/refs/main"
        if [ "$rev" != "$commit" ]; then printf %s "$commit" > "$build/hub/$dir/refs/$rev"; fi
        ln -s "$target" "$build/hub/$dir/snapshots/$commit"
        if [ "$st" != - ]; then ln -s "$stTarget" "$build/st/$st"; fi ;;
    esac
  done < "$manifest"
  touch "$build/.complete"
  if [ -e "$view" ]; then
    old=$(mktemp -d "$cache/tmp/old.XXXXXX")
    mv -T "$view" "$old/view" 2>/dev/null || true
  fi
  mv -T "$build" "$view" 2>/dev/null || rm -rf "$build"   # another run was faster
  rm -rf "${old:-}"
fi
echo "$view"
'''

def _nix_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("${", "\\${") + '"'

def _nix_indented(s: str) -> str:
    """Text for the inside of a Nix '' string."""
    return s.replace("''", "'''").replace("${", "''${")

def _store_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9+._?=-]", "_", s).lstrip(".") or "file"

def _locked_below(spec: dict, package: str, version: str) -> bool:
    locked = spec["environment"]["lock"]["packages"].get(package)
    versions = [locked] if isinstance(locked, str) else (locked or [])
    return any(_version_key(v) < _version_key(version) for v in versions)

def hf_cache_dir(source: dict) -> str:
    return f"{HF_TYPES[source['repo_type']]}--{source['repo'].replace('/', '--')}"

def remote_inputs(spec: dict) -> dict[str, list[str]]:
    """node -> its pinned Hugging Face inputs."""
    pinned = {n for n, a in spec["artifacts"].items() if (a.get("source") or {}).get("digest")}
    users = {node: [a for a in n["inputs"] if a in pinned] for node, n in spec["nodes"].items()}
    return {k: v for k, v in users.items() if v}

def file_url(source: dict, f: dict) -> str:
    """Where a pinned file comes from: its own url (url sources), or the Hub's at the commit."""
    return f.get("url") or hf_file_url(source["repo_type"], source["repo"], source["commit"], f["path"])


def artifacts_nix(spec: dict, indent: str) -> str:
    """let-bindings: the pinned remote artifacts, as fixed-output derivations."""
    users = remote_inputs(spec)
    sources = {a: spec["artifacts"][a]["source"] for arts in users.values() for a in arts}
    copy_datasets = _locked_below(spec, "datasets", DATASETS_FOLLOWS_SYMLINKS)
    legacy_st = _locked_below(spec, "sentence-transformers", LEGACY_SENTENCE_TRANSFORMERS)
    st_name = lambda s: s["repo"].replace("/", "_") if legacy_st and s.get("repo_type") == "model" else "-"
    out = ["# reproflow: pinned remote artifacts (reproflow.lock.json). Each file is a fixed-output",
           "# derivation (sha256 from the lock); a snapshot is a folder of them, and each node gets a",
           "# Hugging Face cache layout of its inputs. store = false: fetched by the node's wrapper.",
           "reproflowArtifacts = rec {",
           "  file = name: url: hash: pkgs.fetchurl { inherit name url hash; };",
           "  snap = {"]
    for name, src in sorted(sources.items()):
        if not src["store"]:
            continue
        prefix = "hf" if src["type"] == "hf" else src["type"]
        drv = _nix_str(_store_name(f"{prefix}-{name}-{(src.get('commit') or src['files'][0]['sha256'])[:7]}"))
        fetch = lambda f, src=src, prefix=prefix: (f"(file {_nix_str(_store_name(prefix + '-' + f['path'].rsplit('/', 1)[-1]))} "
                                                   f"{_nix_str(file_url(src, f))} "
                                                   f"{_nix_str('sha256-' + base64.b64encode(bytes.fromhex(f['sha256'])).decode())})")
        if src.get("repo_type") == "dataset" and copy_datasets:  # real files: older datasets skip symlinks
            out.append(f"    {_nix_str(name)} = pkgs.runCommand {drv} {{ }} ''")
            out += [f"      install -D -m 0444 ${{{fetch(f)}}} \"$out/{_nix_indented(f['path'])}\"" for f in src["files"]]
            out.append("    '';")
        else:
            out.append(f"    {_nix_str(name)} = pkgs.linkFarm {drv} [")
            out += [f"      {{ name = {_nix_str(f['path'])}; path = {fetch(f)}; }}" for f in src["files"]]
            out.append("    ];")
    out += ["  };", "  hub = {"]
    for node, arts in sorted(users.items()):
        if not all(sources[a]["store"] for a in arts):
            continue  # built by the fetch script
        out += [f"    {_nix_str(node)} = pkgs.runCommand {_nix_str(_store_name('reproflow-hf-cache-' + node))} {{ }} ''",
                '      mkdir -p "$out/hub" "$out/st"']
        for a in arts:
            if sources[a]["type"] != "hf":
                continue  # a plain file: no Hugging Face cache entry
            s, d = sources[a], f"$out/hub/{hf_cache_dir(sources[a])}"
            out.append(f'      mkdir -p "{d}/snapshots" "{d}/refs/{os.path.dirname(s["revision"]) or "."}"')
            # code that names only the repo asks for main: it gets the pinned commit too
            for ref in dict.fromkeys(["main"] + ([s["revision"]] if s["revision"] != s["commit"] else [])):
                out.append(f'      printf %s {s["commit"]} > "{d}/refs/{ref}"')
            out.append(f'      ln -s ${{snap.{_nix_str(a)}}} "{d}/snapshots/{s["commit"]}"')
            if st_name(s) != "-":
                out.append(f'      ln -s ${{snap.{_nix_str(a)}}} "$out/st/{st_name(s)}"')
        out.append("    '';")
    out += ["  };", "  manifest = {"]
    for node, arts in sorted(users.items()):
        if all(sources[a]["store"] for a in arts):
            continue
        out.append(f"    {_nix_str(node)} = pkgs.writeText {_nix_str(_store_name('reproflow-artifacts-' + node))} ''")
        for a in arts:
            s = sources[a]
            snap = f"${{snap.{_nix_str(a)}}}" if s["store"] else "-"
            if s["type"] == "hf":
                fields = ["A", a, hf_cache_dir(s), s["commit"], s["revision"]]
                out.append("      " + "\t".join(_nix_indented(x) for x in fields) + f"\t{snap}\t{_nix_indented(st_name(s))}")
            if not s["store"]:
                out += ["      " + "\t".join(_nix_indented(str(x)) for x in
                                          ("F", a, f["sha256"], f["size"], f["path"], file_url(s, f)))
                        for f in s["files"]]
        out.append("    '';")
    out += ["  };",
            '  fetch = pkgs.writeShellScript "reproflow-artifact-fetch" \'\'',
            *["    " + line if line else "" for line in _nix_indented(ARTIFACT_FETCH).replace(
                "@PATH@", "${pkgs.coreutils}/bin:${pkgs.curl}/bin").replace(
                "@CACERT@", "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt").splitlines()],
            "  '';",
            "};"]
    return "".join(f"\n{indent}{line}" if line else "\n" for line in out)

def artifact_env_snippet(spec: dict, node: str) -> str:
    """Wrapper lines that hand a node its pinned remote artifacts."""
    arts = remote_inputs(spec).get(node, [])
    sources = {a: spec["artifacts"][a]["source"] for a in arts}
    legacy_st = _locked_below(spec, "sentence-transformers", LEGACY_SENTENCE_TRANSFORMERS)
    # a file artifact (a url source) gets the file's path, a dir artifact its folder
    leaf = lambda a: ("/" + sources[a]["files"][0]["path"]) if spec["artifacts"][a]["kind"] == "file" else ""
    nix = lambda a: f"${{reproflowArtifacts.snap.{_nix_str(a)}}}" + leaf(a)
    if all(s["store"] for s in sources.values()):
        hub = f"${{reproflowArtifacts.hub.{_nix_str(node)}}}"
        env = [f"{s['env']}={nix(a)}" for a, s in sources.items()] + [f"HF_HUB_CACHE={hub}/hub"]
        if legacy_st:
            env.append(f"SENTENCE_TRANSFORMERS_HOME={hub}/st")
        return ("# reproflow: pinned remote artifacts (reproflow.lock.json), from the Nix store\n"
                f'pre_env_args="\\$pre_env_args {" ".join(env)}"\n')
    cached = lambda a: "\\$rf_art_view/snap/" + a + leaf(a)
    env = [f"{s['env']}={nix(a) if s['store'] else cached(a)}" for a, s in sources.items()]
    env.append("HF_HUB_CACHE=\\$rf_art_view/hub")
    if legacy_st:
        env.append("SENTENCE_TRANSFORMERS_HOME=\\$rf_art_view/st")
    return ("# reproflow: remote artifacts with store = false, fetched into a verified cache (reproflow.lock.json)\n"
            "rf_art_cache=\"\\''${RF_ARTIFACT_CACHE:-\\''${XDG_CACHE_HOME:-\\''${HOME:-/tmp}/.cache}/reproflow/artifacts}\"\n"
            # e.g. a container without a home (docker run --user): a temporary cache
            '${pkgs.coreutils}/bin/mkdir -p "\\$rf_art_cache" 2>/dev/null || '
            'rf_art_cache="\\\'\'${TMPDIR:-/tmp}/reproflow-artifacts-\\$(${pkgs.coreutils}/bin/id -u)"\n'
            f"rf_art_view=\"\\$(${{reproflowArtifacts.fetch}} \"\\$rf_art_cache\" ${{reproflowArtifacts.manifest.{_nix_str(node)}}})\"\n"
            'case "\\$rf_art_view" in *[!A-Za-z0-9_:./,+=@-]*) echo "reproflow: artifact cache \\$rf_art_view: '
            'no spaces or shell characters (set RF_ARTIFACT_CACHE)" >&2; exit 2;; esac\n'
            f'pre_env_args="\\$pre_env_args {" ".join(env)}"\n')

# Every node's cache (XDG_CACHE_HOME; Hugging Face, Triton, matplotlib, ... keep
# what they derive there). reproflow passes RF_CACHE_DIR: one per node and
# environment, recorded in the runlog (`--cold`: an empty one). Started without
# reproflow, one per node build; a temporary one if that isn't writable.
# $(basename "$out") runs when the wrapper is built: the node's store path.
NODE_CACHE = r'''# reproflow: the node's cache (XDG_CACHE_HOME)
rf_cache="\''${RF_CACHE_DIR:-\''${XDG_CACHE_HOME:-\''${HOME:-/tmp}/.cache}/reproflow/nodes/standalone/@APP@-$(basename "$out")}"
${pkgs.coreutils}/bin/mkdir -p "\$rf_cache" 2>/dev/null || rf_cache="\''${TMPDIR:-/tmp}/reproflow-cache-\$(${pkgs.coreutils}/bin/id -u)/@APP@-$(basename "$out")"
${pkgs.coreutils}/bin/mkdir -p "\$rf_cache"
case "\$rf_cache" in *[!A-Za-z0-9_:./,+=@-]*) echo "reproflow: node cache \$rf_cache: no spaces or shell characters (set RF_CACHE_DIR)" >&2; exit 2;; esac
pre_env_args="\$pre_env_args XDG_CACHE_HOME=\$rf_cache"
'''
