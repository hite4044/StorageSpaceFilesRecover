"""间隙集合匹配：每个 freed 事件（空槽段）的候选 E 集合分析。

模型：槽数组 = 分配事件时序。两个已分配组事件（E_a, E_b）之间的空槽段，
其 freed 组事件对应 E 区间 [E_a, E_b] 内的未分配 E 值（集合匹配，顺序未知）。
对每个空槽段输出候选 E 集合；统计可唯锁定的数量。
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
GB = 1 << 30
d = json.loads((ROOT / "tools" / "out" / "slots_dump.json").read_text(encoding="utf-8"))
DOM = d["dominant_D"]
t4 = sorted([x for x in d["t4"] if x[1] == DOM], key=lambda x: x[0])  # rec_no 序
empty_rec = sorted(d["empty_rec_nos"])
E_LO, E_HI = 11124, 11916     # R: 范围

# 组事件（已分配）：相同 E 的 5 条记录 → 事件（rec 区间）
gevents = defaultdict(list)
for rec, _, e, seq, dk, ph in t4:
    gevents[e].append(rec)
ginst = []                     # (E, rec_lo, rec_hi) 按 rec_lo 排序
for e, rs in gevents.items():
    ginst.append((e, min(rs), max(rs)))
ginst.sort(key=lambda g: g[1])

# 空槽 → 归属间隙：空槽 rec 落在相邻两个已分配事件的 rec 区间之间
# 用"事件序列"扫描：把已分配事件的 rec 区间视为占用，空槽段 = 间隙
occupied = sorted((lo, hi, e) for e, lo, hi in ginst)
def gap_of(r):
    """返回空槽 rec r 所在间隙的 (E_a, E_b)（按 rec 序相邻的已分配事件）。"""
    prev = None
    for lo, hi, e in occupied:
        if hi < r:
            prev = (e, hi)
        elif lo > r:
            return (prev[0] if prev else None, e)
    return (prev[0] if prev else None, None)

# 连续空槽段
runs = []
cur = [empty_rec[0]]
for r in empty_rec[1:]:
    if r == cur[-1] + 1:
        cur.append(r)
    else:
        runs.append(cur)
        cur = [r]
runs.append(cur)

# 每个空槽段的候选 E 集合
alloc_e = {e for e, _, _ in ginst}
seg_info = []
for run in runs:
    gaps = {gap_of(r) for r in (run[0], run[-1])}
    # 空槽段可能横跨多个间隙（相邻间隙无已分配事件分隔时合并）
    eas = {a for a, b in gaps if a}
    ebs = {b for a, b in gaps if b}
    # 候选 E：段两端间隙界定的区间内的未分配 E
    lo_e = min((e for e in eas), default=None)
    hi_e = min((e for e in ebs), default=None)
    if lo_e is None or hi_e is None:
        continue
    lo_e, hi_e = min(lo_e, hi_e), max(lo_e, hi_e)
    cands = [e for e in range(lo_e, hi_e + 1, 4) if e not in alloc_e]
    n_groups = len(run) / 5
    seg_info.append(dict(rec_lo=run[0], rec_hi=run[-1], slots=len(run),
                         n_groups=n_groups, lo_e=lo_e, hi_e=hi_e,
                         cands=cands))

# R: 范围相关：候选与 R: 范围有交集的段
rseg = [s for s in seg_info if s["cands"] and not (s["hi_e"] < E_LO or s["lo_e"] > E_HI)]
print(f"空槽段 {len(seg_info)} 个；候选含 R: 范围的 {len(rseg)} 个")
rseg.sort(key=lambda s: -len(s["cands"]))
print("\n候选 E 集合大小分布（R: 相关段）:")
hist = defaultdict(int)
for s in rseg:
    rc = [e for e in s["cands"] if E_LO <= e <= E_HI]
    hist[len(rc)] += 1
for k in sorted(hist):
    print(f"  R:范围候选数 {k}: {hist[k]} 段")

print("\n唯锁定/小候选段示例:")
small = [s for s in rseg if 0 < len([e for e in s['cands'] if E_LO <= e <= E_HI]) <= 4]
for s in small[:15]:
    rc = [e for e in s["cands"] if E_LO <= e <= E_HI]
    print(f"  rec {s['rec_lo']}..{s['rec_hi']} ({s['slots']} 槽={s['n_groups']:.1f}组) "
          f"界 E {s['lo_e']}..{s['hi_e']} → R:候选 {rc}")

big = [s for s in rseg if len([e for e in s['cands'] if E_LO <= e <= E_HI]) > 50]
tot_big = sum(len(s['cands']) for s in big)
print(f"\n大候选段(>50) {len(big)} 个，涉及 R:候选 E 合计 {tot_big}")

# 邻接配对假设统计：空槽段后紧跟的已分配事件 E 是否在段候选中
print("\n邻接配对（段后第一事件 E ∈ 候选？）:")
ok_pair = bad_pair = 0
for s in seg_info:
    nxt = min((g for g in ginst if g[1] > s["rec_hi"]), default=None)
    if nxt and s["cands"]:
        if nxt[0] in s["cands"]:
            ok_pair += 1
        else:
            bad_pair += 1
print(f"  ✓ {ok_pair}  ✗ {bad_pair}")

json.dump(seg_info, open(ROOT / "tools" / "out" / "gap_segments.json", "w", encoding="utf-8"),
          ensure_ascii=False)
print("[+] tools/out/gap_segments.json")
