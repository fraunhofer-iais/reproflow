"""reproflow runtime: seeds, determinism and the runtime report of a node.

Two ways to use it, the same code:
  * the rf-py-sdk package, a dependency in your lock:
        from reproflow import apply_profile
  * a project-owned copy (`rfpy addon add reproflow/runtime`): this file is
    then part of your project: read it, change it, commit it. `reproflow check`
    tells you whether it still matches the version it was copied from, and
    `rfpy addon update` shows the diff to a newer version first.
        from <your_package>.reproflow_runtime import apply_profile

Call apply_profile() once at the start of each entrypoint:

    def main():
        args = parser.parse_args()
        apply_profile()
        ...

apply_profile()
  * reads what reproflow bakes into the app env from pyproject.toml:
    RF_RUNTIME_PROFILE / RF_RUNTIME_LEVEL / RF_RUNTIME_FRAMEWORKS (the node's
    profile: one level over the frameworks of its environment) and
    RF_SEED_SOURCE / RF_SEED_DEFAULT (the node's seed binding),
  * applies the in-process actions of that level for every framework (one
    adapter each: python, numpy, torch, tensorflow, keras, jax, xgboost, lightgbm,
    sklearn, transformers, onnxruntime, cupy, mlflow, ray), in that order; with Ray the
    same in-process part also runs in every Ray worker (ray_worker_setup),
  * verifies the env-level settings the level expects; those must be set
    before Python starts (the baked app env does that), so they can only be
    checked here, not set,
  * writes a report to $RF_RUNTIME_REPORT if it is set (`reproflow run` and
    `reproflow sail` set it) and returns the same report.

Projects that keep their own reproducibility code call record_external_profile()
right after it instead: it changes nothing, it only checks the applied level and
seed against the node's declaration and writes the same kind of report.

Frameworks without a global seed get it through parameters; the helpers return them:
    rf.seed()                         the run's seed (sklearn's random_state=, any API)
    rf.xgboost_params(**params)       seed (+ the fixed thread count, if the profile has one)
    rf.lightgbm_params(**params)      seed, num_threads (if fixed), deterministic + force_row_wise from `deterministic`
    rf.onnxruntime_session_options()  the fixed thread count, deterministic compute from `deterministic`
    rf.jax_key()                      jax.random.PRNGKey(seed)
    rf.dataloader_kwargs()            seeded generator + worker seeding for torch DataLoaders

Only the standard library is required; each framework is used if installed.
"""
from __future__ import annotations

import importlib.util
import json
import os
import platform
import random
import sys
import warnings

ADDON_NAME = "reproflow/runtime"
ADDON_VERSION = 4

# Levels, weakest first (rf-py's profiles); the names before rf-py 0.0.5 (and the benchmarks'
# "weak") are aliases.
LEVELS = ["none", "seeded", "deterministic", "serial"]
LEGACY_LEVELS = {"original": "none", "weak": "seeded", "exact": "seeded", "pinned": "seeded",
                 "solid": "serial", "strong": "serial"}
SEEDING_LEVELS = set(LEVELS[1:]) | {k for k, v in LEGACY_LEVELS.items() if v != "none"}


def canonical_level(level: str | None) -> str | None:
    return LEGACY_LEVELS.get(level, level) if level else level


# Env-level settings a level expects to be present when Python starts.
EXPECTED_ENV = {
    "seeded": ["PYTHONHASHSEED"],
    "deterministic": ["PYTHONHASHSEED"],
    "serial": ["PYTHONHASHSEED", "OMP_NUM_THREADS"],
}

WATCHED_ENV = [
    "PYTHONHASHSEED", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS",
    "CUBLAS_WORKSPACE_CONFIG", "CUDA_VISIBLE_DEVICES", "RF_RUNTIME_PROFILE", "RF_RUNTIME_LEVEL",
    "RF_RUNTIME_FRAMEWORKS", "TF_DETERMINISTIC_OPS", "TF_CUDNN_DETERMINISTIC", "TF_ENABLE_ONEDNN_OPTS",
    "XLA_FLAGS", "RF_HOST_DRIVER_DIR_USED", "RF_HOST_DRIVER_VERSION", "LD_LIBRARY_PATH", "RF_TORCH_DETERMINISM",
    "RAY_RUNTIME_ENV_HOOK", "MLFLOW_TRACKING_URI",
]
# Env each framework's `deterministic` level needs before Python starts (baked by rf-py; checked here).
EXPECTED_FRAMEWORK_ENV = {
    "torch": ["CUBLAS_WORKSPACE_CONFIG"],
    "tensorflow": ["TF_DETERMINISTIC_OPS", "TF_ENABLE_ONEDNN_OPTS"],
    "jax": ["XLA_FLAGS"],
}
# ray last: its worker setup re-runs the adapters before it in every worker
ADAPTER_ORDER = ["numpy", "torch", "tensorflow", "keras", "jax", "xgboost", "lightgbm", "sklearn",
                 "transformers", "onnxruntime", "cupy", "mlflow", "ray"]


def _installed(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def _arg_value(argv: list[str], flag: str) -> str | None:
    for i, a in enumerate(argv):
        if a == flag and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith(flag + "="):
            return a[len(flag) + 1:]
    return None


def resolve_seed() -> dict:
    """The seed of this run, from the node's seed binding (RF_SEED_SOURCE)."""
    binding = os.environ.get("RF_SEED_SOURCE", "env:RF_SEED")
    kind, _, name = binding.partition(":")
    if kind == "arg":
        raw, source = _arg_value(sys.argv[1:], name), "app arguments"
    else:
        raw, source = os.environ.get(name), f"env {name}"
    if raw is None and os.environ.get("RF_SEED_DEFAULT") is not None:
        raw, source = os.environ["RF_SEED_DEFAULT"], "default"
    try:
        value = int(raw) if raw is not None else None
    except ValueError:
        value = None
    info = {"binding": binding, "value": value, "source": source if raw is not None else "unset"}
    if raw is not None and value is None:
        info["raw"] = raw
    return info


class _Actions:
    def __init__(self):
        self.items: list[dict] = []

    def run(self, name: str, fn) -> None:
        try:
            detail = fn()
            self.items.append({"name": name, "status": "applied", **({"detail": detail} if detail else {})})
        except Exception as e:  # recorded, never hidden
            self.items.append({"name": name, "status": "failed", "detail": f"{type(e).__name__}: {e}"})

    def skip(self, name: str, why: str) -> None:
        self.items.append({"name": name, "status": "skipped", "detail": why})


def frameworks() -> list[str]:
    """The node's frameworks (RF_RUNTIME_FRAMEWORKS, baked by rf-py). Older flakes without
    it: numpy and torch if installed, as before frameworks existed."""
    declared = os.environ.get("RF_RUNTIME_FRAMEWORKS")
    if declared is not None:
        names = [] if declared in ("", "none") else declared.split(",")
        return [f for f in ADAPTER_ORDER if f in names]
    return [f for f in ("numpy", "torch") if _installed(f)]


def _level_at_least(level: str | None, floor: str) -> bool:
    level, floor = canonical_level(level), canonical_level(floor)
    return level in LEVELS and LEVELS.index(level) >= LEVELS.index(floor)


# -- adapters: what each framework needs in-process, per level ----------------------

def _numpy(actions: _Actions, level: str, seed) -> None:
    import numpy as np
    if seed is not None:
        actions.run("numpy.random.seed", lambda: np.random.seed(seed))


def _torch(actions: _Actions, level: str, seed) -> None:
    import torch
    if seed is not None:
        actions.run("torch.manual_seed", lambda: torch.manual_seed(seed) and None)
        if torch.cuda.is_available():
            actions.run("torch.cuda.manual_seed_all", lambda: torch.cuda.manual_seed_all(seed))
    _torch_determinism(actions, level)


def _tensorflow(actions: _Actions, level: str, seed) -> None:
    import tensorflow as tf
    if seed is not None:
        actions.run("tensorflow.random.set_seed", lambda: tf.random.set_seed(seed))
    n = _fixed_threads(level)
    if n is not None:
        def threads():
            tf.config.threading.set_intra_op_parallelism_threads(n)
            tf.config.threading.set_inter_op_parallelism_threads(n)
            return f"{n} intra-op and inter-op threads"
        actions.run("tensorflow.threads", threads)  # fails once TF ran an op: call apply_profile first
    if _level_at_least(level, "deterministic"):
        actions.run("tensorflow.enable_op_determinism", lambda: tf.config.experimental.enable_op_determinism())


def _keras(actions: _Actions, level: str, seed) -> None:
    import keras
    if seed is not None:  # Keras 3: python, numpy and the backend (torch, TF or JAX)
        actions.run("keras.utils.set_random_seed", lambda: keras.utils.set_random_seed(seed))


def _jax(actions: _Actions, level: str, seed) -> None:
    # JAX has no global RNG: randomness comes from explicit keys (rf.jax_key()).
    actions.skip("jax.seed", "no global RNG in JAX; take keys from rf.jax_key()")
    if _fixed_threads(level) is not None:
        _jax_pin_cpus(actions, _fixed_threads(level))
    if _level_at_least(level, "deterministic") and "--xla_gpu_deterministic_ops=true" not in os.environ.get("XLA_FLAGS", ""):
        actions.items.append({"name": "jax.deterministic_ops", "status": "failed",
                              "detail": "XLA_FLAGS lacks --xla_gpu_deterministic_ops=true (it must be set before JAX starts)"})


def _jax_backend_started() -> bool:
    if "jax" not in sys.modules:
        return False
    try:
        from jax._src import xla_bridge
        return bool(getattr(xla_bridge, "_backends", None))
    except Exception:
        return False


def _jax_gpu_configured() -> bool:
    platforms = os.environ.get("JAX_PLATFORMS", "")
    if platforms and "cuda" not in platforms and "gpu" not in platforms and "rocm" not in platforms:
        return False
    if os.environ.get("CUDA_VISIBLE_DEVICES") == "":
        return False
    import importlib.util
    return any(importlib.util.find_spec(m) is not None
               for m in ("jax_cuda12_plugin", "jax_cuda13_plugin", "jax_rocm60_plugin", "jax_plugins"))


def _profile_threads() -> int | None:
    """The fixed thread count of the node's profile, None for the host's CPUs. rf-py bakes
    RF_RUNTIME_THREADS ("host" or N; 1 at `serial`); nodes compiled before it fix threads only
    through OMP_NUM_THREADS."""
    value = os.environ.get("RF_RUNTIME_THREADS")
    if value is None:
        value = os.environ.get("OMP_NUM_THREADS")
    if value is None or value == "host":
        return None
    try:
        return max(1, int(value))
    except ValueError:
        return None


def _fixed_threads(level) -> int | None:
    """The thread count to apply in-process: one at `serial`; from `seeded` on the fixed one, if any."""
    if canonical_level(level) == "serial":
        return 1
    return _profile_threads() if _level_at_least(level, "seeded") else None


def _jax_pin_cpus(actions: _Actions, n: int) -> None:
    """XLA:CPU sizes its intra-op thread pool from the schedulable CPUs and no flag caps it
    (OMP_NUM_THREADS and --xla_cpu_multi_thread_eigen don't): in some JAX versions (0.5.x)
    matmul results then depend on the host's CPU count. A fixed number of schedulable CPUs
    fixes XLA:CPU's thread count (one CPU: single-threaded); it must happen before JAX starts
    its backend."""
    name = "jax.pin_cpus"
    if _jax_gpu_configured():
        actions.skip(name, "a JAX GPU plugin is configured: XLA:CPU only runs host-side ops, the process is not pinned")
        return
    if not hasattr(os, "sched_setaffinity"):
        actions.skip(name, "no sched_setaffinity on this platform: XLA:CPU's thread count follows the host's CPUs")
        return
    if _jax_backend_started():
        actions.items.append({"name": name, "status": "failed", "detail": (
            "JAX already started its backend; call rf.apply_profile() before the first JAX operation")})
        return

    cpus = sorted(os.sched_getaffinity(0))
    if len(cpus) < n:
        actions.items.append({"name": name, "status": "skipped", "detail": (
            f"only {len(cpus)} schedulable CPUs, the level fixes {n}: XLA:CPU results may differ from hosts with {n}")})
        return

    def pin():
        if len(cpus) == n:
            return f"already {n} CPU(s)"
        os.sched_setaffinity(0, set(cpus[:n]))
        return f"pinned to {n} of {len(cpus)} CPUs; child processes inherit this"
    actions.run(name, pin)


def _xgboost(actions: _Actions, level: str, seed) -> None:
    actions.skip("xgboost.seed", "per model: pass rf.xgboost_params() (seed, nthread)")


def _lightgbm(actions: _Actions, level: str, seed) -> None:
    actions.skip("lightgbm.seed", "per model: pass rf.lightgbm_params() (seed, deterministic, threads)")


def _sklearn(actions: _Actions, level: str, seed) -> None:
    actions.skip("sklearn.random_state", "per estimator: random_state=rf.seed()")
    n = _fixed_threads(level)
    if n is not None and _installed("threadpoolctl"):
        from threadpoolctl import threadpool_limits
        actions.run("sklearn.threadpool_limits", lambda: threadpool_limits(n) and None)


def _transformers(actions: _Actions, level: str, seed) -> None:
    import transformers
    if seed is not None:
        # seeds python, numpy, torch and TF; deterministic=True also turns on torch's
        # deterministic algorithms (the torch adapter does that too from `deterministic`)
        strong = _level_at_least(level, "deterministic")
        actions.run("transformers.set_seed", lambda: transformers.set_seed(seed, deterministic=strong)
                    if strong else transformers.set_seed(seed))


def _onnxruntime(actions: _Actions, level: str, seed) -> None:
    actions.skip("onnxruntime.session_options", "per session: InferenceSession(path, rf.onnxruntime_session_options())")


def _cupy(actions: _Actions, level: str, seed) -> None:
    import cupy
    if seed is not None:
        actions.run("cupy.random.seed", lambda: cupy.random.seed(seed))
    if _level_at_least(level, "deterministic"):
        # measured (V100, CuPy 13): cupyx.scatter_add differs between runs at every level
        actions.skip("cupy.deterministic_atomics", "CuPy has no deterministic mode: atomics (cupyx.scatter_add, "
                                                   "ElementwiseKernel atomicAdd, ...) stay nondeterministic at 'deterministic' and 'serial'")


def _ray(actions: _Actions, level: str, seed) -> None:
    """Ray runs the node's code in worker processes that start fresh: they inherit the env part
    of the profile (threads, PYTHONHASHSEED, ...) but not the in-process part. Ray reads
    RAY_RUNTIME_ENV_HOOK in ray.init(); our hook adds a worker_process_setup_hook that applies the
    in-process part of the same level (seeds, determinism flags) in every worker, as Ray Train's
    own enable_reproducibility() does: every worker gets the node's seed."""
    if os.environ.get(_RAY_HOOK_ENV, "") not in ("", _RAY_ENV_HOOK):
        os.environ[_RAY_CHAINED_HOOK_ENV] = os.environ[_RAY_HOOK_ENV]  # the project's own hook still runs
    os.environ[_RAY_HOOK_ENV] = _RAY_ENV_HOOK
    # workers can't resolve an argument binding (their argv is Ray's): hand them the value
    if seed is not None:
        os.environ[_WORKER_SEED_ENV] = str(seed)
    actions.run("ray.worker_setup_hook", lambda: (
        "workers apply the same level in-process (via RAY_RUNTIME_ENV_HOOK); only for clusters started by "
        "this node: an existing cluster (ray.init(address=...)) gets the hook, but its workers' env is the cluster's"))
    if _level_at_least(level, "deterministic"):
        # Ray Data hands out blocks in completion order: parallel scheduling decides the row order
        # unless the order is preserved (the DataContext is passed on to every task)
        def preserve_order():
            from ray.data import DataContext
            DataContext.get_current().execution_options.preserve_order = True
        actions.run("ray.data.preserve_order", preserve_order)
    actions.skip("ray.data.shuffle_seeds", "per call: random_shuffle(seed=rf.seed()), random_sample(..., seed=), "
                                           "train_test_split(..., seed=)")


_RAY_HOOK_ENV, _RAY_CHAINED_HOOK_ENV = "RAY_RUNTIME_ENV_HOOK", "RF_RAY_CHAINED_RUNTIME_ENV_HOOK"
_WORKER_SEED_ENV = "RF_WORKER_SEED"
_RAY_ENV_HOOK = f"{__name__}.ray_runtime_env_hook"


def ray_runtime_env_hook(runtime_env):
    """RAY_RUNTIME_ENV_HOOK: add the worker setup to the job's runtime env (keeping the project's)."""
    chained = os.environ.get(_RAY_CHAINED_HOOK_ENV)
    if chained:
        module, _, attr = chained.rpartition(".")
        runtime_env = getattr(importlib.import_module(module), attr)(runtime_env)
    runtime_env = dict(runtime_env or {})
    own = runtime_env.get("worker_process_setup_hook")
    if own is None:
        runtime_env["worker_process_setup_hook"] = f"{__name__}.ray_worker_setup"
    else:  # both run: ours first, then the project's
        def setup(_own=own):
            ray_worker_setup()
            if callable(_own):
                _own()
            else:
                module, _, attr = _own.rpartition(".")
                getattr(importlib.import_module(module), attr)()
        runtime_env["worker_process_setup_hook"] = setup
    return runtime_env


def ray_worker_setup() -> None:
    """Runs in every Ray worker before its first task: the in-process part of the node's level.
    Writes no report (workers run in parallel); failures are warnings in the worker's log."""
    level = os.environ.get("RF_RUNTIME_LEVEL")
    if level not in SEEDING_LEVELS:
        return
    raw = os.environ.get(_WORKER_SEED_ENV)
    seed = int(raw) if raw is not None else None
    actions = _Actions()
    if seed is not None:
        random.seed(seed)
    _run_adapters(actions, [f for f in frameworks() if f not in _DRIVER_ONLY], level, seed)
    failed = [f"{a['name']} ({a.get('detail')})" for a in actions.items if a["status"] == "failed"]
    if failed:
        warnings.warn(f"reproflow runtime (Ray worker): actions failed: {'; '.join(failed)}", stacklevel=2)


def _mlflow(actions: _Actions, level: str, seed) -> None:
    """MLflow has nothing to seed: run ids are random UUIDs and runs carry timestamps, so a
    tracking store never compares bitwise; logged artifacts (models, metrics files) do. Runs get
    the profile as tags (rf-py-sdk registers an MLflow run context provider). Where the store
    goes is handled at every level, see _mlflow_store()."""
    uri = os.environ.get("MLFLOW_TRACKING_URI")
    if not uri:
        actions.items.append({"name": "mlflow.tracking_uri", "status": "failed", "detail": (
            "no tracking store declared: MLflow writes ./mlflow.db and ./mlruns into the working directory, "
            f"outside the node's outputs; declare an output directory with env {MLFLOW_DIR_ENV}")})


MLFLOW_DIR_ENV = "RF_MLFLOW_DIR"


def _mlflow_store() -> dict | None:
    """RF_MLFLOW_DIR (a node output directory): the whole MLflow store goes there, database
    (sqlite) and artifacts, for this process and every process it starts (Ray workers).
    MLflow 3 only takes the artifact root from the server's env variable when the tracking URI
    is a database; the report says where artifacts actually went."""
    store = os.environ.get(MLFLOW_DIR_ENV)
    if not store:
        return None
    store = os.path.abspath(store)
    os.makedirs(store, exist_ok=True)
    if os.environ.get("MLFLOW_TRACKING_URI"):
        return {"dir": store, "status": "skipped", "detail": "MLFLOW_TRACKING_URI is set: it wins over " + MLFLOW_DIR_ENV}
    os.environ["MLFLOW_TRACKING_URI"] = f"sqlite:///{store}/mlflow.db"
    os.environ["_MLFLOW_SERVER_ARTIFACT_ROOT"] = os.path.join(store, "artifacts")
    # create the database here, once: parallel workers (Ray trials) that each find no schema
    # race on MLflow's migrations and fail
    from mlflow import MlflowClient
    MlflowClient().search_experiments(max_results=1)
    return {"dir": store, "status": "applied", "tracking_uri": os.environ["MLFLOW_TRACKING_URI"],
            "artifact_root": os.environ["_MLFLOW_SERVER_ARTIFACT_ROOT"]}


def _run_adapters(actions: _Actions, fws: list[str], level: str, seed) -> dict[str, list[dict]]:
    per_framework: dict[str, list[dict]] = {}
    for fw in fws:
        start = len(actions.items)
        if not _installed(ADAPTER_MODULES[fw]):
            actions.skip(f"{fw}", f"{ADAPTER_MODULES[fw]} is not installed")
        else:
            try:
                ADAPTERS[fw](actions, level, seed)
            except Exception as e:  # an adapter never breaks the node; the report says what failed
                actions.items.append({"name": fw, "status": "failed", "detail": f"{type(e).__name__}: {e}"})
        per_framework[fw] = actions.items[start:]
    return per_framework


ADAPTERS = {"numpy": _numpy, "torch": _torch, "tensorflow": _tensorflow, "keras": _keras, "jax": _jax,
            "xgboost": _xgboost, "lightgbm": _lightgbm, "sklearn": _sklearn, "transformers": _transformers,
            "onnxruntime": _onnxruntime, "cupy": _cupy, "ray": _ray, "mlflow": _mlflow}
# the module each adapter needs (sklearn's adapter imports nothing heavy)
ADAPTER_MODULES = {"numpy": "numpy", "torch": "torch", "tensorflow": "tensorflow", "keras": "keras", "jax": "jax",
                   "xgboost": "xgboost", "lightgbm": "lightgbm", "sklearn": "sklearn", "transformers": "transformers",
                   "onnxruntime": "onnxruntime", "cupy": "cupy", "ray": "ray", "mlflow": "mlflow"}
# adapters that act on the driver only (workers are set up by them, not again)
_DRIVER_ONLY = {"ray", "mlflow"}


def _torch_determinism(actions: _Actions, level: str) -> None:
    import torch

    def cudnn_deterministic():
        torch.backends.cudnn.benchmark = False
        torch.backends.cudnn.deterministic = True

    n = _fixed_threads(level)

    def threads():
        torch.set_num_threads(n)
        torch.set_num_interop_threads(n)  # raises if parallel work already started
        return f"{n} intra-op and inter-op threads"

    if n is not None:
        actions.run("torch.threads", threads)
    if not _level_at_least(level, "deterministic"):
        return
    actions.run("torch.cudnn.deterministic", cudnn_deterministic)

    def tf32_off():
        torch.backends.cuda.matmul.allow_tf32 = False
        torch.backends.cudnn.allow_tf32 = False

    def mkldnn_off():
        torch.backends.mkldnn.enabled = False

    actions.run("torch.tf32_off", tf32_off)
    actions.run("torch.mkldnn_off", mkldnn_off)
    # strict by default: an op without a deterministic CUDA implementation raises, so a run
    # either holds `deterministic` or fails loudly. RF_TORCH_DETERMINISM=warn lets such ops run
    # (one warning each) for models that need them (e.g. AdaptiveAvgPool2d backward): then the
    # level is not guaranteed, and the report says so.
    warn_only = os.environ.get("RF_TORCH_DETERMINISM", "strict") == "warn"

    def deterministic_algorithms():
        torch.use_deterministic_algorithms(True, warn_only=warn_only)
        if warn_only:
            return ("warn_only (RF_TORCH_DETERMINISM=warn): ops without a deterministic implementation "
                    "run nondeterministically, so the level is not guaranteed")
    actions.run("torch.use_deterministic_algorithms", deterministic_algorithms)


_CREDENTIAL_FRAGMENTS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "API_KEY", "APIKEY", "PRIVATE")


def _masked(name: str, value: str | None) -> str | None:
    """Reports end up in runlogs: never write credential-like values."""
    upper = name.upper()
    if value is not None and (any(f in upper for f in _CREDENTIAL_FRAGMENTS) or upper.endswith(("_KEY", "_KEY_ID", "_PAT"))):
        return "<masked>"
    return value


def _state(torch_available: bool) -> dict:
    state = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "env": {k: _masked(k, os.environ.get(k)) for k in WATCHED_ENV},
    }
    versions = {}
    for fw in frameworks():
        mod = sys.modules.get(ADAPTER_MODULES[fw])  # only frameworks already imported: reporting imports nothing
        if mod is not None:
            versions[fw] = getattr(mod, "__version__", None)
    if versions:
        state["frameworks"] = versions
    if _installed("numpy"):
        import numpy as np

        state["numpy"] = np.__version__
    if torch_available:
        import torch

        cuda = torch.cuda.is_available()
        # Device names need a CUDA context; only read them if the app already
        # created one, so reporting never changes when CUDA gets initialized.
        initialized = cuda and torch.cuda.is_initialized()
        state["torch"] = {
            "version": torch.__version__,
            "cuda_available": cuda,
            "cuda_version": torch.version.cuda,
            "cudnn_version": torch.backends.cudnn.version() if torch.backends.cudnn.is_available() else None,
            "devices": [torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())] if initialized else None,
            "deterministic_algorithms": torch.are_deterministic_algorithms_enabled(),
            "cudnn_benchmark": torch.backends.cudnn.benchmark,
            "cudnn_deterministic": torch.backends.cudnn.deterministic,
            "allow_tf32_matmul": torch.backends.cuda.matmul.allow_tf32,
            "allow_tf32_cudnn": torch.backends.cudnn.allow_tf32,
            "mkldnn_enabled": torch.backends.mkldnn.enabled,
            "num_threads": torch.get_num_threads(),
            "num_interop_threads": torch.get_num_interop_threads(),
        }
    return state


def apply_profile(profile: str | None = None, level: str | None = None, seed: int | None = None) -> dict:
    """Apply the node's reproducibility profile in-process and report what happened.

    Arguments override what reproflow baked into the env; normally pass nothing.
    """
    profile = profile or os.environ.get("RF_RUNTIME_PROFILE")
    level = level or os.environ.get("RF_RUNTIME_LEVEL")
    seed_info = resolve_seed() if seed is None else {"binding": "apply_profile(seed=...)", "value": int(seed), "source": "argument"}
    fws = frameworks()
    torch_available = "torch" in fws and _installed("torch")
    actions = _Actions()
    caveats: list[str] = []
    per_framework: dict[str, list[dict]] = {}

    mlflow_store = _mlflow_store() if "mlflow" in fws else None  # every level: it's where outputs go

    if not level:
        caveats.append("no profile set for this node: nothing applied (set `profile` in [tool.reproflow.nodes.<node>])")
    elif canonical_level(level) == "none":
        caveats.append(f"profile '{level}' intentionally leaves seeds and backend settings untouched")
    elif level not in SEEDING_LEVELS:
        caveats.append(f"unknown level {level!r}: nothing applied")
    else:
        seed = seed_info["value"]
        if seed is None:
            caveats.append(f"no seed resolved from {seed_info['binding']}: RNGs were not seeded")
        else:
            actions.run("python.random.seed", lambda: random.seed(seed))
        per_framework = _run_adapters(actions, fws, level, seed)

    for name in EXPECTED_ENV.get(canonical_level(level) or "", []):
        if os.environ.get(name) is None:
            caveats.append(f"{name} is not set; it must come from the app env before Python starts (recompile the flake?)")
    if _level_at_least(level, "deterministic"):
        for fw in fws:
            for name in EXPECTED_FRAMEWORK_ENV.get(fw, []):
                if os.environ.get(name) is None:
                    caveats.append(f"{fw} at '{level}' expects {name} before Python starts; it is not set (recompile the flake?)")

    if _level_at_least(level, "deterministic") and torch_available:
        import torch

        if torch.cuda.is_available():
            msg = f"profile '{level}' on CUDA: bit-exact results still depend on the GPU model, driver, CUDA and cuDNN versions"
            caveats.append(msg)
            warnings.warn(msg, stacklevel=2)

    failed = [a["name"] for a in actions.items if a["status"] == "failed"]
    if failed:
        warnings.warn(f"reproflow runtime: actions failed: {', '.join(failed)}", stacklevel=2)

    report = {
        "addon": {"name": ADDON_NAME, "version": ADDON_VERSION, "file": os.path.abspath(__file__)},
        "profile": profile,
        "level": level,
        "seed": seed_info,
        "frameworks": fws,
        "actions": actions.items,
        "by_framework": {fw: [a["name"] + ": " + a["status"] for a in items] for fw, items in per_framework.items()},
        "caveats": caveats,
        "state": _state(torch_available),
    }
    if mlflow_store:
        report["mlflow_store"] = mlflow_store
    _write_report(report)
    return report


def _write_report(report: dict) -> None:
    """Write the report; later calls in the same process (e.g. train, then
    evaluate) are appended under "later_calls" instead of replacing the first."""
    path = os.environ.get("RF_RUNTIME_REPORT")
    if not path:
        return
    report["pid"] = os.getpid()
    if os.path.exists(path):
        try:
            with open(path) as fh:
                first = json.load(fh)
        except (OSError, ValueError):
            first = None
        if isinstance(first, dict) and first.get("pid") == report["pid"]:
            first.setdefault("later_calls", []).append(report)
            report = first
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as fh:
        json.dump(report, fh, indent=2, sort_keys=True, default=str)


def record_external_profile(level: str, seed: int | None, state: dict | None = None,
                            implementation: str = "project code") -> dict:
    """Report a profile the project applied with its own code. Changes nothing.

    Call it right after your own setup, e.g.

        state = set_global_reproducibility(seed=args.seed, profile=args.profile)
        record_external_profile(args.profile, args.seed, state, "reproducibility.set_global_reproducibility")

    It compares the applied level and seed with the node's declaration (baked
    into the env) and records a caveat if they differ.
    """
    node_level = os.environ.get("RF_RUNTIME_LEVEL")
    binding = resolve_seed()
    caveats: list[str] = []
    if node_level and level != node_level:
        caveats.append(f"the code applied level {level!r}, but the node's profile is {node_level!r}")
    if seed is not None and binding["value"] is not None and int(seed) != binding["value"]:
        caveats.append(f"the code used seed {seed}, but the node's seed binding resolved {binding['value']} ({binding['binding']})")
    for msg in caveats:
        warnings.warn(f"reproflow runtime: {msg}", stacklevel=2)

    report = {
        "addon": {"name": ADDON_NAME, "version": ADDON_VERSION, "file": os.path.abspath(__file__)},
        "mode": "external",
        "profile": os.environ.get("RF_RUNTIME_PROFILE"),
        "level": level,
        "node_level": node_level,
        "seed": {"value": None if seed is None else int(seed), "binding": binding},
        "actions": [{"name": implementation, "status": "external"}],
        "external_state": state,
        "caveats": caveats,
        "state": _state(_installed("torch")),
    }
    _write_report(report)
    return report


def _seed_worker(worker_id: int) -> None:
    import numpy as np
    import torch

    worker_seed = torch.initial_seed() % 2**32
    random.seed(worker_seed)
    np.random.seed(worker_seed)


def dataloader_kwargs(seed: int | None = None) -> dict:
    """Pattern helper: seeded generator + worker seeding for torch DataLoaders.

        DataLoader(dataset, shuffle=True, num_workers=4, **dataloader_kwargs())

    Uses the run's seed (from the seed binding) unless one is given.
    """
    import torch

    if seed is None:
        seed = resolve_seed()["value"] or 0
    generator = torch.Generator()
    generator.manual_seed(int(seed))
    return {"generator": generator, "worker_init_fn": _seed_worker}


def seed(default: int = 0) -> int:
    """The run's seed (from the node's seed binding), for APIs that take one as a
    parameter: random_state=rf.seed() in scikit-learn, seed= in many others."""
    value = resolve_seed()["value"]
    return default if value is None else value


def _level() -> str | None:
    return os.environ.get("RF_RUNTIME_LEVEL")


def xgboost_params(**params) -> dict:
    """XGBoost parameters with the run's seed, and the profile's fixed thread count if it has
    one (thread scheduling changes float sums in histogram building)."""
    out = {"seed": seed()}
    if _fixed_threads(_level()) is not None:
        out["nthread"] = _fixed_threads(_level())
    out.update(params)
    return out


def lightgbm_params(**params) -> dict:
    """LightGBM parameters: seed always; the profile's fixed thread count if any; deterministic,
    row-wise histograms from `deterministic`."""
    out = {"seed": seed()}
    if _fixed_threads(_level()) is not None:
        out["num_threads"] = _fixed_threads(_level())
    if _level_at_least(_level(), "deterministic"):
        out.update(deterministic=True, force_row_wise=True)
    out.update(params)
    return out


def onnxruntime_session_options():
    """onnxruntime.SessionOptions for the node's level: the profile's fixed thread count if any,
    deterministic compute (where the provider offers it) from `deterministic`."""
    import onnxruntime as ort
    options = ort.SessionOptions()
    if _fixed_threads(_level()) is not None:
        options.intra_op_num_threads = _fixed_threads(_level())
        options.inter_op_num_threads = _fixed_threads(_level())
    if _level_at_least(_level(), "deterministic") and hasattr(options, "use_deterministic_compute"):
        options.use_deterministic_compute = True
    return options


def jax_key():
    """jax.random.PRNGKey of the run's seed: JAX has no global RNG to seed."""
    import jax
    return jax.random.PRNGKey(seed())
