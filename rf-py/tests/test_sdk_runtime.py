"""rf-py-sdk's runtime: what apply_profile() does per framework and level (frameworks that
aren't installed in the test environment are covered by reprobench's profile probes)."""
import os
import random
import sys

import pytest

from reproflow import runtime


def _profile_env(monkeypatch, level, frameworks, seed="5"):
    monkeypatch.setenv("RF_RUNTIME_LEVEL", level)
    monkeypatch.setenv("RF_RUNTIME_PROFILE", f"reproflow/{level}")
    monkeypatch.setenv("RF_RUNTIME_FRAMEWORKS", frameworks)
    monkeypatch.setenv("RF_SEED_SOURCE", "env:RF_SEED")
    monkeypatch.setenv("RF_SEED", seed)
    monkeypatch.setattr(runtime, "_write_report", lambda report: None)


def test_frameworks_come_from_the_baked_list_in_adapter_order(monkeypatch):
    monkeypatch.setenv("RF_RUNTIME_FRAMEWORKS", "torch,numpy,unknownfw")
    assert runtime.frameworks() == ["numpy", "torch"]
    monkeypatch.setenv("RF_RUNTIME_FRAMEWORKS", "none")
    assert runtime.frameworks() == []


def test_original_leaves_everything_alone(monkeypatch):
    _profile_env(monkeypatch, "original", "none")
    random.seed(123)
    expected = random.random()
    random.seed(123)
    report = runtime.apply_profile()
    assert random.random() == expected
    assert any("intentionally leaves" in c for c in report["caveats"])


def test_exact_seeds_python_random_from_the_binding(monkeypatch):
    _profile_env(monkeypatch, "exact", "none", seed="5")
    runtime.apply_profile()
    a = random.random()
    runtime.apply_profile()
    assert random.random() == a
    assert runtime.seed() == 5


def test_helpers_follow_the_level(monkeypatch):
    _profile_env(monkeypatch, "exact", "xgboost,lightgbm")
    assert runtime.xgboost_params(max_depth=3) == {"seed": 5, "max_depth": 3}
    monkeypatch.setenv("RF_RUNTIME_LEVEL", "strong")
    assert runtime.xgboost_params()["nthread"] == 1
    lgb = runtime.lightgbm_params(seed=9)
    assert lgb["seed"] == 9 and lgb["num_threads"] == 1 and lgb["deterministic"] and lgb["force_row_wise"]


@pytest.fixture
def fake_affinity(monkeypatch):
    state = {"cpus": {3, 4, 5, 6}}
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: set(state["cpus"]), raising=False)
    monkeypatch.setattr(os, "sched_setaffinity", lambda pid, cpus: state.update(cpus=set(cpus)), raising=False)
    monkeypatch.setattr(runtime, "_jax_gpu_configured", lambda: False)
    monkeypatch.setattr(runtime, "_jax_backend_started", lambda: False)
    return state


def test_jax_serial_pins_one_cpu_before_xla_starts(fake_affinity, monkeypatch):
    monkeypatch.setenv("RF_RUNTIME_THREADS", "1")  # what rf-py bakes at serial
    actions = runtime._Actions()
    runtime._jax(actions, "serial", 5)
    pin = next(a for a in actions.items if a["name"] == "jax.pin_cpus")
    assert pin["status"] == "applied" and "pinned to 1 of 4 CPUs" in pin["detail"]
    assert fake_affinity["cpus"] == {3}


def test_jax_fixed_thread_count_at_seeded(fake_affinity, monkeypatch):
    monkeypatch.setenv("RF_RUNTIME_THREADS", "2")
    actions = runtime._Actions()
    runtime._jax(actions, "seeded", 5)
    assert fake_affinity["cpus"] == {3, 4}
    monkeypatch.setenv("RF_RUNTIME_THREADS", "8")  # more than the host has: no pinning, a note
    fake_affinity["cpus"] = {3, 4, 5, 6}
    actions = runtime._Actions()
    runtime._jax(actions, "seeded", 5)
    pin = next(a for a in actions.items if a["name"] == "jax.pin_cpus")
    assert pin["status"] == "skipped" and "only 4 schedulable CPUs" in pin["detail"]


def test_host_threads_are_not_pinned(fake_affinity, monkeypatch):
    monkeypatch.setenv("RF_RUNTIME_THREADS", "host")
    monkeypatch.setenv("OMP_NUM_THREADS", "4")  # set by someone else: RF_RUNTIME_THREADS decides
    actions = runtime._Actions()
    runtime._jax(actions, "deterministic", 5)
    assert not any(a["name"] == "jax.pin_cpus" for a in actions.items)
    assert fake_affinity["cpus"] == {3, 4, 5, 6}


def test_nodes_compiled_before_runtime_threads_use_omp(monkeypatch):
    monkeypatch.delenv("RF_RUNTIME_THREADS", raising=False)
    monkeypatch.setenv("OMP_NUM_THREADS", "1")
    assert runtime._fixed_threads("strong") == 1 and runtime._fixed_threads("original") is None


def test_jax_seeded_without_fixed_threads_does_not_pin(fake_affinity, monkeypatch):
    monkeypatch.delenv("RF_RUNTIME_THREADS", raising=False)
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    actions = runtime._Actions()
    runtime._jax(actions, "seeded", 5)
    assert not any(a["name"] == "jax.pin_cpus" for a in actions.items)
    assert fake_affinity["cpus"] == {3, 4, 5, 6}


def test_jax_pinning_reports_when_too_late_or_on_gpu(fake_affinity, monkeypatch):
    monkeypatch.setattr(runtime, "_jax_backend_started", lambda: True)
    actions = runtime._Actions()
    runtime._jax_pin_cpus(actions, 1)
    assert actions.items[-1]["status"] == "failed" and "before the first JAX operation" in actions.items[-1]["detail"]
    monkeypatch.setattr(runtime, "_jax_gpu_configured", lambda: True)
    runtime._jax_pin_cpus(actions, 1)
    assert actions.items[-1]["status"] == "skipped"
    assert fake_affinity["cpus"] == {3, 4, 5, 6}


def test_jax_gpu_detection_respects_cpu_only_settings(monkeypatch):
    monkeypatch.setenv("JAX_PLATFORMS", "cpu")
    assert runtime._jax_gpu_configured() is False
    monkeypatch.delenv("JAX_PLATFORMS")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    assert runtime._jax_gpu_configured() is False


def test_ray_adapter_installs_the_worker_hook_and_hands_over_the_seed(monkeypatch):
    pytest.importorskip("ray")
    _profile_env(monkeypatch, "exact", "ray", seed="11")
    monkeypatch.delenv("RAY_RUNTIME_ENV_HOOK", raising=False)
    monkeypatch.delenv("RF_WORKER_SEED", raising=False)
    runtime.apply_profile()
    assert os.environ["RAY_RUNTIME_ENV_HOOK"] == "reproflow.runtime.ray_runtime_env_hook"
    assert os.environ["RF_WORKER_SEED"] == "11"
    env = runtime.ray_runtime_env_hook({"env_vars": {"A": "1"}})
    assert env["worker_process_setup_hook"] == "reproflow.runtime.ray_worker_setup" and env["env_vars"] == {"A": "1"}


def test_ray_hook_keeps_the_projects_setup_hook(monkeypatch):
    calls = []
    monkeypatch.setattr(runtime, "ray_worker_setup", lambda: calls.append("rf"))
    env = runtime.ray_runtime_env_hook({"worker_process_setup_hook": lambda: calls.append("own")})
    env["worker_process_setup_hook"]()
    assert calls == ["rf", "own"]


def test_ray_worker_setup_seeds_from_the_handed_over_seed(monkeypatch):
    monkeypatch.setenv("RF_RUNTIME_LEVEL", "exact")
    monkeypatch.setenv("RF_RUNTIME_FRAMEWORKS", "none")
    monkeypatch.setenv("RF_WORKER_SEED", "4")
    monkeypatch.setattr(sys, "argv", ["default_worker.py"])  # a worker's argv has no --seed
    runtime.ray_worker_setup()
    a = random.random()
    random.seed(4)
    assert random.random() == a


def test_mlflow_store_dir_routes_database_and_artifacts(monkeypatch, tmp_path):
    pytest.importorskip("mlflow")
    _profile_env(monkeypatch, "original", "mlflow")
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    monkeypatch.setenv("RF_MLFLOW_DIR", str(tmp_path / "store"))
    report = runtime.apply_profile()
    assert report["mlflow_store"]["status"] == "applied"
    assert os.environ["MLFLOW_TRACKING_URI"] == f"sqlite:///{tmp_path}/store/mlflow.db"
    assert (tmp_path / "store" / "mlflow.db").exists()
