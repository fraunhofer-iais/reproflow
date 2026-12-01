"""Template data from a reproflow spec (rendering itself needs rf-render)."""

import re
from pathlib import Path

import pytest

from rfpy.render import spec_template_data, template_data


def _spec(**node_extra):
    node = {"run": "toy.train:main", "summary": "Train", "template": None, "profile": None,
            "seed": {"env": "RF_SEED"}, "options": None, "inputs": ["notes"], "outputs": ["notes"],
            "bindings": {"notes": {"arg": "--db"}}, "env": {"RF_SEED_SOURCE": "env:RF_SEED"},
            "host_requirements": [], **node_extra}
    return {
        "project": {"name": "toy", "version": "0.1.0", "description": ""},
        "environment": {"python": "python312", "nixpkgs": "nixos-25.11", "scaffold": "uv", "wrapper_cwd": "caller",
                        "dependencies": [], "lock": {"manager": "uv", "file": "uv.lock", "sha256": "ab", "packages": {}}},
        "source": {"layout": "roots", "roots": ["src"], "boundary_files": [], "digest": "cd"},
        "artifacts": {"notes": {"kind": "file", "format": None, "fingerprint": "probe",
                                "probe": {"run": "toy.probes:notes", "app": "probe-notes"}}},
        "nodes": {"train": node},
        "default_node": "train",
        "container": {"image": "toy:0.1.0-0123456789ab"},
        "spec_digest": "ef" * 32,
    }


def test_apps_nodes_first_then_probes():
    data = template_data(_spec())
    assert [a["__RF_APP_NAME"] for a in data["__RF_APPS_INSTALL"]] == ["train", "probe-notes"]
    assert data["__RF_DEFAULT_APP"] == "train"
    assert data["__RF_PROJECT_DESCRIPTION"] == "Reproflow project"  # the default for an empty description
    assert data["__RFPY_SOURCE_INCLUDE"] == ["src", "pyproject.toml", "uv.lock"]


@pytest.mark.parametrize("form", ["current", "legacy"])
def test_spec_sections(form):
    from rfpy import gpu
    cuda = {"cuda": "12.1", "min_version": "525.60.13", "recommended_version": "530.30.02"}
    spec = (_spec(host_requirements=[gpu.driver_requirement(cuda)]) if form == "current"
            else _spec(host_requirements=["nvidia-driver"], nvidia_driver=cuda))  # specs of rf-py 0.0.3
    data = spec_template_data(spec, template_data(spec))
    apps = {a["__RF_APP_NAME"]: a for a in data["__RF_APPS_INSTALL"]}
    train, probe = apps["train"], apps["probe-notes"]
    assert train["__RF_APP_ENV"] == "RF_SEED_SOURCE=env:RF_SEED"
    assert "RF_SEED" in train["__RF_APP_PASSTHROUGH"]
    assert train["__RF_APP_CALLER_CWD"] is True
    assert "host NVIDIA driver bridge" in train["__RF_APP_PRE_MODE"]
    assert "CUDA 12.1 needs a host NVIDIA driver >= 525.60.13" in train["__RF_APP_PRE_MODE"]
    assert "the node's cache" in train["__RF_APP_PRE_MODE"]
    assert train["__RFPY_MODULE_FILENAME"] == "_rf_train.py" and not train["__RFPY_PROBE"]
    assert probe["__RFPY_PROBE"] and "driver" not in probe["__RF_APP_PRE_MODE"]
    assert data["__RF_ARTIFACTS_LET"] == ""
    assert data["__RF_IMAGE_TAG"] == "0.1.0-0123456789ab"
    assert '"dev.reproflow.spec-digest" = "' + "ef" * 32 + '";' in data["__RF_IMAGE_LABELS"]


def test_driver_requirement_is_self_describing():
    """The core checks the driver from what the spec says (it names no vendor or library)."""
    from rfpy import gpu
    req = gpu.driver_requirement({"cuda": "12.6", "min_version": "525.60.13", "recommended_version": "560.28.03"})
    assert req["library"] == "libcuda.so.1" and req["device"] == "gpu" and req["needed_by"] == "CUDA 12.6"
    assert req["version_sources"] and set(req["hints"]) == {"missing", "too_old", "below_recommended"}
    line = "NVRM version: NVIDIA UNIX Open Kernel Module for x86_64  570.86.15  Release Build  (dvs-builder@U16)\n"
    assert re.search(req["version_sources"][0]["pattern"], line).group(1) == "570.86.15"
    assert gpu.driver_requirement(None) == {k: req[k] for k in ("name", "library", "device", "version_sources")}


def test_addons_copy_the_sdk_modules():
    """`rfpy addon add` copies rf-py-sdk's own modules (one source, no second copy in rf-py)."""
    import reproflow
    from rfpy import common
    for name, addon in common.BUILTIN_ADDONS.items():
        assert common.addon_source(name) == Path(reproflow.__file__).parent / addon["module"]
        assert common.builtin_addon_version(name) >= 1


def test_remote_artifact_env_in_both_modes():
    """The wrapper lines that hand a node its pinned files: Nix store and verified cache (store = false)."""
    from rfpy import snippets as sr
    for store in (True, False):
        spec = _spec()
        spec["artifacts"]["card"] = {"kind": "file", "format": None, "fingerprint": "source", "source": {
            "type": "url", "url": "https://example.com/card.md", "store": store, "env": "CARD_FILE",
            "ref": "url:card.md@sha256:00", "digest": "sha256:00",
            "files": [{"path": "card.md", "size": 3, "sha256": "ab" * 32, "url": "https://example.com/card.md"}]}}
        spec["nodes"]["train"]["inputs"] = ["card"]
        text = sr.artifact_env_snippet(spec, "train")
        assert "join(" not in text and "{" not in text.replace("${", "").replace("\\''${", ""), text
        if store:
            assert 'CARD_FILE=${reproflowArtifacts.snap."card"}/card.md' in text
        else:
            assert "CARD_FILE=\\$rf_art_view/snap/card/card.md" in text
        nix = sr.artifacts_nix(spec, "  ")
        assert "https://example.com/card.md" in nix and ("pkgs.linkFarm" in nix) == store


def test_sdk_dependency_edits_pyproject():
    """`rfpy addon add reproflow`: rf-py-sdk in [project].dependencies, from the explicit local index."""
    import tomllib
    from rfpy.addons import _add_dependency, _add_uv_source
    for deps in ('dependencies = []', 'dependencies = ["numpy>=1.26"]',
                 'dependencies = [\n    "numpy",\n    "torch==2.3.1"\n]', 'dependencies = [\n    "numpy",\n]', ''):
        text = f'[project]\nname = "p"\n{deps}\n\n[tool.uv.sources]\ntorch = {{ index = "cu121" }}\n'
        new = _add_uv_source(_add_dependency(text, "rf-py-sdk"), "rf-py-sdk", "reproflow", "http://127.0.0.1:8025/")
        data = tomllib.loads(new)
        assert data["project"]["dependencies"][-1] == "rf-py-sdk", new
        assert data["tool"]["uv"]["sources"] == {"rf-py-sdk": {"index": "reproflow"}, "torch": {"index": "cu121"}}
        assert data["tool"]["uv"]["index"] == [{"name": "reproflow", "url": "http://127.0.0.1:8025/", "explicit": True}]
        again = _add_uv_source(new, "rf-py-sdk", "reproflow", "http://127.0.0.1:8025/")
        assert again == new  # idempotent


def test_check_finds_a_decorator_copied_onto_the_wrong_function(tmp_path: Path):
    """The evaluate decorator pasted onto train: model is bound but declared nowhere, and both nodes look alike."""
    from rfpy.check import check
    from rfpy.project import Project
    pkg = tmp_path / "src" / "toy"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    evaluate = ('import argparse\nimport reproflow as rf\n\n'
                '@rf.node(profile="solid", inputs={"model": rf.arg("--model")})\n'
                'def main():\n    p = argparse.ArgumentParser()\n    p.add_argument("--model")\n    p.parse_args()\n')
    (pkg / "train.py").write_text(evaluate)
    (pkg / "evaluate.py").write_text(evaluate)
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "toy"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n'
                                             'dependencies = ["rf-py-sdk"]\n\n[tool.reproflow]\n')
    (tmp_path / "uv.lock").write_text('version = 1\nrequires-python = ">=3.11"\n\n[[package]]\nname = "rf-py-sdk"\n'
                                      'version = "0.1.0"\nsource = { registry = "http://127.0.0.1:8025/" }\n')
    findings = [(f["level"], f["where"], f["msg"]) for f in check(Project(tmp_path))]
    model = [f for f in findings if f[1] == "artifacts.model"]
    assert model and model[0][0] == "ERROR" and "declared nowhere" in model[0][2] and "format=" in model[0][2], findings
    assert any(lvl == "WARN" and "same arguments as node" in msg for lvl, _, msg in findings), findings


def test_check_hints_parameter_seeded_frameworks(tmp_path: Path):
    """xgboost's seed is a parameter: without rf.xgboost_params (or rf.seed()) check says so."""
    from rfpy.check import check
    from rfpy.project import Project
    pkg = tmp_path / "src" / "toy"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "toy"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n'
                                             'dependencies = ["rf-py-sdk", "xgboost-cpu"]\n\n[tool.reproflow]\n')
    (tmp_path / "uv.lock").write_text('version = 1\nrequires-python = ">=3.11"\n\n'
                                      '[[package]]\nname = "rf-py-sdk"\nversion = "0.2.0"\nsource = { registry = "http://127.0.0.1:8025/" }\n\n'
                                      '[[package]]\nname = "xgboost-cpu"\nversion = "3.0.0"\nsource = { registry = "https://pypi.org/simple" }\n')

    def hints(body):
        (pkg / "train.py").write_text('import reproflow as rf\nimport xgboost as xgb\n\n'
                                      '@rf.node(profile="exact", seed=rf.arg("--seed"))\n'
                                      f'def main():\n    {body}\n')
        return [f["msg"] for f in check(Project(tmp_path)) if f["where"] == "nodes.train" and "xgboost takes" in f["msg"]]

    assert hints("xgb.train({}, None)") and "rf.xgboost_params" in hints("xgb.train({}, None)")[0]
    assert not hints("xgb.train(rf.xgboost_params(max_depth=3), None)")
    assert not hints("xgb.train({'seed': rf.seed()}, None)")


def test_dataloader_rule_distinguishes_worker_processes(tmp_path: Path):
    """Single-process loaders follow the seeded global RNG; workers need worker_init_fn/generator."""
    from rfpy.source import _unseeded_dataloaders
    f = tmp_path / "m.py"
    f.write_text("from torch.utils.data import DataLoader\n"
                 "a = DataLoader(d, shuffle=True)\n"
                 "b = DataLoader(d, shuffle=True, num_workers=0)\n"
                 "c = DataLoader(d, shuffle=True, num_workers=4)\n"
                 "e = DataLoader(d, num_workers=n)\n"
                 "g = DataLoader(d, num_workers=4, **rf.dataloader_kwargs())\n"
                 "h = DataLoader(d, num_workers=4, generator=g, worker_init_fn=w)\n")
    assert _unseeded_dataloaders(f) == [(2, False), (3, False), (4, True), (5, True)]


def test_hub_rule_ignores_a_projects_own_from_pretrained(tmp_path: Path):
    """nanoGPT: GPT.from_pretrained(init_from) is the project's own class, not a Hub download."""
    from rfpy.check import hub_downloads
    f = tmp_path / "train.py"
    f.write_text("from model import GPT\nfrom transformers import AutoModel\nimport transformers as tf\n"
                 "init_from = 'scratch'\nGPT.from_pretrained(init_from)\n"
                 "AutoModel.from_pretrained('bert-base-uncased')\ntf.AutoTokenizer.from_pretrained('gpt2')\n")
    assert [(line, repo) for line, _, _, repo in hub_downloads(f)] == [(6, "bert-base-uncased"), (7, "gpt2")]


def test_script_node_with_launcher_profile(tmp_path: Path):
    """A script-only repository: run = "train.py" (flat layout), apply_profile = "launcher"."""
    from rfpy.check import check
    from rfpy.project import Project
    (tmp_path / "train.py").write_text("import torch\nprint('training')\n")
    base = ('[project]\nname = "scripts"\nversion = "0.1.0"\nrequires-python = ">=3.11"\ndependencies = []\n\n'
            '[tool.reproflow.source]\ninclude = ["train.py"]\n\n'
            '[tool.reproflow.nodes.train]\nrun = "train.py"\nprofile = "exact"\n')
    (tmp_path / "uv.lock").write_text('version = 1\nrequires-python = ">=3.11"\n')
    (tmp_path / "pyproject.toml").write_text(base)
    msgs = {(f["level"], f["msg"]) for f in check(Project(tmp_path)) if f["where"] == "nodes.train"}
    assert ("OK", "run target: script train.py (run like `python train.py`)") in msgs, msgs

    (tmp_path / "pyproject.toml").write_text(base + 'apply_profile = "launcher"\n')
    errors = [f["msg"] for f in check(Project(tmp_path)) if f["where"] == "nodes.train" and f["level"] == "ERROR"]
    assert any("needs rf-py-sdk in the lock" for m in errors), errors

    (tmp_path / "pyproject.toml").write_text(base.replace('run = "train.py"', 'run = "missing.py"'))
    errors = [f["msg"] for f in check(Project(tmp_path)) if f["where"] == "nodes.train" and f["level"] == "ERROR"]
    assert any("script 'missing.py' not found" in m for m in errors), errors


def test_script_and_launcher_template_data():
    from rfpy.render import template_data
    spec = {"environment": {"lock": {"file": "uv.lock", "manager": "uv"}, "nixpkgs": "nixos-25.11", "python": "python312",
                            "scaffold": "uv"},
            "source": {"roots": ["train.py"], "layout": "include", "boundary_files": []},
            "project": {"name": "scripts"}, "artifacts": {},
            "nodes": {"train": {"run": "train.py", "profile_applied_by": "launcher"}, "eval": {"run": "pkg.eval:main"}}}
    apps = {a["__RF_APP_NAME"]: a for a in template_data(spec)["__RF_APPS_INSTALL"]}
    assert apps["train"]["__RFPY_SCRIPT"] == "train.py" and apps["train"]["__RFPY_LAUNCHER_PROFILE"] is True
    assert apps["eval"]["__RFPY_SCRIPT"] == "" and apps["eval"]["__RFPY_LAUNCHER_PROFILE"] is False
    assert apps["eval"]["__RFPY_MODULE_NAME"] == "pkg.eval" and apps["eval"]["__RFPY_FUNC_NAME"] == "main"


def _fw_project(tmp_path: Path, packages: dict[str, str], layout="src"):
    pkg = tmp_path / ("src/toy" if layout == "src" else "toy")
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    deps = ", ".join(f'"{p}"' for p in ["rf-py-sdk", *packages])
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "toy"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n'
                                             f'dependencies = [{deps}]\n\n[tool.reproflow]\n'
                                             + ("" if layout == "src" else '\n[tool.reproflow.source]\ninclude = ["toy"]\n'))
    lock = 'version = 1\nrequires-python = ">=3.11"\n\n[[package]]\nname = "rf-py-sdk"\nversion = "0.3.0"\nsource = { registry = "http://127.0.0.1:8025/" }\n'
    for name, version in packages.items():
        lock += f'\n[[package]]\nname = "{name}"\nversion = "{version}"\nsource = {{ registry = "https://pypi.org/simple" }}\n'
    (tmp_path / "uv.lock").write_text(lock)
    return pkg


def _node_msgs(tmp_path: Path, pkg: Path, decorator: str, body: str, imports: str):
    from rfpy.check import check
    from rfpy.project import Project
    (pkg / "train.py").write_text(f"import reproflow as rf\n{imports}\n\n@rf.node({decorator})\ndef main():\n    {body}\n")
    return [(f["level"], f["msg"]) for f in check(Project(tmp_path)) if f["where"] == "nodes.train"]


def test_check_mlflow_store_must_be_declared(tmp_path: Path):
    pkg = _fw_project(tmp_path, {"mlflow": "3.18.0"})
    warn = lambda msgs: [m for lvl, m in msgs if lvl == "WARN" and "RF_MLFLOW_DIR" in m]
    assert warn(_node_msgs(tmp_path, pkg, 'profile="exact"', "mlflow.log_metric('a', 1)", "import mlflow"))
    declared = 'profile="exact", outputs={"mlflow": rf.env("RF_MLFLOW_DIR", kind="directory")}'
    assert not warn(_node_msgs(tmp_path, pkg, declared, "mlflow.log_metric('a', 1)", "import mlflow"))
    # in the lock only (a dependency of something else): nothing to say
    assert not warn(_node_msgs(tmp_path, pkg, 'profile="exact"', "pass", "import os"))


def test_check_ray_hints(tmp_path: Path):
    pkg = _fw_project(tmp_path, {"ray": "2.60.0"}, layout="flat")
    msgs = _node_msgs(tmp_path, pkg, 'profile="exact", seed=rf.arg("--seed")',
                      "ds.random_shuffle(); ds.random_shuffle(seed=rf.seed()); ds.train_test_split(0.2, shuffle=True)",
                      "import ray")
    assert any(lvl == "WARN" and "wrapper_cwd" in m and "./toy" in m for lvl, m in msgs)
    unseeded = [m for _, m in msgs if "without seed=" in m]
    assert len(unseeded) == 2 and any("random_shuffle" in m for m in unseeded) and any("train_test_split" in m for m in unseeded)


def test_check_ray_cwd_hint_only_for_flat_layouts(tmp_path: Path):
    pkg = _fw_project(tmp_path, {"ray": "2.60.0"})
    msgs = _node_msgs(tmp_path, pkg, 'profile="exact"', "pass", "import ray")
    assert not any("wrapper_cwd" in m for _, m in msgs)


def test_writes_next_to_code_are_found(tmp_path: Path):
    from rfpy.source import _writes_next_to_code
    f = tmp_path / "config.py"
    f.write_text("import os\nfrom pathlib import Path\nROOT = Path(__file__).parent.parent.absolute()\n"
                 "LOGS = Path(ROOT, 'logs')\nLOGS.mkdir(parents=True, exist_ok=True)\n"
                 "os.makedirs(os.path.join(os.path.dirname(__file__), 'efs'), exist_ok=True)\n"
                 "OUT = Path('/data/out')\nOUT.mkdir()\n"
                 "def later():\n    LOGS.mkdir()\n")
    found = _writes_next_to_code(f)
    assert [line for line, _ in found] == [5, 6]  # module level only; /data/out is no code path


def test_gpu_arch_limits():
    from rfpy import gpu
    locked = {"nvidia-cudnn-cu12": "9.28.0.1", "xgboost": "3.2.0", "torch": "2.10.0", "nvidia-cublas-cu13": "13.0.1"}
    hits = {name for name, *_ in gpu.lock_conflicts(locked, 7.0)}
    assert hits == {"nvidia-cudnn-cu12", "nvidia-cublas-cu13"}
    assert not gpu.lock_conflicts(locked, 8.0)
    assert not gpu.lock_conflicts({"nvidia-cudnn-cu12": "9.10.2.21"}, 7.0)


def test_init_converts_requirements_plan(tmp_path: Path, monkeypatch):
    from rfpy import gpu, onboard
    (tmp_path / "requirements.txt").write_text("torch==2.0.0+cu118\nxgboost\n-e .\n.\n")
    monkeypatch.setattr(gpu, "host_gpus", lambda: [{"index": "0", "name": "Tesla V100", "cc": 7.0}])
    p = onboard.plan(tmp_path, None)
    assert p["requirements"] == ["torch==2.0.0", "xgboost"]
    assert p["torch_index"][0] == "pytorch-cu118" and p["torch_packages"] == ["torch"]  # the line it names
    assert p["constraints"] == ["xgboost<3.3"]  # cuDNN only once a lock needs it
    (tmp_path / "requirements.txt").write_text("torch\nxgboost\n")
    p = onboard.plan(tmp_path, None)
    assert p["torch_index"] is None and p["constraints"] == ["xgboost<3.3"]  # none named: the lock decides
    # a lock with CUDA 13 libraries: CUDA 12.6 index and the cuDNN limit
    assert onboard.review_lock(p, {"torch": "2.12.0", "nvidia-cublas-cu13": "13.1", "nvidia-cudnn-cu12": "9.12"})
    assert p["torch_index"][0] == "pytorch-cu126" and "nvidia-cudnn-cu12<9.11" in p["constraints"]
    # torch 2.0 locked without CUDA libraries (aarch64 metadata): its CUDA 11.8 index
    p2 = onboard.plan(tmp_path, None)
    assert "without CUDA" in onboard.review_lock(p2, {"torch": "2.0.0", "nvidia-ml-py": "12.5"})
    assert p2["torch_index"][0] == "pytorch-cu118"
    assert onboard.review_lock(p2, {"torch": "2.0.0+cu118", "numpy": "1.24"}) is None
    text = onboard._pyproject(p, None, "3.11")
    assert 'requires-python = ">=3.11,<3.12"' in text and 'torch = { index = "pytorch-cu126" }' in text
    monkeypatch.setattr(gpu, "host_gpus", lambda: [{"index": "0", "name": "A100", "cc": 8.0}])
    p = onboard.plan(tmp_path, None)
    assert p["torch_index"] is None and p["constraints"] == []
