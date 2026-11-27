# -*- coding: utf-8 -*-
"""指纹索引 v2 采集器（fp_index_v2.py）。

v1 的三个缺陷（推动本次改进）：
  1. 只采样行 0——组首行恰为零填充时（录像零区域极常见），5 个成员的
     指纹全零被预过滤，整组对聚类不可见
  2. 头 8 字节前缀指纹——前导零字节（box size 等结构）造成结构性碰撞
     （实测 pair-xor 碰撞 84 万对）
  3. 候选只含 freed slab——组员被重分配但新主人未写入该行时，组不可见

v2 改进：
  - 采样行 {0, 512}：行 0 保留可比性，行 512 = slab 中部（顺序写入的
    视频数据几乎必然非零），零首行组在行 512 可见
  - 指纹 = 整块 256KB 的 uint64 词 XOR（GF(2) 线性泛函，覆盖全块熵，
    无前导零结构性弱点；组约束仍精确传递：内容 XOR=0 ⟹ 指纹 XOR=0）
  - 候选 = freed + allocated（type4 在册的全部 slab），来源标注
    （选用规律先验：66% 相邻组共享 ≥4 盘，重分配成员藏于已分配集合）

输出 tools/out/fp_v2.npz：
  keys (n,3) int32   [disk, phys, src]  src: 0=freed, 1=allocated
  fpx  (n,2) uint64  全块 XOR 指纹，列对应采样行
  fp8  (n,2) uint64  前 8 字节指纹（与 v1 可比）
  rows [2]           采样行号

用法:
  python tools/fp_index_v2.py                # 全量采集
  python tools/fp_index_v2.py --limit 200    # 冒烟测试（每盘前 N slab）
"""
import json
import os
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tools" / "out"
ROWS = (0, 512)
CHUNK = 1 << 18
SLAB = 1 << 28


def log(m):
    print(m, flush=True)


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def load_slab_sets():
    """freed = 内容索引在册；allocated = type4(D=143) 在册。返回 [(disk, phys, src)]。"""
    freed = set()
    for f in sorted((OUT / "content_index").glob("disk_*.npz")):
        d = np.load(f)
        disk_id = int(f.stem.split("_")[1])
        for ph in d["slabs"]:
            freed.add((disk_id, int(ph)))
    dump = json.loads((OUT / "slots_dump.json").read_text(encoding="utf-8"))
    alloc = set()
    for rec in dump["t4"]:
        _, D, E, seq, disk, phys = rec
        if D == 143:
            alloc.add((disk, phys))
    overlap = freed & alloc
    slabs = ([(d, p, 0) for (d, p) in sorted(freed - alloc)]
             + [(d, p, 1) for (d, p) in sorted(alloc)])
    return slabs, len(freed), len(alloc), overlap


def collect(progress_cb=None, limit=None):
    sys.path.insert(0, str(ROOT))
    from ssrecover.rawdisk import RawDevice

    slabs, n_freed, n_alloc, overlap = load_slab_sets()
    if limit:
        slabs = [s for s in slabs if s[1] < limit]
    n = len(slabs)
    log(f"== 指纹索引 v2：{n} slab（freed {n_freed} / allocated {n_alloc} / "
        f"重叠 {len(overlap)}）× 行 {ROWS} ==")

    by_disk = defaultdict(list)
    for i, (d, p, s) in enumerate(slabs):
        by_disk[d].append((i, p))
    dump = json.loads((OUT / "slots_dump.json").read_text(encoding="utf-8"))
    # device path 需经 engine 映射（disk_id ≠ PhysicalDriveN）
    from ssrecover.engine import RecoveryEngine
    engine = RecoveryEngine(error_sink=lambda rec: None)
    pool = engine.scan_local_pool()
    path_map = {d.disk_id: d.device_path for d in pool.disks}
    pstart = {d.disk_id: d.partition_start for d in pool.disks}

    fpx = np.zeros((n, len(ROWS)), dtype=np.uint64)
    fp8 = np.zeros((n, len(ROWS)), dtype=np.uint64)
    errs = defaultdict(int)
    done = [0]
    lock = threading.Lock()
    t0 = time.time()

    def work(disk, items):
        try:
            dev = RawDevice(path_map[disk])
        except OSError as ex:
            with lock:
                for i, _ in items:
                    errs[disk] += 1
                done[0] += len(items)
            log(f"  !! 盘{disk} 打开失败: {ex}")
            return
        ps = pstart[disk]
        for i, ph in items:
            for ri, row in enumerate(ROWS):
                off = ps + (ph + 2) * SLAB + row * CHUNK
                try:
                    buf = dev.read(off, CHUNK)
                    if len(buf) < CHUNK:
                        buf = buf + b"\x00" * (CHUNK - len(buf))
                    words = np.frombuffer(buf, dtype="<u8")
                    fpx[i, ri] = np.bitwise_xor.reduce(words)
                    fp8[i, ri] = int.from_bytes(buf[:8], "big")
                except OSError:
                    errs[disk] += 1
            with lock:
                done[0] += 1
                if progress_cb:
                    el = time.time() - t0
                    progress_cb(dict(stage="collect", done=done[0], total=n,
                                     eta_s=el / max(1, done[0]) * (n - done[0]),
                                     msg=f"盘{disk} {ph}"))

    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(work, d, items) for d, items in by_disk.items()]
        for f in futs:
            f.result()

    el = time.time() - t0
    keys = np.array([[d, p, s] for (d, p, s) in slabs], dtype=np.int32)
    np.savez_compressed(OUT / "fp_v2.npz", keys=keys, fpx=fpx, fp8=fp8,
                        rows=np.array(ROWS))
    log(f"== 采集完成 {n} slab × {len(ROWS)} 行  读失败块 {sum(errs.values())}  "
        f"用时 {el:.0f}s ({n * len(ROWS) * CHUNK / el / 1e6:.0f}MB/s) ==")
    log(f"[+] {OUT / 'fp_v2.npz'}")
    return dict(keys=keys, fpx=fpx, fp8=fp8, errs=dict(errs))


def main():
    limit = None
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])
    collect(limit=limit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
