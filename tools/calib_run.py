# -*- coding: utf-8 -*-
"""calib_run — 校准 au_longest_run 阈值：已知正确 vs 已知错列 colmap 的段长分布。"""
import json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols
from stream_bind import hevc_au_scan_blind, au_score, au_longest_run
CHUNK, SLAB, MB, GB, GVB, VB = 1 << 18, 1 << 28, 1 << 20, 1 << 30, 4, 0x2B77FF00000
OUT = os.path.join(ROOT, "tools", "out")
LF = open(os.path.join(OUT, "calib_run.log"), "w", encoding="utf-8", buffering=1)
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); LF.write(s + "\n")
import traceback
def _hook(t, v, tb):
    s = "".join(traceback.format_exception(t, v, tb)); print(s, flush=True); LF.write(s + "\n"); LF.flush()
sys.excepthook = _hook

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

def asm(cm, rin0, nrows=16):
    parts = []
    for rin in range(rin0, min(rin0 + nrows, 1024)):
        for jc in range(4):
            parts.append(chunk(cm[data_cols(rin)[jc]], rin))
    return b"".join(parts)

def test(label, cm, rin0):
    aus, _ = hevc_au_scan_blind(asm(cm, rin0))
    s, m = au_score(aus); run = au_longest_run(aus)
    P("%-32s n=%-5d score=%.4f mode=%-10s longest_run=%d" % (label, len(aus), s, m, run))

scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))
def cm_of(E):
    for fn in ["group_maps_chain.json", "group_maps_recheck.json",
               "group_maps_solved.json", "group_maps_rebuild.json"]:
        p = os.path.join(OUT, fn)
        if not os.path.exists(p): continue
        d = json.load(open(p, encoding="utf-8"))
        for sec in ["solved", "full"]:
            for k, r in d.get(sec, {}).items():
                if r.get("E") == E and r.get("colmap"):
                    return {int(c): tuple(s) for c, s in r["colmap"].items()}
    return None

# 500：已知正确（calib score=1.000）
e500 = next(x for x in scan["entries"] if "2026-02-10 17-13-28" in x["name"])
E500 = ((VB + e500["lcn_runs"][0][0] * MB) // GB) * GVB
r500 = ((VB + e500["lcn_runs"][0][0] * MB) % GB) // MB
cm500 = cm_of(E500)
test("500 correct", cm500, r500)
bad = dict(cm500); bad[0], bad[1] = cm500[1], cm500[0]
test("500 swap col0/1 (WRONG)", bad, r500)

# group 66：chain 错列 vs 交换 col0/4 修正
cm66 = cm_of(11708)
f66 = next(x for x in scan["entries"] if x.get("deleted")
           and ((VB + x["lcn_runs"][0][0] * MB) // GB) * GVB == 11708
           and "礼仪队" in x["name"])
r66 = ((VB + f66["lcn_runs"][0][0] * MB) % GB) // MB
test("g66 chain (WRONG)", cm66, r66)
fix66 = dict(cm66); fix66[0], fix66[4] = cm66[4], cm66[0]
test("g66 swap col0/4 (CORRECT?)", fix66, r66)

# 一个 killed 组
cm84 = cm_of(11584)
test("E11584 chain", cm84, 0)
P("DONE")
