# -*- coding: utf-8 -*-
"""analyze_state.py — 当前组恢复状态 + 文件492 corruption 定位（只读）。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
GB = 1 << 30
MB = 1 << 20
GVB = 4
VOL_BASE = 0x2B77FF00000

# ---- 1. 汇总所有绑定 ----
bind_E = {}   # E -> (gi, src)
def add(fn, key):
    d = json.load(open(os.path.join(OUT, fn), encoding="utf-8"))
    sec = d.get(key, {})
    for k, rec in sec.items():
        E = rec.get("E")
        if E is not None:
            src = rec.get("src", fn.replace("group_maps_", "").replace(".json", ""))
            bind_E.setdefault(E, (int(k), src))
add("group_maps_solved.json", "full")
add("group_maps_solved.json", "solved")
add("group_maps_chain.json", "solved")
add("group_maps_tail.json", "solved")
add("group_maps_pocfix.json", "solved")
print("绑定 E 总数(去重):", len(bind_E))

# ---- 2. 已删除文件使用的 E ----
scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))
file_E = {}
for e in scan["entries"]:
    runs = e.get("lcn_runs") or []
    if not runs:
        continue
    Es = set()
    for lcn, cnt in runs:
        v0 = VOL_BASE + lcn * MB
        v1 = v0 + cnt * MB - 1
        for E in range((v0 // GB) * GVB, (v1 // GB) * GVB + 1):
            Es.add(E)
    file_E[e.get("name", "?")] = Es
need_E = set().union(*file_E.values())
print("已删除文件使用 E 总数:", len(need_E))
got_E = need_E & set(bind_E)
print("其中已绑定:", len(got_E), f"({len(got_E)/len(need_E)*100:.1f}%)")
print("未绑定:", len(need_E - set(bind_E)))

# ---- 3. 文件级覆盖率 ----
full = [n for n, Es in file_E.items() if Es and Es <= set(bind_E)]
part = [n for n, Es in file_E.items() if Es and (Es & set(bind_E)) and not (Es <= set(bind_E))]
none = [n for n, Es in file_E.items() if Es and not (Es & set(bind_E))]
print(f"文件级: 全组绑定 {len(full)} / 部分 {len(part)} / 全无 {len(none)}")

# ---- 4. 文件 492 专项 ----
tgt = [n for n in file_E if "2026-01-24 19-45-30" in n]
for n in tgt:
    Es = sorted(file_E[n])
    print("\n=== 文件:", n)
    print("  使用 E:", Es, f"(共{len(Es)}组)")
    print("  绑定情况:")
    for E in Es:
        b = bind_E.get(E)
        print(f"    E={E}: {'绑定 '+str(b) if b else '未绑定 <<<<'}")
    e = next(x for x in scan["entries"] if x.get("name") == n)
    print("  lcn_runs:", e["lcn_runs"][:8], "size=", e.get("size"))

# ---- 5. 未绑定 E 的分布 ----
missing = sorted(need_E - set(bind_E))
print("\n未绑定 E 列表(前40):", missing[:40])
