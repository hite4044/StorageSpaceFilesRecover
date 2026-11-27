"""联合求解旧拷贝的虚拟起点 V0（纯本地，无需管理员）。

输入：anchor_E2.json（12 锚点：X, slab(d,p,off)）、slots_dump.json（freed E 列表）
模型：voff_B(X) = V0 + X（旧拷贝连续写入）
      = group_base(E_B) + row_slab×1MB + k×256KB + sub_slab
枚举 (g₁ = E_B(1)/4, k₁) → V0 → 全锚点验证：
  a. rin == row_slab（行号吻合）
  b. 每个 slab 在所有命中上的列号 c_s 一致（k = dcols(rin).index(c_s)）
  c. E_B ∈ R: 范围 freed E 集合
输出：tools/out/anchor_E3.json
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
GB = 1 << 30
MB = 1 << 20
CHUNK = 1 << 18

a2 = json.loads((ROOT / "tools" / "out" / "anchor_E2.json").read_text(encoding="utf-8"))
hits = a2["hits"]                  # [X, size, m]
vol_base = a2["vol_base"]
NROWS = 1024
NCOLS = 5
GVB = 4

d = json.loads((ROOT / "tools" / "out" / "slots_dump.json").read_text(encoding="utf-8"))
DOM = d["dominant_D"]
alloc_e = {x[2] for x in d["t4"] if x[1] == DOM}
# R: 范围 freed E：未分配且邻域有空槽（简化：未分配即候选，稍后用空槽佐证筛选）
E_LO, E_HI = 11124, 11916
freed_e = sorted(e for e in range(E_LO, E_HI + 1, 4) if e not in alloc_e)
print(f"R: 范围 freed E 候选 {len(freed_e)}")

def data_cols(rin):
    pcol = (NCOLS - 1 - rin) % NCOLS
    return [(pcol + i) % NCOLS for i in range(1, NCOLS)]

solutions = []
for g1 in range(2700, 3010):
    for k1 in range(4):
        row1_global = g1 * NROWS + hits[0][2]["off"] // CHUNK
        V0 = g1 * GVB * (1 << 28) + (hits[0][2]["off"] // CHUNK) * MB \
            + k1 * CHUNK + hits[0][2]["off"] % CHUNK - hits[0][0]
        # 全锚点验证
        ok = True
        col_of_slab = defaultdict(set)
        e_set = set()
        for x, n, m in hits:
            v = V0 + x
            g, rin = v // GB, (v % GB) // MB
            row_slab = m["off"] // CHUNK
            sub_slab = m["off"] % CHUNK
            if rin != row_slab:
                ok = False
                break
            E_b = g * GVB
            e_set.add(E_b)
            sub = v % CHUNK
            if sub != sub_slab:
                ok = False
                break
            k = (v % MB) // CHUNK
            dc = data_cols(rin)
            if k >= len(dc):
                ok = False
                break
            col_of_slab[(m["disk"], m["phys"])].add(dc[k])
        if not ok:
            continue
        if any(len(c) != 1 for c in col_of_slab.values()):
            continue
        sol = dict(V0=V0, g1=g1, k1=k1, E=sorted(e_set),
                   cols={f"{d_}_{p_}": sorted(c) for (d_, p_), c in col_of_slab.items()})
        solutions.append(sol)

print(f"解候选 {len(solutions)}")
for s in solutions[:10]:
    mark = " ★freed" if all(e in freed_e for e in s["E"]) else ""
    print(f"  V0={s['V0']:#x} g1={s['g1']} k1={s['k1']} E={s['E']} "
          f"cols={s['cols']}{mark}")

# 与聚类组对照
gj = json.loads((ROOT / "tools" / "out" / "xor0_groups.json").read_text(encoding="utf-8"))
slab2gi = {}
for gi, g in enumerate(gj["groups"]):
    for s in g["slabs"]:
        slab2gi[(s["disk"], s["phys"])] = gi
anchor_slabs = [tuple(s) for s in a2["slabs"]]
print("\n锚点 slab 的聚类归属:", {str(k): slab2gi.get(k) for k in anchor_slabs})

OUT = ROOT / "tools" / "out" / "anchor_E3.json"
OUT.write_text(json.dumps({"solutions": solutions,
                           "anchor_slabs": [list(s) for s in anchor_slabs],
                           "slab2group": {f"{d_}_{p_}": slab2gi.get((d_, p_))
                                          for d_, p_ in anchor_slabs}},
                          ensure_ascii=False, indent=1), encoding="utf-8")
print(f"[+] {OUT}")
