"""验证池分配的 phys 时序单调性（freed 组 E 反插值的前提）。

事实核查：
  1. 已分配组按 rec_no 排序后，每盘的 phys 序列是否严格递增
  2. E 随 rec_no 的单调违例位置
  3. (E → 每盘 phys) 的可反演性：每盘 phys 集合是否与 E 一一对应趋势
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
d = json.loads((ROOT / "tools" / "out" / "slots_dump.json").read_text(encoding="utf-8"))
DOM = d["dominant_D"]
t4 = [x for x in d["t4"] if x[1] == DOM]

groups = defaultdict(dict)          # E → seq → (rec_no, disk, phys)
for rec, _, e, seq, dk, ph in t4:
    groups[e][seq] = (rec, dk, ph)
gstarts = sorted(groups, key=lambda e: min(r for r, _, _ in groups[e].values()))  # rec_no 序

# ---- 1. 每盘 phys 时序单调性 ----
print("== 每盘 phys 按 rec_no 序 ==")
for dk_target in sorted({v[1] for g in groups.values() for v in g.values()}):
    seqs = []
    for e in gstarts:
        for seq, (rec, dk, ph) in groups[e].items():
            if dk == dk_target:
                seqs.append((rec, e, seq, ph))
    seqs.sort()
    phs = [p for _, _, _, p in seqs]
    inc = sum(1 for a, b in zip(phs, phs[1:]) if b > a)
    eq = sum(1 for a, b in zip(phs, phs[1:]) if b == a)
    dec = sum(1 for a, b in zip(phs, phs[1:]) if b < a)
    print(f"  盘{dk_target}: {len(seqs)} 组  递增 {inc}  相等 {eq}  回跳 {dec}  "
          f"phys {min(phs)}..{max(phs)}")

# ---- 2. E 单调违例 ----
print("\n== E(rec_no 序) 违例 ==")
bad = []
prev_e = None
for e in gstarts:
    if prev_e is not None and e <= prev_e:
        bad.append((prev_e, e))
    prev_e = e
print(f"违例 {len(bad)} 处: {bad[:15]}")

# ---- 3. phys↔E 反演可行性：每盘 (E, phys) 散点抽样 ----
print("\n== 盘195/盘1 的 (E, phys) 抽样（按 E 序） ==")
for dk_target in (195, 1):
    pts = []
    for e in sorted(groups):
        for seq, (rec, dk, ph) in groups[e].items():
            if dk == dk_target:
                pts.append((e, ph, rec))
    pts.sort()
    step = max(1, len(pts) // 25)
    samp = pts[::step]
    print(f"  盘{dk_target} ({len(pts)} 组): " + " ".join(f"{e}:{p}" for e, p, _ in samp[:25]))
