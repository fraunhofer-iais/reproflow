"""Reproducibility profiles: one level per node, composed over the frameworks in its environment.

A node declares a level (none, seeded, deterministic, serial) and a thread setting. Its profile
is that level applied to every framework the environment contains (detected from the lock, or
declared with `frameworks = [...]`; `include_frameworks` / `exclude_frameworks` adjust either:
`rfpy node update --with-framework / --without-framework`). Each framework contributes

  * env set before Python starts (thread pools, determinism switches), baked into the
    node's wrapper: this table;
  * in-process actions (seeds, determinism flags) that rf-py-sdk's `rf.apply_profile()`
    runs for the same frameworks (reproflow/runtime.py, one adapter per framework).

Levels, cumulative; whether a weaker one already gives identical results for a project is for
reprobench to show, so the cost is only paid where needed:
  none           the code as it is (the baseline to compare against)
  seeded         every RNG seeded from the node's seed binding, PYTHONHASHSEED (no runtime cost):
                 identical repeats on the same host for CPU code
  deterministic  + deterministic algorithms and kernels (cuDNN, torch, XLA, TF ops, no TF32 or
                 oneDNN reordering); served engines: no prompt-cache reuse. GPU runs repeat;
                 slower kernels, some ops raise
  serial         + one thread (one slot for served engines): identical on any CPU count, served
                 answers independent of concurrent requests; the highest CPU cost

Threads, independent of the level ([tool.reproflow].threads or the node's `threads`):
  "host" (default)  the frameworks use the host's CPUs: full speed, but threaded reductions can
                    differ between hosts with different CPU counts
  N                 a fixed thread count from `seeded` on: identical on every host with >= N CPUs,
                    still parallel (measured: all 17 CPU stacks at N=8 on 8/16/32 CPUs; a 32-thread
                    matmul takes 2.4x at N=8, vs 15x single-threaded)
`serial` always runs one thread.

The levels before 0.0.5 are accepted as aliases (LEGACY_LEVELS).

Multi-process frameworks: Ray workers inherit the env part; rf-py-sdk's ray adapter applies the
in-process part in every worker (RAY_RUNTIME_ENV_HOOK -> worker_process_setup_hook). MLflow has
nothing to seed; its adapter checks where the tracking store goes and tags runs with the profile.

Served engines (nixpkgs tools in [tool.reproflow.tools], e.g. llama-cpp's llama-server) are
frameworks too; their env part is the engine's own settings variables (LLAMA_ARG_*). What each
level gives was measured with `reproflow resend` (rf-py/examples/servedllm/README.md).

Composition: the env parts of all frameworks are merged. Thread counts take the smallest
value; any other key set to two different values is a conflict (`rfpy check` reports it).
"""
from __future__ import annotations

LEVELS = ["none", "seeded", "deterministic", "serial"]
SEEDING_LEVELS = {"seeded", "deterministic", "serial"}
# old name -> level (rf-py <= 0.0.4); `solid` was single-threaded plus cuDNN determinism, so it maps
# to the level that includes both
LEGACY_LEVELS = {"original": "none", "exact": "seeded", "solid": "serial", "strong": "serial"}
HOST_THREADS = "host"


def canonical_level(level: str | None) -> str | None:
    """A level by its current name (old names are aliases)."""
    return LEGACY_LEVELS.get(level, level) if level else level


# package in the lock -> framework (adapter) name
FRAMEWORK_PACKAGES = {
    "numpy": "numpy",
    "scikit-learn": "sklearn",
    "xgboost": "xgboost", "xgboost-cpu": "xgboost",
    "lightgbm": "lightgbm",
    "torch": "torch",
    "tensorflow": "tensorflow", "tensorflow-cpu": "tensorflow", "tf-keras": "tensorflow",
    "keras": "keras",
    "jax": "jax",
    "transformers": "transformers",
    "onnxruntime": "onnxruntime", "onnxruntime-gpu": "onnxruntime",
    "cupy-cuda11x": "cupy", "cupy-cuda12x": "cupy", "cupy-cuda13x": "cupy",
    "ray": "ray",
    "mlflow": "mlflow", "mlflow-skinny": "mlflow",
}
# nixpkgs tool ([tool.reproflow.tools].packages) -> framework
FRAMEWORK_TOOLS = {
    "llama-cpp": "llama-cpp",
}
FRAMEWORKS = sorted(set(FRAMEWORK_PACKAGES.values()) | set(FRAMEWORK_TOOLS.values()))

# /dev/shm a container run of a node needs (spec container.shm_size; the core passes it to
# docker as --shm-size). Data loaders with worker processes hand batches over shared memory,
# and Docker's 64 MB default fails them. A limit, not an allocation.
CONTAINER_SHM = {"torch": "1g", "tensorflow": "1g", "ray": "1g"}


def container_shm(frameworks: list[str]) -> str | None:
    sizes = [CONTAINER_SHM[f] for f in frameworks if f in CONTAINER_SHM]
    return max(sizes, key=lambda s: (len(s), s)) if sizes else None

_THREAD_VARS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
                "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS", "BLIS_NUM_THREADS")
THREAD_KEYS = set(_THREAD_VARS)
_SERIAL = {k: "1" for k in _THREAD_VARS}
_BLAS = ("numpy", "sklearn", "xgboost", "lightgbm", "torch", "tensorflow", "jax", "onnxruntime", "ray")

# (framework, level) -> env; levels are cumulative (see env_for). "python" applies to every node.
_ENV = {
    ("python", "seeded"): {"PYTHONHASHSEED": "0"},
    ("torch", "deterministic"): {"CUBLAS_WORKSPACE_CONFIG": ":4096:8"},
    ("cupy", "deterministic"): {"CUBLAS_WORKSPACE_CONFIG": ":4096:8"},
    # oneDNN reorders float operations; determinism switches for ops and cuDNN
    ("tensorflow", "deterministic"): {"TF_DETERMINISTIC_OPS": "1", "TF_CUDNN_DETERMINISTIC": "1",
                                      "TF_ENABLE_ONEDNN_OPTS": "0"},
    ("jax", "deterministic"): {"XLA_FLAGS": "--xla_gpu_deterministic_ops=true"},
    # every framework that computes with BLAS / OpenMP: one thread at `serial`
    **{(f, "serial"): dict(_SERIAL) for f in _BLAS},
    # llama-server. `deterministic`: no prompt-cache reuse (a cached prefix is computed in other
    # batch shapes: CACHE_PROMPT for the slot, CACHE_RAM for the host cache), a fixed number of
    # slots, batch sizes pinned to their defaults; KV_UNIFIED keeps builds that default to one slot
    # from switching to four. Concurrent requests still share batches. `serial`: one slot, so an
    # answer never depends on other traffic. Builds without a server-side CACHE_PROMPT (e.g. b6981
    # in nixos-25.11) reuse slot prefixes anyway: use a newer nixpkgs. The seed has no variable:
    # the launcher passes --seed.
    ("llama-cpp", "deterministic"): {"LLAMA_ARG_N_PARALLEL": "4", "LLAMA_ARG_KV_UNIFIED": "1",
                                     "LLAMA_ARG_CACHE_PROMPT": "false", "LLAMA_ARG_CACHE_RAM": "0",
                                     "LLAMA_ARG_BATCH": "2048", "LLAMA_ARG_UBATCH": "512"},
    ("llama-cpp", "serial"): {"LLAMA_ARG_N_PARALLEL": "1"},
}


def _thread_env(frameworks: list[str], threads) -> dict[str, str]:
    """A fixed thread count N for the frameworks that compute with BLAS / OpenMP."""
    if not isinstance(threads, int) or not any(f in _BLAS for f in frameworks):
        return {}
    return {**{k: str(threads) for k in _THREAD_VARS}, "OMP_DYNAMIC": "FALSE", "MKL_DYNAMIC": "FALSE"}


def normalize_threads(threads):
    """"host" (default) or a positive thread count; anything else raises ValueError."""
    if threads in (None, HOST_THREADS):
        return HOST_THREADS
    if isinstance(threads, int) and not isinstance(threads, bool) and threads > 0:
        return threads
    raise ValueError(f'threads must be "host" or a positive number (got {threads!r})')


# Engine fields of answers that differ between identical requests by design.
_ENGINE_VOLATILE = {"llama-cpp": ["timings"]}

# (framework, level) -> what identical requests get; measured (docs/guide/services.md).
_DETERMINISM = {
    ("llama-cpp", "serial"): "identical answers to identical requests, also under concurrent traffic "
                             "(one slot, no prompt-cache reuse); measured on CPU and on a V100",
}


class ProfileConflict(ValueError):
    pass


def frameworks_in_lock(packages) -> list[str]:
    """The frameworks a set of locked package names contains."""
    return sorted({FRAMEWORK_PACKAGES[p] for p in packages if p in FRAMEWORK_PACKAGES})


def frameworks_in_tools(tools) -> list[str]:
    """The frameworks among nixpkgs tools ([tool.reproflow.tools].packages)."""
    return sorted({FRAMEWORK_TOOLS[t] for t in tools if t in FRAMEWORK_TOOLS})


def engine_volatile(frameworks) -> list[str]:
    return sorted({f for fw in frameworks for f in _ENGINE_VOLATILE.get(fw, [])})


def determinism_claim(frameworks, level: str | None) -> str | None:
    """What a service's profile claims about identical requests (None: nothing measured)."""
    level = canonical_level(level)
    claims = [_DETERMINISM[(fw, level)] for fw in frameworks if (fw, level) in _DETERMINISM]
    return "; ".join(dict.fromkeys(claims)) or None


def env_for(frameworks: list[str], level: str, threads=HOST_THREADS) -> tuple[dict[str, str], dict[str, str]]:
    """(env, origin of each key) of `level` with `threads` over `frameworks`; raises
    ProfileConflict. Within a framework a stronger level overrides a weaker one; across
    frameworks thread counts take the smallest value and other keys must agree."""
    level = canonical_level(level)
    if level not in LEVELS:
        raise ValueError(f"unknown level {level!r}; one of {LEVELS}")
    threads = normalize_threads(threads)
    upto = LEVELS[:LEVELS.index(level) + 1]
    env: dict[str, str] = {}
    origin: dict[str, str] = {}
    pinned = _thread_env(frameworks, threads) if level in SEEDING_LEVELS else {}
    for k, v in pinned.items():
        env[k], origin[k] = v, "threads"
    for fw in ["python", *frameworks]:
        own: dict[str, str] = {}
        for lvl in upto:
            own.update(_ENV.get((fw, lvl), {}))
        for k, v in own.items():
            if k in env and env[k] != v:
                if k in THREAD_KEYS:
                    v = str(min(int(env[k]), int(v)))
                else:
                    raise ProfileConflict(f"{k}: {origin[k]} sets {env[k]!r}, {fw} sets {v!r}")
            env[k] = v
            origin.setdefault(k, fw)
    return dict(sorted(env.items())), origin


def effective_threads(level: str | None, threads=HOST_THREADS):
    """What the run's thread setting is: 1 at `serial`, else the declared one."""
    return 1 if canonical_level(level) == "serial" else normalize_threads(threads)


def resolve(frameworks: list[str], level: str | None, threads=HOST_THREADS) -> dict | None:
    """The node's profile: level, threads, name, frameworks, env (with what the SDK reads)."""
    level = canonical_level(level)
    if not level:
        return None
    env, origin = env_for(frameworks, level, threads)
    eff = effective_threads(level, threads)
    env.update(RF_RUNTIME_PROFILE=f"reproflow/{level}", RF_RUNTIME_LEVEL=level,
               RF_RUNTIME_FRAMEWORKS=",".join(frameworks) or "none")
    if level in SEEDING_LEVELS:
        env["RF_RUNTIME_THREADS"] = str(eff)
    return {"level": level, "threads": eff, "name": f"reproflow/{level}", "frameworks": list(frameworks),
            "env": dict(sorted(env.items())), "origin": origin}
