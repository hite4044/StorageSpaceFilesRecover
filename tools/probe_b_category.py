# -*- coding: utf-8 -*-
"""probe_b_category — 验证 B 类（已有簇待裁决）E 是否可用现有 3085 簇 + 列序裁决解出。
对样本 E：头锚 slab → 找含它的 XOR-0 簇 → 24 列排列 × au/tc 零坏差判据。
"""
import json, os, sys, glob, time
from collections import defaultdict
from itertools import permutations
import numpy as np
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols, EXT_MAGIC
from stream_bind import hevc_au_scan_blind, au_score, mkv_block_tc_scan, block_tc_score
CHUNK, MB, GB, SLAB, GVB = 1<<18, 1<<20, 1<<30, 1<<28, 4
VB = 0x2B77FF00000
NCOLS = 5
LF = open(os.path.join(OUT, "probe_b_category.log"), "w", encoding="utf-8", buffering=1)
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); LF.write(s + "\n")
import traceback
def _hook(t, v, tb):
    s = "".join(traceback.format_exception(t, v, tb)); print(s, flush=True); LF.write(s + "\n"); LF.flush()
sys.excepthook = _hook

scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))
def file_E(e):
    return ((VB + e["lcn_runs"][0][0] * MB) // GB) * GVB
# magic 索引
magic = defaultdict(set)
for f in glob.glob(os.path.join(OUT, "content_index", "disk_*.npz")):
    d = np.load(f); dk = int(os.path.basename(f).split("_")[1].split(".")[0])
    for si, ph in enumerate(d["slabs"]):
        mag = d["mag"][si]
        for rin in np.nonzero(mag)[0]:
            fl = int(mag[rin])
            for bit in [1,2,4,8,16,32]:
                if fl & bit: magic[(int(rin), bit)].add((dk, int(ph)))
# XOR-0 簇：slab -> [group]
g0 = json.load(open(os.path.join(OUT, "xor0_groups.json"), encoding="utf-8"))
slab2grp = defaultdict(list)
for gi, gr in enumerate(g0["groups"]):
    for s in gr["slabs"]:
        slab2grp[(s["disk"], s["phys"])].append(gi)

from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng = RecoveryEngine(error_sink=lambda r: None); pool = eng.scan_local_pool()
pm = {d.disk_id: d.device_path for d in pool.disks}
ps = {d.disk_id: d.partition_start for d in pool.disks}
dev, cache = {}, {}
def chunk_of(s, rin):
    k = (tuple(s), rin)
    if k in cache: return cache[k]
    dk, ph = s; off = ps[dk] + (ph + 2) * SLAB + rin * CHUNK
    if dk not in dev: dev[dk] = RawDevice(pm[dk])
    b = dev[dk].read(off, CHUNK)
    b = b if len(b) == CHUNK else b + b"\x00" * (CHUNK - len(b))
    if len(cache) > 3000: cache.clear()
    cache[k] = b; return b
def assemble_head(e, cm, kclust=16):
    parts = []
    for rr in e["lcn_runs"]:
        for c in range(rr[1]):
            if len(parts) >= kclust: return b"".join(parts)
            rin = ((VB + (rr[0]+c)*MB) % GB) // MB
            for jc in range(4):
                s = cm.get(data_cols(rin)[jc])
                if s is None: return None
                parts.append(chunk_of(s, rin))
    return b"".join(parts)

# 从 B 类样本中挑选（mp4 + mkv 各一）
TEST_E = [11400, 11440, 11600, 11716, 11872]
for E in TEST_E:
    fs = [e for e in scan["entries"] if e.get("deleted") and e.get("lcn_runs")
          and e["lcn_runs"][0][0] >= 0 and file_E(e) == E
          and e["name"].lower().endswith((".mkv", ".mp4"))]
    if not fs: P(f"E{E}: 无视频"); continue
    fs.sort(key=lambda e: (not e["name"].lower().endswith(".mkv"), -e.get("size", 0)))
    e0 = fs[0]
    ext = e0["name"].rsplit(".", 1)[-1].lower()
    flag = EXT_MAGIC.get(ext)
    rin_h = ((VB + e0["lcn_runs"][0][0]*MB) % GB) // MB
    anchors = magic.get((rin_h, flag), set())
    # 找含锚的簇
    gis = set()
    for s in anchors: gis |= set(slab2grp.get(s, []))
    P(f"E{E} {ext} 文件{len(fs)} 头锚{len(anchors)} 含锚簇{len(gis)}")
    if not gis: P("  ✗ 无含锚簇"); continue
    head_col = data_cols(rin_h)[0]
    t0 = time.time(); found = False
    for gi in gis:
        gs = [ (s["disk"], s["phys"]) for s in g0["groups"][gi]["slabs"] ]
        a0 = anchors & set(gs)
        if not a0: continue
        head_slab = sorted(a0)[0]
        others = [s for s in gs if s != head_slab]
        ocols = [c for c in range(NCOLS) if c != head_col]
        if len(others) != 4: continue
        for perm in permutations(range(4)):
            trial = {head_col: head_slab}
            for j, idx in enumerate(perm): trial[ocols[j]] = others[idx]
            stream = assemble_head(e0, trial)
            if not stream: continue
            if ext == "mkv":
                tr = mkv_block_tc_scan(stream); s, _n, nt = block_tc_score(tr)
                if nt >= 200 and s == 1.0:
                    P(f"  ✓ 解出 colmap（block_tc {nt}）{trial} 组{gi} {time.time()-t0:.0f}s"); found = True; break
                aus, _ = hevc_au_scan_blind(stream); sa, ma = au_score(aus)
                if ma == "normal" and len(aus) >= 8 and sa == 1.0:
                    P(f"  ✓ 解出 colmap（au {len(aus)}）{trial} 组{gi} {time.time()-t0:.0f}s"); found = True; break
            else:
                aus, _ = hevc_au_scan_blind(stream); sa, ma = au_score(aus)
                if ma == "normal" and len(aus) >= 8 and sa == 1.0:
                    P(f"  ✓ 解出 colmap（au {len(aus)}）{trial} 组{gi} {time.time()-t0:.0f}s"); found = True; break
        if found: break
    if not found: P(f"  ✗ 24×簇排列无零坏差 ({time.time()-t0:.0f}s)")
P("DONE")
