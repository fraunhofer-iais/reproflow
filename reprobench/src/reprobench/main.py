#!/usr/bin/env python3
"""
reprobench

Generic controlled-variation tooling over packaged workflows.
"""

import argparse
import hashlib
import json
import os
import re
import selectors
import subprocess
import sys
import time
import statistics
from datetime import datetime, timezone
from contextlib import ExitStack
from pathlib import Path
from typing import Dict, Any, List, Tuple, Optional
import tempfile

_SRC_ROOT = Path(__file__).resolve().parents[1]
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from reprobench.backends import (  # noqa: E402 (after the sys.path setup above)
    BackendError,
    detect_backend,
    prepare_case_execution,
    supported_factor_kinds_for_backend,
)
from reprobench.spec import SpecError, expand_cases, load_spec, summarize_spec  # noqa: E402
from reprobench.services import ServiceError, ServicePool, service_flags, summarize_services  # noqa: E402

# psutil for CPU/mem sampling
try:
    import psutil
except ImportError:
    psutil = None

# pynvml for GPU stats
try:
    import pynvml

    pynvml.nvmlInit()
    _GPU_AVAILABLE = True
except Exception:
    _GPU_AVAILABLE = False
    pynvml = None


###############################################################################
# Config you might tweak for your repo layout
###############################################################################

# ARTIFACT_BUILD_DIR = "experiments/{bench}/build"
# ARTIFACT_RUN_DIR = "experiments/{bench}/run/last_run"
METRICS_FILE = "result.json"  # expected inside ARTIFACT_RUN_DIR

CPU_SAMPLE_INTERVAL = 0.1  # seconds between resource polls

###############################################################################
# Helpers
###############################################################################


def hash_file(path: Path) -> str:
    """Return sha256 of a file's bytes."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def hash_json_value(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_fingerprint(*, strategy: str, value: str, algorithm: str = "sha256", required: bool = True) -> Dict[str, Any]:
    return {
        "strategy": strategy,
        "algorithm": algorithm,
        "required": bool(required),
        "value": value,
    }


def file_fingerprint(path: Path, required: bool = True) -> Dict[str, Any]:
    return build_fingerprint(strategy="file_bytes", value=hash_file(path), required=required)


def canonical_json_fingerprint(value: Any, required: bool = True) -> Dict[str, Any]:
    return build_fingerprint(strategy="canonical_json", value=hash_json_value(value), required=required)


def git_source_identity(path: Path) -> Optional[str]:
    try:
        root = subprocess.check_output(
            ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        rev = subprocess.check_output(
            ["git", "-C", root, "rev-parse", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        status = subprocess.check_output(
            ["git", "-C", root, "status", "--porcelain"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        return f"git:{rev}-dirty" if status else f"git:{rev}"
    except Exception:
        return None


def reprobench_executor_info() -> Dict[str, Any]:
    entrypoint = Path(__file__).resolve()
    python_executable = Path(sys.executable).resolve()
    execution_mode = os.environ.get("REPROBENCH_EXECUTION_MODE", "python-script")
    flake_packaged = execution_mode == "flake-app" or str(entrypoint).startswith("/nix/store/")
    info = {
        "name": "reprobench",
        "mode": execution_mode,
        "entrypoint": str(entrypoint),
        "entrypoint_hash": hash_file(entrypoint),
        "entrypoint_fingerprint": file_fingerprint(entrypoint),
        "python_executable": str(python_executable),
        "python_version": sys.version,
        "flake_packaged": flake_packaged,
    }
    if python_executable.exists():
        info["python_executable_hash"] = hash_file(python_executable)
        info["python_executable_fingerprint"] = file_fingerprint(python_executable)
    source_identity = git_source_identity(entrypoint.parent)
    if source_identity:
        info["source_identity"] = source_identity
    return info


def build_run_manifest(
    *,
    spec: dict[str, Any],
    spec_path: Path,
    cases: list[dict[str, Any]],
    reports: list[dict[str, Any]],
    dry_run: bool,
    case_timeout_s: Optional[int],
) -> dict[str, Any]:
    spec_hash = hash_file(spec_path)
    expanded_cases_hash = hash_json_value(cases)
    report_hash = hash_json_value(reports)
    return {
        "kind": "reprobench_run_report",
        "format_version": 1,
        "created_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dry_run": dry_run,
        "case_timeout_s": case_timeout_s,
        "executor": reprobench_executor_info(),
        "spec": {
            "path": str(spec_path),
            "hash": spec_hash,
            "fingerprint": file_fingerprint(spec_path),
            "name": spec.get("name"),
            "description": spec.get("description"),
        },
        "case_manifest": {
            "case_count": len(cases),
            "expanded_cases_hash": expanded_cases_hash,
            "expanded_cases_fingerprint": canonical_json_fingerprint(cases),
        },
        "reports_hash": report_hash,
        "reports_fingerprint": canonical_json_fingerprint(reports),
        "reports": reports,
    }


def print_case_start(case_name: str, index: int, total: int, command: list[str]) -> None:
    print(f"[reprobench] case {index}/{total} start: {case_name}", flush=True)
    print(f"[reprobench] command: {' '.join(command)}", flush=True)


def print_case_phase_start(case_name: str, phase: str, command: list[str], cwd: Optional[str] = None) -> None:
    print(f"[reprobench] {case_name} phase start: {phase}", flush=True)
    print(f"[reprobench] {phase} command: {' '.join(command)}", flush=True)
    if cwd:
        print(f"[reprobench] {phase} cwd: {cwd}", flush=True)


def print_case_phase_result(
    case_name: str,
    phase: str,
    *,
    status: str,
    wallclock_s: Optional[float],
    returncode: Optional[int] = None,
    stderr: Optional[str] = None,
) -> None:
    wallclock_text = f"{wallclock_s:.2f}s" if isinstance(wallclock_s, (int, float)) else "n/a"
    print(
        f"[reprobench] {case_name} phase complete: {phase} status={status} wallclock={wallclock_text}",
        flush=True,
    )
    if returncode is not None:
        print(f"[reprobench] {phase} return code: {returncode}", flush=True)
    stderr_text = (stderr or "").strip()
    if stderr_text and status != "ok":
        tail = "\n".join(stderr_text.splitlines()[-8:])
        print(f"[reprobench] {phase} stderr tail:", flush=True)
        print(tail, flush=True)


def print_case_result(report: dict[str, Any]) -> None:
    status = report.get("status", "unknown")
    wallclock = report.get("wallclock_s")
    wallclock_text = f"{wallclock:.2f}s" if isinstance(wallclock, (int, float)) else "n/a"
    print(
        f"[reprobench] case complete: {report.get('name')} status={status} wallclock={wallclock_text}",
        flush=True,
    )
    runlog = report.get("reproflow_runlog") or {}
    runlog_path = runlog.get("path")
    if runlog_path:
        print(f"[reprobench] reproflow runlog: {runlog_path}", flush=True)
    if status != "ok":
        returncode = report.get("returncode")
        if returncode is not None:
            print(f"[reprobench] return code: {returncode}", flush=True)
        stderr = (report.get("stderr") or "").strip()
        if stderr:
            tail = "\n".join(stderr.splitlines()[-8:])
            print("[reprobench] stderr tail:", flush=True)
            print(tail, flush=True)


def print_failure_summary(reports: list[dict[str, Any]]) -> None:
    failed = [r for r in reports if r.get("status") not in {"ok", "dry-run"}]
    if not failed:
        print("[reprobench] all cases completed successfully", flush=True)
        return
    print(f"[reprobench] {len(failed)} case(s) failed", flush=True)
    first = failed[0]
    print(
        f"[reprobench] first failure: {first.get('name')} status={first.get('status')} returncode={first.get('returncode')}",
        flush=True,
    )
    runlog = first.get("reproflow_runlog") or {}
    if runlog.get("path"):
        print(f"[reprobench] first failure runlog: {runlog.get('path')}", flush=True)
    stderr = (first.get("stderr") or "").strip()
    if stderr:
        tail = "\n".join(stderr.splitlines()[-12:])
        print("[reprobench] first failure stderr tail:", flush=True)
        print(tail, flush=True)


def build_prepare_manifest(
    *,
    spec: dict[str, Any],
    spec_path: Path,
    cases: list[dict[str, Any]],
    prepared_cases: list[dict[str, Any]],
    persist_root: Path,
    warm_build: bool,
) -> dict[str, Any]:
    return {
        "kind": "reprobench_prepared_manifest",
        "format_version": 1,
        "created_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "executor": reprobench_executor_info(),
        "spec": {
            "path": str(spec_path),
            "hash": hash_file(spec_path),
            "fingerprint": file_fingerprint(spec_path),
            "name": spec.get("name"),
            "description": spec.get("description"),
        },
        "case_manifest": {
            "case_count": len(cases),
            "expanded_cases_hash": hash_json_value(cases),
            "expanded_cases_fingerprint": canonical_json_fingerprint(cases),
        },
        "prepared_root": str(persist_root),
        "warm_build": warm_build,
        "prepared_cases_hash": hash_json_value(prepared_cases),
        "prepared_cases_fingerprint": canonical_json_fingerprint(prepared_cases),
        "prepared_cases": prepared_cases,
    }


def load_prepare_manifest(path: Any) -> dict[str, Any]:
    path = Path(path)
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or data.get("kind") != "reprobench_prepared_manifest":
        raise SystemExit(f"invalid prepared manifest: {path}")
    return data


def hash_tree(root: Path) -> Dict[str, str]:
    """
    Recursively hash all files under root.
    Returns {relative_path: sha256hex}
    Sorts paths for determinism.
    """
    result = {}
    if not root.exists():
        return result
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rel = str(p.relative_to(root))
            result[rel] = hash_file(p)
    return result


def run_subprocess_with_monitor(cmd: List[str]) -> Dict[str, Any]:
    """
    Run a command while sampling system + process resource usage.
    Returns:
        {
          "returncode": int,
          "wallclock_s": float,
          "peak_rss_mb": float,
          "peak_cpu_pct": float,
          "peak_gpu_util_pct": float or None,
          "peak_vram_mb": float or None,
          "stdout": str,
          "stderr": str,
        }
    Notes:
        - peak_cpu_pct is max(psutil.Process.cpu_percent + sum(children))
        - peak_rss_mb is max(resident set size of proc+children)
        - GPU stats: max util% and used bytes across all GPUs
    """
    if psutil is None:
        raise RuntimeError("psutil is required. pip install psutil")

    # launch subprocess
    start = time.time()
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    p = psutil.Process(proc.pid)

    peak_rss = 0
    peak_cpu = 0.0
    peak_gpu_util = 0.0
    peak_vram = 0

    # warm up cpu_percent measurement
    try:
        p.cpu_percent(interval=None)
    except psutil.Error:
        pass

    # monitoring loop
    while True:
        if proc.poll() is not None:
            # process ended; one last sample
            try:
                cpu_now, rss_now = sample_proc_tree_cpu_mem(p)
                peak_cpu = max(peak_cpu, cpu_now)
                peak_rss = max(peak_rss, rss_now)
            except psutil.Error:
                pass

            if _GPU_AVAILABLE:
                gpu_util_now, vram_now = sample_gpu()
                peak_gpu_util = max(peak_gpu_util, gpu_util_now)
                peak_vram = max(peak_vram, vram_now)

            break

        try:
            cpu_now, rss_now = sample_proc_tree_cpu_mem(p)
            peak_cpu = max(peak_cpu, cpu_now)
            peak_rss = max(peak_rss, rss_now)
        except psutil.Error:
            # proc may have exited while sampling
            pass

        if _GPU_AVAILABLE:
            gpu_util_now, vram_now = sample_gpu()
            peak_gpu_util = max(peak_gpu_util, gpu_util_now)
            peak_vram = max(peak_vram, vram_now)

        time.sleep(CPU_SAMPLE_INTERVAL)

    stdout, stderr = proc.communicate()
    end = time.time()

    return {
        "returncode": proc.returncode,
        "wallclock_s": end - start,
        "peak_rss_mb": peak_rss / (1024 * 1024),
        "peak_cpu_pct": peak_cpu,
        "peak_gpu_util_pct": peak_gpu_util if _GPU_AVAILABLE else None,
        "peak_vram_mb": peak_vram / (1024 * 1024) if _GPU_AVAILABLE else None,
        "stdout": stdout,
        "stderr": stderr,
    }


def run_subprocess_live(
    cmd: List[str],
    *,
    env: Optional[Dict[str, str]] = None,
    cwd: Optional[str] = None,
    timeout: Optional[int] = None,
) -> Dict[str, Any]:
    start = time.time()
    proc = subprocess.Popen(
        cmd,
        env=env,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    process_handle = None
    peak_rss = 0
    peak_cpu = 0.0
    peak_gpu_util = 0.0
    peak_vram = 0
    if psutil is not None:
        try:
            process_handle = psutil.Process(proc.pid)
            process_handle.cpu_percent(interval=None)
        except psutil.Error:
            process_handle = None

    selector = selectors.DefaultSelector()
    assert proc.stdout is not None
    assert proc.stderr is not None
    selector.register(proc.stdout, selectors.EVENT_READ, ("stdout", sys.stdout))
    selector.register(proc.stderr, selectors.EVENT_READ, ("stderr", sys.stderr))

    stdout_chunks: list[str] = []
    stderr_chunks: list[str] = []

    try:
        while selector.get_map():
            if process_handle is not None:
                try:
                    cpu_now, rss_now = sample_proc_tree_cpu_mem(process_handle)
                    peak_cpu = max(peak_cpu, cpu_now)
                    peak_rss = max(peak_rss, rss_now)
                except psutil.Error:
                    process_handle = None
            if _GPU_AVAILABLE:
                gpu_util_now, vram_now = sample_gpu()
                peak_gpu_util = max(peak_gpu_util, gpu_util_now)
                peak_vram = max(peak_vram, vram_now)

            if timeout is not None:
                elapsed = time.time() - start
                remaining = timeout - elapsed
                if remaining <= 0:
                    terminate_process_tree(proc, process_handle)
                    selector.close()
                    stdout_tail, stderr_tail = proc.communicate()
                    raise subprocess.TimeoutExpired(
                        cmd=cmd,
                        timeout=timeout,
                        output=(b"".join(chunk.encode("utf-8") for chunk in stdout_chunks) + (stdout_tail or b"")),
                        stderr=(b"".join(chunk.encode("utf-8") for chunk in stderr_chunks) + (stderr_tail or b"")),
                    )
                select_timeout = min(0.2, max(remaining, 0.01))
            else:
                select_timeout = 0.2

            events = selector.select(select_timeout)
            if not events and proc.poll() is not None:
                break

            for key, _ in events:
                stream_name, sink = key.data
                chunk = key.fileobj.read1(4096)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                text = chunk.decode("utf-8", errors="replace")
                if stream_name == "stdout":
                    stdout_chunks.append(text)
                else:
                    stderr_chunks.append(text)
                sink.write(text)
                sink.flush()
    except KeyboardInterrupt:
        print("[reprobench] interrupt received; terminating child process tree...", file=sys.stderr, flush=True)
        terminate_process_tree(proc, process_handle)
        raise
    finally:
        selector.close()

    stdout_tail, stderr_tail = proc.communicate()
    if process_handle is not None:
        try:
            cpu_now, rss_now = sample_proc_tree_cpu_mem(process_handle)
            peak_cpu = max(peak_cpu, cpu_now)
            peak_rss = max(peak_rss, rss_now)
        except psutil.Error:
            pass
    if _GPU_AVAILABLE:
        gpu_util_now, vram_now = sample_gpu()
        peak_gpu_util = max(peak_gpu_util, gpu_util_now)
        peak_vram = max(peak_vram, vram_now)
    if stdout_tail:
        text = stdout_tail.decode("utf-8", errors="replace")
        stdout_chunks.append(text)
        sys.stdout.write(text)
        sys.stdout.flush()
    if stderr_tail:
        text = stderr_tail.decode("utf-8", errors="replace")
        stderr_chunks.append(text)
        sys.stderr.write(text)
        sys.stderr.flush()

    return {
        "returncode": proc.returncode,
        "wallclock_s": time.time() - start,
        "peak_rss_mb": peak_rss / (1024 * 1024) if peak_rss else None,
        "peak_cpu_pct": peak_cpu if process_handle is not None else None,
        "peak_gpu_util_pct": peak_gpu_util if _GPU_AVAILABLE else None,
        "peak_vram_mb": peak_vram / (1024 * 1024) if _GPU_AVAILABLE else None,
        "stdout": "".join(stdout_chunks),
        "stderr": "".join(stderr_chunks),
    }


def terminate_process_tree(
    proc: subprocess.Popen[Any],
    process_handle: Optional["psutil.Process"] = None,
    *,
    grace_s: float = 2.0,
) -> None:
    if process_handle is None and psutil is not None:
        try:
            process_handle = psutil.Process(proc.pid)
        except psutil.Error:
            process_handle = None

    descendants: list[Any] = []
    if process_handle is not None:
        try:
            descendants = process_handle.children(recursive=True)
        except psutil.Error:
            descendants = []

    for child in reversed(descendants):
        try:
            child.terminate()
        except Exception:
            pass
    try:
        proc.terminate()
    except Exception:
        pass

    deadline = time.time() + grace_s
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        time.sleep(0.1)

    for child in reversed(descendants):
        try:
            if child.is_running():
                child.kill()
        except Exception:
            pass
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass


def sample_proc_tree_cpu_mem(p: "psutil.Process") -> Tuple[float, int]:
    """
    Sum CPU% and RSS over proc and all children (recursively).
    Returns (cpu_percent, rss_bytes)
    """
    procs = [p] + p.children(recursive=True)
    total_cpu = 0.0
    total_rss = 0
    for child in procs:
        with child.oneshot():
            try:
                total_cpu += child.cpu_percent(interval=None)
                meminfo = child.memory_info()
                total_rss += meminfo.rss
            except psutil.Error:
                continue
    return total_cpu, total_rss


def sample_gpu() -> Tuple[float, int]:
    """
    Return (max_util_pct, max_used_bytes) across all GPUs.
    If no GPUs, (0.0, 0)
    """
    if not _GPU_AVAILABLE:
        return 0.0, 0
    n = pynvml.nvmlDeviceGetCount()
    max_util = 0.0
    max_used = 0
    for i in range(n):
        handle = pynvml.nvmlDeviceGetHandleByIndex(i)
        util = pynvml.nvmlDeviceGetUtilizationRates(handle)
        mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
        max_util = max(max_util, float(util.gpu))
        max_used = max(max_used, int(mem.used))
    return max_util, max_used


def gather_env_metadata() -> Dict[str, Any]:
    """
    Try to collect environment metadata relevant for reproducibility:
    - uname -a
    - python version
    - CUDA driver / GPU info if present
    - environment variables that often matter
    """
    meta: Dict[str, Any] = {}

    # uname -a
    try:
        meta["uname"] = subprocess.check_output(["uname", "-a"], text=True).strip()
    except Exception:
        meta["uname"] = None

    # python
    meta["python_version"] = sys.version

    # CUDA / GPU info
    if _GPU_AVAILABLE:
        gpus = []
        try:
            n = pynvml.nvmlDeviceGetCount()
            for i in range(n):
                h = pynvml.nvmlDeviceGetHandleByIndex(i)
                name = pynvml.nvmlDeviceGetName(h).decode("utf-8", errors="ignore")
                mem = pynvml.nvmlDeviceGetMemoryInfo(h)
                compute_cap = pynvml.nvmlDeviceGetCudaComputeCapability(h)
                driver_ver = pynvml.nvmlSystemGetDriverVersion().decode(
                    "utf-8", errors="ignore"
                )
                gpus.append(
                    {
                        "name": name,
                        "total_mem_mb": mem.total / (1024 * 1024),
                        "compute_capability": "{}.{}".format(*compute_cap),
                        "driver_version": driver_ver,
                    }
                )
        except Exception:
            pass
        meta["gpus"] = gpus
    else:
        meta["gpus"] = []

    # env vars the caller asks to record (REPROBENCH_RECORD_ENV, space-separated); reproflow
    # runs record the node's complete env in their runlog instead
    for var in os.environ.get("REPROBENCH_RECORD_ENV", "").split():
        if var in os.environ:
            meta[var] = os.environ[var]

    return meta


def load_metrics(metrics_path: Path) -> Dict[str, float]:
    """
    Load a metrics.json like:
    {
        "accuracy": 0.91,
        "loss": 0.123,
        "bleu": 31.2,
        "f1": 0.88
    }
    Non-numeric values are ignored.
    """
    if not metrics_path.exists():
        return {}
    with metrics_path.open("r") as f:
        raw = json.load(f)
    out = {}
    for k, v in raw.items():
        if isinstance(v, (int, float)):
            out[k] = float(v)
    return out


def summarize_distribution(values: List[float]) -> Dict[str, float]:
    """
    Return mean, std, min, max for a list.
    std is population stdev (statistics.pstdev).
    """
    if not values:
        return {}
    return {
        "mean": statistics.fmean(values),
        "std": statistics.pstdev(values) if len(values) > 1 else 0.0,
        "min": min(values),
        "max": max(values),
    }


###############################################################################
# Core phases
###############################################################################


def build_phase(bench: str, runs: int) -> Dict[str, Any]:
    """
    Perform N builds.
    Returns:
    {
      "per_run": [
        {
          "wallclock_s": ...,
          "peak_rss_mb": ...,
          "peak_cpu_pct": ...,
          "artifact_hashes": {relpath: sha256, ...}
        }, ...
      ],
      "bit_identical_across_runs": bool,
      "reproducibility_pct": float
    }
    """
    per_run = []

    for i in range(runs):
        cmd = [
            "./repronode.sh",
            "build",
            bench,
            "--rebuild",
            "--no-link",
            "--print-out-paths",
        ]

        print(f"> Build run {i} for workflow {bench} ...")

        # optional: ensure clean env per instructions ("Rebuild every node from scratch.")
        # This could be `nix-store --delete` / docker prune / etc.
        # We'll leave a hook here you can customize:
        cleanup_before_build()

        res = run_subprocess_with_monitor(cmd)
        # build_dir = Path(ARTIFACT_BUILD_DIR.format(bench=bench))

        build_dir = Path(res["stdout"])
        build_hashes = hash_tree(build_dir)

        per_run.append(
            {
                "wallclock_s": res["wallclock_s"],
                "peak_rss_mb": res["peak_rss_mb"],
                "peak_cpu_pct": res["peak_cpu_pct"],
                "build_hashes": build_hashes,
                "returncode": res["returncode"],
            }
        )

    # compute bit-identical across runs
    all_hash_sets = [json.dumps(r["build_hashes"], sort_keys=True) for r in per_run]
    first = all_hash_sets[0] if per_run else ""
    identical_mask = [1 if h == first else 0 for h in all_hash_sets]
    bit_identical_across_runs = all(m == 1 for m in identical_mask)

    reproducibility_pct = (
        100.0 * sum(identical_mask) / len(identical_mask) if identical_mask else 0.0
    )

    return {
        "per_run": per_run,
        "bit_identical_across_runs": bit_identical_across_runs,
        "reproducibility_pct": reproducibility_pct,
    }


def cleanup_before_build():
    """
    Hook for forcing clean builds.
    For now it's a no-op because it depends on your infra
    (e.g. nix-store --gc / docker rmi / rm -rf build cache).
    """
    return


def run_phase(bench: str, runs: int, run_cmd: Optional[str]) -> Dict[str, Any]:
    """
    Perform K benchmark executions.

    run_cmd:
        If provided, we run this shell command instead of "./RUN.sh bench".
        This is used for:
        - deterministic mode (default)
        - or "fast-and-loose mode" for overhead estimation

        We always capture metrics.json afterward.

    Returns:
    {
      "per_run": [
        {
          "metrics": {...},
          "wallclock_s": ...,
          "peak_rss_mb": ...,
          "peak_cpu_pct": ...,
          "peak_gpu_util_pct": ...,
          "peak_vram_mb": ...,
          "returncode": ...,
        }, ...
      ],
      "metric_stats": {
         "metric_name": {"mean":..,"std":..,"min":..,"max":..,"std_over_mean":..},
         ...
      },
      "env_metadata": {...}
    }
    """

    per_run = []
    for i in range(runs):

        print(f"> Execution run {i} for workflow {bench} ...")

        with tempfile.TemporaryDirectory() as tmpdirname:
            if run_cmd is None:
                cmd = [
                    "./repronode.sh",
                    "run",
                    bench,
                    "--",
                    "orch",
                    "-o",
                    tmpdirname,
                    "-w",
                    bench,
                ]
                shell = False
            else:
                # run custom shell string verbatim
                cmd = run_cmd
                shell = True

            res = run_subprocess_with_monitor(cmd if shell else cmd)

            # load metrics
            # run_dir = Path(ARTIFACT_RUN_DIR.format(bench=bench))
            run_dir = Path(tmpdirname)
            metrics_path = run_dir / METRICS_FILE
            metrics = load_metrics(metrics_path)

            per_run.append(
                {
                    "metrics": metrics,
                    "wallclock_s": res["wallclock_s"],
                    "peak_rss_mb": res["peak_rss_mb"],
                    "peak_cpu_pct": res["peak_cpu_pct"],
                    "peak_gpu_util_pct": res["peak_gpu_util_pct"],
                    "peak_vram_mb": res["peak_vram_mb"],
                    "returncode": res["returncode"],
                }
            )

    # summarize metrics across runs
    metric_values: Dict[str, List[float]] = {}
    for r in per_run:
        for k, v in r["metrics"].items():
            metric_values.setdefault(k, []).append(v)

    metric_stats: Dict[str, Any] = {}
    for metric_name, vals in metric_values.items():
        dist = summarize_distribution(vals)
        if "mean" in dist and dist["mean"] != 0:
            dist["std_over_mean"] = dist["std"] / dist["mean"]
        else:
            dist["std_over_mean"] = None
        metric_stats[metric_name] = dist

    env_metadata = gather_env_metadata()

    return {
        "per_run": per_run,
        "metric_stats": metric_stats,
        "env_metadata": env_metadata,
    }


def _resolve_flake_ref_for_execution(flake_ref: str, *, spec_path: Path) -> str:
    candidate = Path(flake_ref)
    if candidate.is_absolute():
        return str(candidate)
    if flake_ref.startswith("."):
        return str((spec_path.parent / candidate).resolve())
    return flake_ref


def build_case_command(case: dict[str, Any], *, spec_path: Path) -> list[str]:
    subject = case["subject"]
    executor = case.get("executor")
    invocation = case["invocation"]
    subject_flake = _resolve_flake_ref_for_execution(subject["flake"], spec_path=spec_path)
    if executor and executor.get("kind") == "reproflow":
        executor_flake = _resolve_flake_ref_for_execution(
            executor["subject"]["flake"], spec_path=spec_path
        )
        command = [
            "nix",
            "run",
            f"{executor_flake}#{executor['subject']['app']}",
            "--",
            "run",
            f"{subject_flake}#{subject['app']}",
        ]
        env_items = invocation.get("env", {})
        if env_items:
            command.extend(["--env_mode", "repro", "--env"])
            for key, value in env_items.items():
                command.append(f"{key}={value}")
        command.extend(service_flags(case.get("service_endpoints") or {}))
        command.append("--")
        command.extend([str(arg) for arg in invocation.get("args", [])])
        return command
    return [
        "nix",
        "run",
        f"{subject_flake}#{subject['app']}",
        "--",
        *[str(arg) for arg in invocation.get("args", [])],
    ]


def unsupported_execution_factors(spec: dict[str, Any], *, spec_path: Path) -> list[str]:
    reference = (spec.get("reference") or {}).get("subject") or {}
    backend = detect_backend(reference.get("flake", ""), spec_path)
    supported = supported_factor_kinds_for_backend(backend)
    unsupported = []
    for factor in spec.get("factors") or []:
        kind = factor.get("kind")
        if kind not in supported:
            unsupported.append(factor.get("name") or "<unnamed>")
    return unsupported


def extract_output_dir(args: list[str]) -> Optional[str]:
    for i, arg in enumerate(args):
        if arg == "--output-dir" and i + 1 < len(args):
            return str(args[i + 1])
    return None


def parse_reproflow_runlog_path(stderr: Optional[str]) -> Optional[str]:
    if not stderr:
        return None
    match = re.search(r"\[reproflow\] Run log written to (\S+)", stderr)
    if match:
        return match.group(1)
    return None


def load_json_if_exists(path: Optional[Path]) -> Optional[dict[str, Any]]:
    if path is None or not path.exists():
        return None
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            return data
    except Exception:
        return None
    return None


def flatten_numeric_metrics(value: Any, prefix: str = "") -> dict[str, float]:
    metrics: dict[str, float] = {}
    if isinstance(value, dict):
        for key, item in value.items():
            child_prefix = f"{prefix}.{key}" if prefix else str(key)
            metrics.update(flatten_numeric_metrics(item, child_prefix))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            child_prefix = f"{prefix}[{index}]"
            metrics.update(flatten_numeric_metrics(item, child_prefix))
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        metrics[prefix] = float(value)
    return metrics


# Identity fields a subject reports in its summary.json / evaluation_details.json, by naming
# convention (no knowledge of what the subject is): keys ending in one of these suffixes, at the
# top level ("config_identity") or one section down ("train.dataloader_randomness").
IDENTITY_SUFFIXES = ("_identity", "_rule", "_randomness")


def collect_identities(doc: Optional[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in (doc or {}).items():
        if key.endswith(IDENTITY_SUFFIXES) and value is not None:
            out[key] = value
        elif isinstance(value, dict):
            for sub, v in value.items():
                if sub.endswith(IDENTITY_SUFFIXES) and v is not None:
                    out[f"{key}.{sub}"] = v
    return out


def summarize_output_artifacts(output_dir: Optional[str]) -> dict[str, Any]:
    if not output_dir:
        return {}
    root = Path(output_dir)
    if not root.exists():
        return {"output_dir": output_dir}

    summary_path = root / "summary.json"
    evaluation_details_path = root / "evaluation_details.json"
    runtime_path = root / "runtime.json"
    summary_json = load_json_if_exists(summary_path)
    evaluation_details_json = load_json_if_exists(evaluation_details_path)
    runtime_json = load_json_if_exists(runtime_path)

    metrics: dict[str, float] = {}
    if summary_json is not None:
        metrics.update(flatten_numeric_metrics(summary_json.get("train"), "summary.train"))
        metrics.update(flatten_numeric_metrics(summary_json.get("eval"), "summary.eval"))
    if evaluation_details_json is not None:
        metrics.update(flatten_numeric_metrics(evaluation_details_json.get("evaluation"), "evaluation"))

    artifact_info = {
        "output_dir": output_dir,
        "summary_path": str(summary_path) if summary_path.exists() else None,
        "evaluation_details_path": str(evaluation_details_path) if evaluation_details_path.exists() else None,
        "runtime_path": str(runtime_path) if runtime_path.exists() else None,
        "summary_hash": hash_file(summary_path) if summary_path.exists() else None,
        "summary_fingerprint": file_fingerprint(summary_path) if summary_path.exists() else None,
        "evaluation_details_hash": hash_file(evaluation_details_path) if evaluation_details_path.exists() else None,
        "evaluation_details_fingerprint": file_fingerprint(evaluation_details_path) if evaluation_details_path.exists() else None,
        "runtime_hash": hash_file(runtime_path) if runtime_path.exists() else None,
        "runtime_fingerprint_file": file_fingerprint(runtime_path) if runtime_path.exists() else None,
        "metrics": metrics,
    }
    identities: dict[str, Any] = {}
    for doc in (summary_json, evaluation_details_json):
        identities.update(collect_identities(doc))
    if identities:
        artifact_info["identities"] = identities
    if runtime_json is not None:
        artifact_info["runtime_fingerprint"] = runtime_json
    return artifact_info


def summarize_reproflow_runlog(runlog_path: Optional[str]) -> Optional[dict[str, Any]]:
    if not runlog_path:
        return None
    path = Path(runlog_path)
    runlog_json = load_json_if_exists(path)
    if runlog_json is None:
        return {
            "path": runlog_path,
            "exists": path.exists(),
        }
    summary = {
        "path": runlog_path,
        "hash": hash_file(path),
        "fingerprint": file_fingerprint(path),
        "status": runlog_json.get("status"),
        "reproflow_version": runlog_json.get("reproflow_version"),
        "run_id": runlog_json.get("run_id"),
        "target": runlog_json.get("target"),
        "runtime_profile": (runlog_json.get("invocation") or {}).get("runtime_profile"),
        "runtime_adapters": (runlog_json.get("invocation") or {}).get("runtime_adapters"),
        "runtime_env": (runlog_json.get("invocation") or {}).get("runtime_env"),
        "profiling": runlog_json.get("profiling"),
        "executor": runlog_json.get("executor"),
    }
    return summary


def summarize_case_profiling(report: dict[str, Any]) -> dict[str, Any]:
    profiling: dict[str, Any] = {}
    for key in ("wallclock_s", "peak_rss_mb", "peak_cpu_pct", "peak_gpu_util_pct", "peak_vram_mb"):
        value = report.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            profiling[key] = float(value)

    runlog_summary = report.get("reproflow_runlog") or {}
    runlog_profiling = runlog_summary.get("profiling") or {}
    profiling.update(
        flatten_numeric_metrics(
            runlog_profiling,
            "reproflow",
        )
    )
    return profiling


def standard_case_output_root(spec_name: str, case_name: str) -> str:
    safe_spec = re.sub(r"[^A-Za-z0-9._-]+", "-", spec_name).strip("-") or "spec"
    safe_case = re.sub(r"[^A-Za-z0-9._-]+", "-", case_name).strip("-") or "case"
    return f"/tmp/{safe_spec}-{safe_case}"


def execute_cases(
    cases: list[dict[str, Any]],
    *,
    spec_path: Path,
    dry_run: bool = False,
    case_timeout_s: Optional[int] = None,
) -> list[dict[str, Any]]:
    reports: list[dict[str, Any]] = []
    total_cases = len(cases)
    pool = ServicePool(lambda ref: _resolve_flake_ref_for_execution(ref, spec_path=spec_path))
    with ExitStack() as exits:
        exits.callback(lambda: [print(f"[reprobench] stopped service {s['name']} (runlog {s.get('runlog')})")
                                for s in pool.stop_all()])
        for idx, case in enumerate(cases, start=1):
            if "invocation" in case and "materialized_flake" in case and "backend" in case and "pre_commands" in case:
                pre_commands_already_ran = "pre_command_reports" in case
                prepared = {
                    "backend": case["backend"],
                    "subject": dict(case["subject"]),
                    "invocation": {
                        "args": list((case["invocation"] or {}).get("args", [])),
                        "env": dict((case["invocation"] or {}).get("env", {})),
                        "artifacts": dict((case["invocation"] or {}).get("artifacts", {})),
                        "pipeline": dict((case["invocation"] or {}).get("pipeline", {})),
                        "dependencies": dict((case["invocation"] or {}).get("dependencies", {})),
                    },
                    "pre_commands": list(case.get("pre_commands", [])),
                    "materialized_flake": case["materialized_flake"],
                }
            else:
                pre_commands_already_ran = False
                try:
                    prepared = prepare_case_execution(
                        case,
                        spec_path=spec_path,
                        dry_run=dry_run,
                        exits=exits,
                    )
                except BackendError as exc:
                    reports.append(
                        {
                            "name": case["name"],
                            "status": "backend-error",
                            "backend_error": str(exc),
                            "dependencies": case["invocation"].get("dependencies", {}),
                        }
                    )
                    continue

            service_endpoints = {}
            if (case["invocation"] or {}).get("services"):
                try:
                    service_endpoints = pool.endpoints(case["invocation"]["services"],
                                                       subject_flake=prepared["subject"]["flake"],
                                                       executor=case.get("executor"), dry_run=dry_run)
                except ServiceError as exc:
                    reports.append({"name": case["name"], "status": "service-error", "service_error": str(exc)})
                    print(f"[reprobench] {case['name']}: {exc}", flush=True)
                    continue
            runnable_case = {
                "subject": prepared["subject"],
                "executor": case.get("executor"),
                "invocation": prepared["invocation"],
                "service_endpoints": service_endpoints,
            }
            command = build_case_command(runnable_case, spec_path=spec_path)
            print_case_start(case["name"], idx, total_cases, command)
            env = os.environ.copy()
            env.update(
                {
                    str(k): str(v)
                    for k, v in prepared["invocation"].get("env", {}).items()
                }
            )
            report = {
                "name": case["name"],
                "backend": prepared["backend"],
                "executor": case.get("executor"),
                "materialized_flake": prepared["materialized_flake"],
                "pre_commands": prepared["pre_commands"],
                "command": command,
                "env": prepared["invocation"].get("env", {}),
                "artifacts": prepared["invocation"].get("artifacts", {}),
                "pipeline": prepared["invocation"].get("pipeline", {}),
                "dependencies": prepared["invocation"].get("dependencies", {}),
            }
            if service_endpoints:
                report["services"] = service_endpoints
            if dry_run:
                report["status"] = "dry-run"
            else:
                pre_reports = []
                pre_failed = False
                if pre_commands_already_ran:
                    pre_reports = list(case.get("pre_command_reports", []))
                else:
                    for pre in prepared["pre_commands"]:
                        pre_start = time.time()
                        print_case_phase_start(
                            case["name"],
                            "pre-command",
                            pre["command"],
                            pre.get("cwd"),
                        )
                        try:
                            pre_proc = subprocess.run(
                                pre["command"],
                                cwd=pre.get("cwd"),
                                env={**os.environ, **pre["env"]} if pre.get("env") else None,
                                capture_output=True,
                                text=True,
                                timeout=case_timeout_s,
                            )
                            pre_report = {
                                "command": pre["command"],
                                "cwd": pre.get("cwd"),
                                "env": pre.get("env", {}),
                                "returncode": pre_proc.returncode,
                                "wallclock_s": time.time() - pre_start,
                                "stdout": pre_proc.stdout,
                                "stderr": pre_proc.stderr,
                                "status": "ok" if pre_proc.returncode == 0 else "failed",
                            }
                            pre_reports.append(pre_report)
                            print_case_phase_result(
                                case["name"],
                                "pre-command",
                                status=pre_report["status"],
                                wallclock_s=pre_report["wallclock_s"],
                                returncode=pre_report["returncode"],
                                stderr=pre_report["stderr"],
                            )
                            if pre_proc.returncode != 0:
                                report["status"] = "pre-command-failed"
                                report["failed_stage"] = "pre-command"
                                report["pre_command_reports"] = pre_reports
                                pre_failed = True
                                break
                        except subprocess.TimeoutExpired as exc:
                            pre_reports.append(
                                {
                                    "command": pre["command"],
                                    "cwd": pre.get("cwd"),
                                    "wallclock_s": time.time() - pre_start,
                                    "stdout": exc.stdout,
                                    "stderr": exc.stderr,
                                    "status": "timeout",
                                }
                            )
                            timeout_stderr = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else exc.stderr
                            print_case_phase_result(
                                case["name"],
                                "pre-command",
                                status="timeout",
                                wallclock_s=time.time() - pre_start,
                                stderr=timeout_stderr,
                            )
                            report["status"] = "pre-command-timeout"
                            report["failed_stage"] = "pre-command"
                            report["pre_command_reports"] = pre_reports
                            pre_failed = True
                            break

                if pre_failed:
                    reports.append(report)
                    print_case_result(report)
                    continue

                report["pre_command_reports"] = pre_reports
                start = time.time()
                print_case_phase_start(case["name"], "execution", command)
                print(
                    f"[reprobench] {case['name']} execution is live; waiting for child output...",
                    flush=True,
                )
                try:
                    proc = run_subprocess_live(
                        command,
                        env=env,
                        cwd=None,
                        timeout=case_timeout_s,
                    )
                    report["status"] = "ok" if proc["returncode"] == 0 else "failed"
                    report["returncode"] = proc["returncode"]
                    report["wallclock_s"] = proc["wallclock_s"]
                    report["peak_rss_mb"] = proc.get("peak_rss_mb")
                    report["peak_cpu_pct"] = proc.get("peak_cpu_pct")
                    report["peak_gpu_util_pct"] = proc.get("peak_gpu_util_pct")
                    report["peak_vram_mb"] = proc.get("peak_vram_mb")
                    report["stdout"] = proc["stdout"]
                    report["stderr"] = proc["stderr"]
                    runlog_path = parse_reproflow_runlog_path(proc["stderr"])
                    output_dir = extract_output_dir(command)
                    report["reproflow_runlog"] = summarize_reproflow_runlog(runlog_path)
                    used = summarize_services(load_json_if_exists(Path(runlog_path)) if runlog_path else None)
                    if used:
                        report["service_use"] = used
                    report["outputs"] = summarize_output_artifacts(output_dir)
                    print_case_phase_result(
                        case["name"],
                        "execution",
                        status=report["status"],
                        wallclock_s=report["wallclock_s"],
                        returncode=report["returncode"],
                        stderr=report["stderr"],
                    )
                except subprocess.TimeoutExpired as exc:
                    report["status"] = "timeout"
                    report["failed_stage"] = "execution"
                    report["wallclock_s"] = time.time() - start
                    report["stdout"] = exc.stdout
                    report["stderr"] = exc.stderr
                    timeout_stderr = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else exc.stderr
                    print_case_phase_result(
                        case["name"],
                        "execution",
                        status="timeout",
                        wallclock_s=report["wallclock_s"],
                        stderr=timeout_stderr,
                    )
            reports.append(report)
            print_case_result(report)
    return reports


def prepare_cases(
    cases: list[dict[str, Any]],
    *,
    spec: dict[str, Any],
    spec_path: Path,
    persist_root: Path,
    warm_build: bool = False,
) -> list[dict[str, Any]]:
    prepared_reports: list[dict[str, Any]] = []
    spec_name = spec.get("name") or spec_path.stem
    with ExitStack() as exits:
        for case in cases:
            prepared = prepare_case_execution(
                case,
                spec_path=spec_path,
                dry_run=False,
                exits=exits,
                persist_root=persist_root,
            )
            args = list(prepared["invocation"].get("args", []))
            if extract_output_dir(args) is None:
                args.extend(["--output-dir", standard_case_output_root(spec_name, case["name"])])
                prepared["invocation"]["args"] = args
            runnable_case = {
                "subject": prepared["subject"],
                "executor": case.get("executor"),
                "invocation": prepared["invocation"],
            }
            command = build_case_command(runnable_case, spec_path=spec_path)
            record: dict[str, Any] = {
                "name": case["name"],
                "backend": prepared["backend"],
                "executor": case.get("executor"),
                "subject": prepared["subject"],
                "invocation": prepared["invocation"],
                "materialized_flake": prepared["materialized_flake"],
                "pre_commands": prepared["pre_commands"],
                "command": command,
                "env": prepared["invocation"].get("env", {}),
                "artifacts": prepared["invocation"].get("artifacts", {}),
                "pipeline": prepared["invocation"].get("pipeline", {}),
                "dependencies": prepared["invocation"].get("dependencies", {}),
                "output_dir": extract_output_dir(prepared["invocation"].get("args", [])),
            }
            pre_reports = []
            for pre in prepared["pre_commands"]:
                start = time.time()
                proc = subprocess.run(
                    pre["command"],
                    cwd=pre.get("cwd"),
                    env={**os.environ, **pre["env"]} if pre.get("env") else None,
                    capture_output=True,
                    text=True,
                )
                pre_reports.append(
                    {
                        "command": pre["command"],
                        "cwd": pre.get("cwd"),
                        "env": pre.get("env", {}),
                        "returncode": proc.returncode,
                        "wallclock_s": time.time() - start,
                        "stdout": proc.stdout,
                        "stderr": proc.stderr,
                        "status": "ok" if proc.returncode == 0 else "failed",
                    }
                )
                if proc.returncode != 0:
                    record["status"] = "pre-command-failed"
                    record["pre_command_reports"] = pre_reports
                    prepared_reports.append(record)
                    break
            else:
                build_report = None
                if warm_build:
                    build_reports = []
                    build_targets = [f"{prepared['subject']['flake']}#{prepared['subject']['app']}"]
                    executor = case.get("executor")
                    if executor and executor.get("kind") == "reproflow":
                        executor_flake = _resolve_flake_ref_for_execution(
                            executor["subject"]["flake"], spec_path=spec_path
                        )
                        build_targets.insert(
                            0,
                            f"{executor_flake}#{executor['subject']['app']}",
                        )
                    build_failed = False
                    for target in build_targets:
                        build_start = time.time()
                        proc = subprocess.run(
                            ["nix", "build", target],
                            capture_output=True,
                            text=True,
                        )
                        build_reports.append(
                            {
                                "command": ["nix", "build", target],
                                "returncode": proc.returncode,
                                "wallclock_s": time.time() - build_start,
                                "stdout": proc.stdout,
                                "stderr": proc.stderr,
                                "status": "ok" if proc.returncode == 0 else "failed",
                            }
                        )
                        if proc.returncode != 0:
                            build_failed = True
                            break
                    build_report = build_reports
                    record["status"] = "prepared" if not build_failed else "build-failed"
                else:
                    record["status"] = "prepared"
                record["pre_command_reports"] = pre_reports
                if build_report is not None:
                    record["warm_build_report"] = build_report
                prepared_reports.append(record)
    return prepared_reports


def build_case_provenance_summary(report: dict[str, Any]) -> dict[str, Any]:
    provenance = {
        "backend": report.get("backend"),
        "materialized_flake": report.get("materialized_flake"),
        "dependencies": report.get("dependencies", {}),
        "env": report.get("env", {}),
    }
    runlog_summary = report.get("reproflow_runlog") or {}
    for key in ("target", "runtime_profile", "runtime_adapters", "profiling", "executor"):
        if key in runlog_summary:
            provenance[f"reproflow_{key}"] = runlog_summary.get(key)
    return provenance


def build_case_identity_summary(report: dict[str, Any]) -> dict[str, Any]:
    identities = {}
    outputs = report.get("outputs") or {}
    for key, value in (outputs.get("identities") or {}).items():
        identities[key] = value
    return identities


def classify_failure(report: dict[str, Any]) -> Optional[str]:
    status = report.get("status")
    if status in {"ok", "dry-run", "prepared"}:
        return None
    if status == "backend-error":
        return "backend_error"
    if status == "pre-command-failed":
        return "pre_command_failure"
    if status == "pre-command-timeout":
        return "pre_command_timeout"
    if status == "timeout":
        return "execution_timeout"
    if status in {"failed", "build-failed"}:
        stderr = (report.get("stderr") or "").lower()
        if "builder failed" in stderr or "derivation" in stderr:
            return "build_or_packaging_failure"
        if "not found" in stderr or "experimental nix feature" in stderr:
            return "environment_or_tooling_failure"
        return "execution_failure"
    return "unknown_failure"


def summarize_profiling_across_reports(reports: list[dict[str, Any]]) -> dict[str, Any]:
    values_by_key: dict[str, list[float]] = {}
    for report in reports:
        if report.get("status") != "ok":
            continue
        profiling = summarize_case_profiling(report)
        for key, value in profiling.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                values_by_key.setdefault(key, []).append(float(value))

    summary: dict[str, Any] = {}
    for key, values in sorted(values_by_key.items()):
        dist = summarize_distribution(values)
        if dist:
            summary[key] = dist
    return summary


def compare_run_report(
    run_report: dict[str, Any],
    *,
    baseline_name: Optional[str] = None,
) -> dict[str, Any]:
    reports = run_report.get("reports") or []
    if not reports:
        return {
            "kind": "reprobench_comparison_report",
            "case_count": 0,
            "comparisons": [],
        }

    baseline = None
    if baseline_name is not None:
        for report in reports:
            if report.get("name") == baseline_name:
                baseline = report
                break
        if baseline is None:
            raise SystemExit(f"baseline case not found: {baseline_name}")
    else:
        baseline = reports[0]

    baseline_metrics = ((baseline.get("outputs") or {}).get("metrics")) or {}
    baseline_provenance = build_case_provenance_summary(baseline)
    baseline_profiling = summarize_case_profiling(baseline)
    baseline_identities = build_case_identity_summary(baseline)
    comparisons = []
    for report in reports:
        metrics = ((report.get("outputs") or {}).get("metrics")) or {}
        metric_deltas = {}
        for key in sorted(set(baseline_metrics) | set(metrics)):
            if key in baseline_metrics and key in metrics:
                metric_deltas[key] = {
                    "baseline": baseline_metrics[key],
                    "candidate": metrics[key],
                    "delta": metrics[key] - baseline_metrics[key],
                }
        profiling = summarize_case_profiling(report)
        profiling_deltas = {}
        for key in sorted(set(baseline_profiling) | set(profiling)):
            if key in baseline_profiling and key in profiling:
                profiling_deltas[key] = {
                    "baseline": baseline_profiling[key],
                    "candidate": profiling[key],
                    "delta": profiling[key] - baseline_profiling[key],
                }
        provenance = build_case_provenance_summary(report)
        identities = build_case_identity_summary(report)
        provenance_diff = {}
        for key in sorted(set(baseline_provenance) | set(provenance)):
            if baseline_provenance.get(key) != provenance.get(key):
                provenance_diff[key] = {
                    "baseline": baseline_provenance.get(key),
                    "candidate": provenance.get(key),
                }
        identity_diff = {}
        for key in sorted(set(baseline_identities) | set(identities)):
            if baseline_identities.get(key) != identities.get(key):
                identity_diff[key] = {
                    "baseline": baseline_identities.get(key),
                    "candidate": identities.get(key),
                }
        comparisons.append(
            {
                "name": report.get("name"),
                "status": report.get("status"),
                "failure_category": classify_failure(report),
                "metric_deltas": metric_deltas,
                "profiling_deltas": profiling_deltas,
                "identity_diff": identity_diff,
                "provenance_diff": provenance_diff,
            }
        )

    profiling_summary = summarize_profiling_across_reports(reports)

    return {
        "kind": "reprobench_comparison_report",
        "baseline_case": baseline.get("name"),
        "case_count": len(reports),
        "profiling_summary": profiling_summary,
        "comparisons": comparisons,
    }


def compute_overhead_stats(
    det_runs: Dict[str, Any], fast_runs: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    """
    Compare deterministic mode vs fast mode.
    We'll look at runtime and VRAM.
    Returns:
    {
      "runtime_overhead_pct": ...,
      "vram_overhead_mb": ...,
      "notes": ...
    }
    """
    if not fast_runs:
        return {
            "runtime_overhead_pct": None,
            "vram_overhead_mb": None,
            "notes": "fast mode not provided",
        }

    def avg(lst, key):
        vals = [r[key] for r in lst if r.get(key) is not None]
        return sum(vals) / len(vals) if vals else None

    det_avg_time = avg(det_runs["per_run"], "wallclock_s")
    fast_avg_time = avg(fast_runs["per_run"], "wallclock_s")
    det_peak_vram = max(
        [
            r["peak_vram_mb"]
            for r in det_runs["per_run"]
            if r["peak_vram_mb"] is not None
        ]
        or [0]
    )
    fast_peak_vram = max(
        [
            r["peak_vram_mb"]
            for r in fast_runs["per_run"]
            if r["peak_vram_mb"] is not None
        ]
        or [0]
    )

    if det_avg_time is not None and fast_avg_time is not None and fast_avg_time > 0:
        runtime_overhead_pct = 100.0 * (det_avg_time - fast_avg_time) / fast_avg_time
    else:
        runtime_overhead_pct = None

    vram_overhead_mb = (
        det_peak_vram - fast_peak_vram if (det_peak_vram and fast_peak_vram) else None
    )

    return {
        "runtime_overhead_pct": runtime_overhead_pct,
        "vram_overhead_mb": vram_overhead_mb,
        "notes": "positive runtime_overhead_pct means deterministic mode is slower / more expensive",
    }


###############################################################################
# CLI + main
###############################################################################


def main():

    parser = argparse.ArgumentParser(description="reprobench experiment harness")

    sub = parser.add_subparsers(dest="mode", required=True)

    m_inspect = sub.add_parser(
        "inspect", help="Inspect a reprobench experiment spec"
    )
    m_inspect.add_argument("spec", help="Path to reprobench experiment spec JSON")
    m_inspect.add_argument(
        "--show-cases",
        action="store_true",
        help="Include expanded cases in the JSON/text output",
    )

    m_expand = sub.add_parser(
        "expand", help="Expand a reprobench experiment spec into concrete cases"
    )
    m_expand.add_argument("spec", help="Path to reprobench experiment spec JSON")
    m_expand.add_argument("--output-json", type=str, default=None)

    m_prepare = sub.add_parser(
        "prepare",
        help="Materialize case variants and write a prepared manifest for later execution",
    )
    m_prepare.add_argument("spec", help="Path to reprobench experiment spec JSON")
    m_prepare.add_argument("--output-json", type=str, default=None)
    m_prepare.add_argument(
        "--prepared-root",
        type=str,
        default=None,
        help="Optional persistent directory for materialized case variants",
    )
    m_prepare.add_argument(
        "--warm-build",
        action="store_true",
        help="Also pre-build executor and subject apps during preparation",
    )

    m_run_spec = sub.add_parser(
        "run",
        help="Run or dry-run a generic reprobench experiment spec (no timeout by default)",
    )
    m_run_spec.add_argument("spec", help="Path to reprobench experiment spec JSON or a prepared manifest JSON")
    m_run_spec.add_argument(
        "--dry-run",
        action="store_true",
        help="Print/record the resolved case commands without executing them",
    )
    m_run_spec.add_argument(
        "--case-timeout",
        type=int,
        default=None,
        help="Optional timeout in seconds for each pre-command and case execution. "
        "By default there is no timeout.",
    )
    m_run_spec.add_argument("--output-json", type=str, default=None)

    m_compare = sub.add_parser(
        "compare",
        help="Compare metrics and provenance across cases in a reprobench run report",
    )
    m_compare.add_argument("report", help="Path to a reprobench run report JSON")
    m_compare.add_argument("--baseline", type=str, default=None, help="Optional baseline case name")
    m_compare.add_argument("--output-json", type=str, default=None)

    args = parser.parse_args()

    if args.mode == "inspect":
        try:
            spec = load_spec(args.spec)
            summary = summarize_spec(spec)
        except SpecError as exc:
            raise SystemExit(f"invalid reprobench spec: {exc}") from exc

        print(f"Spec: {summary.get('name') or Path(args.spec).name}")
        if summary.get("description"):
            print(summary["description"])
        print(f"Reference flake: {summary['reference']['subject']['flake']}")
        print(f"Reference app:   {summary['reference']['subject']['app']}")
        if summary["reference"].get("executor"):
            executor = summary["reference"]["executor"]
            print(
                f"Executor:        {executor['kind']} via {executor['subject']['flake']}#{executor['subject']['app']}"
            )
        spec_path = Path(args.spec).resolve()
        backend = detect_backend(summary["reference"]["subject"]["flake"], spec_path)
        supported = sorted(supported_factor_kinds_for_backend(backend))
        print(f"Backend:         {backend}")
        print(f"Runnable kinds:  {', '.join(supported)}")
        print(f"Cases:           {summary['case_count']}")
        if summary["factors"]:
            print("Factors:")
            for factor in summary["factors"]:
                print(
                    f"  - {factor['name']} ({factor['kind']}:{factor.get('target')}) -> {factor['values']}"
                )
        if args.show_cases:
            print(json.dumps(summary["cases"], indent=2))
        return

    elif args.mode == "expand":
        try:
            spec = load_spec(args.spec)
            cases = expand_cases(spec)
        except SpecError as exc:
            raise SystemExit(f"invalid reprobench spec: {exc}") from exc

        if args.output_json:
            outp = Path(args.output_json)
            outp.parent.mkdir(parents=True, exist_ok=True)
            with outp.open("w", encoding="utf-8") as f:
                json.dump(cases, f, indent=2)
            print(f"Wrote expanded cases to {outp}")
        else:
            print(json.dumps(cases, indent=2))
        return

    elif args.mode == "prepare":
        try:
            spec = load_spec(args.spec)
            cases = expand_cases(spec)
        except SpecError as exc:
            raise SystemExit(f"invalid reprobench spec: {exc}") from exc

        spec_path = Path(args.spec).resolve()
        unsupported = unsupported_execution_factors(spec, spec_path=spec_path)
        if unsupported:
            raise SystemExit(
                "cannot prepare runnable variants for unsupported factor kinds: "
                + ", ".join(unsupported)
            )

        prepared_root = Path(args.prepared_root) if args.prepared_root else (
            spec_path.parent / ".reprobench-prepared" / spec_path.stem
        )
        prepared_cases = prepare_cases(
            cases,
            spec=spec,
            spec_path=spec_path,
            persist_root=prepared_root,
            warm_build=args.warm_build,
        )
        manifest = build_prepare_manifest(
            spec=spec,
            spec_path=spec_path,
            cases=cases,
            prepared_cases=prepared_cases,
            persist_root=prepared_root,
            warm_build=args.warm_build,
        )
        if args.output_json:
            outp = Path(args.output_json)
            outp.parent.mkdir(parents=True, exist_ok=True)
            with outp.open("w", encoding="utf-8") as f:
                json.dump(manifest, f, indent=2)
            print(f"Wrote prepared manifest to {outp}")
        else:
            print(json.dumps(manifest, indent=2))
        return

    elif args.mode == "run":
        input_path = Path(args.spec).resolve()
        with input_path.open("r", encoding="utf-8") as handle:
            raw_input = json.load(handle)

        if isinstance(raw_input, dict) and raw_input.get("kind") == "reprobench_prepared_manifest":
            manifest_in = raw_input
            spec = {
                "name": manifest_in.get("spec", {}).get("name"),
                "description": manifest_in.get("spec", {}).get("description"),
            }
            cases = manifest_in.get("prepared_cases") or []
            spec_path = Path(manifest_in.get("spec", {}).get("path") or input_path)
            reports = execute_cases(
                cases,
                spec_path=spec_path,
                dry_run=args.dry_run,
                case_timeout_s=args.case_timeout,
            )
            manifest = {
                "kind": "reprobench_run_report",
                "format_version": 1,
                "created_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "dry_run": args.dry_run,
                "case_timeout_s": args.case_timeout,
                "executor": reprobench_executor_info(),
                "prepared_manifest": {
                    "path": str(input_path),
                    "hash": hash_file(input_path),
                    "fingerprint": file_fingerprint(input_path),
                    "prepared_cases_hash": manifest_in.get("prepared_cases_hash"),
                    "prepared_cases_fingerprint": manifest_in.get("prepared_cases_fingerprint"),
                },
                "spec": manifest_in.get("spec"),
                "case_manifest": {
                    "case_count": len(cases),
                    "expanded_cases_hash": manifest_in.get("case_manifest", {}).get("expanded_cases_hash"),
                    "expanded_cases_fingerprint": manifest_in.get("case_manifest", {}).get("expanded_cases_fingerprint"),
                },
                "reports_hash": hash_json_value(reports),
                "reports_fingerprint": canonical_json_fingerprint(reports),
                "reports": reports,
            }
        else:
            try:
                spec = load_spec(args.spec)
                cases = expand_cases(spec)
            except SpecError as exc:
                raise SystemExit(f"invalid reprobench spec: {exc}") from exc

            spec_path = Path(args.spec).resolve()
            unsupported = unsupported_execution_factors(spec, spec_path=spec_path)
            if unsupported and not args.dry_run:
                raise SystemExit(
                    "cannot execute spec yet because some factor kinds are semantic-only: "
                    + ", ".join(unsupported)
                    + ". Use --dry-run for planning, or keep to factor kinds supported by the detected backend."
                )

            reports = execute_cases(
                cases,
                spec_path=spec_path,
                dry_run=args.dry_run,
                case_timeout_s=args.case_timeout,
            )
            manifest = build_run_manifest(
                spec=spec,
                spec_path=spec_path,
                cases=cases,
                reports=reports,
                dry_run=args.dry_run,
                case_timeout_s=args.case_timeout,
            )
        if args.output_json:
            outp = Path(args.output_json)
            outp.parent.mkdir(parents=True, exist_ok=True)
            with outp.open("w", encoding="utf-8") as f:
                json.dump(manifest, f, indent=2)
            print(f"Wrote run report to {outp}")
        else:
            print(json.dumps(manifest, indent=2))
        print_failure_summary(reports)
        return

    elif args.mode == "compare":
        report_path = Path(args.report)
        with report_path.open("r", encoding="utf-8") as handle:
            run_report = json.load(handle)
        comparison = compare_run_report(run_report, baseline_name=args.baseline)
        if args.output_json:
            outp = Path(args.output_json)
            outp.parent.mkdir(parents=True, exist_ok=True)
            with outp.open("w", encoding="utf-8") as f:
                json.dump(comparison, f, indent=2)
            print(f"Wrote comparison report to {outp}")
        else:
            print(json.dumps(comparison, indent=2))
        return

    else:
        raise SystemExit(f"unsupported mode: {args.mode}")


if __name__ == "__main__":
    main()
