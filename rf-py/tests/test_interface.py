import pytest

from rfpy import interface as itf


def empty():
    return {"interface": "closed", "args": {}, "env": {}, "files": {}, "streams": {}}


def test_one_line_parameters():
    assert itf.parse_param("epochs:int=200", flag=True) == ("epochs", {"flag": "--epochs", "type": "int", "default": 200})
    assert itf.parse_param("out-dir:dir!", flag=True) == ("out_dir", {"flag": "--out-dir", "type": "dir", "required": True})
    assert itf.parse_param("DATA_DIR:dir", flag=False) == ("DATA_DIR", {"type": "dir"})
    with pytest.raises(ValueError):
        itf.parse_param("x:integer", flag=True)


def test_data_declares_its_parameter():
    iface = empty()
    itf.add_data(iface, "reads", "train_config", "--config")
    itf.add_data(iface, "writes", "model", "--out-dir/model.npy")
    itf.add_data(iface, "writes", "metrics", "--out-dir/metrics.json")
    itf.add_data(iface, "updates", "notes", "data/notes.db")
    itf.add_data(iface, "reads", "model_in", "env:DATA_DIR/in/model.json")
    assert iface["args"]["config"] == {"flag": "--config", "type": "file", "reads": "train_config"}
    assert iface["args"]["out_dir"]["type"] == "dir"
    assert iface["args"]["out_dir"]["writes"] == {"model": "model.npy", "metrics": "metrics.json"}
    fields = itf.legacy_fields(iface)
    assert fields["inputs"] == ["train_config", "model_in", "notes"]
    assert fields["outputs"] == ["model", "metrics", "notes"]
    assert fields["bindings"]["model"] == {"arg": "--out-dir", "file": "model.npy"}
    assert fields["bindings"]["notes"] == {"path": "data/notes.db"}
    assert fields["bindings"]["model_in"] == {"env": "DATA_DIR", "file": "in/model.json"}
    assert itf.remove_data(iface, "model") and "model" not in iface["args"]["out_dir"]["writes"]


def test_streams_and_conflicts():
    iface = empty()
    with pytest.raises(ValueError, match="not supported yet"):
        itf.add_data(iface, "writes", "predictions", "stdout")   # 0.1: files only
    itf.add_data(iface, "reads", "cfg", "--config")
    with pytest.raises(ValueError):
        itf.add_data(iface, "reads", "other", "--config")  # one artifact per value


def test_older_nodes_become_an_open_interface():
    node = {"seed": {"arg": "--seed"}, "options": {"env": ["CUDA_VISIBLE_DEVICES"]},
            "inputs": {"notes": {"arg": "--db"}}, "outputs": {"notes": {"arg": "--db"}, "model": {"arg": "--out-dir", "file": "m.npy"}}}
    iface = itf.merged(node)
    assert iface["interface"] == "open"
    assert iface["args"]["seed"]["role"] == "seed"
    assert iface["args"]["db"]["updates"] == "notes"           # read and written: state
    assert iface["args"]["out_dir"]["writes"] == {"model": "m.npy"}
    assert "CUDA_VISIBLE_DEVICES" in iface["env"]
    spec = itf.spec(iface)
    assert spec["mode"] == "open" and spec["streams"] == {"stdin": "none", "stdout": "log", "stderr": "log"}


def test_seed_and_options_from_the_interface():
    iface = empty()
    itf.set_param(iface, "arg", "seed", {"flag": "--seed", "type": "int", "role": "seed", "default": 3})
    iface["env"]["OPENAI_API_KEY"] = {"type": "str", "role": "secret"}
    fields = itf.legacy_fields(iface)
    assert fields["seed"] == {"arg": "--seed", "default": 3}
    assert fields["option_env"] == ["OPENAI_API_KEY"]
    assert itf.problems({**iface, "args": {"x": {"flag": "x"}}})
