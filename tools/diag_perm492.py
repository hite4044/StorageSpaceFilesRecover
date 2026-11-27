# -*- coding: utf-8 -*-
"""diag_perm492.py — 对 rin223 穷举列映射，找能让导出4块全部匹配物理块的排列。"""
import json, os, glob, hashlib, sys
from itertools import permutations
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols
from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
CHUNK, SLAB = 1 << 18, 1 << 28
OUT = os.path.join(ROOT, "tools", "out")
rb = json.load(open(os.path.join(OUT, "group_maps_rebuild.json"), encoding="utf-8"))
base = {int(c): tuple(s) for c, s in rb["solved"]["11128"]["colmap"].items()}
f = glob.glob(r"D:\Recovery_R\recovered_freed\*2026-01-24 19-45-30*")[0]
data = open(f, "rb").read(4 * CHUNK)
eng = RecoveryEngine(error_sink=lambda r: None); pool = eng.scan_local_pool()
pm = {d.disk_id: d.device_path for d in pool.disks}
ps = {d.disk_id: d.partition_start for d in pool.disks}
dev = {}
def chunk(s, rin):
    dk, ph = s; off = ps[dk] + (ph + 2) * SLAB + rin * CHUNK
    if dk not in dev: dev[dk] = RawDevice(pm[dk])
    b = dev[dk].read(off, CHUNK)
    return b if len(b) == CHUNK else b + b"\x00" * (CHUNK - len(b))
LF = open(os.path.join(OUT, "diag_perm492.log"), "w", encoding="utf-8")
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); LF.write(s + "\n")

rin = 223
cols = data_cols(rin)             # [2,3,4,0]
P("data_cols(rin223) =", cols, "base colmap =", base)
slabs = list(base.values())
exp_md5 = [hashlib.md5(data[j * CHUNK:(j + 1) * CHUNK]).hexdigest() for j in range(4)]
# 对 5 列全排列（120），检查 rin223 的 4 个数据列块是否匹配导出
for perm in permutations(range(5)):
    cm = {perm[j]: slabs[j] for j in range(5)}   # slabs[j] 放到列 perm[j]
    ok = 0
    for jc, c in enumerate(cols):
        s = cm.get(c)
        if s is None: break
        if hashlib.md5(chunk(s, rin)).hexdigest() == exp_md5[jc]:
            ok += 1
    if ok == 4:
        P("MATCH colmap:", cm)
# 同时也检查 rin224（第二行）——用同一 colmap 验证两行
P("rin224 验证:")
for perm in permutations(range(5)):
    cm = {perm[j]: slabs[j] for j in range(5)}
    cols2 = data_cols(224)
    exp2 = [hashlib.md5(data[(4 + j) * CHUNK:(5 + j) * CHUNK]).hexdigest()
            for j in range(4)]
    ok = 0
    for jc, c in enumerate(cols2):
        s = cm.get(c)
        if s is None: break
        if hashlib.md5(chunk(s, 224)).hexdigest() == exp2[jc]:
            ok += 1
    if ok == 4:
        P("  rin224 MATCH colmap:", cm)
P("DONE")
