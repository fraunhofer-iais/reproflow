import types

from rfpy.authoring import _node_spans, apply_framework_flags, implied_artifact
from rfpy.project import Project

PYPROJECT = """\
[tool.reproflow.nodes.evaluate]
run = "toyclf.evaluate:main"

[[tool.uv.index]]
name = "reproflow"
url = "http://127.0.0.1:8025/"
explicit = true

[tool.uv.sources]
rf-py-sdk = { index = "reproflow" }
"""


def test_node_span_ends_at_an_array_of_tables():
    # `node update` rewrites exactly these lines; [[tool.uv.index]] after the node must survive
    lines, spans = _node_spans(PYPROJECT, "evaluate")
    assert spans == [(0, 2)]
    assert "".join(lines[0:2]) == '[tool.reproflow.nodes.evaluate]\nrun = "toyclf.evaluate:main"\n'


class _Lock(Project):
    """A project whose lock shows numpy and torch."""
    def __init__(self, tool):
        self.tool = tool

    def locked_packages(self):
        return {"numpy": "2.0", "torch": "2.5"}

    def tools(self):
        return [], False

    lock_file = "uv.lock"


def _flags(**kw):
    return types.SimpleNamespace(frameworks=kw.get("frameworks"), with_framework=kw.get("with_"),
                                 without_framework=kw.get("without"))


def test_frameworks_detected_then_adjusted():
    p = _Lock({})
    assert p.node_frameworks({}, str)[0] == ["numpy", "torch"]
    fws, how = p.node_frameworks({"exclude_frameworks": ["torch"]}, str)
    assert fws == ["numpy"] and "excluded: torch" in how
    fws, how = p.node_frameworks({"include_frameworks": ["jax"]}, str)
    assert fws == ["jax", "numpy", "torch"] and "added: jax" in how
    # project-level and node-level lists add up; an explicit list replaces detection
    assert _Lock({"exclude_frameworks": ["numpy"]}).node_frameworks({"exclude_frameworks": ["torch"]}, str)[0] == []
    assert p.node_frameworks({"frameworks": ["sklearn"]}, str)[0] == ["sklearn"]


def test_framework_flags_edit_the_node_table():
    p = _Lock({})
    node = {}
    assert apply_framework_flags(p, node, _flags(without=["torch"])) is None
    assert node == {"exclude_frameworks": ["torch"]}
    apply_framework_flags(p, node, _flags(with_=["torch", "jax"]))
    assert node == {"include_frameworks": ["jax"]}          # torch: detected again; jax: added
    apply_framework_flags(p, node, _flags(frameworks="numpy"))
    apply_framework_flags(p, node, _flags(without=["numpy"], with_=["sklearn"]))
    assert node["frameworks"] == ["sklearn"]                 # an explicit list is edited in place
    apply_framework_flags(p, node, _flags(frameworks="detect"))
    assert node == {}
    assert "unknown framework" in apply_framework_flags(p, {}, _flags(without=["tensorflw"]))


def test_bindings_imply_artifacts():
    assert implied_artifact({"arg": "--out-dir", "file": "model.npy"}) == {"kind": "file", "format": "npy", "fingerprint": "sha256"}
    assert implied_artifact({"arg": "--out-dir", "file": "m.json"})["fingerprint"] == "canonical_json"
    assert implied_artifact({"arg": "--db"}) == {"kind": "file", "fingerprint": "sha256"}
    assert implied_artifact({"path": "data/notes.db"})["fingerprint"] == "sqlite"
    assert implied_artifact({"arg": "--data-dir"}) == {"kind": "dir", "fingerprint": "manifest"}
    assert implied_artifact({"env": "MODEL_DIR"})["kind"] == "dir"
