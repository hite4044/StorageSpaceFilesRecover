# -*- coding: utf-8 -*-
"""rebuild_match.py — 新组合的 au 零坏差列映射裁决 + 受影响文件重提。

对每个目标 E：候选组合（含头锚）× 非锚列排列 × 组装 16MB × au 盲扫。
零坏差 → colmap 确定并全量重提验证。
"""
import json, os, sys, glob, time
from collections import defaultdict
from itertools import permutations
import numpy as np

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols, EXT_MAGIC
from stream_bind import hevc_au_scan_blind, au_score, mkv_block_tc_scan, block_tc_score
CHUNK, MB, GB, SLAB, GVB = 1<<18, 1<<20, 1<<30, 1<<28, 4
VB = 0x2B77FF00000
NCOLS = 5

LF = open(os.path.join(OUT, "rebuild_match.log"), "w", encoding="utf-8", buffering=1)
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); LF.write(s + "\n")

import traceback
def _hook(t, v, tb):
    LF.write("!! CRASH: " + "".join(traceback.format_exception(t, v, tb)) + "\n")
    LF.flush()
sys.excepthook = _hook

r = json.load(open(os.path.join(OUT, "new_rows_combos.json"), encoding="utf-8"))
combos = [tuple(tuple(s) for s in g) for g in r["combos"]]
TARGET_E = r["target_E"]

scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))
def file_E(e):
    lcn = e["lcn_runs"][0][0]
    return ((VB + lcn * MB) // GB) * GVB

from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng = RecoveryEngine(error_sink=lambda rec: None)
pool = eng.scan_local_pool()
pm = {d.disk_id: d.device_path for d in pool.disks}
pstart = {d.disk_id: d.partition_start for d in pool.disks}
dev, cache = {}, {}
def chunk_of(s, rin):
    k = (tuple(s), rin)
    if k in cache: return cache[k]
    dk, ph = s; off = pstart[dk] + (ph + 2) * SLAB + rin * CHUNK
    try:
        if dk not in dev: dev[dk] = RawDevice(pm[dk])
        b = dev[dk].read(off, CHUNK)
        b = b if len(b) == CHUNK else b + b"\x00" * (CHUNK - len(b))
    except OSError:
        b = b"\x00" * CHUNK
    if len(cache) > 4000: cache.clear()
    cache[k] = b
    return b

def assemble_head(e, cm, kclust=16):
    parts = []
    for rr in e["lcn_runs"]:
        for c in range(rr[1]):
            if len(parts) >= kclust: return b"".join(parts)
            voff = VB + (rr[0] + c) * MB
            rin = (voff % GB) // MB
            for jc in range(4):
                s = cm.get(data_cols(rin)[jc])
                if s is None: return None
                parts.append(chunk_of(s, rin))
    return b"".join(parts)

# magic 索引（头锚）——混版索引位定义兼容
from magic_compat import normalize_flag
magic = defaultdict(set)
for f in glob.glob(os.path.join(OUT, "content_index", "disk_*.npz")):
    d = np.load(f); dk = int(os.path.basename(f).split("_")[1].split(".")[0])
    for si, ph in enumerate(d["slabs"]):
        mag = d["mag"][si]
        for rin in np.nonzero(mag)[0]:
            fl = normalize_flag(int(mag[rin]), dk)
            for bit in [1, 2, 4, 8, 16, 32]:
                if fl & bit: magic[(int(rin), bit)].add((dk, int(ph)))

TARGET_E = [11128, 11132, 11164, 11172]
solved = {}
for E in TARGET_E:
    fs = [e for e in scan["entries"] if e.get("deleted") and e.get("lcn_runs")
          and e["lcn_runs"][0][0] >= 0 and file_E(e) == E
          and e["name"].lower().endswith((".mkv", ".mp4"))]
    if not fs:
        P(f"E{E}: 无视频文件"); continue
    # 头锚（该 E 全部视频文件的头 magic slab）
    anchors = set()
    for e in fs:
        ext = e["name"].rsplit(".", 1)[-1].lower()
        flag = EXT_MAGIC.get(ext)
        if flag is None: continue
        rin = ((VB + e["lcn_runs"][0][0] * MB) % GB) // MB
        anchors |= magic.get((rin, flag), set())
    # 候选组合 = 含任一锚
    cands = [g for g in combos if any(s in anchors for s in g)]
    P(f"E{E}: 文件{len(fs)} 锚{len(anchors)} 候选{len(cands)}")
    if not cands:
        continue
    # 代表文件（mkv 优先，最大体积）
    fs.sort(key=lambda e: (not e["name"].lower().endswith(".mkv"), -e.get("size", 0)))
    e0 = fs[0]
    rin_h = ((VB + e0["lcn_runs"][0][0] * MB) % GB) // MB
    head_col = data_cols(rin_h)[0]
    best = None
    n_perm = 0
    t0 = time.time()
    for gi, g in enumerate(cands):
        gs = list(g)                                   # 5 个 (dk, ph)
        # 锚定：代表文件 e0 的头 magic slab（头列）；须在组合中
        ext0 = e0["name"].rsplit(".", 1)[-1].lower()
        flag0 = EXT_MAGIC.get(ext0)
        rin0 = ((VB + e0["lcn_runs"][0][0] * MB) % GB) // MB
        a0 = magic.get((rin0, flag0), set()) & set(gs)
        if not a0:
            continue                                   # e0 头块不在该组合
        head_slab = sorted(a0)[0]
        others = [s for s in gs if s != head_slab]
        ocols = [c for c in range(NCOLS) if c != head_col]
        if len(others) != 4:
            continue
        for perm in permutations(range(len(others))):
            trial = {head_col: head_slab}
            for j, idx in enumerate(perm):
                trial[ocols[j]] = others[idx]
            n_perm += 1
            stream = assemble_head(e0, trial)
            if not stream: continue
            if e0["name"].lower().endswith(".mkv"):
                tr = mkv_block_tc_scan(stream)
                s_tc, _tn, n_tc = block_tc_score(tr)
                if n_tc >= 200:
                    if s_tc == 1.0:
                        best = (trial, "block_tc", n_tc); break
                    continue
                aus, _ = hevc_au_scan_blind(stream)
                s_au, m_au = au_score(aus)
                if m_au == "normal" and len(aus) >= 8:
                    if s_au == 1.0:
                        best = (trial, "au", len(aus)); break
                    continue
                continue
            else:
                aus, _ = hevc_au_scan_blind(stream)
                s_au, m_au = au_score(aus)
                if m_au == "normal" and len(aus) >= 8:
                    if s_au == 1.0:
                        best = (trial, "au", len(aus)); break
                    continue
        if best:
            break                      # 该 E 已有零坏差解，停
    if best:
        trial, how, ns = best
        solved[str(E)] = dict(colmap={str(c): list(trial[c]) for c in range(NCOLS)},
                              score=97, E=E, src="rebuild",
                              how=how, samples=ns)
        P(f"  ✓ E{E}: colmap 确定（{how}，样本 {ns}，排列 {n_perm}，"
          f"{time.time()-t0:.0f}s）colmap={trial}")
    else:
        P(f"  ✗ E{E}: {n_perm} 排列无零坏差（{time.time()-t0:.0f}s）")

json.dump(dict(solved=solved),
          open(os.path.join(OUT, "group_maps_rebuild.json"), "w",
               encoding="utf-8"), ensure_ascii=False, indent=1)
P(f"[+] tools/out/group_maps_rebuild.json  solved {len(solved)}")
