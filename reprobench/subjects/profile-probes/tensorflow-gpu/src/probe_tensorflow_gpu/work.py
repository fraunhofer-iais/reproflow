"""TensorFlow on GPU: segment sums (atomics), conv-net `fit` (cuDNN), tf.data with a
parallel map that draws random numbers, large reductions."""
from __future__ import annotations

import os

import numpy as np

os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")


def run(args):
    import keras
    import tensorflow as tf

    if not tf.config.list_physical_devices("GPU"):
        raise SystemExit("probe needs a GPU visible to TensorFlow")
    rng = np.random.default_rng(1234)                          # fixed inputs

    # 1. atomics: unsorted segment sum, scatter_nd add
    data = tf.constant(rng.normal(size=1 << 22).astype("float32"))
    seg = tf.constant(rng.integers(0, 1024, size=1 << 22).astype("int32"))
    segsum = tf.math.unsorted_segment_sum(data, seg, 1024)
    scat = tf.tensor_scatter_nd_add(tf.zeros(1024), tf.expand_dims(seg, 1), data)

    # 2. conv net fit (cuDNN conv backward, dropout, shuffled batches)
    x = rng.normal(size=(512, 32, 32, 3)).astype("float32")
    y = rng.integers(0, 10, size=512).astype("int32")
    model = keras.Sequential([keras.Input((32, 32, 3)), keras.layers.Conv2D(32, 3, padding="same", activation="relu"),
                              keras.layers.BatchNormalization(), keras.layers.Conv2D(64, 3, padding="same", activation="relu"),
                              keras.layers.GlobalAveragePooling2D(), keras.layers.Dropout(0.3), keras.layers.Dense(10)])
    model.compile(optimizer=keras.optimizers.SGD(0.05, momentum=0.9),
                  loss=keras.losses.SparseCategoricalCrossentropy(from_logits=True))
    model.fit(x, y, batch_size=64, epochs=2, shuffle=True, verbose=0)
    weights = b"".join(np.asarray(w).tobytes() for w in model.get_weights())

    # 3. tf.data: shuffle + parallel map with a random op per element
    ds = (tf.data.Dataset.range(2048).shuffle(512)
          .map(lambda i: tf.cast(i, tf.float32) + tf.random.uniform(()), num_parallel_calls=8)
          .batch(256))
    pipeline = np.concatenate([b.numpy() for b in ds])

    # 4. large reductions / matmul on the GPU
    a = tf.constant(rng.normal(size=(2048, 2048)).astype("float32"))
    red = tf.stack([tf.reduce_sum(tf.matmul(a, a)), tf.reduce_sum(a), tf.norm(tf.matmul(a, a, transpose_b=True))])

    return ({"segment_sum": segsum.numpy().tobytes(), "scatter_nd_add": scat.numpy().tobytes(),
             "conv_fit": weights, "tf_data": pipeline.tobytes(), "reductions": red.numpy().tobytes()}, {})
