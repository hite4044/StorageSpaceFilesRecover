"""本地头交叉引用分析（无需管理员）：
文件头(E,rin) ← r_scan.json 的 lcn_runs；魔数查索引；slab→组 ← 聚类。
统计：完整列映射组数、E 覆盖、列映射构成、冲突。
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
MB = 1 << 20
GB = 1 << 30
NROWS, NCOLS, GVB = 1024, 5, 4
VOL_BASE = 0x2B77FF00000

EXT_MAGIC = {"jpg": 0x1, "mkv": 0x2, "dng": 0x4, "tiff_le": 0x4,
             "par2": 0x10, "zip": 0x8, "mp4": 0x20}


def data_cols(rin):
    pcol = (NCOLS - 1 - rin) % NCOLS
    return [(pcol + i) % NCOLS for i in range(1, NCOLS)]


def main():
    # 索引
    slab_mag = {}
    for f in sorted((ROOT / "tools" / "out" / "content_index").glob("disk_*.npz")):
        d = np.load(f)
        disk_id = int(f.stem.split("_")[1])
        for si, ph in enumerate(d["slabs"]):
            slab_mag[(disk_id, int(ph))] = d["mag"][si].copy()
    print(f"索引 slab {len(slab_mag)}")
    print(f"非零魔数块总数: {sum(int((m != 0).sum()) for m in slab_mag.values())}")

    # 聚类组
    gj = json.loads((ROOT / "tools" / "out" / "xor0_groups.json").read_text(encoding="utf-8"))
    slab2groups = defaultdict(list)
    for gi, g in enumerate(gj["groups"]):
        for s in g["slabs"]:
            slab2groups[(s["disk"], s["phys"])].append(gi)

    # 删除文件
    scan = json.loads((ROOT / "tools" / "out" / "r_scan.json").read_text(encoding="utf-8"))
    deleted = [e for e in scan["entries"]
               if e.get("deleted") and not e.get("is_dir") and e.get("size") and e.get("lcn_runs")]

    # 魔数索引
    magic_index = defaultdict(list)
    for s, mag in slab_mag.items():
        for rin in np.nonzero(mag)[0]:
            magic_index[(int(rin), int(mag[rin]))].append(s)
    print(f"魔数索引键数: {len(magic_index)}")

    # 头交叉引用
    group_col = defaultdict(dict)
    group_E = {}
    group_files = defaultdict(list)
    no_magic = no_head = xref = 0
    conflicts = []
    per_ext = defaultdict(lambda: [0, 0, 0])   # ext → [总数, 有头, 进完整组]
    for e in deleted:
        ext = e["name"].rsplit(".", 1)[-1].lower() if "." in e["name"] else ""
        flag = EXT_MAGIC.get(ext)
        if flag is None:
            no_magic += 1
            continue
        lcn0 = e["lcn_runs"][0][0]
        voff_h = VOL_BASE + lcn0 * MB
        E_h = (voff_h // GB) * GVB
        rin_h = (voff_h % GB) // MB
        col_h = data_cols(rin_h)[0]
        per_ext[ext][0] += 1
        cands = magic_index.get((rin_h, flag), [])
        if not cands:
            no_head += 1
            continue
        per_ext[ext][1] += 1
        for s in cands:
            for gi in slab2groups.get(s, []):
                prev = group_col[gi].get(col_h)
                if prev is None:
                    group_col[gi][col_h] = s
                    if gi in group_E and group_E[gi] != E_h:
                        conflicts.append(dict(gi=gi, E1=group_E[gi], E2=E_h))
                    group_E.setdefault(gi, E_h)
                    group_files[gi].append(e)
                    xref += 1
                elif prev == s:
                    group_files[gi].append(e)

    full_groups = {gi: m for gi, m in group_col.items()
                   if len(m) == NCOLS and all(isinstance(k, int) for k in m)}
    print(f"\n头引用: {xref}  有头组 {len(group_col)}  完整列映射组 {len(full_groups)}  "
          f"无魔数 {no_magic}  头未找到 {no_head}  冲突 {len(conflicts)}")
    for ext, (tot, headed, _) in sorted(per_ext.items()):
        print(f"  {ext}: 总 {tot}  有头候选 {headed}")
    if conflicts:
        print(f"冲突样例: {conflicts[:5]}")

    # 组的列映射构成
    from collections import Counter
    shapes = Counter(tuple(sorted(m.keys())) for m in group_col.values())
    print(f"\n列映射构成（列集合 → 组数）:")
    for shape, n in shapes.most_common(10):
        print(f"  {shape}: {n} 组")
    partial = {gi: m for gi, m in group_col.items() if gi not in full_groups}
    print(f"不完整组 {len(partial)}: 列数分布 {dict(Counter(len(m) for m in partial.values()))}")

    # E 覆盖
    E_of_full = {gi: group_E[gi] for gi in full_groups}
    print(f"\n完整组的 E 分布: {sorted(set(E_of_full.values()))}")
    # R: 范围
    r_e = [E for E in set(E_of_full.values()) if 11124 <= E <= 11916]
    print(f"R: 范围内 (11124..11916): {len(r_e)} 个 E")

    # 有多少删除文件可被完整组覆盖
    covered_files = 0
    for e in deleted:
        ext = e["name"].rsplit(".", 1)[-1].lower() if "." in e["name"] else ""
        if EXT_MAGIC.get(ext) is None or not e.get("lcn_runs"):
            continue
        eset = set()
        for lcn, cl in e["lcn_runs"]:
            for c in range(cl):
                voff = VOL_BASE + (lcn + c) * MB
                eset.add((voff // GB) * GVB)
        full_E = set(E_of_full.values())
        if eset & full_E:
            covered_files += 1
    print(f"\n文件 E 集合与完整组 E 有交集的文件: {covered_files}/{len(deleted)}")

    # 保存组映射供提取器使用
    out = dict(
        group_col={str(gi): {str(k): [s[0], s[1]] for k, s in m.items()}
                   for gi, m in full_groups.items()},
        group_E={str(gi): E for gi, E in E_of_full.items()})
    (ROOT / "tools" / "out" / "group_maps.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("[+] tools/out/group_maps.json")


if __name__ == "__main__":
    main()
