# -*- coding: utf-8 -*-
"""diag_killed — 对 11 个被新 au 判据杀死的 chain 组，比较全局 score 与
最长 +1 段长度，验证“文件边界导致全局 score<1.0 误杀”的假设。"""
import json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols
from stream_bind import hevc_au_scan_blind, au_score, au_longest_run
CHUNK, SLAB, MB, GB, GVB, VB = 1 << 18, 1 << 28, 1 << 20, 1 << 30, 4, 0x2B77FF00000
OUT = os.path.join(ROOT, "tools", "out")
LF = open(os.path.join(OUT, "diag_killed.log"), "w", encoding="utf-8", buffering=1)
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); LF.write(s + "\n")

import traceback
def _hook(t, v, tb):
    s = "".join(traceback.format_exception(t, v, tb))
    print(s, flush=True); LF.write(s + "\n"); LF.flush()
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

KILLED = [11568, 11584, 11588, 11592, 11608, 11640, 11668, 11672, 11684, 11688, 11692]
chain = json.load(open(os.path.join(OUT, "group_maps_chain.json"), encoding="utf-8"))
gmap = {}
for k, r in chain.get("solved", {}).items():
    if r.get("E") in KILLED:
        gmap[r["E"]] = {int(c): tuple(s) for c, s in r["colmap"].items()}
scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))

def asm(cm, nrows=16):
    parts = []
    for rin in range(nrows):
        for jc in range(4):
            parts.append(chunk(cm[data_cols(rin)[jc]], rin))
    return b"".join(parts)

P("START groups:", len(gmap))
for E in KILLED:
    cm = gmap.get(E)
    if not cm:
        P("E%d : 无 chain colmap" % E); continue
    f = next((x for x in scan["entries"] if x.get("deleted")
              and x.get("lcn_runs") and x["lcn_runs"][0][0] >= 0
              and ((VB + x["lcn_runs"][0][0] * MB) // GB) * GVB == E), None)
    aus, _ = hevc_au_scan_blind(asm(cm))
    s, m = au_score(aus)
    run = au_longest_run(aus)
    P("E%-6d %-38s n=%-5d score=%.4f mode=%-10s longest_run=%d" %
      (E, (f["name"][:38] if f else "?"), len(aus), s, m, run))
P("DONE")
