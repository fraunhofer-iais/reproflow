"""The service node(s): llama.cpp's OpenAI-compatible server on a pinned GGUF model.

reproflow passes the port in RF_SERVICE_PORT and the model folder in RF_ARTIFACT_MODEL;
the profile sets llama-server's own LLAMA_ARG_* variables (one slot, no prompt-cache reuse).
llama-server takes its seed only as an argument, so it comes from the seed binding here.
"""
import os
from pathlib import Path


def serve() -> int:
    model = sorted(Path(os.environ["RF_ARTIFACT_MODEL"]).rglob("*.gguf"))[0]
    args = ["llama-server", "--model", str(model), "--host", "127.0.0.1", "--port", os.environ["RF_SERVICE_PORT"]]
    seed = os.environ.get("RF_SEED") or os.environ.get("RF_SEED_DEFAULT")  # the seed binding (default when not given)
    if seed:
        args += ["--seed", seed]
    os.execvp(args[0], args)
    return 1  # not reached
