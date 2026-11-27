# -*- coding: utf-8 -*-
"""analyze_rerun.py — 判断重跑提取是否有收益（纯分析，只读）。

核心问题：recheck 40 组 changed=False（colmap 内容没变），唯一变量是
信任度从 score=1 提到 95。这会不会改变 E→组的选择（e2group.setdefault），
从而让某些文件用上不同的 colmap？

分析：
1. 复现 extract_session 的信任度表（旧 vs 新含 recheck）。
2. 对每个 E，比较排序后第一个 gi（e2group 选中的组）。
3. 若选中者变化且 colmap 不同 → 该 E 下文件会重导出不同内容 → 有收益。
"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")

def load(fn):
    p = os.path.join(OUT, fn)
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}

sb = load("group_maps_solved.json")
tb = load("group_maps_tail.json")
pf = load("group_maps_pocfix.json")
cb = load("group_maps_chain.json")
rc = load("group_maps_recheck.json")

# 构建 gi -> (E, colmap_tuple, src, base_trust)
groups = {}   # gi -> dict
def add(gi, E, colmap, src, trust):
    d = groups.setdefault(gi, dict(E=None, cm=None, src=src, trust=0))
    if E is not None:
        d["E"] = E
    if colmap is not None:
        d["cm"] = {int(c): tuple(s) for c, s in colmap.items()}
    d["trust"] = max(d["trust"], trust)

for k, r in list(sb.get("full", {}).items()) + list(sb.get("solved", {}).items()):
    add(int(k), r.get("E"), r.get("colmap"), "full" if k in sb.get("full", {}) else "solved",
        99 if k in sb.get("full", {}) else r.get("score", 0))
for k, r in tb.get("solved", {}).items():
    add(int(k), r.get("E"), r.get("colmap"), "tail", 90)
for k, r in pf.get("solved", {}).items():
    add(int(k), r.get("E"), r.get("colmap"), "pocfix", 85)
for k, r in cb.get("solved", {}).items():
    add(int(k), r.get("E"), r.get("colmap"), "chain", 92)

# recheck 信任度（模拟合并）
recheck_gi = set()
for k, r in rc.get("solved", {}).items():
    gi = int(k)
    recheck_gi.add(gi)
    add(gi, r.get("E"), r.get("colmap"), "recheck", 2)
    if gi in groups:
        groups[gi]["trust"] = max(groups[gi]["trust"], 2) if groups[gi]["trust"] < 2 else groups[gi]["trust"]
        groups[gi]["recheck"] = True

# 只保留完整5列组
full = {gi: d for gi, d in groups.items() if d["cm"] and len(d["cm"]) == 5 and d["E"] is not None}

def e2group(trust_map):
    """复现 e2group.setdefault：按信任度降序排序，同E取第一个。"""
    order = sorted(full.items(), key=lambda kv: -trust_map.get(kv[0], 0))
    out = {}
    for gi, d in order:
        out.setdefault(d["E"], gi)
    return out

# 旧信任度 = 去掉 recheck 的95提升（回退到基础信任度）
base_trust = {}
for gi, d in full.items():
    # 重算：若无 recheck，信任度为该 gi 的非 recheck 来源最高值
    t = 0
    if gi in recheck_gi:
        # 从原始来源重算
        for k, r in list(sb.get("full", {}).items()) + list(sb.get("solved", {}).items()):
            if int(k) == gi:
                t = max(t, 99 if k in sb.get("full", {}) else r.get("score", 0))
        for k, r in tb.get("solved", {}).items():
            if int(k) == gi: t = max(t, 90)
        for k, r in pf.get("solved", {}).items():
            if int(k) == gi: t = max(t, 85)
        for k, r in cb.get("solved", {}).items():
            if int(k) == gi: t = max(t, 92)
    else:
        t = d["trust"]
    base_trust[gi] = t

new_trust = {gi: d["trust"] for gi, d in full.items()}
old = e2group(base_trust)
new = e2group(new_trust)

changed = []
for E in set(old) | set(new):
    og, ng = old.get(E), new.get(E)
    if og != ng:
        changed.append((E, og, ng))

print(f"完整组 {len(full)}  重新绑定组(recheck) {len(recheck_gi)}")
print(f"E→组变化数: {len(changed)}")
for E, og, ng in sorted(changed):
    ocm = full[og]["cm"] if og in full else None
    ncm = full[ng]["cm"] if ng in full else None
    same = ocm == ncm
    print(f"  E{E}: 旧gi{og}(trust{base_trust.get(og)}) → 新gi{ng}(trust{new_trust.get(ng)}) "
          f"colmap{'相同' if same else '不同<<<有收益'}")
    if not same:
        print(f"      旧cm={ocm}")
        print(f"      新cm={ncm}")

# 这些E下有文件使用吗
scan = load("r_scan.json")
GB, MB, GVB, VB = 1<<30, 1<<20, 4, 0x2B77FF00000
for E, og, ng in sorted(changed):
    ocm = full[og]["cm"] if og in full else None
    ncm = full[ng]["cm"] if ng in full else None
    if ocm == ncm:
        continue
    hits = []
    for e in scan.get("entries", []):
        for r in e.get("lcn_runs", []):
            if r[0] < 0: continue
            for c in range(r[1]):
                if ((VB + (r[0]+c)*MB)//GB)*GVB == E:
                    hits.append(e.get("name","")[:40]); break
            else:
                continue
            break
    print(f"  E{E} 涉及文件 {len(hits)}: {hits[:5]}")
