from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import torch
from torch import nn
from torch.utils.data import DataLoader, TensorDataset

import reproflow as rf  # rf-py-sdk (`rfpy addon add reproflow`)


def main() -> None:
    parser = argparse.ArgumentParser(prog="train", description="Train a small MLP on synthetic data on the GPU.")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    report = rf.apply_profile()  # seeds + torch determinism for the node's profile

    # Fixed synthetic dataset; the seed only affects initialization and shuffling.
    g = torch.Generator().manual_seed(1234)
    x = torch.randn(4096, 32, generator=g)
    w = torch.randn(32, 1, generator=g)
    y = ((x @ w + 0.1 * torch.randn(4096, 1, generator=g)) > 0).float()
    loader = DataLoader(TensorDataset(x, y), batch_size=128, shuffle=True, num_workers=2, **rf.dataloader_kwargs())

    if args.device == "cuda" and not torch.cuda.is_available():
        raise SystemExit("CUDA requested but not available")
    device = torch.device(args.device)
    model = nn.Sequential(nn.Linear(32, 64), nn.ReLU(), nn.Linear(64, 1)).to(device)
    optimizer = torch.optim.SGD(model.parameters(), lr=0.1)
    loss_fn = nn.BCEWithLogitsLoss()
    for _ in range(args.epochs):
        for xb, yb in loader:
            xb, yb = xb.to(device), yb.to(device)
            optimizer.zero_grad()
            loss = loss_fn(model(xb), yb)
            loss.backward()
            optimizer.step()

    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    torch.save(model.state_dict(), out / "model.pt")
    params = torch.cat([p.detach().cpu().flatten() for p in model.parameters()])
    params_sha = hashlib.sha256(params.numpy().tobytes()).hexdigest()
    with torch.no_grad():
        accuracy = ((model(x.to(device)) > 0).float().cpu() == y).float().mean().item()
    metrics = {
        "seed": args.seed,
        "device": str(device),
        "gpu": torch.cuda.get_device_name(device) if device.type == "cuda" else None,
        "train_accuracy": accuracy,
        "final_loss": loss.item(),
        "params_sha256": params_sha,
        "profile_level": report.get("level"),
    }
    (out / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n")
    print(f"device={device} accuracy={accuracy:.4f} params_sha256={params_sha[:16]}")


if __name__ == "__main__":
    main()
