"""验证 xor0_groups.json 的结构假设（为提取阶段铺路）：
  1. 每组 5 盘互异
  2. 每组 5 slab 是否共享同一 phys（条带组在 5 盘上的同一 slab 号）
  3. 组的 phys 分布 → 与行区间的线性对应
  4. 覆盖率：组内 slab 并集 vs 候选总数
"""
import json
import sys
from pathlib import Path
from collections import Counter

import numpy as np

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
gj = json.loads((ROOT / "tools" / "out" / "xor0_groups.json").read_text(encoding="utf-8"))
groups = gj["groups"]
print(f"组数 {gj['count']}, 行 {gj['row']}, 候选 {gj['candidates']}")

bad_disk = same_phys = diff_phys = 0
phys_counter = Counter()
disk_combos = Counter()
slabs_seen = set()
phys_sets = []
for g in groups:
    disks = tuple(s["disk"] for s in g["slabs"])
    if len(set(disks)) != 5:
        bad_disk += 1
    disk_combos[tuple(sorted(disks))] += 1
    phs = {s["phys"] for s in g["slabs"]}
    phys_sets.append(phs)
    if len(phs) == 1:
        same_phys += 1
    else:
        diff_phys += 1
    for s in g["slabs"]:
        slabs_seen.add((s["disk"], s["phys"]))
    phys_counter[next(iter(phs)) if len(phs) == 1 else -1] += 1

print(f"5盘互异异常: {bad_disk}")
print(f"phys 一致组: {same_phys}  phys 不一致组: {diff_phys}")
if diff_phys:
    for g, phs in zip(groups, phys_sets):
        if len(phs) != 1:
            print(f"  示例: {[(s['disk'], s['phys']) for s in g['slabs']]}")
            break
print(f"覆盖 slab: {len(slabs_seen)} / 候选 {gj['candidates']} ({100 * len(slabs_seen) / gj['candidates']:.1f}%)")

same = sorted(p for p in phys_counter if p >= 0)
if same:
    ps = np.array(same)
    print(f"phys 范围: {ps.min()}..{ps.max()}  缺口数: {int(((ps[1:] - ps[:-1]) > 1).sum())}")
    print(f"phys 最小 20 个: {same[:20]}")
    print(f"phys 最大 5 个: {same[-5:]}")
d = sorted(disk_combos.items(), key=lambda x: -x[1])[:3]
print("出现最多的盘组合:", d)
