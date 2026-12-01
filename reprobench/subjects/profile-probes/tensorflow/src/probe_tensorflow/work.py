"""TensorFlow + Keras 3: random init, dropout, shuffled fit; a tf.random op."""
from __future__ import annotations

import os

import numpy as np

os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")


def run(args):
    import keras
    import tensorflow as tf

    rng = np.random.default_rng(1234)                          # fixed task data
    x = rng.normal(size=(2048, 32)).astype("float32")
    y = (x[:, :8].sum(axis=1) > 0).astype("int32")

    model = keras.Sequential([keras.Input((32,)), keras.layers.Dense(64, activation="relu"),
                              keras.layers.Dropout(0.2), keras.layers.Dense(2)])
    model.compile(optimizer=keras.optimizers.SGD(0.1, momentum=0.9),
                  loss=keras.losses.SparseCategoricalCrossentropy(from_logits=True), metrics=["accuracy"])
    model.fit(x, y, batch_size=64, epochs=3, shuffle=True, verbose=0)
    acc = float(model.evaluate(x, y, verbose=0)[1])
    weights = b"".join(np.asarray(w).tobytes() for w in model.get_weights())

    noise = tf.random.uniform((64, 8)).numpy()                 # global TF RNG

    # a reduction large enough to be split across threads: its float result depends on the split
    big = tf.constant(np.random.default_rng(7).normal(size=1 << 23).astype("float32"))
    threaded = tf.stack([tf.reduce_sum(big), tf.reduce_sum(big * big),
                         tf.reduce_sum(tf.matmul(tf.reshape(big[:1 << 20], (1024, 1024)),
                                                 tf.reshape(big[:1 << 20], (1024, 1024))))]).numpy()

    return ({"keras_weights": weights, "tf_random": noise.tobytes(), "threaded_sum": threaded.tobytes()},
            {"acc_keras": acc})
