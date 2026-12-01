"""reproflow node declarations in code.

From the rf-py-sdk package, or a project-owned copy of the
reproflow/decorators addon (`rfpy addon add reproflow/decorators`):

    from reproflow import node, arg, env, path          # the package
    from mypkg.reproflow_decorators import node, arg, env, path   # the copy

    @node("train", profile="serial", seed=arg("--seed"),
          outputs={"model": arg("--out-dir", file="model.npy", format="npy")})
    def main(): ...

At run time these decorators do nothing: `node` returns your function unchanged
and the helpers return plain dicts. rf-py reads the declarations from the source
when it checks and compiles the project, without importing your code, so every
argument must be a literal (strings, numbers, lists, dicts, and the helpers).

Equivalent to [tool.reproflow.nodes.NAME] in pyproject.toml; where both declare
a node, pyproject.toml wins key by key. `reproflow explain` shows the origin of
every value (file and line of the decorator).

node(name=None, *, summary, template, profile, threads, seed, options, inputs, outputs, service, uses)
    name      the node name; default: the module name for a function called
              `main` (train.py -> "train"), else the function name
    profile   "none" | "seeded" | "deterministic" | "serial" (cumulative)
    threads   "host" (default) or a fixed thread count N (identical on hosts with >= N CPUs)
    seed      arg("--seed") or env("RF_SEED"), optionally with default=<int>
    options   {"env": ["CUDA_VISIBLE_DEVICES"]}
    inputs / outputs
              {"artifact": arg(...) | env(...) | path(...) | None}; None (or a
              list of names) declares an artifact without a binding

arg(flag, *, file=None, default=None, kind=None, format=None, fingerprint=None)
env(var,  *, file=None, default=None, kind=None, format=None, fingerprint=None)
path(p,   *,                          kind=None, format=None, fingerprint=None)
    where the node finds an artifact: a CLI argument, an environment variable
    or a fixed path (`file` is a file below the directory they name). kind,
    format and fingerprint declare the artifact itself if pyproject.toml
    doesn't ([tool.reproflow.artifacts]).
"""

ADDON_VERSION = 1


def node(name=None, **declaration):
    def register(fn):
        return fn
    return register


def _binding(where, value, **extra):
    return {where: value, **{k: v for k, v in extra.items() if v is not None}}


def arg(flag, *, file=None, default=None, kind=None, format=None, fingerprint=None):
    return _binding("arg", flag, file=file, default=default, kind=kind, format=format, fingerprint=fingerprint)


def env(var, *, file=None, default=None, kind=None, format=None, fingerprint=None):
    return _binding("env", var, file=file, default=default, kind=kind, format=format, fingerprint=fingerprint)


def path(p, *, kind=None, format=None, fingerprint=None):
    return _binding("path", p, kind=kind, format=format, fingerprint=fingerprint)
