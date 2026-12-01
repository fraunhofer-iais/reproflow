"""rf-py: reproflow's Python plugin (the `rfpy` command). Reads a project's
pyproject.toml and code, writes its reproflow.spec.json and flake.nix.
Node code doesn't import this; its runtime is rf-py-sdk (`import reproflow as rf`)."""
