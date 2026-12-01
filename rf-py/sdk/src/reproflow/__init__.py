"""rf-py-sdk: what a reproflow node's own code calls.

    from reproflow import apply_profile, dataloader_kwargs, node, arg, env, path

apply_profile()          the node's profile in-process (seeds, torch determinism)
                         and the runtime report reproflow records
record_external_profile()  for projects with their own reproducibility code
dataloader_kwargs()      a seeded torch DataLoader generator and worker init
seed(), xgboost_params(), lightgbm_params(), onnxruntime_session_options(), jax_key()
                         the seed and settings for frameworks that take them per call
node(), arg(), env(), path()
                         node declarations in code (no effect at run time)

The same modules can be copied into a project instead (`rfpy addon add`).
Only the standard library is required; numpy and torch are used if installed.
"""

from .decorators import arg, env, node, path
from .runtime import (apply_profile, dataloader_kwargs, frameworks, jax_key, lightgbm_params,
                      onnxruntime_session_options, record_external_profile, resolve_seed, seed, xgboost_params)

__version__ = "0.2.0"
__all__ = ["apply_profile", "arg", "dataloader_kwargs", "env", "frameworks", "jax_key", "lightgbm_params", "node",
           "onnxruntime_session_options", "path", "record_external_profile", "resolve_seed", "seed", "xgboost_params"]
