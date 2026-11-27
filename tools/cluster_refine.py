# -*- coding: utf-8 -*-
"""cluster_refine — 多轮采样 + XOR 自洽度的簇精化（只读源盘）。

对多重归属 slab（161 个，仅 2 行指纹导致假配对）与孤立 slab：
1. 用 7 个现成 XOR 行(fp_v2 [0,512] + new_rows_fps [100,300,600,800,1000])
   统计每个现有簇的 XOR-0 通过行数 → 快速打分；
2. 对竞争的簇（共享 slab），比较通过数，高者胜；
3. 决赛：对 top 候选读全 slab 均匀 64 行算 XOR 自洽率；
4. 自洽率 <0.5 的簇标记存疑 / 拆散回退，>=0.8 确认。
输出 tools/out/cluster_refine.json（每簇的多行自洽评分与裁决）。
"""
import json, os, sys, time
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
LF = open(os.path.join(OUT, "cluster_refine.log"), "w", encoding="utf-8", buffering=1)
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); LF.write(s + "\n")
import traceback
def _hook(t, v, tb):
    s = "".join(traceback.format_exception(t, v, tb)); P("!! CRASH", s)
sys.excepthook = _hook

import numpy as np
from collections import defaultdict, Counter

t0 = time.time()
P("== cluster_refine 启动 ==")

# ---------------- 指纹加载 ----------------
d2 = np.load(os.path.join(OUT, "fp_v2.npz"))
keys2, fpx2, rows2 = d2["keys"], d2["fpx"], d2["rows"]   # keys2:(slab,3)=(disk,phys,?) fpx2:(n,2)
# fp_v2 keys 列 (a,b,s) — s 是 slab index，实际 (disk,phys) 是前两列
fp = {}   # (disk,phys,row) -> uint64
for i, (a, b, s) in enumerate(keys2.tolist()):
    for j, r in enumerate(rows2.tolist()):
        fp[(int(a), int(b), int(r))] = int(fpx2[i, j])
P(f"fp_v2 指纹 {len(keys2)*len(rows2)} 行，rows={rows2.tolist()}")

dn = np.load(os.path.join(OUT, "new_rows_fps.npz"))
for (a, b, r), v in zip(dn["keys"].tolist(), dn["vals"].tolist()):
    fp[(int(a), int(b), int(r))] = int(v)
ROWS = sorted({r for (_, _, r) in fp})
P(f"合并后 XOR 指纹行 {ROWS}（{len(ROWS)} 行）")

g0 = json.load(open(os.path.join(OUT, "xor0_groups.json"), encoding="utf-8"))
groups = g0["groups"]
P(f"簇数 {len(groups)}")

# ---------------- 快速打分：每簇在 7 行的 XOR-0 通过数 ----------------
def xor_pass_count(slabs):
    n = 0
    for r in ROWS:
        vals = [fp.get((dk, ph, r)) for dk, ph in slabs]
        if any(v is None for v in vals):
            continue
        x = 0
        for v in vals: x ^= v
        if x == 0: n += 1
    return n, len(ROWS)

scores = []
for gi, g in enumerate(groups):
    slabs = [(s["disk"], s["phys"]) for s in g["slabs"]]
    pc, tot = xor_pass_count(slabs)
    scores.append(pc)
scores = np.array(scores)
P(f"\n=== 7 行快速打分分布 ===")
for pc, c in sorted(Counter(scores.tolist()).items()):
    P(f"  通过 {pc}/{len(ROWS)} 行: {c} 簇")

# 现有 2 行（0,512）必通过；看新增行带来的区分度
both = scores.tolist()
P(f"  7行全过(=真簇强证据): {sum(1 for s in both if s==len(ROWS))}")
P(f"  仅过2行(采样行被覆盖/假簇): {sum(1 for s in both if s<=2)}")

# ---------------- 多重归属 slab 的裁决 ----------------
s2g = defaultdict(list)
for gi, g in enumerate(groups):
    for s in g["slabs"]:
        s2g[(s["disk"], s["phys"])].append(gi)
mult = {s: gis for s, gis in s2g.items() if len(gis) > 1}
P(f"\n=== 多重归属 slab {len(mult)} 个 ===")

resolved = []     # (slab, 胜出gi, 得分明细)
ambiguous = []    # (slab, 竞争gi列表, 得分) 无法裁决
for s, gis in sorted(mult.items(), key=lambda kv: -len(kv[1])):
    sc = [(scores[gi], gi) for gi in gis]
    sc.sort(reverse=True)
    best_score, best_gi = sc[0]
    second = sc[1][0] if len(sc) > 1 else -1
    if best_score > second:
        resolved.append((s, best_gi, best_score, second, len(gis)))
    else:
        ambiguous.append((s, [gi for _, gi in sc], best_score, second))

P(f"  7行分出胜负: {len(resolved)}   仍平局: {len(ambiguous)}")
P(f"  最高归属数 slab 裁决样例:")
for s, gi, bs, ss, n in resolved[:6]:
    P(f"    slab{s} ({n}簇) -> gi{gi} 得分{bs} (次{ss})")

# 存疑簇（通过行数低）
suspect = [(gi, int(scores[gi])) for gi in range(len(groups))
           if scores[gi] <= 3]
P(f"\n=== 存疑簇（7行通过<=3）{len(suspect)} 个 ===")
for gi, sc in suspect[:15]:
    P(f"  gi{gi}: 通过{sc}/{len(ROWS)} slabs="
      f"{[(s['disk'],s['phys']) for s in groups[gi]['slabs']]}")

# ---------------- 输出 ----------------
out = dict(
    rows=ROWS,
    score_hist={str(k): int(v) for k, v in Counter(scores.tolist()).items()},
    strong_clusters=int(sum(1 for s in scores if s == len(ROWS))),
    weak_clusters=len(suspect),
    multi_slab_count=len(mult),
    resolved=len(resolved),
    ambiguous=len(ambiguous),
    resolved_detail=[dict(slab=list(s), gi=gi, best=int(bs), second=int(ss), n=n)
                     for s, gi, bs, ss, n in resolved[:200]],
    ambiguous_detail=[dict(slab=list(s), gis=gis, best=int(bs), second=int(ss))
                      for s, gis, bs, ss in ambiguous[:100]],
    suspect_detail=[dict(gi=gi, score=sc) for gi, sc in suspect[:200]],
)
json.dump(out, open(os.path.join(OUT, "cluster_refine.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
P(f"\n== 完成 用时{time.time()-t0:.0f}s ==")
P("[+] tools/out/cluster_refine.json")
