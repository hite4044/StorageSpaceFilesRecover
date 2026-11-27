# -*- coding: utf-8 -*-
"""verify_g66_merge — 按 extract_session 合并逻辑验证修正后的 E11708 绑定。"""
import json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols
from stream_bind import hevc_au_scan_blind, au_score
MB, GB, GVB, VB, SLAB, CHUNK = 1 << 20, 1 << 30, 4, 0x2B77FF00000, 1 << 28, 1 << 18
OUT = os.path.join(ROOT, "tools", "out")
LF = open(os.path.join(OUT, "verify_g66_merge.log"), "w", encoding="utf-8", buffering=1)
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); LF.write(s + "\n")
import traceback
def _hook(t, v, tb):
    s = "".join(traceback.format_exception(t, v, tb)); print(s, flush=True); LF.write(s + "\n"); LF.flush()
sys.excepthook = _hook

ch = json.load(open(os.path.join(OUT, "group_maps_chain.json"), encoding="utf-8"))["solved"]
rc = json.load(open(os.path.join(OUT, "group_maps_recheck.json"), encoding="utf-8"))
groups = {}
for k, r in ch.items():
    groups[int(k)] = {"E": r.get("E"), "cm": {int(c): tuple(s) for c, s in r["colmap"].items()}}
for k, r in rc.get("solved", {}).items():
    groups[int(k)] = {"E": r.get("E"), "cm": {int(c): tuple(s) for c, s in r["colmap"].items()}}
g = groups[66]
P("gi66 E%s cm=%s" % (g["E"], g["cm"]))

from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng = RecoveryEngine(error_sink=lambda r: None); pool = eng.scan_local_pool()
pm = {d.disk_id: d.device_path for d in pool.disks}
ps = {d.disk_id: d.partition_start for d in pool.disks}
dev = {}
def chunk(s, rin):
    dk, ph = s; off = ps[dk] + (ph + 2) * SLAB + rin * CHUNK
    if dk not in dev: dev[dk] = RawDevice(pm[dk])
    b = dev[dk].read(off, CHUNK)
    return b if len(b) == CHUNK else b + b"\x00" * (CHUNK - len(b))

scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))
fs = [x for x in scan["entries"] if x.get("deleted") and x.get("lcn_runs")
      and x["lcn_runs"][0][0] >= 0
      and ((VB + x["lcn_runs"][0][0] * MB) // GB) * GVB == 11708
      and x["name"].lower().endswith((".mkv", ".mp4"))]
for e in fs:
    rin0 = ((VB + e["lcn_runs"][0][0] * MB) % GB) // MB
    parts = []
    for rin in range(rin0, min(rin0 + 16, 1024)):
        for jc in range(4):
            parts.append(chunk(g["cm"][data_cols(rin)[jc]], rin))
    aus, _ = hevc_au_scan_blind(b"".join(parts))
    s, m = au_score(aus)
    P("%-42s n=%-4d s=%.4f mode=%s" % (e["name"][:42], len(aus), s, m))
P("DONE")
