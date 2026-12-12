"""Teach the dust finder from files of samples (app/samples.py: what people
marked as dust in the Dust tab of the editor, and what they left unmarked in
checked areas). Files of several people are simply given together. Nothing
here talks to the scanner.

    .venv/bin/python tools/dusttrain.py local/scans/dust-samples [more files or folders] [--out local/models/dust-finder.pt]

Needs PyTorch. First the samples are split in five and a network is taught
five times on four parts and asked about the fifth (whole files are held out
when there are five or more; with fewer, samples at random, which flatters the
numbers: samples of one frame are alike). That says how many places that are
not dust have to be taken to find a share of the dust. Then one network is
taught on everything and written to --out, and as ONNX next to it (the editor
needs only that, with onnxruntime). `--export-only` writes just the ONNX from
an existing --out.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
try:
    import torch
    from torch import nn
except ImportError:
    sys.exit("tools/dusttrain.py needs PyTorch (pip install torch); it is not part of the editor extra")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import samples  # noqa: E402


def network() -> nn.Module:
    def block(a, b):
        return nn.Sequential(nn.Conv2d(a, b, 3, padding=1), nn.BatchNorm2d(b), nn.ReLU(), nn.Conv2d(b, b, 3, padding=1), nn.BatchNorm2d(b), nn.ReLU())
    return nn.Sequential(block(6, 24), nn.MaxPool2d(2), block(24, 48), nn.MaxPool2d(2), block(48, 96), nn.AdaptiveAvgPool2d(1),
                         nn.Flatten(), nn.Dropout(0.3), nn.Linear(96, 1))


def inputs(s: dict) -> torch.Tensor:
    """Six planes: the dips of the three colours, and the level of the film there in each, as flat planes."""
    dips = torch.tensor(s["patches"].astype(np.float32) * (5.0 / samples.SCALE))
    levels = torch.tensor(s["levels"].astype(np.float32) * 2.0)[:, :, None, None].expand(-1, -1, samples.PATCH, samples.PATCH)
    return torch.cat([dips, levels], dim=1)


def export(state: dict, out: Path) -> None:
    """Write the network as ONNX (input `patches` (n, 6, 32, 32), output `logits` (n,)), one pass, no rotations."""
    net = network()
    net.load_state_dict(state)
    net.eval()

    class Logits(nn.Module):
        def __init__(self, inner):
            super().__init__()
            self.inner = inner

        def forward(self, patches):
            return self.inner(patches)[:, 0]

    try:
        import onnx  # noqa: F401
    except ImportError:
        sys.exit("writing the network as ONNX needs the onnx package (uv pip install onnx)")
    example = torch.zeros(2, 6, samples.PATCH, samples.PATCH)
    torch.onnx.export(Logits(net), (example,), str(out), input_names=["patches"], output_names=["logits"],
                      dynamic_axes={"patches": {0: "n"}, "logits": {0: "n"}}, opset_version=17, dynamo=False)
    print(f"{out}: written")


def teach(x: torch.Tensor, y: np.ndarray, rows: np.ndarray, device: str, steps: int, rng) -> nn.Module:
    net = network().to(device)
    opt = torch.optim.AdamW(net.parameters(), 2e-3, weight_decay=1e-3)
    pace = torch.optim.lr_scheduler.OneCycleLR(opt, 4e-3, total_steps=steps)
    dust, rest = rows[y[rows]], rows[~y[rows]]
    net.train()
    for _ in range(steps):
        i = np.concatenate([rng.choice(dust, 48), rng.choice(rest, 80)])
        batch = torch.rot90(x[i].to(device), int(rng.integers(4)), (2, 3))
        if rng.random() < 0.5:
            batch = batch.flip(3)
        loss = nn.functional.binary_cross_entropy_with_logits(net(batch)[:, 0], torch.tensor(y[i], dtype=torch.float32, device=device))
        opt.zero_grad()
        loss.backward()
        opt.step()
        pace.step()
    return net.eval()


def ask(net: nn.Module, x: torch.Tensor, rows: np.ndarray, device: str) -> np.ndarray:
    out = []
    with torch.no_grad():
        for a in range(0, len(rows), 1024):
            batch = x[rows[a : a + 1024]].to(device)
            out.append(sum(net(torch.rot90(batch, k, (2, 3)))[:, 0] for k in range(4)).cpu().numpy() / 4)
    return np.concatenate(out) if out else np.zeros(0)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("sources", type=Path, nargs="*", help="files of samples (.npz) or folders of them")
    p.add_argument("--out", type=Path, default=ROOT / "local" / "models" / "dust-finder.pt")
    p.add_argument("--steps", type=int, default=1500)
    p.add_argument("--export-only", action="store_true", help="only write the .onnx next to the existing --out (.pt), no teaching")
    args = p.parse_args()
    if args.export_only:
        export(torch.load(args.out, map_location="cpu")["state"], args.out.with_suffix(".onnx"))
        return
    if not args.sources:
        p.error("give files of samples")
    files = [f for s in args.sources for f in (sorted(s.glob("*.npz")) if s.is_dir() else [s])]
    s, abouts = samples.gather(files)
    if "group" not in s or not len(s["labels"]):
        raise SystemExit("no samples")
    y = s["labels"] != samples.NOT_DUST
    print(f"{len(files)} files, {int(y.sum())} samples of dust and scratches, {int((~y).sum())} that are not; "
          f"{sorted({(a['scanner'], a['dpi'], a['width'], a['bw']) for a in abouts})}")
    if y.sum() < 20 or (~y).sum() < 20:
        raise SystemExit("too few samples of one of the two kinds")
    device = "mps" if torch.backends.mps.is_available() else "cpu"
    x, rng = inputs(s), np.random.default_rng(0)
    torch.manual_seed(0)
    groups = np.unique(s["group"])
    part = np.searchsorted(groups, s["group"]) % 5 if len(groups) >= 5 else rng.integers(5, size=len(y))
    print("held out:", "whole files" if len(groups) >= 5 else "samples at random (fewer than five files: the numbers flatter)")
    score = np.zeros(len(y))
    for k in range(5):
        out = np.flatnonzero(part == k)
        score[out] = ask(teach(x, y, np.flatnonzero(part != k), device, args.steps, rng), x, out, device)
    order = np.argsort(-score)
    hits = np.cumsum(y[order])
    for share in (0.5, 0.8, 0.9, 0.95):
        k = int(np.searchsorted(hits, share * y.sum()))
        print(f"  {int(share * 100)} % of the dust: {k + 1 - int(hits[k])} places that are not dust taken with it")
    taken = score > 0
    print(f"  at the middle cut: {int((taken & y).sum())} of {int(y.sum())} found, {int((taken & ~y).sum())} taken wrongly")
    net = teach(x, y, np.arange(len(y)), device, args.steps, rng)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    torch.save({"state": net.cpu().state_dict(), "version": samples.VERSION, "patch": samples.PATCH, "scale": samples.SCALE,
                "samples": int(len(y)), "files": len(files)}, args.out)
    print(f"{args.out}: taught on all {len(y)} samples")
    export(net.state_dict(), args.out.with_suffix(".onnx"))


if __name__ == "__main__":
    main()
