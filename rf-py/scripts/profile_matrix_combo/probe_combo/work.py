"""torch + tensorflow + jax probes in one process: composed profile, interacting thread pools."""
from probe_jax.work import run as run_jax
from probe_tensorflow.work import run as run_tf
from probe_torch.work import run as run_torch


def run(args):
    components, metrics = {}, {}
    for name, fn in (("torch", run_torch), ("tensorflow", run_tf), ("jax", run_jax)):
        c, m = fn(args)
        components.update({f"{name}.{k}": v for k, v in c.items()})
        metrics.update({f"{name}.{k}": v for k, v in m.items()})
    return components, metrics
