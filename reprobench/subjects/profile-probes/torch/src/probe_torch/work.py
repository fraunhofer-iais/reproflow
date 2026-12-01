"""PyTorch: random init, dropout, a shuffling DataLoader, SGD; a randomly initialised
transformers model in train mode (dropout). Nothing is downloaded."""
from __future__ import annotations

import numpy as np


class Augmented:
    """A map-style dataset whose items draw from the global RNGs, as many augmentation pipelines
    do. Module level: under the "forkserver" start method (the default on Linux from Python 3.14)
    DataLoader workers receive the dataset pickled, and a class defined in a function can't be.
    torch is imported lazily, as in the rest of the probe."""

    def __len__(self):
        return 256

    def __getitem__(self, i):
        import random

        import torch

        return torch.tensor([float(i), np.random.rand(), random.random()])


def run(args):
    import torch
    from torch import nn
    from transformers import BertConfig, BertForSequenceClassification

    # fixed task data (its own generator); init, dropout and shuffling use the global RNG
    g = torch.Generator().manual_seed(1234)
    x = torch.randn(2048, 32, generator=g)
    y = (x[:, :8].sum(dim=1) > 0).long()
    data = torch.utils.data.TensorDataset(x, y)
    loader = torch.utils.data.DataLoader(data, batch_size=64, shuffle=True)

    model = nn.Sequential(nn.Linear(32, 64), nn.ReLU(), nn.Dropout(0.2), nn.Linear(64, 2))
    opt = torch.optim.SGD(model.parameters(), lr=0.1, momentum=0.9)
    for _ in range(3):
        for xb, yb in loader:
            opt.zero_grad()
            nn.functional.cross_entropy(model(xb), yb).backward()
            opt.step()
    model.eval()
    with torch.no_grad():
        acc = float((model(x).argmax(1) == y).float().mean())
    weights = b"".join(p.detach().numpy().tobytes() for p in model.parameters())

    config = BertConfig(vocab_size=128, hidden_size=32, num_hidden_layers=2, num_attention_heads=2,
                        intermediate_size=64, max_position_embeddings=64, num_labels=2)
    bert = BertForSequenceClassification(config)
    bert.train()                                              # dropout active
    tokens = torch.arange(4 * 16).reshape(4, 16) % 128
    logits = bert(input_ids=tokens).logits.detach().numpy()

    # DataLoader with worker processes; the dataset augments with numpy's and python's global
    # RNGs (as many augmentation pipelines do). Plain: workers fork with copies of the parent's
    # numpy state; with rf.dataloader_kwargs(): each worker reseeded from the run's seed.

    import reproflow as rf

    def drain(**kw):
        loader = torch.utils.data.DataLoader(Augmented(), batch_size=32, shuffle=True, num_workers=2, **kw)
        return torch.cat(list(loader)).numpy()

    workers_plain = drain()
    workers_seeded = drain(**rf.dataloader_kwargs())
    # identical augmentation values across workers = duplicated randomness
    dup = float(len(np.unique(workers_plain[:, 1])) < len(workers_plain))

    # a reduction large enough to be split across threads: its float result depends on the split
    big = torch.randn(1 << 23, generator=torch.Generator().manual_seed(7))
    threaded = torch.stack([big.sum(), (big @ big), torch.linalg.norm(big.reshape(2048, -1), dim=0).sum()])

    return ({"mlp_weights": weights, "bert_logits": np.ascontiguousarray(logits).tobytes(),
             "threaded_sum": threaded.numpy().tobytes(), "dataloader_workers": workers_plain.tobytes(),
             "dataloader_workers_seeded": workers_seeded.tobytes()},
            {"acc_mlp": acc, "workers_duplicate_augmentations": dup})
