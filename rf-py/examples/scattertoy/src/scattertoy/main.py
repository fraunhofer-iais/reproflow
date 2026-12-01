def main():
    import torch
    from torch_scatter import scatter_max
    device = "cuda" if torch.cuda.is_available() else "cpu"
    src = torch.tensor([[2.0, 0, 1, 4, 3], [0, 2, 1, 3, 4]], device=device)
    index = torch.tensor([[4, 5, 4, 2, 3], [0, 0, 2, 2, 1]], device=device)
    out, argmax = scatter_max(src, index, dim=-1)
    print("device", device, "torch", torch.__version__, "cuda", torch.version.cuda)
    print(out.cpu().tolist())
