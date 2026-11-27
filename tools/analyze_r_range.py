"""分析 R: 卷范围（E 11124..11916）内的解分配结构。

产出：
  1. R: 范围内已分配组列表（E → 各列 disk/phys + rec_no 区间）
  2. 空槽块 → 组间隙对齐 → freed E 列表（区分 freed / 从未分配）
  3. 每盘 phys↔E 单调性（已分配组标定，用于 freed 组匹配）
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
d = json.loads((ROOT / "tools" / "out" / "slots_dump.json").read_text(encoding="utf-8"))
DOM = d["dominant_D"]
t4 = [x for x in d["t4"] if x[1] == DOM]          # [rec_no, D, E, seq, disk, phys]
empty_rec = sorted(d["empty_rec_nos"])
E_LO, E_HI = 11124, 11916                          # R: 卷的组范围（E=4×g, g=2781..2979）

groups = defaultdict(list)
for x in t4:
    groups[x[2]].append(x)
for e in groups:
    groups[e].sort(key=lambda x: x[3])             # 按 seq

# ---- 1. 全范围时序：组实例（rec_no 升序） ----
ginst = []                                          # (E, rec_lo, rec_hi, entries)
for e in sorted(groups, key=lambda e: min(x[0] for x in groups[e])):
    rs = [x[0] for x in groups[e]]
    ginst.append((e, min(rs), max(rs), {x[3]: (x[4], x[5]) for x in groups[e]}))

# ---- 2. R: 范围内的组与空槽 ----
r_groups = [g for g in ginst if E_LO <= g[0] <= E_HI]
print(f"R: 范围已分配组: {len(r_groups)}  E: {[g[0] for g in r_groups]}")

# 空槽块（连续 rec_no）
blocks = []
cur = [empty_rec[0]]
for r in empty_rec[1:]:
    if r == cur[-1] + 1:
        cur.append(r)
    else:
        blocks.append(cur)
        cur = [r]
blocks.append(cur)
print(f"空槽块 {len(blocks)} 个 (共 {len(empty_rec)} 空槽)")

# R: 范围内的空槽（按 rec_no 落在 R: 组时序附近）
r_first = r_groups[0][1] if r_groups else 0
r_last = r_groups[-1][2] if r_groups else 10 ** 9
r_blocks = [b for b in blocks if b[0] >= r_first - 10 and b[-1] <= r_last + 10]
print(f"R: 时序范围内的空槽块: {len(r_blocks)} (槽 {sum(len(b) for b in r_blocks)})")
for b in r_blocks:
    print(f"  空槽块 rec {b[0]}..{b[-1]} ({len(b)} 槽) = {len(b) / 5:.1f} 组")

# ---- 3. freed E 判定：范围 + 有空槽佐证 ----
alloc_e = {g[0] for g in ginst}
freed_e, never_e = [], []
for e in range(E_LO, E_HI + 1, 4):
    if e in alloc_e:
        continue
    # 该 E 的组位置：E/4 → 间隙在哪些已分配组之间
    prev = max((g for g in ginst if g[0] < e), key=lambda g: g[0], default=None)
    nxt = min((g for g in ginst if g[0] > e), key=lambda g: g[0], default=None)
    if prev and nxt:
        span = sum(1 for r in empty_rec if prev[2] < r < nxt[1])
        (freed_e if span > 0 else never_e).append((e, span, prev[0], nxt[0]))
print(f"\nR: 范围未分配 E: {len(freed_e) + len(never_e)}")
print(f"  有空槽佐证 (freed): {len(freed_e)}")
for e, span, p, n in freed_e:
    print(f"    E={e} (g={e // 4}) 间隙空槽 {span} ({span / 5:.1f} 组) 于 E {p}..{n}")
print(f"  无空槽 (从未分配): {len(never_e)}  E: {[x[0] for x in never_e][:20]}")

# ---- 4. 每盘 phys↔E 单调性（R: 范围已分配组） ----
print("\n每盘 phys vs E (R: 范围已分配组):")
for seq in range(5):
    rows = []
    for e, rl, rh, ent in r_groups:
        if seq in ent:
            rows.append((e, ent[seq][0], ent[seq][1]))
    rows.sort()
    disks = defaultdict(list)
    for e, dk, ph in rows:
        disks[dk].append((e, ph))
    for dk, lst in sorted(disks.items()):
        phs = [p for _, p in lst]
        mono = all(a < b for a, b in zip(phs, phs[1:]))
        inv = sum(1 for a, b in zip(phs, phs[1:]) if b <= a)
        print(f"  seq{seq} 盘{dk}: {len(lst)} 组, E {lst[0][0]}..{lst[-1][0]}, "
          f"phys {min(phs)}..{max(phs)}, 严格递增 {mono} (回跳 {inv})")

# ---- 5. 全范围已分配组的 (E→phys) 样本（高位 phys 区） ----
print("\nR: 范围组示例（E, rec区间, 各列盘/phys）:")
for e, rl, rh, ent in r_groups[:5]:
    print(f"  E={e} rec {rl}..{rh}: " + " ".join(f"s{q}=盘{v[0]}/p{v[1]}" for q, v in sorted(ent.items())))
