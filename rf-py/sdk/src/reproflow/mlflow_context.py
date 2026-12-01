"""MLflow run context provider (entry point `mlflow.run_context_provider`): every MLflow run a
reproflow node starts is tagged with the node's profile, level, seed and frameworks, so the
tracking store says under which reproducibility settings a run was made. Loaded by MLflow only."""
from __future__ import annotations

import os

from mlflow.tracking.context.abstract_context import RunContextProvider

_TAGS = {"reproflow.profile": "RF_RUNTIME_PROFILE", "reproflow.level": "RF_RUNTIME_LEVEL",
         "reproflow.frameworks": "RF_RUNTIME_FRAMEWORKS", "reproflow.node": "RF_APP_NAME"}


class ReproflowRunContext(RunContextProvider):
    def in_context(self) -> bool:
        return bool(os.environ.get("RF_RUNTIME_PROFILE"))

    def tags(self) -> dict:
        from .runtime import resolve_seed
        tags = {tag: os.environ[var] for tag, var in _TAGS.items() if os.environ.get(var)}
        seed = os.environ.get("RF_WORKER_SEED")  # set once apply_profile() ran with Ray; else the binding
        if seed is None:
            value = resolve_seed()["value"]
            seed = None if value is None else str(value)
        if seed is not None:
            tags["reproflow.seed"] = seed
        return tags
