"""PyTorch on CUDA: what `strong` is for. Each component isolates one source of GPU
nondeterminism: cuDNN convolution algorithms (backward), float atomics (scatter_add,
index_add, embedding backward), CUDA RNG (dropout), and a small conv-net training loop."""
from __future__ import annotations



def _bytes(t) -> bytes:
    return t.detach().float().cpu().numpy().tobytes()


def run(args):
    import torch
    from torch import nn

    if not torch.cuda.is_available():
        raise SystemExit("probe needs CUDA (CUDA_VISIBLE_DEVICES)")
    dev = torch.device("cuda")
    g = torch.Generator().manual_seed(1234)                    # fixed inputs (CPU generator)

    # 1. float atomics: many values into few buckets
    src = torch.randn(1 << 22, generator=g).to(dev)
    idx = torch.randint(0, 1024, (1 << 22,), generator=g).to(dev)
    scattered = torch.zeros(1024, device=dev).scatter_add_(0, idx, src)
    indexed = torch.zeros(1024, device=dev).index_add_(0, idx, src)

    # 2. embedding backward (index_put with accumulate)
    emb = nn.Embedding(512, 64).to(dev)
    tokens = torch.randint(0, 512, (64, 256), generator=g).to(dev)
    emb(tokens).pow(2).sum().backward()
    emb_grad = emb.weight.grad

    # 3. CUDA RNG: dropout and randn on the device
    drop = nn.functional.dropout(torch.ones(1 << 16, device=dev), 0.5, training=True)
    noise = torch.randn(4096, device=dev)

    # 4. conv net training: cuDNN algorithm choice, conv backward, batchnorm
    x = torch.randn(512, 3, 32, 32, generator=g).to(dev)
    y = torch.randint(0, 10, (512,), generator=g).to(dev)
    net = nn.Sequential(nn.Conv2d(3, 32, 3, padding=1), nn.BatchNorm2d(32), nn.ReLU(),
                        nn.Conv2d(32, 64, 3, padding=1), nn.ReLU(), nn.AvgPool2d(8),   # AdaptiveAvgPool2d: no deterministic CUDA backward
                        nn.Flatten(), nn.Dropout(0.3), nn.Linear(64 * 16, 10)).to(dev)
    opt = torch.optim.SGD(net.parameters(), lr=0.05, momentum=0.9)
    for step in range(20):
        b = slice((step % 8) * 64, (step % 8 + 1) * 64)
        opt.zero_grad()
        nn.functional.cross_entropy(net(x[b]), y[b]).backward()
        opt.step()
    conv_weights = b"".join(_bytes(p) for p in net.parameters())

    # 5. large matmul + reduction (cuBLAS)
    a = torch.randn(2048, 2048, generator=g).to(dev)
    mm = torch.stack([(a @ a).sum(), a.sum(), torch.linalg.norm(a @ a.T)])

    torch.cuda.synchronize()
    return ({"scatter_add": _bytes(scattered), "index_add": _bytes(indexed), "embedding_grad": _bytes(emb_grad),
             "cuda_rng": _bytes(drop) + _bytes(noise), "conv_training": conv_weights, "matmul": _bytes(mm)},
            {"gpu": float(torch.cuda.get_device_capability()[0] * 10 + torch.cuda.get_device_capability()[1])})
