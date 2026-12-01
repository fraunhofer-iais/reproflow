"""rf-py's NVIDIA/CUDA knowledge, in one place.

- GPU architectures and the wheels that still have kernels for them. GPU libraries drop old
  architectures from time to time; a lock that resolves fine then fails at the first kernel
  launch ("no kernel image is available", CUDNN_STATUS_..._ARCH_MISMATCH). Used by `rfpy init`
  (constraints for the host's GPUs) and `check` (a lock without kernels for the host's GPUs).
- The host driver a CUDA runtime needs, stated in the spec as a host requirement. reproflow's
  core checks and records it without knowing what a driver or CUDA is: everything it needs
  (library, version sources, versions, advice) comes from here.
"""
from __future__ import annotations

import re
import shutil
import subprocess

from .common import normalize_name

# GPU architectures torch C++/CUDA extensions and kernels are compiled for: V100 (7.0) to H100 (9.0).
DEFAULT_CUDA_ARCHS = "7.0;8.0;8.6;8.9;9.0"


# Host NVIDIA driver a CUDA runtime needs (Linux x86_64; NVIDIA's CUDA toolkit
# release notes, "CUDA Toolkit and Corresponding Driver Versions"): the driver
# each toolkit release shipped with. Since CUDA 11, a release also runs on older
# drivers of its major ("minor version compatibility", CUDA_MAJOR_MIN_DRIVER),
# except for JIT-compiling PTX, i.e. kernels not built for the GPU in use.
CUDA_RELEASE_DRIVER = {
    "10.0": "410.48", "10.1": "418.39", "10.2": "440.33",
    "11.0": "450.36.06", "11.1": "455.23", "11.2": "460.27.03", "11.3": "465.19.01", "11.4": "470.42.01",
    "11.5": "495.29.05", "11.6": "510.39.01", "11.7": "515.43.04", "11.8": "520.61.05",
    "12.0": "525.60.13", "12.1": "530.30.02", "12.2": "535.54.03", "12.3": "545.23.06", "12.4": "550.54.14",
    "12.5": "555.42.02", "12.6": "560.28.03", "12.8": "570.26", "12.9": "575.51.03", "13.0": "580.65.06",
}


CUDA_MAJOR_MIN_DRIVER = {"11": "450.80.02", "12": "525.60.13", "13": "580.65.06"}

# The oldest compute capability each CUDA major builds for (NVIDIA's release notes: CUDA 13
# dropped Maxwell, Pascal and Volta, i.e. everything below 7.5).
CUDA_MAJOR_MIN_ARCH = {"12": 5.0, "13": 7.5}


def tools_cuda_packages(archs: str, declared: str | None = None) -> tuple[str | None, str]:
    """(nixpkgs CUDA package set for [tool.reproflow.tools] built with CUDA, why). None: nixpkgs'
    default. GPUs older than the newest CUDA major supports need the previous major's set."""
    if declared:
        return declared, "[tool.reproflow.tools].cuda_packages"
    caps = [float(c) for c in re.split(r"[;,\s]+", archs or "") if re.fullmatch(r"[0-9]+(\.[0-9]+)?", c)]
    if caps and min(caps) < CUDA_MAJOR_MIN_ARCH["13"]:
        return "cudaPackages_12", (f"derived: cuda_archs include {min(caps)}, which CUDA 13 doesn't build for "
                                   f"(it starts at {CUDA_MAJOR_MIN_ARCH['13']})")
    return None, "nixpkgs default"


def tools_driver_needs(cuda_packages: str | None) -> dict | None:
    """{cuda, min_version} for tools built against a CUDA package set (by its major only:
    minor version compatibility covers the rest)."""
    m = re.fullmatch(r"cudaPackages_(\d+)(?:_\d+)?", cuda_packages or "")
    if not m or m.group(1) not in CUDA_MAJOR_MIN_DRIVER:
        return None
    return {"cuda": m.group(1), "min_version": CUDA_MAJOR_MIN_DRIVER[m.group(1)]}

# The spec's host requirement for nodes with CUDA libraries (nodes.<name>.host_requirements).
NVIDIA_DRIVER = "nvidia-driver"
DRIVER_LIBRARY = "libcuda.so.1"
DRIVER_VERSION_SOURCES = [
    # "NVRM version: NVIDIA UNIX [Open Kernel Module for] x86_64 Kernel Module  580.95.05  Thu ..."
    {"file": "/proc/driver/nvidia/version", "pattern": r"NVRM version:.*?\s([0-9]{3,}\.[0-9]+(?:\.[0-9]+)?)\s"},
    {"command": ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"], "pattern": r"^\s*([0-9]+(?:\.[0-9]+)+)"},
]
DRIVER_HINTS = {
    "missing": "nothing to check here; check on the GPU host",
    "too_old": "CUDA calls fail here (frameworks fall back to the CPU). Update the driver or lock a build for an older CUDA",
    "below_recommended": "runs through CUDA minor version compatibility; JIT-compiling PTX for GPUs the binaries "
                         "weren't built for needs the recommended version",
}


def driver_requirement(cuda: dict | None) -> dict:
    """The host requirement of a node with CUDA libraries; `cuda` ({cuda, min_version,
    recommended_version}) adds the driver versions its CUDA runtime needs."""
    req = {"name": NVIDIA_DRIVER, "library": DRIVER_LIBRARY, "device": "gpu", "version_sources": DRIVER_VERSION_SOURCES}
    if cuda:
        req["needed_by"] = f"CUDA {cuda['cuda']}"
        req["min_version"] = cuda["min_version"]
        if cuda.get("recommended_version"):
            req["recommended_version"] = cuda["recommended_version"]
        req["hints"] = DRIVER_HINTS
    return req


def cuda_driver_needs(packages: dict, lock_file: str) -> tuple[dict, str] | None:
    """({cuda, min_version, recommended_version}, why) for the CUDA runtime in a lock's
    packages ({name: version or [versions]}), or None if the lock has no CUDA runtime."""
    # uv.lock can lock several versions (one per platform fork): prefer a CUDA build.
    first = lambda v: v if isinstance(v, str) else next((x for x in v if "+cu" in x), v[-1] if v else "")
    torch = first(packages.get("torch", ""))
    local = re.search(r"\+cu(\d+)(\d)$", torch)
    if local:
        cuda, why = f"{local.group(1)}.{local.group(2)}", f"torch {torch} in {lock_file}"
    elif "+" in torch:  # +cpu, +rocm...
        return None
    else:
        name = next((n for n in ("nvidia-cuda-runtime-cu12", "nvidia-cuda-runtime-cu11", "nvidia-cuda-runtime")
                     if n in packages), None)
        if name is None:
            return None
        version = first(packages[name])
        cuda, why = ".".join(version.split(".")[:2]), f"{name} {version} in {lock_file}"
    major = cuda.split(".")[0]
    release = CUDA_RELEASE_DRIVER.get(cuda)
    minimum = CUDA_MAJOR_MIN_DRIVER.get(major, release)
    if minimum is None:
        return None
    req = {"cuda": cuda, "min_version": minimum}
    if release and release != minimum:
        req["recommended_version"] = release
    if release is None:
        why += f"; CUDA {cuda} is newer than rf-py's driver table: only the CUDA {major}.x minimum is known"
    return req, why


def node_driver(node: dict) -> dict | None:
    """A spec node's driver requirement (also the name-only form of older specs), or None."""
    for r in node.get("host_requirements") or []:
        if r == NVIDIA_DRIVER:
            legacy = node.get("nvidia_driver")
            return driver_requirement(legacy) if legacy else {"name": NVIDIA_DRIVER}
        if isinstance(r, dict) and r.get("name") == NVIDIA_DRIVER:
            return r
    return None


# Releases without kernels for compute capabilities below `min_cc`:
# (package name pattern, first version without them, min_cc from then on, what happened).
ARCH_LIMITS = [
    (r"nvidia-cudnn-cu12", "9.11", 7.5, "cuDNN 9.11 dropped Maxwell, Pascal and Volta (measured: 9.10.2.21 runs on a V100, 9.28 fails)"),
    (r"xgboost", "3.3", 7.5, "XGBoost 3.3 dropped Volta kernels (measured: 3.2.0 runs on a V100)"),
    # CUDA 13 dropped sm50-sm72: every nvidia-*-cu13 wheel, and torch/jax builds on it
    (r"nvidia-[a-z0-9-]+-cu13", "0", 7.5, "CUDA 13 has no kernels for Maxwell, Pascal or Volta (sm50-sm72)"),
    (r"nvidia-cuda-runtime", "13", 7.5, "CUDA 13 has no kernels for Maxwell, Pascal or Volta (sm50-sm72)"),
]
# The constraint that keeps each limited package on the last release with the kernels.
ARCH_CONSTRAINTS = {r"nvidia-cudnn-cu12": "nvidia-cudnn-cu12<9.11", r"xgboost": "xgboost<3.3"}
# PyTorch builds for GPUs CUDA 13 dropped: the CUDA 12.6 index (the last whose wheels have sm50-sm70)
TORCH_LEGACY_INDEX = ("pytorch-cu126", "https://download.pytorch.org/whl/cu126")
TORCH_PACKAGES = ("torch", "torchvision", "torchaudio")


def host_gpus() -> list[dict]:
    """[{index, name, cc}] of this host's NVIDIA GPUs; [] without nvidia-smi or GPUs."""
    if not shutil.which("nvidia-smi"):
        return []
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=index,name,compute_cap", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    gpus = []
    for line in out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) == 3:
            try:
                gpus.append({"index": parts[0], "name": parts[1], "cc": float(parts[2])})
            except ValueError:
                pass
    return gpus


def _version_tuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v.split("+")[0])[:4])


def lock_conflicts(locked: dict[str, str | list[str]], cc: float) -> list[tuple[str, str, str, str | None]]:
    """(package, version, why, fix) for every locked package without kernels for compute capability cc."""
    out = []
    for name, versions in locked.items():
        for version in versions if isinstance(versions, list) else [versions]:
            for pattern, first, min_cc, why in ARCH_LIMITS:
                if cc < min_cc and re.fullmatch(pattern, normalize_name(name)) \
                        and _version_tuple(version) >= _version_tuple(first):
                    out.append((name, version, why, ARCH_CONSTRAINTS.get(pattern)))
    return out


def describe(gpus: list[dict]) -> str:
    return ", ".join(sorted({f"{g['name']} (sm{int(g['cc'] * 10)})" for g in gpus}))
