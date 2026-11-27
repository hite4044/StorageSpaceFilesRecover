# -*- coding: utf-8 -*-
"""diag_492_perm.py — 文件492 头组 E11128 的 5 slab 全排列检验（只读物理盘）。"""
import json, os, sys, itertools
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
CHUNK, MB, SLAB = 1 << 18, 1 << 20, 1 << 28
from stream_bind import mkv_chain

rec = json.load(open(os.path.join(OUT, "group_maps_solved.json"), encoding="utf-8"))["solved"]["1836"]
cm = {int(c): tuple(s) for c, s in rec["colmap"].items()}
slabs = [cm[j] for j in range(5)]
print("当前 colmap:", cm)

from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng = RecoveryEngine(error_sink=lambda r: None)
pool = eng.scan_local_pool()
path_map = {d.disk_id: d.device_path for d in pool.disks}
pstart = {d.disk_id: d.partition_start for d in pool.disks}
dev = {}
def chunk_of(slab, rin):
    dk, ph = slab
    off = pstart[dk] + (ph + 2) * SLAB + rin * CHUNK
    if dk not in dev:
        dev[dk] = RawDevice(path_map[dk])
    b = dev[dk].read(off, CHUNK)
    return b if len(b) == CHUNK else b + b"\x00" * (CHUNK - len(b))

chunks = [chunk_of(s, 0) for s in slabs]
print("EBML 头检查 (各 chunk 首16字节):")
for i, c in enumerate(chunks):
    print(f"  chunk{i} slab={slabs[i]}: {c[:16].hex(' ')}")

# 当前顺序组装
cur = b"".join(chunks[j] for j in [0,1,2,3])
print("\n当前 col0-3 组装首字节:", cur[:16].hex(" "))
print("当前 mkv_chain:", mkv_chain(cur, 0)[:2])

# 全排列：col0-3 = 4个数据 chunk，col4 = parity（row0 的 pcol=4）
best = []
for perm in itertools.permutations(range(5), 4):
    buf = b"".join(chunks[i] for i in perm)
    if not buf.startswith(b"\x1a\x45\xdf\xa3"):
        continue
    steps, end, cl, nb = mkv_chain(buf, 0)
    best.append((steps, end, perm))
best.sort(key=lambda t: -t[0])
print("\n以 EBML 头起始的排列 (按 chain steps 排序, 前10):")
for steps, end, perm in best[:10]:
    mark = "  <<< 当前" if perm == (0,1,2,3) else ""
    print(f"  perm={perm} steps={steps} end={end}{mark}")
print("总有效排列:", len(best))
