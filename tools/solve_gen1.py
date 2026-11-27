"""gen-1 参数求解 v2：枚举 L，标准布局推 rin'，检验 C 一致性。

模型：gen-1 = 文件在 LCN' = 224 + L 处的另一份写入（标准布局）。
  文件字节 x → voff' = VOL_BASE + (224+L)×MB + x
  组 g' = voff'//GB；行 rin' = (voff'%GB)//MB；块 j' = (x%MB)//CHUNK
  列 c' = dcols(rin')[j']；slab 内偏移 = rin'×CHUNK + x%CHUNK + C
锚点约束：同一 L 下 12 个锚点的 C 必须相等，且锚点 slab 的列互异。
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
MB = 1 << 20
CHUNK = 1 << 18
GB = 1 << 30
NROWS, NCOLS, GVB = 1024, 5, 4
VOL_BASE = 0x2B77FF00000
LCN0 = 224

a2 = json.loads((ROOT / "tools" / "out" / "anchor_E2.json").read_text(encoding="utf-8"))
hits = a2["hits"]


def data_cols(rin):
    pcol = (NCOLS - 1 - rin) % NCOLS
    return [(pcol + i) % NCOLS for i in range(1, NCOLS)]


sols = []
best = []
for L in range(0, 4096):
    Cs = []
    colmap = defaultdict(set)
    Es = set()
    ok = True
    for x, n, m in hits:
        voff = VOL_BASE + (LCN0 + L) * MB + x
        g = voff // GB
        rin = (voff % GB) // MB
        j = (x % MB) // CHUNK
        dc = data_cols(rin)
        if j >= len(dc):
            ok = False
            break
        colmap[(m["disk"], m["phys"])].add(dc[j])
        Es.add(g * GVB)
        Cs.append(m["off"] - (rin * CHUNK + x % CHUNK))
    if not ok:
        continue
    spread = max(Cs) - min(Cs)
    best.append((spread, L, min(Cs), Es, dict(colmap)))
    if spread == 0 and all(len(c) == 1 for c in colmap.values()) \
            and all(e in range(11124, 11917) for e in Es):
        sols.append(dict(L=L, C=min(Cs), E=sorted(Es),
                         cols={f"{d_}_{p_}": sorted(c) for (d_, p_), c in colmap.items()}))

best.sort(key=lambda t: t[0])
print("C 散布最小的 10 个 L:")
for spread, L, c0, Es, cm in best[:10]:
    print(f"  L={L} (LCN'={LCN0 + L})  C散布={spread}  C0={c0:#x}  E={sorted(Es)}")
print(f"\n完全解 {len(sols)} 个:")
for s in sols:
    print(f"  L={s['L']} C={s['C']:#x} E={s['E']} cols={s['cols']}")

json.dump(sols, open(ROOT / "tools" / "out" / "gen1_params.json", "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print("[+] tools/out/gen1_params.json")
