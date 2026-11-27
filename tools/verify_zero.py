# -*- coding: utf-8 -*-
"""零段根因验证：读"周期性零块"文件所在组的原始行块。

验证三件事：
1. 零块是否列对齐（同一列的 slab 在文件的行上全零）
2. 该列 slab 是整个 slab 全零，还是只有文件的行范围零
3. 行内 5 块 XOR-0 是否成立（若破坏 = 该行被 F: 覆盖过）
"""
import json
import sys
import os
from collections import Counter

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

CHUNK, MB, GB = 1 << 18, 1 << 20, 1 << 30
NROWS = 1024
VOL_BASE = 0x2B77FF00000
SLAB = 1 << 28
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")


def data_cols(rin):
    pcol = (4 - rin) % 5
    return [(pcol + i) % 5 for i in range(1, 5)]


def main():
    import io

    class _Tee:
        def __init__(self, a, b):
            self.a, self.b = a, b

        def write(self, s):
            self.a.write(s)
            self.b.write(s)

        def flush(self):
            self.a.flush()
            self.b.flush()

    log_f = open(os.path.join(OUT, "verify_zero.log"), "w", encoding="utf-8", buffering=1)
    sys.stdout = _Tee(sys.stdout, log_f)
    sys.stderr = _Tee(sys.stderr, log_f)
    from ssrecover.engine import RecoveryEngine
    from ssrecover.rawdisk import RawDevice

    sess = json.load(open(os.path.join(OUT, "extract_session.json"), encoding="utf-8"))
    sb = json.load(open(os.path.join(OUT, "group_maps_solved.json"), encoding="utf-8"))
    colmaps = {}
    for k, rec in list(sb.get("full", {}).items()) + list(sb.get("solved", {}).items()):
        colmaps[int(k)] = {int(c): tuple(s) for c, s in rec["colmap"].items()}

    # 文件 49：周期零模式最规整的样本
    tgt = None
    for v in sess["done"].values():
        if os.path.basename(v.get("file", "")).startswith("49_"):
            tgt = v
    if tgt is None:
        print("未找到目标文件")
        return
    gi = tgt["groups"][0] if isinstance(tgt["groups"][0], int) else tgt["groups"][0][1]
    colmap = colmaps[gi]
    print(f"文件 {os.path.basename(tgt['file'])[:50]}  组 {gi}")
    print(f"colmap: {colmap}")

    engine = RecoveryEngine(error_sink=lambda rec: None)
    pool = engine.scan_local_pool()
    path_map = {d.disk_id: d.device_path for d in pool.disks}
    pstart = {d.disk_id: d.partition_start for d in pool.disks}
    dev = {}

    def get_dev(disk):
        if disk not in dev:
            dev[disk] = RawDevice(path_map[disk])
        return dev[disk]

    def chunk(slab, rin):
        dk, ph = slab
        off = pstart[dk] + (ph + 2) * SLAB + rin * CHUNK
        try:
            b = get_dev(dk).read(off, CHUNK)
            return b if len(b) == CHUNK else b + b"\x00" * (CHUNK - len(b))
        except OSError:
            return b"\x00" * CHUNK

    sz = os.path.getsize(tgt["file"])
    nrows = min(sz // MB, 40)          # 前 40 行
    # 每列零块计数 + 每行 XOR 检验
    col_zero = Counter()
    col_total = Counter()
    xor_bad = 0
    rows_detail = []
    for rin in range(nrows):
        blocks = {c: chunk(colmap[c], rin) for c in range(5)}
        zero_cols = [c for c in range(5) if not any(blocks[c])]
        for c in range(5):
            col_total[c] += 1
            if c in zero_cols:
                col_zero[c] += 1
        acc = None
        for c in range(5):
            a = int.from_bytes(blocks[c][:8], "big")
            acc = a if acc is None else acc ^ a
        if acc != 0:
            xor_bad += 1
        rows_detail.append((rin, zero_cols))
    print(f"\n前 {nrows} 行统计：")
    for c in range(5):
        print(f"  列 {c} slab {colmap[c]}: 零块 {col_zero[c]}/{col_total[c]}")
    print(f"  行 XOR-0 不成立的行数: {xor_bad}/{nrows}")
    print("\n行明细（前 15 行，zero_cols = 该行全零的列）：")
    for rin, zc in rows_detail[:15]:
        print(f"  行 {rin:3d}: 零列 {zc}  数据列 {data_cols(rin)}  parity {(4-rin)%5}")


if __name__ == "__main__":
    main()
