"""尺寸精确匹配：收割片段 == 删除文件尺寸 → 整文件收割 → 组的 E 直接锁定。

原理：整文件收割片段以 FFD8（文件偏移 0）开始 → 片段起始 slab 行 = 文件头行 rin_h。
F 的 runs 给出头簇 (E_h, rin_h)（确定性）→ 包含该 slab 的组 E = E_h。
pending 修正：P' = off - rin_h×256KB，须 ∈ [0, 30MB)。
"""
import json
import sys
from collections import defaultdict, Counter
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
GB, MB, CHUNK = 1 << 30, 1 << 20, 1 << 18
NROWS, NCOLS, GVB = 1024, 5, 4
VOL_BASE = 0x2B77FF00000
MAXPENDING = 30 * MB

scan = json.loads((ROOT / "tools" / "out" / "r_scan.json").read_text(encoding="utf-8"))
deleted = [e for e in scan["entries"]
           if e.get("deleted") and not e.get("is_dir") and e.get("size") and e.get("lcn_runs")]
by_size = defaultdict(list)
for e in deleted:
    by_size[e["size"]].append(e)
print(f"删除文件 {len(deleted)}, 唯一尺寸 {len(by_size)}")

har = json.loads((ROOT / "tools" / "out" / "harvest.json").read_text(encoding="utf-8"))["results"]
print(f"收割 {len(har)} 片")


def data_cols(rin):
    pcol = (NCOLS - 1 - rin) % NCOLS
    return [(pcol + i) % NCOLS for i in range(1, NCOLS)]


def head_of(e):
    """头簇 (E, rin, lcn0)。"""
    lcn0 = e["lcn_runs"][0][0]
    voff = VOL_BASE + lcn0 * MB
    g, rin = voff // GB, (voff % GB) // MB
    return g * GVB, rin, lcn0


pins = []
seen_refs = set()
multi_size = 0
for m in har:
    cands = by_size.get(m["size"], [])
    if not cands:
        continue
    if len(cands) > 1:
        multi_size += 1
        continue
    e = cands[0]
    if not e.get("lcn_runs"):
        continue
    E_h, rin_h, lcn0 = head_of(e)
    Pp = m["off"] - rin_h * CHUNK
    if not (0 <= Pp < MAXPENDING):
        continue
    if e["ref"] in seen_refs:
        continue
    seen_refs.add(e["ref"])
    col = data_cols(rin_h)[0]
    pins.append(dict(ref=e["ref"], name=e["name"], size=e["size"], disk=m["disk"],
                     phys=m["phys"], off=m["off"], Pp=Pp, rin_h=rin_h, E=E_h, col=col,
                     lcn0=lcn0, hash=m["hash"]))

print(f"\n尺寸唯一匹配 + pending 合理的 pin: {len(pins)}（另有同尺寸多候选 {multi_size} 片跳过）")
for p in pins[:15]:
    print(f"  {p['name'][:40]} {p['size'] / 1e6:.2f}MB → 盘{p['disk']}/p{p['phys']} "
          f"E={p['E']} rin_h={p['rin_h']} col={p['col']} P'={p['Pp']:#x}")
es = Counter(p["E"] for p in pins)
print("pin 的 E 分布:", dict(sorted(es.items())))
slabs = sorted({(p["disk"], p["phys"]) for p in pins})
print(f"涉及 slab {len(slabs)} 个")

json.dump(pins, open(ROOT / "tools" / "out" / "size_pins.json", "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print("[+] tools/out/size_pins.json")
