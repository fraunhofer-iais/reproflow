"""JAX on GPU: scatter-add (atomics), segment_sum, a conv, large reductions; randomness
from explicit keys (rf.jax_key())."""
from __future__ import annotations

import numpy as np

import reproflow as rf


def run(args):
    import jax
    import jax.numpy as jnp

    if jax.default_backend() != "gpu":
        raise SystemExit(f"probe needs a GPU backend (got {jax.default_backend()})")
    rng = np.random.default_rng(1234)                          # fixed inputs
    data = jnp.asarray(rng.normal(size=1 << 22).astype("float32"))
    seg = jnp.asarray(rng.integers(0, 1024, size=1 << 22).astype("int32"))

    scattered = jnp.zeros(1024).at[seg].add(data)
    segsum = jax.ops.segment_sum(data, seg, num_segments=1024)

    x = jnp.asarray(rng.normal(size=(64, 3, 32, 32)).astype("float32"))
    w = jax.random.normal(rf.jax_key(), (32, 3, 3, 3))

    def loss(w):
        out = jax.lax.conv_general_dilated(x, w, (1, 1), "SAME")
        return jnp.mean(out ** 2)

    conv_grad = jax.jit(jax.grad(loss))(w)                     # conv backward
    a = jnp.asarray(rng.normal(size=(2048, 2048)).astype("float32"))
    red = jnp.stack([jnp.sum(a @ a), jnp.sum(a), jnp.linalg.norm(a @ a.T)])

    return ({"scatter_add": np.asarray(scattered).tobytes(), "segment_sum": np.asarray(segsum).tobytes(),
             "conv_grad": np.asarray(conv_grad).tobytes(), "reductions": np.asarray(red).tobytes()}, {})
