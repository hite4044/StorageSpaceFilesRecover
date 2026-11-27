# -*- coding: utf-8 -*-
"""verify_g66_swap — 对 E11708 全部 4 个文件验证 chain colmap vs 交换 col0/4。"""
import json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols
from stream_bind import hevc_au_scan_blind, au_score, au_longest_run
CHUNK, SLAB, MB, GB, GVB, VB = 1 << 18, 1 << 28, 1 << 20, 1 << 30, 4, 0x2B77FF00000
OUT = os.path.join(ROOT, "tools", "out")
LF = open(os.path.join(OUT, "verify_g66_swap.log"), "w", encoding="utf-8", buffering=1)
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

def score(cm, rin0):
    aus, _ = hevc_au_scan_blind(asm(cm, rin0))
    s, m = au_score(aus)
    return len(aus), s, m, au_longest_run(aus)

chain = json.load(open(os.path.join(OUT, "group_maps_chain.json"), encoding="utf-8"))['solved']
cm66 = {int(c): tuple(s) for c, s in chain['66']['colmap'].items()}
fix = dict(cm66); fix[0], fix[4] = cm66[4], cm66[0]
P("chain colmap:", cm66)
P("swap col0/4 :", fix)

scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))
fs = [x for x in scan["entries"] if x.get("deleted") and x.get("lcn_runs")
      and x["lcn_runs"][0][0] >= 0
      and ((VB + x["lcn_runs"][0][0] * MB) // GB) * GVB == 11708
      and x["name"].lower().endswith((".mkv", ".mp4"))]
P("files:", len(fs))
for e in fs:
    rin0 = ((VB + e["lcn_runs"][0][0] * MB) % GB) // MB
    n1, s1, m1, r1 = score(cm66, rin0)
    n2, s2, m2, r2 = score(fix, rin0)
    P("%-44s rin0=%-4d chain: n=%-4d s=%.4f run=%-4d | swap: n=%-4d s=%.4f run=%-4d %s" %
      (e["name"][:44], rin0, n1, s1, r1, n2, s2, r2, "<< SWAP BETTER" if s2 > s1 else ""))
P("DONE")
