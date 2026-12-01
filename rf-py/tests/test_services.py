"""Service nodes and the services a node uses (rfpy.services, docs/guide/services.md)."""

from argparse import Namespace
from pathlib import Path

from rfpy import profiles
from rfpy.authoring import node_block, service_table, uses_tables
from rfpy.check import check
from rfpy.project import Project
from rfpy.services import service_spec, uses_spec


def test_service_spec_defaults_and_engine_tables():
    svc = service_spec({"service": {"ready": {"http": "/health"}, "protocol": "openai-chat"}}, ["llama-cpp"], "serial")
    assert svc["port"] == {"env": "RF_SERVICE_PORT"}
    assert svc["volatile_fields"] == ["created", "id", "timings"]  # protocol + engine
    assert "one slot" in svc["determinism"]
    bare = service_spec({"service": {}}, [], None)
    assert bare == {"port": {"env": "RF_SERVICE_PORT"}, "ready": {"tcp": True}}  # nothing claimed
    declared = service_spec({"service": {"volatile_fields": ["x"], "determinism": "mine"}}, ["llama-cpp"], "serial")
    assert declared["volatile_fields"] == ["x"] and declared["determinism"] == "mine"
    assert service_spec({}, [], None) is None


def test_uses_spec_keeps_known_keys():
    uses = uses_spec({"uses": {"llm": {"env": "LLM_URL", "node": "llm", "path": "/v1", "record": False, "x": 1}}})
    assert uses == {"llm": {"env": "LLM_URL", "node": "llm", "path": "/v1", "record": False}}
    assert uses_spec({"uses": {}}) is None


def test_llama_cpp_profile_env():
    env, _ = profiles.env_for(["llama-cpp"], "serial")
    assert env["LLAMA_ARG_N_PARALLEL"] == "1" and env["LLAMA_ARG_CACHE_PROMPT"] == "false"
    assert "LLAMA_ARG_N_PARALLEL" not in profiles.env_for(["llama-cpp"], "seeded")[0]
    assert profiles.frameworks_in_tools(["llama-cpp", "ffmpeg"]) == ["llama-cpp"]


def _project(tmp_path: Path, nodes: str, llm_py: str, answer_py: str) -> Project:
    pkg = tmp_path / "src" / "toy"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "llm.py").write_text(llm_py)
    (pkg / "answer.py").write_text(answer_py)
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "toy"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n'
                                             "dependencies = []\n\n[tool.reproflow]\n" + nodes)
    (tmp_path / "uv.lock").write_text('version = 1\nrequires-python = ">=3.11"\n')
    return Project(tmp_path)


NODES = '''
[tool.reproflow.tools]
packages = ["llama-cpp"]

[tool.reproflow.nodes.llm]
run = "toy.llm:serve"
profile = "serial"

[tool.reproflow.nodes.llm.service]
ready = { http = "/health" }
protocol = "openai-chat"

[tool.reproflow.nodes.answer]
run = "toy.answer:main"

[tool.reproflow.nodes.answer.uses.llm]
env = "LLM_BASE_URL"
node = "llm"
'''


def _findings(project, *wheres):
    return [(f["level"], f["msg"]) for f in check(project) if f["where"].startswith(wheres)]


def test_check_accepts_a_well_formed_service_and_client(tmp_path: Path):
    p = _project(tmp_path, NODES,
                 "import os\ndef serve():\n    port = os.environ['RF_SERVICE_PORT']\n",
                 "import os\ndef main():\n    base = os.environ.get('LLM_BASE_URL')\n")
    found = _findings(p, "nodes.llm", "nodes.answer")
    assert not [f for f in found if f[0] in ("ERROR", "WARN")], found
    assert any("reproflow serve .#llm" in m for _, m in found)
    spec = p.compile()
    assert spec["nodes"]["llm"]["service"]["ready"] == {"http": "/health"}
    assert spec["nodes"]["answer"]["uses"]["llm"]["node"] == "llm"
    assert spec["environment"]["tools"] == {"packages": ["llama-cpp"], "cuda": False}
    assert spec["nodes"]["llm"]["profile"]["frameworks"] == ["llama-cpp"]


def test_check_finds_fixed_ports_and_hardcoded_urls(tmp_path: Path):
    p = _project(tmp_path, NODES.replace('node = "llm"', 'node = "answer"'),
                 "def serve():\n    run(port=8080)\n",
                 "def main():\n    base = 'http://localhost:8080/v1'\n")
    msgs = " | ".join(m for _, m in _findings(p, "nodes.llm", "nodes.answer"))
    assert "doesn't read RF_SERVICE_PORT" in msgs
    assert "a fixed port 8080" in msgs
    assert "doesn't read LLM_BASE_URL" in msgs
    assert "hardcoded URL http://localhost:8080/v1" in msgs
    assert "'answer' is not a service node" in msgs


def test_authoring_writes_service_and_uses_tables():
    args = Namespace(service=True, port_env=None, ready_http="/health", ready_tcp=False, ready_log=None,
                     start_timeout=600, protocol="openai-chat", no_service=False)
    svc = service_table(None, args)
    assert svc == {"port_env": "RF_SERVICE_PORT", "ready": {"http": "/health"}, "start_timeout_s": 600, "protocol": "openai-chat"}
    uses = uses_tables(None, [["llm", "env=LLM_BASE_URL", "node=llm", "record=false"]], None)
    assert uses == {"llm": {"env": "LLM_BASE_URL", "node": "llm", "record": False}}
    block = node_block("llm", "toy.llm:serve", None, None, "solid", None, [], {}, {}, service=svc, uses=uses)
    assert "[tool.reproflow.nodes.llm.service]" in block and 'ready = { http = "/health" }' in block
    assert "[tool.reproflow.nodes.llm.uses.llm]" in block and "record = false" in block
    assert uses_tables(uses, None, ["llm"]) == {}
