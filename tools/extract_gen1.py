"""金标准测试 v3：gen-1 提取（最终模型）。

模型（11/12 锚点精确验证）：
  gen-1 = 文件在 LCN 224+54=278 处的另一份写入（标准布局）。
  文件字节 x（簇 i, 行 rin, 块 jc）在 gen-1 的位置：
    行 srow = rin + 54；列 = dcols(srow)[jc]（gen-1 自己的网格）
  锚点列分配：(193,1744)=col1 (195,1436)=col4 (1,1763)=col0 (192,1785)=col3
  缺失列 col2 → 用在场 4 列 XOR 重建（含当行 parity 时公式自动成立）。
"""
import hashlib
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CHUNK = 1 << 18
MB = 1 << 20
GB = 1 << 30
NROWS, NCOLS, GVB = 1024, 5, 4
DEST = Path(r"D:\Recovery_R\recovered_gen1")
COLMAP = {(193, 1744): 1, (195, 1436): 4, (1, 1763): 0, (192, 1785): 3}
E_ANCHOR = 11128
ROW_SHIFT = 54
MKV_NAME = "实况 2026-01-24 19-45-30.mkv"


def data_cols(rin):
    pcol = (NCOLS - 1 - rin) % NCOLS
    return [(pcol + i) % NCOLS for i in range(1, NCOLS)]


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    t0 = time.time()
    from ssrecover.engine import RecoveryEngine
    from ssrecover.rawdisk import RawDevice

    engine = RecoveryEngine(error_sink=lambda rec: None)
    print("== 扫描池 ==")
    pool = engine.scan_local_pool()
    vd = next(v for v in pool.virtual_disks if v.windows_vd_number is not None)
    target = next(p for p in engine.partitions if p.drive_letter == "R")
    vol_base = target.offset_vd
    vol = engine.open_volume(vd, target)
    entries, stats = engine.scan_filesystem()
    ent = next(e for e in entries if e.name == MKV_NAME and e.deleted)
    lcn0 = ent.runs[0].lcn

    def grid(x):
        c = x // MB
        run_acc = 0
        for r in ent.runs:
            if r.lcn < 0:
                run_acc += r.clusters
                continue
            if c < run_acc + r.clusters:
                voff = vol_base + (r.lcn + c) * MB
                return run_acc + c, (voff % GB) // MB
            run_acc += r.clusters
        return None

    # 锚点复核（列 = dcols(rin+54)[j]）
    a2 = json.loads((ROOT / "tools" / "out" / "anchor_E2.json").read_text(encoding="utf-8"))
    print("== 锚点列复核 ==")
    colmap_check = defaultdict(set)
    for x, n, m in a2["hits"]:
        i, rin = grid(x)
        srow = rin + ROW_SHIFT
        j = (x % MB) // CHUNK
        col = data_cols(srow)[j]
        colmap_check[(m["disk"], m["phys"])].add(col)
        print(f"  X={x:#x} rin={rin} srow={srow} j={j} col={col} slab=盘{m['disk']}/p{m['phys']}")
    bad = {k: v for k, v in colmap_check.items()
           if v != {COLMAP.get(k)} or (k not in COLMAP)}
    print("列复核:", "全部一致 ✓" if not bad else f"不一致: {bad}")
    assert not bad, "列分配与锚点矛盾"

    nclusters = (ent.size + MB - 1) // MB
    cl_rin = [grid(i * MB)[1] for i in range(nclusters)]
    srows = sorted({r + ROW_SHIFT for r in cl_rin})
    print(f"簇 {nclusters}  gen-1 行 {srows[0]}..{srows[-1]}")

    pstart_map = {d.disk_id: d.partition_start for d in pool.disks}
    raw = {k: RawDevice(next(d.device_path for d in pool.disks if d.disk_id == k[0]))
           for k in COLMAP}
    slab_buf = {}
    for (dk, ph), dev in raw.items():
        off = pstart_map[dk] + (ph + 2) * 0x10000000 + srows[0] * CHUNK
        n = (srows[-1] - srows[0] + 1) * CHUNK
        print(f"  盘{dk}/p{ph}: 读 gen-1 行 {srows[0]}..{srows[-1]} ({n / MB:.0f}MB)")
        slab_buf[(dk, ph)] = dev.read(off, n)
    col2slab = {c: k for k, c in COLMAP.items()}
    base_row = srows[0]

    def slab_slice(k, srow, length):
        s = (srow - base_row) * CHUNK
        e = s + length
        if s < 0 or e > len(slab_buf[k]):
            return None
        return slab_buf[k][s:e]

    # 组装
    out = bytearray(ent.size)
    covered = bytearray(ent.size)
    rebuilt = 0
    missing_data = 0
    MISS_COL = 2
    for i in range(nclusters):
        rin = cl_rin[i]
        srow = rin + ROW_SHIFT
        for jc in range(4):
            foff = i * MB + jc * CHUNK
            if foff >= ent.size:
                break
            col = data_cols(srow)[jc]
            nn = min(CHUNK, ent.size - foff)
            if col == MISS_COL:
                acc = None
                for ci in range(NCOLS):
                    if ci == MISS_COL:
                        continue
                    k = col2slab.get(ci)
                    ch = slab_slice(k, srow, CHUNK) if k is not None else None
                    if ch is None or len(ch) < CHUNK:
                        acc = None
                        break
                    a = np.frombuffer(ch, dtype=np.uint64)
                    acc = a if acc is None else acc ^ a
                if acc is None:
                    continue
                data = acc.tobytes()[:nn]
                rebuilt += 1
            else:
                k = col2slab.get(col)
                data = slab_slice(k, srow, nn) if k is not None else None
                if data is None or len(data) < nn:
                    missing_data += 1
                    continue
            out[foff:foff + nn] = data
            covered[foff:foff + nn] = b"\x01" * nn
    cov = 100 * sum(covered) / max(1, ent.size)
    print(f"\n覆盖 {cov:.2f}%  重建块 {rebuilt}  读缺 {missing_data}  ({time.time() - t0:.0f}s)")

    exp = json.loads((ROOT / "tools" / "out" / "export_mapped.json").read_text(encoding="utf-8"))
    ref_path = next(o for o in exp["outputs"] if Path(o).name == MKV_NAME)
    h_new = hashlib.sha256(bytes(out)).hexdigest()
    h_ref = hashlib.sha256(Path(ref_path).read_bytes()).hexdigest()
    print(f"gen-1 提取 sha256 = {h_new}")
    print(f"导出文件   sha256 = {h_ref}")
    print("==>" + ("  完全一致 ✓✓✓ 金标准通过" if h_new == h_ref else "  不一致 ✗"))
    DEST.mkdir(parents=True, exist_ok=True)
    (DEST / MKV_NAME).write_bytes(bytes(out))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BaseException:
        import traceback
        print(traceback.format_exc(), file=sys.stderr)
        sys.exit(2)
