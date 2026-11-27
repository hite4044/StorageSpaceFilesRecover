# -*- coding: utf-8 -*-
"""诊断：已确认组的全块 XOR 指纹为何搜不到。

步骤：
 1. 取 v1 复核确认组的成员，验证 npz 中 fpx 行 0 XOR=0
 2. 构建 GPU pair 表（全集），确认组的 10 个 pair 是否在表内
 3. 对组内一个 single 跑 probe_single，看命中情况
"""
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
# 找一个确认组（前 50 个里挑）
picked = None
for gi, g in enumerate(gj["groups"][:50]):
    idxs = [key2i.get((int(s["disk"]), int(s["phys"]))) for s in g["slabs"]]
    if any(x is None for x in idxs):
        continue
    ok = all(int(np.bitwise_xor.reduce([fpx[x, ri] for x in idxs])) == 0
             for ri in range(fpx.shape[1]))
    if ok:
        picked = (gi, idxs)
        break
gi, idxs = picked
vals5 = [int(fpx[i, 0]) for i in idxs]
print(f"确认组 gi={gi}: 成员 {[(int(keys[i,0]), int(keys[i,1])) for i in idxs]}")
print("行0 全块 XOR 指纹:")
for i, v in zip(idxs, vals5):
    print(f"  slab({int(keys[i,0])},{int(keys[i,1])}): {v:#018x}")
acc = 0
for v in vals5:
    acc ^= v
print(f"五者 XOR = {acc:#018x}  ({'OK' if acc == 0 else 'BAD'})")
disks = {int(keys[i, 0]) for i in idxs}
print(f"盘数 {len(disks)}")

# GPU 管线实测
import torch
from xor0_cuda_cluster import build_pairs, build_value_index, probe_single, DEV

m = np.array([fpx[i, 0] != 0 for i in range(len(fpx))]) & (
    keys[:, 2] >= 0)
sel = np.nonzero(m)[0]
vals = fpx[sel, 0]
ks = keys[sel]
n = len(vals)
print(f"\n候选 {n}，构建 pair 表…")
X = torch.from_numpy(np.ascontiguousarray(vals.view(np.int64))).to(DEV)
D = torch.from_numpy(np.ascontiguousarray(ks[:, 0].astype(np.int64))).to(DEV)
v, ij = build_pairs(X, D)
tv, U, ij_sorted, starts, cnts, Tmask, shift, C = build_value_index(v, ij)
print(f"pair {v.shape[0]:,}  唯一值 {U.numel():,}")

# 组内 10 个 pair 是否都在
gidx = [int(np.nonzero(sel == i)[0][0]) for i in idxs]   # 在候选里的下标
print("\n组内 pair 值检查:")
xp = {}
for a in range(5):
    for b in range(a + 1, 5):
        pv = vals5[a] ^ vals5[b]
        xp[(a, b)] = pv
uu = U.cpu().numpy()
in_tab = {k: (int(vv) in set(uu.tolist()) if False else None) for k, vv in xp.items()}
# 用 torch searchsorted 批量查
pair_bits = np.array([xp[k] for k in sorted(xp)], dtype=np.uint64)
q = torch.from_numpy(pair_bits.view(np.int64)).to(DEV)
pos = torch.searchsorted(U, q)
found = (U[pos.clamp(max=U.numel() - 1)] == q).cpu().numpy()
for (k, vv), f in zip(sorted(xp), found):
    print(f"  pair{k}: {vv:#018x}  在表内: {bool(f)}")

# probe 一个 single
s_local = gidx[4]
print(f"\nprobe single（成员4，值 {vals5[4]:#018x}）:")
hi, hs_ = probe_single(X[s_local], U, tv, Tmask, shift, C)
if hi is None:
    print("  无命中！")
else:
    print(f"  命中 {hi.numel()} 个 pair 值")
