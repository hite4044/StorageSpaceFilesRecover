"""哈希质量实验：乘法哈希 vs splitmix64 混合，在真实 pair 值上的占用游程分布。"""
import sys
import time
from pathlib import Path

import numpy as np
import torch

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
c = np.load(ROOT / "tools" / "out" / "xor0_cache.npz")
vals, keys = c["vals"], c["keys"]
nz = vals != 0
vals, keys = vals[nz], keys[nz]
X = torch.from_numpy(np.ascontiguousarray(vals.view(np.int64))).cuda()
D = torch.from_numpy(np.ascontiguousarray(keys[:, 0].astype(np.int64))).cuda()
n = X.shape[0]

vs = []
CH = 4096
col = torch.arange(n, device="cuda")
for lo in range(0, n, CH):
    hi = min(lo + CH, n)
    V = X[lo:hi, None] ^ X[None, :]
    m = (D[lo:hi, None] != D[None, :]) & (col[None, :] > torch.arange(lo, hi, device="cuda")[:, None]) & (V != 0)
    vs.append(V[m])
    del V, m
v = torch.cat(vs)
u = torch.unique(v)
M = u.shape[0]
print(f"pair {v.shape[0]:,}  唯一值 {M:,}")

C1 = 0x9E3779B97F4A7C15 - (1 << 64)
C2 = 0xBF58476D1CE4E5B9 - (1 << 64)
C3 = 0x94D049BB133111EB - (1 << 64)
L = 28
T = 1 << L


def runs_of(hash_vals, label):
    h = hash_vals & (T - 1)
    order = torch.argsort(h)
    hs = h[order]
    ar = torch.arange(M, device="cuda")
    slot = ar + torch.cummax(hs - ar, dim=0).values
    occ = torch.zeros(T, dtype=torch.bool, device="cuda")
    occ[slot] = True
    # 游程：occ 变化点
    d = occ[1:].to(torch.int8) - occ[:-1].to(torch.int8)
    starts = torch.where(d == 1)[0] + 1
    ends = torch.where(d == -1)[0] + 1
    if bool(occ[0]):
        starts = torch.cat([torch.zeros(1, dtype=torch.int64, device="cuda"), starts])
    if bool(occ[-1]):
        ends = torch.cat([ends, torch.full((1,), T, dtype=torch.int64, device="cuda")])
    lens = ends - starts
    print(f"[{label}] 最大游程 {int(lens.max())}  游程≥32: {int((lens >= 32).sum())}  "
          f"≥16: {int((lens >= 16).sum())}  总占用 {int(occ.sum()):,}")
    return int(lens.max())


t0 = time.time()
h_mul = (u * C1) >> (64 - L)
runs_of(h_mul, f"乘法哈希      {time.time() - t0:.1f}s")

t0 = time.time()
h1 = (u ^ (u >> 30)) * C2
h2 = (h1 ^ (h1 >> 27)) * C3
h_sm = (h2 ^ (h2 >> 31)) >> (64 - L)
runs_of(h_sm, f"splitmix64    {time.time() - t0:.1f}s")
