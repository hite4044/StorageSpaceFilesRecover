"""联合求解 freed 组的 E：用 mkv 的两个写入世代 + 12 个 JPEG 锚点。

模型：
  旧拷贝（freed slab 内容）= 同一录像的另一次保存，其文件容器头长与导出版差 δ 字节，
  数据位于 LCN_B 起的簇（可能跨组）。对每个锚点：
    voff_B = vol_base + LCN_B×1MB + ((X + δ) mod 1MB)
    voff_B = group_base(E_B) + row_slab×1MB + k_s×256KB + sub_slab
  其中 k_s = dcols(row_slab) 中该 slab 列 c_s 的位置。
  约束：相邻锚点的 voff_B 差 = X 差（同一文件连续）→ 解出 k 序列与 c_s → 解出 LCN_B。

先查是否存在同名第二 MFT 记录（旧世代直接有 runs）。
"""
import hashlib
import itertools
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / "tools" / "out" / "anchor_E2.json"
MKV_NAME = "实况 2026-01-24 19-45-30.mkv"


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    from ssrecover.engine import RecoveryEngine
    from ssrecover import layout as lay

    har = json.loads((ROOT / "tools" / "out" / "harvest.json").read_text(encoding="utf-8"))
    hmap = {h["hash"]: h for h in har["results"]}
    exp = json.loads((ROOT / "tools" / "out" / "export_mapped.json").read_text(encoding="utf-8"))
    mkv_path = next(o for o in exp["outputs"] if Path(o).name == MKV_NAME)

    engine = RecoveryEngine(error_sink=lambda rec: None)
    print("== 扫描池 ==")
    pool = engine.scan_local_pool()
    vd = next(v for v in pool.virtual_disks if v.windows_vd_number is not None)
    target = next(p for p in engine.partitions if p.drive_letter == "R")
    vol_base = target.offset_vd
    vol = engine.open_volume(vd, target)
    entries, stats = engine.scan_filesystem()
    print(f"条目 {len(entries)} (deleted_files {stats.deleted_files})")

    # 同名条目
    same = [e for e in entries if e.name == MKV_NAME]
    print(f"同名条目 {len(same)}:")
    for e in same:
        print(f"  ref={e.mft_ref} deleted={e.deleted} size={e.size} runs={len(e.runs)}"
              + (f" first_lcn={e.runs[0].lcn} clusters={sum(r.clusters for r in e.runs)}" if e.runs else ""))

    # 雕刻 + 匹配
    data = Path(mkv_path).read_bytes()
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
                hits.append((i, n, m))
            start = j + 2
        else:
            start = i + 3
    hits.sort()
    print(f"\n锚点 {len(hits)} 个")

    # ---- 联合求解 ----
    # 未知: LCN_B, δ, 每个 slab 的列 c_s
    # 步骤1: 用相邻锚点差分解 k 序列（LCN_B/δ 在差分中消去——单运行假设下）
    #   voff_B diff = X diff  (连续文件)
    #   X diff = Δrow×1MB + Δk×256KB + Δsub  (Δrow = row_slab 差)
    #   → Δk = (X diff - Δrow×1MB - Δsub) / 256KB  必须整数且 |Δk|≤3
    print("\n== 相邻锚点差分 → Δk ==")
    ks = None
    seqs = []
    for (x1, n1, m1), (x2, n2, m2) in zip(hits, hits[1:]):
        r1, r2 = m1["off"] // 0x40000, m2["off"] // 0x40000
        s1, s2 = m1["off"] % 0x40000, m2["off"] % 0x40000
        dx = x2 - x1
        dr = r2 - r1
        ds = s2 - s1
        num = dx - dr * (1 << 20) - ds
        if num % 0x40000 or abs(num // 0x40000) > 3:
            print(f"  ✗ X {x1:#x}→{x2:#x}: Δrow={dr} Δsub={ds} Δk={num / 0x40000:.3f} 非整数!")
            seqs.append(None)
        else:
            k = num // 0x40000
            seqs.append(k)
            print(f"  ✓ X {x1:#x}→{x2:#x}: Δrow={dr} Δsub={ds} Δk={k}")
    if all(s is not None for s in seqs):
        print("差分全部整数 ✓")

    # 步骤2: 枚举 c_s（各 slab 列号，0..4 互异）+ LCN_B + δ —— 用 k 与 dcols 一致性
    slabs = []
    for _, _, m in hits:
        key = (m["disk"], m["phys"])
        if key not in slabs:
            slabs.append(key)
    print(f"\n锚点 slab {len(slabs)}: {slabs}")

    # 若存在同名第二记录 → 直接用其 runs 求 LCN_B
    second = [e for e in same if e.runs and e.runs[0].lcn >= 0
              and abs(e.runs[0].lcn - 224) > 2]
    if second:
        e_old = second[0]
        lcn_b = e_old.runs[0].lcn
        print(f"\n!! 发现第二世代记录 ref={e_old.mft_ref} lcn={lcn_b} → 直接求解")
        # 对每个锚点: voff_B = vol_base + (lcn_b + (X+δ)//1MB)×1MB + (X+δ)%1MB
        # 与 slab 行/列一致性定 δ 与 c_s
        found = None
        for delta in range(-65536, 65537, 4096):
            ok = True
            cols = {}
            for x, n, m in hits:
                xb = x + delta
                voff_b = vol_base + (lcn_b + xb // (1 << 20)) * (1 << 20) + xb % (1 << 20)
                row = voff_b // (1 << 20)
                E_b = (row // vd.rows) * vd.group_vblocks
                rin = row % vd.rows
                rs, ss = m["off"] // 0x40000, m["off"] % 0x40000
                if rs != rin:
                    ok = False
                    break
                sub_ok = ss == xb % 0x40000
                if not sub_ok:
                    ok = False
                    break
            if ok:
                found = delta
                break
        print(f"δ 搜索: {'找到 ' + str(found) if found is not None else '未找到（扩大范围/模型修正）'}")
    else:
        print("\n无第二世代记录 → 需联合枚举 (LCN_B, δ, c_s)")

    OUT.write_text(json.dumps({"hits": [[x, n, m] for x, n, m in hits],
                               "dks": seqs, "slabs": [list(s) for s in slabs],
                               "vol_base": vol_base},
                              ensure_ascii=False), encoding="utf-8")
    print(f"[+] {OUT}")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BaseException:
        import traceback
        print(traceback.format_exc(), file=sys.stderr)
        sys.exit(2)
