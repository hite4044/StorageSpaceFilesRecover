# -*- coding: utf-8 -*-
"""批量诊断：50 个确认组的成员逐个 probe，检验搜索能否找回自己的组。"""
import json
import os
import sys

import numpy as np

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, os.path.join(ROOT, "tools"))

d = np.load(os.path.join(OUT, "fp_v2.npz"))
keys, fpx = d["keys"], d["fpx"]
key2i = {(int(a), int(b)): i for i, (a, b, s) in enumerate(keys.tolist())}
gj = json.load(open(os.path.join(OUT, "xor0_groups.json"), encoding="utf-8"))

# 确认组（两行全过）
confirmed = []
for gi, g in enumerate(gj["groups"][:300]):
    idxs = [key2i.get((int(s["disk"]), int(s["phys"]))) for s in g["slabs"]]
    if any(x is None for x in idxs):
        continue
    if all(int(np.bitwise_xor.reduce([fpx[x, ri] for x in idxs])) == 0
           for ri in range(fpx.shape[1])):
        confirmed.append((gi, idxs))
print(f"确认组样本 {len(confirmed)}")

import torch
from xor0_cuda_cluster import build_pairs, build_value_index, probe_single, DEV

m = fpx[:, 0] != 0
sel = np.nonzero(m)[0]
vals = fpx[sel, 0]
ks = keys[sel]
n = len(vals)
X = torch.from_numpy(np.ascontiguousarray(vals.view(np.int64))).to(DEV)
D = torch.from_numpy(np.ascontiguousarray(ks[:, 0].astype(np.int64))).to(DEV)
print(f"候选 {n}，建表…")
v, ij = build_pairs(X, D)
tv, U, ij_sorted, starts, cnts, Tmask, shift, C = build_value_index(v, ij)
del v, ij
print(f"pair 唯一值 {U.numel():,}  开始 probe…")

pos_of = {int(i): k for k, i in enumerate(sel)}
found_self = 0
probed = 0
hit_stats = []
for gi, idxs in confirmed[:50]:
    gvals = [int(fpx[i, 0]) for i in idxs]
    gpos = [pos_of[i] for i in idxs]
    # 真分解：以成员 4 为 single，pairs (0,1) 和 (2,3)
    x_s = gvals[4]
    hi, hs_ = probe_single(X[gpos[4]], U, tv, Tmask, shift, C)
    probed += 1
    if hi is None:
        hit_stats.append((gi, 0, False))
        continue
    # 命中的值里是否有 v0^v1 或 v2^v3（两个真分解方向之一）
    V1 = tv[hs_]
    tgt1 = np.uint64(gvals[0] ^ gvals[1]).view(np.int64) if False else int(
        np.uint64(gvals[0] ^ gvals[1]).view(np.int64))
    tgt2 = int(np.uint64(gvals[2] ^ gvals[3]).view(np.int64))
    hit_vals = U[hi].cpu().numpy()
    hit_int = hit_vals.view(np.int64)
    ok = (tgt1 in hit_int) or (tgt2 in hit_int)
    found_self += int(ok)
    hit_stats.append((gi, len(hit_vals), ok))

print(f"\nprobe {probed} 个确认组成员：")
print(f"  找到自身分解: {found_self}/{probed}")
print(f"  零命中: {sum(1 for _, h, _ in hit_stats if h == 0)}")
print("样例（组, 命中数, 找回）:", hit_stats[:12])
