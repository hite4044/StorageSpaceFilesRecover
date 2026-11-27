# -*- coding: utf-8 -*-
"""检验 2：4 元组 XOR-0 搜索。

原理：组内 5 块内容 XOR=0。若某成员行 0 内容全零（指纹=0，被聚类预过滤），
则其余 4 个成员的指纹仍满足 XOR=0——**4 元组搜索能找到这类组**，
且它们的数据完好（只是行 0 恰好是零填充，常见于录像的零区域）。

随机碰撞期望：C(14630,4) × 2^-64 ≈ 0，任何命中都是真组。
输出：4 元组列表 + 与需求 E 的锚定关联。
"""
import json
import os
import sys
from collections import defaultdict

import numpy as np

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
VOL_BASE, MB, GB, GVB = 0x2B77FF00000, 1 << 20, 1 << 30, 4

cache = np.load(os.path.join(OUT, "xor0_cache.npz"))
keys, vals = cache["keys"], cache["vals"]
nz = vals != 0
fvs = vals[nz].astype(np.uint64)
fks = keys[nz]
n = len(fvs)
print(f"非零指纹 {n} 个")

# 全部 pair-xor（上三角）
print("计算 pair-xor…")
chunks = []
for i in range(n - 1):
    row = fvs[i] ^ fvs[i + 1:]
    idx = np.full(row.size, i, dtype=np.int32)
    chunks.append((row, idx, np.arange(i + 1, n, dtype=np.int32)))
    if i % 2000 == 0:
        print(f"  {i}/{n}", flush=True)
xs = np.concatenate([c[0] for c in chunks])
is_ = np.concatenate([c[1] for c in chunks])
js = np.concatenate([c[2] for c in chunks])
del chunks
print(f"pair 总数 {len(xs)/1e6:.0f}M")

order = np.argsort(xs, kind="stable")
sx = xs[order]
si = is_[order]
sj = js[order]
# 相邻相等且非零
eq = np.nonzero((sx[1:] == sx[:-1]) & (sx[1:] != 0))[0]
print(f"pair-xor 碰撞对数: {len(eq)}")

# 组装 4 元组候选（相同 xor 的 pair 两两配对，要求 4 slab 互异、4 盘互异）
from collections import defaultdict as dd
byv = dd(list)
for k in eq:
    byv[int(sx[k])].append((k, int(si[k]), int(sj[k + 1])))
    byv[int(sx[k])].append((k + 1, int(si[k + 1]), int(sj[k + 1])))

quads = []
for v, plist in byv.items():
    for a in range(len(plist)):
        for b in range(a + 1, len(plist)):
            _, i1, j1 = plist[a]
            _, i2, j2 = plist[b]
            slabs = {i1, j1, i2, j2}
            if len(slabs) != 4:
                continue
            disks = {int(fks[s][0]) for s in slabs}
            if len(disks) != 4:
                continue
            quads.append(tuple(sorted(slabs)))
quads = sorted(set(quads))
print(f"4 元组候选（4 slab 互异 + 4 盘互异）: {len(quads)}")

# 与需求 E 的关联：成员 slab 的 magic 锚
gj = json.load(open(os.path.join(OUT, "xor0_groups.json"), encoding="utf-8"))
slab2gi = defaultdict(list)
for gi, g in enumerate(gj["groups"]):
    for s in g["slabs"]:
        slab2gi[(s["disk"], s["phys"])].append(gi)

import pathlib
EXT_MAGIC = {"jpg": 0x1, "mkv": 0x2, "dng": 0x4, "tiff_le": 0x4,
             "par2": 0x10, "zip": 0x8, "mp4": 0x20}
slab_mag = {}
for f in sorted(pathlib.Path(OUT, "content_index").glob("disk_*.npz")):
    d = np.load(f)
    disk_id = int(f.stem.split("_")[1])
    mag_all = d["mag"]
    for si, ph in enumerate(d["slabs"]):
        slab_mag[(disk_id, int(ph))] = mag_all[si]

scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))
need_E = set()
rin_flags = defaultdict(set)         # rin -> {flag}
for e in scan["entries"]:
    if not (e.get("deleted") and e.get("size") and e.get("lcn_runs")):
        continue
    ext = e["name"].rsplit(".", 1)[-1].lower()
    flag = EXT_MAGIC.get(ext)
    lcn0 = e["lcn_runs"][0][0]
    voff = VOL_BASE + lcn0 * MB
    E_h, rin_h = (voff // GB) * GVB, (voff % GB) // MB
    need_E.add(E_h)
    if flag is not None:
        rin_flags[rin_h].add(flag)

anchored = 0
for q in quads:
    for s in q:
        key = (int(fks[s][0]), int(fks[s][1]))
        mag = slab_mag.get(key)
        if mag is None:
            continue
        for rin in np.nonzero(mag)[0]:
            flags = rin_flags.get(int(rin))
            if flags and (int(mag[rin]) & sum(flags) if flags else False):
                anchored += 1
                break
        else:
            continue
        break
# 粗统计：包含“曾在需求锚点出现过的 slab”的 4 元组
anchored_quads = 0
anchor_slabs = set()
for e in scan["entries"]:
    if not (e.get("deleted") and e.get("size") and e.get("lcn_runs")):
        continue
    ext = e["name"].rsplit(".", 1)[-1].lower()
    flag = EXT_MAGIC.get(ext)
    if flag is None:
        continue
    lcn0 = e["lcn_runs"][0][0]
    voff = VOL_BASE + lcn0 * MB
    rin_h = (voff % GB) // MB
    for s, mag in slab_mag.items():
        if rin_h < mag.size and (mag[rin_h] & flag):
            anchor_slabs.add(s)
keyset = {(int(fks[s][0]), int(fks[s][1])) for s in range(n)}
for q in quads:
    ks = [(int(fks[s][0]), int(fks[s][1])) for s in q]
    if any(k in anchor_slabs for k in ks):
        anchored_quads += 1
print(f"含需求文件头锚 slab 的 4 元组: {anchored_quads}")

json.dump([[int(fks[s][0]), int(fks[s][1])] for q in quads for s in q],
          open(os.path.join(OUT, "quad4_groups.json"), "w"), indent=1)
print("[+] tools/out/quad4_groups.json（每 4 个一组）")
