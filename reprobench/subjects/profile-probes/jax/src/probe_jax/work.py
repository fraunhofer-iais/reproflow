"""JAX: explicit keys from rf.jax_key(); data shuffled with the global numpy RNG; a few
gradient steps of logistic regression."""
from __future__ import annotations

import numpy as np

import reproflow as rf


def run(args):
    import jax
    import jax.numpy as jnp

    rng = np.random.default_rng(1234)                          # fixed task data
    x = rng.normal(size=(2048, 32)).astype("float32")
    y = (x[:, :8].sum(axis=1) > 0).astype("float32")
    perm = np.random.permutation(len(x))                       # global numpy RNG (hashed on its own)
    x, y = jnp.asarray(x), jnp.asarray(y)

    key_init, key_drop = jax.random.split(rf.jax_key())
    w = jax.random.normal(key_init, (32,)) * 0.01

    def loss(w, key):
        keep = jax.random.bernoulli(key, 0.8, x.shape)            # dropout on the inputs
        logits = (jnp.where(keep, x / 0.8, 0.0)) @ w
        return jnp.mean(jnp.logaddexp(0.0, logits) - y * logits)

    step = jax.jit(lambda w, key: w - 0.5 * jax.grad(loss)(w, key))
    for key in jax.random.split(key_drop, 50):
        w = step(w, key)
    acc = float(jnp.mean(((x @ w) > 0) == (y > 0.5)))

    # a reduction large enough to be split across threads by XLA:CPU
    big = jnp.asarray(np.random.default_rng(7).normal(size=1 << 23).astype("float32"))
    m = big[:1 << 20].reshape(1024, 1024)
    threaded = np.asarray(jnp.stack([jnp.sum(big), jnp.dot(big, big), jnp.sum(m @ m)]))

    return ({"shuffle": perm.tobytes(), "weights": np.asarray(w).tobytes(), "threaded_sum": threaded.tobytes()},
            {"acc_logreg": acc})
