"""Profiles: one level over the frameworks of a node's environment."""
import pytest

from rfpy import profiles


def test_frameworks_from_lock_packages():
    assert profiles.frameworks_in_lock(["numpy", "torch", "xgboost-cpu", "tf-keras", "requests"]) == \
        ["numpy", "tensorflow", "torch", "xgboost"]


def test_levels_are_cumulative():
    env = {lvl: profiles.env_for(["numpy", "torch"], lvl)[0] for lvl in profiles.LEVELS}
    assert env["none"] == {} and env["seeded"] == {"PYTHONHASHSEED": "0"}
    assert env["deterministic"]["CUBLAS_WORKSPACE_CONFIG"] == ":4096:8" and "OMP_NUM_THREADS" not in env["deterministic"]
    assert env["serial"]["OMP_NUM_THREADS"] == "1"
    for weak, strong in zip(profiles.LEVELS, profiles.LEVELS[1:]):
        assert set(env[weak]) <= set(env[strong])


def test_thread_setting_is_independent_of_the_level():
    assert profiles.env_for(["numpy"], "seeded", threads=32)[0]["OPENBLAS_NUM_THREADS"] == "32"
    det = profiles.env_for(["numpy", "torch"], "deterministic", threads=8)[0]
    assert det["OMP_NUM_THREADS"] == "8" and det["MKL_DYNAMIC"] == "FALSE" and det["CUBLAS_WORKSPACE_CONFIG"] == ":4096:8"
    assert profiles.env_for(["numpy"], "serial", threads=32)[0]["OPENBLAS_NUM_THREADS"] == "1"
    assert profiles.env_for(["numpy"], "none", threads=8)[0] == {}  # the code as it is
    assert profiles.env_for(["mlflow"], "seeded", threads=8)[0] == {"PYTHONHASHSEED": "0"}  # no BLAS framework
    assert profiles.resolve(["numpy"], "seeded")["threads"] == "host"
    assert profiles.resolve(["numpy"], "serial", threads=8)["threads"] == 1
    assert profiles.resolve(["numpy"], "seeded", threads=8)["env"]["RF_RUNTIME_THREADS"] == "8"
    with pytest.raises(ValueError):
        profiles.normalize_threads("all")


def test_old_level_names_are_aliases():
    assert profiles.resolve(["numpy"], "strong")["level"] == "serial"
    assert profiles.resolve(["numpy"], "exact")["level"] == "seeded"
    assert profiles.canonical_level("original") == "none" and profiles.canonical_level("solid") == "serial"


def test_llama_cpp_slots_per_level():
    assert profiles.env_for(["llama-cpp"], "deterministic")[0]["LLAMA_ARG_N_PARALLEL"] == "4"
    assert profiles.env_for(["llama-cpp"], "serial")[0]["LLAMA_ARG_N_PARALLEL"] == "1"
    assert "LLAMA_ARG_CACHE_PROMPT" not in profiles.env_for(["llama-cpp"], "seeded")[0]


def test_composition_over_several_frameworks():
    env, origin = profiles.env_for(["numpy", "tensorflow", "torch", "jax"], "strong")
    assert env["TF_DETERMINISTIC_OPS"] == "1" and env["XLA_FLAGS"] == "--xla_gpu_deterministic_ops=true"
    assert env["CUBLAS_WORKSPACE_CONFIG"] == ":4096:8"
    assert origin["TF_DETERMINISTIC_OPS"] == "tensorflow" and origin["PYTHONHASHSEED"] == "python"


def test_same_value_from_two_frameworks_is_no_conflict():
    env, _ = profiles.env_for(["torch", "cupy"], "strong")
    assert env["CUBLAS_WORKSPACE_CONFIG"] == ":4096:8"


def test_conflicting_values_are_reported(monkeypatch):
    monkeypatch.setitem(profiles._ENV, ("cupy", "deterministic"), {"CUBLAS_WORKSPACE_CONFIG": ":16:8"})
    with pytest.raises(profiles.ProfileConflict, match="CUBLAS_WORKSPACE_CONFIG"):
        profiles.env_for(["torch", "cupy"], "strong")


def test_thread_counts_take_the_smallest(monkeypatch):
    monkeypatch.setitem(profiles._ENV, ("onnxruntime", "serial"), {"OMP_NUM_THREADS": "4"})
    env, _ = profiles.env_for(["numpy", "onnxruntime"], "serial")
    assert env["OMP_NUM_THREADS"] == "1"


def test_resolve_names_the_level_and_bakes_the_frameworks():
    p = profiles.resolve(["sklearn", "xgboost"], "deterministic")
    assert p["name"] == "reproflow/deterministic" and p["frameworks"] == ["sklearn", "xgboost"]
    assert p["env"]["RF_RUNTIME_FRAMEWORKS"] == "sklearn,xgboost" and p["env"]["RF_RUNTIME_LEVEL"] == "deterministic"
    assert profiles.resolve([], "seeded")["env"]["RF_RUNTIME_FRAMEWORKS"] == "none"
    assert profiles.resolve(["torch"], None) is None


def test_ray_and_mlflow_are_frameworks():
    assert profiles.frameworks_in_lock(["ray", "mlflow-skinny", "mlflow"]) == ["mlflow", "ray"]
    env, _ = profiles.env_for(["ray", "mlflow"], "serial")
    assert env["OMP_NUM_THREADS"] == "1"  # Ray workers inherit the env part
    assert profiles.env_for(["mlflow"], "strong")[0] == {"PYTHONHASHSEED": "0"}  # nothing of its own


def test_container_shm_only_for_frameworks_that_need_it():
    assert profiles.container_shm(["numpy", "sklearn"]) is None
    assert profiles.container_shm(["numpy", "torch"]) == "1g"
