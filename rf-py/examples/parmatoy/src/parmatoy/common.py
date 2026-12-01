"""Channels to the outside, the way parma-light passes them to a container:
values as environment variables, files at fixed paths. DATA_DIR only exists so
the same code runs on a host (`--env DATA_DIR=./data`); inside the container it
is unset and the paths are /data/in/... and /data/out/...
"""
import json
import os
from pathlib import Path


def data_dir() -> Path:
    return Path(os.environ.get("DATA_DIR", "/data"))


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # write in place (no temp file + rename): parma-light mounts output files one by one
    with open(path, "w") as f:
        json.dump(value, f, indent=2, sort_keys=True)
        f.write("\n")
