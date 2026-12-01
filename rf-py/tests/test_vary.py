"""`rfpy vary` (plugin verb behind `reproflow variant`): textual pyproject edits."""
import pytest

from rfpy.vary import VaryError, set_dependencies, set_workspace, vary


def test_dependency_pins_accept_specifiers():
    text = '[project]\nname = "demo"\ndependencies = [\n    "numpy>=2",\n    "torch==2.9.1",\n]\n'
    out = set_dependencies(text, {"numpy": "<2", "torch": "2.4.1", "jax": ">=0.4.30,<0.5"})
    assert '"numpy<2"' in out and '"torch==2.4.1"' in out and '"jax>=0.4.30,<0.5"' in out


def test_workspace_settings_keep_rfpy_init_comments():
    text = ('[project]\nname = "demo"\nrequires-python = ">=3.12,<3.13"\n\n'
            '[tool.reproflow]\nnixpkgs = "nixos-25.11"    # pinned; change deliberately\n'
            'python = "python312"    # uv.lock: all packages from wheels\n')
    out = set_workspace(text, {"requires_python": ">=3.10,<3.11", "reproflow_python": "python310"})
    assert 'requires-python = ">=3.10,<3.11"\n' in out
    assert 'python = "python310"    # uv.lock: all packages from wheels\n' in out
    assert 'nixpkgs = "nixos-25.11"    # pinned' in out


def test_unknown_keys_are_refused(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\ndependencies = []\n')
    with pytest.raises(VaryError, match="unknown change keys"):
        vary(tmp_path, {"packages": {}})
    with pytest.raises(VaryError, match="unknown workspace setting"):
        set_workspace("", {"python_version": "3.10"})
