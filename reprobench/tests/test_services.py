import os
import stat
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from reprobench.main import build_case_command  # noqa: E402
from reprobench.services import ServicePool, service_flags, summarize_services  # noqa: E402
from reprobench.spec import SpecError, expand_cases  # noqa: E402


def _spec(services, factors=None):
    return {
        "kind": "reprobench_spec", "name": "t",
        "reference": {
            "subject": {"flake": "../subjects/x", "app": "answer"},
            "executor": {"kind": "reproflow", "subject": {"flake": "../../reproflow", "app": "reproflow"}},
            "invocation": {"args": ["--output-dir", "/tmp/x"], "services": services},
        },
        "factors": factors or [],
    }


def test_service_factor_varies_one_service_per_case():
    cases = expand_cases(_spec({"llm": {"app": "llm", "env": {"CUDA_VISIBLE_DEVICES": ""}}}, [
        {"name": "level", "kind": "service", "target": "llm.app", "values": ["llm_original", "llm"]},
        {"name": "gpu", "kind": "service", "target": "llm.env.CUDA_VISIBLE_DEVICES", "values": ["", "1"]},
    ]))
    assert [(c["invocation"]["services"]["llm"]["app"], c["invocation"]["services"]["llm"]["env"]["CUDA_VISIBLE_DEVICES"])
            for c in cases] == [("llm_original", ""), ("llm_original", "1"), ("llm", ""), ("llm", "1")]
    remote = expand_cases(_spec({"llm": {"app": "llm"}}, [
        {"name": "where", "kind": "service", "target": "llm.url", "values": ["https://llm.example.org"]}]))
    assert remote[0]["invocation"]["services"]["llm"] == {"args": [], "env": {}, "url": "https://llm.example.org"}


def test_service_spec_errors():
    with pytest.raises(SpecError, match="needs 'app'"):
        expand_cases(_spec({"llm": {}}))
    with pytest.raises(SpecError, match="unknown keys"):
        expand_cases(_spec({"llm": {"app": "llm", "port": 1}}))
    with pytest.raises(SpecError, match="target must be"):
        expand_cases(_spec({"llm": {"app": "llm"}}, [{"name": "x", "kind": "service", "target": "other.app", "values": ["a"]}]))


def test_case_command_connects_services():
    case = expand_cases(_spec({"llm": {"app": "llm"}}))[0]
    case["service_endpoints"] = {"llm": {"url": "http://127.0.0.1:4000"}}
    cmd = build_case_command(case, spec_path=ROOT / "examples" / "x.json")
    i = cmd.index("--service")
    assert cmd[i + 1] == "llm=http://127.0.0.1:4000" and len(cmd) - 1 - cmd[::-1].index("--") > i
    assert service_flags({}) == []


def test_pool_starts_once_and_stops(tmp_path: Path):
    """A fake `nix` that prints reproflow serve's ready line, then waits for SIGINT."""
    fake = tmp_path / "nix"
    fake.write_text("#!/bin/sh\necho '[reproflow] Service ready after 0.1s: http://127.0.0.1:4555 (stop with Ctrl-C)' >&2\n"
                    "trap 'echo \"[reproflow] Run log written to /tmp/svc.runlog.json\" >&2; exit 0' INT\n"
                    "while true; do sleep 0.1; done\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    old = os.environ["PATH"]
    os.environ["PATH"] = f"{tmp_path}:{old}"
    try:
        pool = ServicePool(lambda ref: ref, start_timeout_s=10)
        executor = {"kind": "reproflow", "subject": {"flake": "/r", "app": "reproflow"}}
        services = {"llm": {"app": "llm", "args": [], "env": {"CUDA_VISIBLE_DEVICES": ""}}}
        a = pool.endpoints(services, subject_flake="/s", executor=executor, log=lambda _: None)
        b = pool.endpoints(services, subject_flake="/s", executor=executor, log=lambda _: None)
        assert a["llm"]["url"] == b["llm"]["url"] == "http://127.0.0.1:4555" and len(pool.running) == 1
        assert a["llm"]["command"][-4:] == ["--env_mode", "repro", "--env", "CUDA_VISIBLE_DEVICES="]
        stopped = pool.stop_all()
        assert stopped[0]["runlog"] == "/tmp/svc.runlog.json"
    finally:
        os.environ["PATH"] = old


def test_summarize_services_from_runlog():
    runlog = {"services": {"llm": {"endpoint_source": "--service", "identity": "sha256:ab", "identity_check": "checked",
                                   "traffic": {"recording": "/r/x.svc-llm", "fingerprint": "sha256:cd", "requests": 5}}}}
    assert summarize_services(runlog) == {"llm": {"endpoint_source": "--service", "identity": "sha256:ab",
                                                  "identity_check": "checked", "recording": "/r/x.svc-llm",
                                                  "traffic_fingerprint": "sha256:cd", "requests": 5}}
    assert summarize_services({}) is None
