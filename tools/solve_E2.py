"""用修正后的 slab 偏移（扣除 harvest pending 结转）重解 V0 + 簇对齐约束。

关键修正：harvest 的 off 在跨 slab 结转时包含 pending 长度 P。
  12 个锚点的 off 均含 P = 0xD7F000（由恒定 +54 行/-0x1000 sub 反推）。
  true_off = off - P → row = rin、sub = computed sub（标准模型精确吻合）。

簇对齐约束：文件起点必须 1MB 对齐 → (V0 - X_1) mod 1MB == 0
  → 唯一确定 g1 → E_B = 4×g1 → 与"双世代"模型对照（E_B 应 = mkv 的 E=11128）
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
NROWS, NCOLS, GVB = 1024, 5, 4

a2 = json.loads((ROOT / "tools" / "out" / "anchor_E2.json").read_text(encoding="utf-8"))
hits = a2["hits"]
vol_base = a2["vol_base"]

P = 0xD7F000     # pending 结转长度（12 锚点恒定偏移）
for x, n, m in hits:
    m["true_off"] = m["off"] - P

def data_cols(rin):
    pcol = (NCOLS - 1 - rin) % NCOLS
    return [(pcol + i) % NCOLS for i in range(1, NCOLS)]

print("== 修正后锚点 (row_slab, sub_slab) vs 计算 (rin, sub) ==")
# mkv: lcn=224 → voff = vol_base + (224 + X//1MB)×1MB + X%1MB
LCN0 = 224
ok_all = True
for x, n, m in hits:
    v = vol_base + (LCN0 + x // MB) * MB + x % MB
    rin, sub = (v % GB) // MB, v % CHUNK
    row_slab = m["true_off"] // CHUNK
    sub_slab = m["true_off"] % CHUNK
    ok = (rin == row_slab and sub == sub_slab)
    ok_all &= ok
    print(f"  X={x:#010x} rin={rin} row_slab={row_slab} sub={sub:#x} "
          f"sub_slab={sub_slab:#x} {'✓' if ok else '✗'}")
print(f"全部吻合: {ok_all}")

# 簇对齐求解：V0 = vol_base + LCN_B×1MB + 0 起点（X 是文件内偏移 → voff = V0 + X）
# (V0 - X_1) ≡ 0 (mod 1MB) 且 V0 + X_1 = group_base(E_B) + row_slab_1×1MB + k1×256KB + sub_slab_1
# 枚举 E_B ∈ [11124..11916 step4] × k1 ∈ 0..3
print("\n== 簇对齐求解 ==")
sols = []
x1, m1 = hits[0][0], hits[0][2]
row1 = m1["true_off"] // CHUNK
sub1 = m1["true_off"] % CHUNK
for E_b in range(11124, 11916 + 1, 4):
    gb = E_b * (1 << 28)
    # V0 + X_1 = gb + row1×1MB + k1×256KB + sub1
    for k1 in range(4):
        V0 = gb + row1 * MB + k1 * CHUNK + sub1 - x1
        if (V0 - x1) % MB:
            continue
        # 全锚点验证
        ok = True
        cols = defaultdict(set)
        e_set = set()
        for x, n, m in hits:
            v = V0 + x
            g, rin = v // GB, (v % GB) // MB
            rs, ss = m["true_off"] // CHUNK, m["true_off"] % CHUNK
            if rin != rs or v % CHUNK != ss:
                ok = False
                break
            e_set.add(g * GVB)
            k = (v % MB) // CHUNK
            dc = data_cols(rin)
            if k >= len(dc):
                ok = False
                break
            cols[(m["disk"], m["phys"])].add(dc[k])
        if ok and all(len(c) == 1 for c in cols.values()):
            sols.append(dict(V0=V0, E=sorted(e_set), LCN_B=(V0 - vol_base) // MB,
                             cols={f"{d_}_{p_}": sorted(c) for (d_, p_), c in cols.items()}))
print(f"解 {len(sols)} 个:")
for s in sols:
    print(f"  V0={s['V0']:#x} LCN_B={s['LCN_B']} E={s['E']} cols={s['cols']}")

# 与 mkv 的当前 E（=11128）对照
if sols:
    es = set(tuple(s["E"]) for s in sols)
    print(f"\nE_B 候选集合: {es}")
    print("mkv 当前映射 E=11128 → 双世代模型", "成立 ✓" if (11128,) in es else "需再验证")

OUT = ROOT / "tools" / "out" / "anchor_E4.json"
OUT.write_text(json.dumps({"solutions": sols, "pending": P}, ensure_ascii=False, indent=1),
               encoding="utf-8")
print(f"[+] {OUT}")
