# -*- coding: utf-8 -*-
"""diag_gap492.py — 492 缺口行（rin 223-226）的 5 盘分块 XOR 验证（管理员）。
区分：colmap 错（某行 XOR≠0 但换排列可修）vs 数据覆盖（XOR≠0 不可修）。
"""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
import numpy as np
from solve_bind import data_cols
CHUNK, SLAB = 1<<18, 1<<28
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools', 'out')
LF = open(os.path.join(OUT, "diag_gap492.log"), "w", encoding="utf-8", buffering=1)
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); LF.write(s + "\n")
import traceback
sys.excepthook = lambda t,v,tb: (LF.write("!! "+"".join(traceback.format_exception(t,v,tb))+"\n"), LF.flush())

rb = json.load(open(os.path.join(OUT, "group_maps_rebuild.json"), encoding="utf-8"))
cm = {int(c): tuple(s) for c, s in rb["solved"]["11128"]["colmap"].items()}
P("colmap:", cm)

from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng = RecoveryEngine(error_sink=lambda r: None)
pool = eng.scan_local_pool()
pm = {d.disk_id: d.device_path for d in pool.disks}
ps = {d.disk_id: d.partition_start for d in pool.disks}
dev = {}
def chunk(s, rin):
    dk, ph = s; off = ps[dk] + (ph + 2) * SLAB + rin * CHUNK
    if dk not in dev: dev[dk] = RawDevice(pm[dk])
    b = dev[dk].read(off, CHUNK)
    return b if len(b) == CHUNK else b + b"\x00" * (CHUNK - len(b))

# 缺口 rin 223-226（au 缺口 3→10 等在文件头行区域）
for rin in [223, 224, 225, 226, 230, 250, 300, 500]:
    xs = []
    blocks = {}
    for c in range(5):
        dk, ph = cm[c]
        b = chunk((dk, ph), rin)
        blocks[c] = (dk, ph, b)
        w = np.frombuffer(b, dtype="<u8")
        xs.append(int(np.bitwise_xor.reduce(w)))
    x = 0
    for v in xs: x ^= v
    # 定位坏列：某列坏 → 其余 4 列 XOR = 校验列值 ≠ 校验列实际值
    bad = None
    for c in range(5):
        o = 0
        for k, v in enumerate(xs):
            if k != c: o ^= v
        if o != xs[c]:
            bad = c
    P(f"rin{rin}: 全XOR={'0 OK' if x == 0 else hex(x)}  坏列={bad}  "
      f"值={[hex(v)[:6] for v in xs]}")
P("DONE")
