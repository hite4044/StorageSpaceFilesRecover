"""组↔E 锚定：用已导出 mkv 的内嵌 JPEG 与收割 JPEG 的 hash 匹配 + MFT runs 反解 E。

流程：
  1. 引擎扫描 → 找到 mkv 条目（MFT runs + R: 分区虚拟基址）
  2. 在导出的 mkv 字节流中雕刻 FFD8FF..FFD9 段，sha256[:16] 与收割表匹配
  3. 每个命中：文件偏移 X → 簇 → LCN → 全局行 → row_in_group → E = 4×(行//1024)
     交叉验证：slab 偏移 Y // 256KB 应等于 row_in_group；Y % 256KB 应等于 sub
  4. 命中 slab 与 xor0_groups.json 干净组比对 → 把 E 锚定到聚类组

需要管理员权限。输出 tools/out/anchor_E.json。
"""
import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / "tools" / "out" / "anchor_E.json"
MKV = "实况 2026-01-24 19-45-30.mkv"


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    t0 = time.time()
    from ssrecover.engine import RecoveryEngine
    from ssrecover import layout as lay

    exp = json.loads((ROOT / "tools" / "out" / "export_mapped.json").read_text(encoding="utf-8"))
    mkv_path = next((o for o in exp["outputs"] if Path(o).name == MKV), None)
    if mkv_path is None or not Path(mkv_path).exists():
        print(f"!! 找不到导出的 {MKV}")
        return 1
    har = json.loads((ROOT / "tools" / "out" / "harvest.json").read_text(encoding="utf-8"))
    hmap = {h["hash"]: h for h in har["results"]}

    engine = RecoveryEngine(error_sink=lambda rec: None)
    print("== 扫描池 ==")
    pool = engine.scan_local_pool()
    vd = next(v for v in pool.virtual_disks if v.windows_vd_number is not None)
    print(f"vd cols={vd.ncols} group_vblocks={vd.group_vblocks} rows={vd.rows}")
    print("== 打开卷/扫描文件系统 ==")
    target = next(p for p in engine.partitions if p.drive_letter == "R")
    vol_base = target.offset_vd
    print(f"R: 分区虚拟基址 {vol_base:#x} ({vol_base / 2 ** 40:.3f} TiB)")
    vol = engine.open_volume(vd, target)
    entries, stats = engine.scan_filesystem()
    ent = next((e for e in entries if e.name == MKV and e.deleted), None)
    if ent is None:
        ent = next((e for e in entries if e.name == MKV), None)
    if ent is None or not ent.runs:
        print("!! 找不到 mkv 或无 runs")
        return 1
    print(f"mkv: {ent.path!r} size {ent.size} runs {len(ent.runs)}")
    for r in ent.runs[:8]:
        print(f"  run lcn={r.lcn} clusters={r.clusters}")

    # 簇 → voff：LCN 为卷内绝对簇号（1MB 簇）
    def file_off_to_rowinfo(x: int):
        c = x // (1 << 20)
        run_acc = 0
        for r in ent.runs:
            if r.lcn < 0:
                run_acc += r.clusters
                continue
            if c < run_acc + r.clusters:
                lcn_abs = r.lcn + (c - run_acc)
                voff = vol_base + lcn_abs * (1 << 20) + (x % (1 << 20))
                row = voff // (1 << 20)
                rin = row % vd.rows
                g = row // vd.rows
                E = g * vd.group_vblocks
                j = (voff % (1 << 20)) // 0x40000
                sub = voff % 0x40000
                dcols = lay.data_cols_of(vd, rin)
                col = dcols[j] if j < len(dcols) else -1
                return dict(E=E, row=row, rin=rin, j=j, sub=sub, col=col,
                            lcn=lcn_abs, voff=voff)
            run_acc += r.clusters
        return None

    # 雕刻 mkv 内嵌 JPEG
    data = Path(mkv_path).read_bytes()
    print(f"mkv 导出文件 {len(data)} 字节，雕刻内嵌 JPEG…")
    hits = []
    start = 0
    while True:
        i = data.find(b"\xff\xd8\xff", start)
        if i < 0:
            break
        j = data.find(b"\xff\xd9", i + 3)
        if j < 0:
            break
        n = j + 2 - i
        if n >= 100 * 1024:
            h = hashlib.sha256(data[i:j + 2]).hexdigest()[:16]
            m = hmap.get(h)
            if m:
                ri = file_off_to_rowinfo(i)
                hits.append(dict(file_off=i, size=n, hash=h, slab=m, rowinfo=ri))
            start = j + 2
        else:
            start = i + 3
    print(f"内嵌段命中 {len(hits)}")

    # 汇总 E 锚点 + 交叉验证
    print("\n== 锚点明细 ==")
    anchors = {}
    ok_cross = 0
    for h in hits:
        ri, m = h["rowinfo"], h["slab"]
        y = m["off"]
        rin_slab = y // 0x40000
        sub_slab = y % 0x40000
        cross = (rin_slab == ri["rin"]) and (sub_slab == ri["sub"])
        ok_cross += cross
        col_d, col_p = None, None
        for q, (dk, ph) in (vd.groups.get(ri["E"]).entries.items() if vd.groups.get(ri["E"]) else []):
            pass
        print(f"  文件内 {h['file_off']:#010x} → E={ri['E']} (g={ri['E'] // 4}) 行rin={ri['rin']} "
              f"块j={ri['j']} 列={ri['col']} sub={ri['sub']:#x} | slab 盘{m['disk']}/p{m['phys']} "
              f"@{y:#x} (行{rin_slab}, sub {sub_slab:#x}) 交叉验证 {'✓' if cross else '✗'}")
        key = (m["disk"], m["phys"])
        anchors.setdefault(key, set()).add(ri["E"])
        anchors.setdefault(("E_only", ri["E"]), set()).add(key)
    print(f"\n交叉验证通过 {ok_cross}/{len(hits)}")
    print("\nslab → E 候选:")
    for k, v in anchors.items():
        if isinstance(k, tuple) and len(k) == 2 and isinstance(k[0], int):
            print(f"  盘{k[0]}/p{k[1]} → E {sorted(v)}")

    # 命中 slab 在聚类干净组中的归属
    print("\n== 与聚类组对照 ==")
    gj = json.loads((ROOT / "tools" / "out" / "xor0_groups.json").read_text(encoding="utf-8"))
    slab2gi = {}
    for gi, g in enumerate(gj["groups"]):
        for s in g["slabs"]:
            slab2gi[(s["disk"], s["phys"])] = gi
    out_recs = []
    for h in hits:
        m, ri = h["slab"], h["rowinfo"]
        key = (m["disk"], m["phys"])
        gi = slab2gi.get(key)
        rec = dict(file_off=h["file_off"], size=h["size"], disk=m["disk"], phys=m["phys"],
                   slab_off=m["off"], E=ri["E"], row=ri["row"], rin=ri["rin"],
                   chunk_j=ri["j"], sub=ri["sub"], col=ri["col"], group_index=gi)
        out_recs.append(rec)
        if gi is not None:
            g = gj["groups"][gi]
            print(f"  盘{key[0]}/p{key[1]} ∈ 聚类组#{gi} (盘{sorted(s['disk'] for s in g['slabs'])}) "
                  f"→ 锚定 E={ri['E']}")
        else:
            print(f"  盘{key[0]}/p{key[1]} 不在聚类组中!!")

    OUT.write_text(json.dumps({
        "vol_base": vol_base, "mkv": MKV, "hits": len(hits),
        "anchors": out_recs,
        "slab2E": {f"{d}_{p}": sorted(es) for (d, p), es in anchors.items()
                   if isinstance(d, int)},
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n[+] {OUT} ({time.time() - t0:.0f}s)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BaseException:
        import traceback
        print(traceback.format_exc(), file=sys.stderr)
        sys.exit(2)
