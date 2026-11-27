"""诊断：候选值与 pair 值的重复度（决定 XOR-0 聚类的指纹策略）。"""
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

ux = torch.unique(X)
print(f"候选 {n:,}  唯一 X 值 {ux.numel():,} ({100 * ux.numel() / n:.1f}%)")
xcnt = torch.bincount(torch.searchsorted(ux, X))
print(f"X 值最大重复 {int(xcnt.max())}  重复≥2 的值数 {int((xcnt > 1).sum())}")

# pair 值（跨盘、i<j、v≠0），分块收集
vs = []
CH = 4096
col = torch.arange(n, device="cuda")
t0 = time.time()
for lo in range(0, n, CH):
    hi = min(lo + CH, n)
    V = X[lo:hi, None] ^ X[None, :]
    m = (D[lo:hi, None] != D[None, :]) & (col[None, :] > torch.arange(lo, hi, device="cuda")[:, None]) & (V != 0)
    vs.append(V[m])
    del V, m
v = torch.cat(vs)
del vs
M = v.shape[0]
print(f"pair {M:,} ({time.time() - t0:.1f}s)")

uv = torch.unique(v)
print(f"唯一 pair 值 {uv.numel():,} ({100 * uv.numel() / M:.1f}%)")
vcnt = torch.bincount(torch.searchsorted(uv, v))
top = torch.topk(vcnt, 20)
print("重复最多的 20 个 pair 值及其出现次数:")
for k in range(top.indices.shape[0]):
    val = int(uv[top.indices[k]])
    print(f"  {val & 0xFFFFFFFFFFFFFFFF:016x}  ×{int(top.values[k])}")
for th in (2, 4, 16, 64, 256, 1024):
    print(f"重复≥{th}: {int((vcnt >= th).sum()):,} 个值, 覆盖 {int(vcnt[vcnt >= th].sum()):,} 个 pair "
          f"({100 * int(vcnt[vcnt >= th].sum()) / M:.1f}%)")
