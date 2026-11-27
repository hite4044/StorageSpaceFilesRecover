# -*- coding: utf-8 -*-
"""diag_g66b — 对 E11708 的文件跑 24 列排列，判断组 66 colmap 是否最优；
并用已知正确的 500 组作校准（同样 16 行组装法）。"""
import json, os, sys, itertools
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols
from stream_bind import hevc_au_scan_blind, au_score
CHUNK, SLAB, MB, GB, GVB, VB = 1 << 18, 1 << 28, 1 << 20, 1 << 30, 4, 0x2B77FF00000
OUT = os.path.join(ROOT, "tools", "out")
LF = open(os.path.join(OUT, "diag_g66b.log"), "w", encoding="utf-8", buffering=1)
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); LF.write(s + "\n")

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

scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))

def find_cm(E):
    for fn in ["group_maps_chain.json", "group_maps_recheck.json", "group_maps_solved.json"]:
        p = os.path.join(OUT, fn)
        if not os.path.exists(p): continue
        d = json.load(open(p, encoding="utf-8"))
        for sec in ["solved", "full"]:
            for k, r in d.get(sec, {}).items():
                if r.get("E") == E and r.get("colmap"):
                    return {int(c): tuple(s) for c, s in r["colmap"].items()}
    return None

def asm(cm, rin0, nrows=16):
    parts = []
    for rin in range(rin0, min(rin0 + nrows, 1024)):
        for jc in range(4):
            parts.append(chunk(cm[data_cols(rin)[jc]], rin))
    return b"".join(parts)

def score(cm, rin0):
    aus, _ = hevc_au_scan_blind(asm(cm, rin0))
    s, m = au_score(aus)
    return s, m, len(aus)

# ---- E11708 组 66：4 个文件各跑 24 排列 ----
cm66 = find_cm(11708)
P("E11708 colmap:", cm66)
if cm66:
    fs = [e for e in scan["entries"] if e.get("deleted") and e.get("lcn_runs")
          and e["lcn_runs"][0][0] >= 0
          and ((VB + e["lcn_runs"][0][0] * MB) // GB) * GVB == 11708
          and e["name"].lower().endswith((".mkv", ".mp4"))]
    perms = list(itertools.permutations(range(5)))
    for e in fs[:2]:
        rin0 = ((VB + e["lcn_runs"][0][0] * MB) % GB) // MB
        rows = []
        for p in perms:
            pcm = {c: cm66[p[c]] for c in range(5)}
            s, m, n = score(pcm, rin0)
            rows.append((s, p, n, m))
        rows.sort(key=lambda x: -x[0])
        ident = tuple(range(5))
        rank = next(i for i, r in enumerate(rows) if r[1] == ident) + 1
        P("FILE", e["name"][:40], "rin0", rin0, "identity rank", rank, "/", len(perms))
        for s, p, n, m in rows[:4]:
            P("   score=%.4f n=%d mode=%s perm=%s %s" % (s, n, m, p, "<<CHAIN" if p == ident else ""))

# ---- 校准：已知正确的 500 (E?) ----
e500 = next((x for x in scan["entries"] if "2026-02-10 17-13-28" in x["name"]), None)
if e500:
    lcn0 = e500["lcn_runs"][0][0]
    E0 = ((VB + lcn0 * MB) // GB) * GVB
    cm0 = find_cm(E0)
    rin0 = ((VB + lcn0 * MB) % GB) // MB
    P("CALIB 500 E%d rin0=%d cm=%s" % (E0, rin0, bool(cm0)))
    if cm0:
        s, m, n = score(cm0, rin0)
        P("   CALIB correct-colmap score=%.4f n=%d mode=%s" % (s, n, m))
P("DONE")
