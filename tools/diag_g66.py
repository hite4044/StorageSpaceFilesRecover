# -*- coding: utf-8 -*-
"""diag_g66 — 用 au 判据验证 chain 组 66（E11708）是否正确。"""
import json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols
from stream_bind import hevc_au_scan_blind, au_score
CHUNK, SLAB, MB, GB, GVB, VB = 1 << 18, 1 << 28, 1 << 20, 1 << 30, 4, 0x2B77FF00000
OUT = os.path.join(ROOT, "tools", "out")

d = json.load(open(os.path.join(OUT, "group_maps_chain.json"), encoding="utf-8"))
cm = {int(c): tuple(s) for c, s in d["solved"]["66"]["colmap"].items()}
scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))
fs = [e for e in scan["entries"]
      if e.get("deleted") and e.get("lcn_runs") and e["lcn_runs"][0][0] >= 0
      and ((VB + e["lcn_runs"][0][0] * MB) // GB) * GVB == 11708
      and e["name"].lower().endswith((".mkv", ".mp4"))]

from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng = RecoveryEngine(error_sink=lambda r: None)
pool = eng.scan_local_pool()
pm = {x.disk_id: x.device_path for x in pool.disks}
ps = {x.disk_id: x.partition_start for x in pool.disks}
dev = {}
def chunk(s, rin):
    dk, ph = s; off = ps[dk] + (ph + 2) * SLAB + rin * CHUNK
    if dk not in dev: dev[dk] = RawDevice(pm[dk])
    b = dev[dk].read(off, CHUNK)
    return b if len(b) == CHUNK else b + b"\x00" * (CHUNK - len(b))

LF = open(os.path.join(OUT, "diag_g66.log"), "w", encoding="utf-8")
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); LF.write(s + "\n")

P("files:", len(fs))
for e in fs[:4]:
    rin0 = ((VB + e["lcn_runs"][0][0] * MB) % GB) // MB
    parts = []
    for rin in range(rin0, min(rin0 + 16, 1024)):
        for jc in range(4):
            parts.append(chunk(cm[data_cols(rin)[jc]], rin))
    buf = b"".join(parts)
    aus, _ = hevc_au_scan_blind(buf)
    s, m = au_score(aus)
    P("%s au=%d score=%.3f mode=%s" % (e["name"][:45], len(aus), s, m))
P("DONE")
