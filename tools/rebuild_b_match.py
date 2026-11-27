# -*- coding: utf-8 -*-
"""rebuild_b_match — 43 个"已有簇待裁决" E 的列序消歧（只读物理盘）。

对每个 B 类 E：magic 头锚固定列 → 现有 3085 簇候选 → 24 列排列 →
多文件联合判据（au 零坏差 / block_tc 零坏差 / 结构验证器 + tail_ok）。
输出 tools/out/group_maps_rebuild_b.json。
"""
import json, os, sys, glob, time
from collections import defaultdict, Counter
from itertools import permutations
import numpy as np

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols, EXT_MAGIC, VERIFY
from stream_bind import (hevc_au_scan_blind, au_score,
                         mkv_block_tc_scan, block_tc_score)
CHUNK, MB, GB, SLAB, GVB = 1 << 18, 1 << 20, 1 << 30, 1 << 28, 4
VB = 0x2B77FF00000
NCOLS = 5

LF = open(os.path.join(OUT, "rebuild_b_match.log"), "w", encoding="utf-8", buffering=1)
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); LF.write(s + "\n")
import traceback
def _hook(t, v, tb):
    s = "".join(traceback.format_exception(t, v, tb))
    print("!! CRASH " + s, flush=True); LF.write("!! CRASH " + s + "\n"); LF.flush()
sys.excepthook = _hook

t_start = time.time()
P("== rebuild_b_match 启动 ==")

# ---------------- 数据加载 ----------------
scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))
deleted = [e for e in scan["entries"]
           if e.get("deleted") and e.get("size") and e.get("lcn_runs")
           and all(r[0] >= 0 for r in e["lcn_runs"])]
g0 = json.load(open(os.path.join(OUT, "xor0_groups.json"), encoding="utf-8"))
groups = g0["groups"]
P(f"删除文件 {len(deleted)}  XOR-0 簇 {len(groups)}")

def file_E(e):
    return ((VB + e["lcn_runs"][0][0] * MB) // GB) * GVB

# 已绑定 E（并入 rebuild）
groups_bound = {}
def merge(fn, secs):
    p = os.path.join(OUT, fn)
    if not os.path.exists(p): return
    d = json.load(open(p, encoding="utf-8"))
    for sec in secs:
        for k, r in d.get(sec, {}).items():
            cm = r.get("colmap")
            if cm and len(cm) == 5 and r.get("E") is not None:
                groups_bound[int(k)] = r["E"]
for fn, secs in [("group_maps_solved.json", ["full", "solved"]),
                 ("group_maps_tail.json", ["solved"]),
                 ("group_maps_pocfix.json", ["solved"]),
                 ("group_maps_chain.json", ["solved"]),
                 ("group_maps_recheck.json", ["solved"]),
                 ("group_maps_e11376.json", ["solved"]),
                 ("group_maps_rebuild.json", ["solved"])]:
    merge(fn, secs)
bound_E = set(groups_bound.values())
need_E = set()
for e in deleted:
    for r in e["lcn_runs"]:
        for c in range(r[1]):
            need_E.add(((VB + (r[0] + c) * MB) // GB) * GVB)
unbound = sorted(need_E - bound_E)
P(f"未绑定 E {len(unbound)}")

# magic 索引 (rin,flag) -> slabs
from magic_compat import normalize_flag          # 混版索引位定义兼容
magic = defaultdict(set)
for f in glob.glob(os.path.join(OUT, "content_index", "disk_*.npz")):
    d = np.load(f); dk = int(os.path.basename(f).split("_")[1].split(".")[0])
    for si, ph in enumerate(d["slabs"]):
        mag = d["mag"][si]
        for rin in np.nonzero(mag)[0]:
            fl = normalize_flag(int(mag[rin]), dk)
            for bit in [1, 2, 4, 8, 16, 32]:
                if fl & bit:
                    magic[(int(rin), bit)].add((dk, int(ph)))
P(f"magic 索引键 {len(magic)}")

# slab -> 簇
slab2groups = defaultdict(list)
for gi, gr in enumerate(groups):
    for s in gr["slabs"]:
        slab2groups[(s["disk"], s["phys"])].append(gi)

# ---------------- 物理盘读取 ----------------
from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng = RecoveryEngine(error_sink=lambda r: None)
pool = eng.scan_local_pool()
pm = {d.disk_id: d.device_path for d in pool.disks}
pstart = {d.disk_id: d.partition_start for d in pool.disks}
dev, cache = {}, {}
def chunk_of(s, rin):
    k = (tuple(s), rin)
    if k in cache: return cache[k]
    dk, ph = s; off = pstart[dk] + (ph + 2) * SLAB + rin * CHUNK
    if dk not in dev: dev[dk] = RawDevice(pm[dk])
    b = dev[dk].read(off, CHUNK)
    b = b if len(b) == CHUNK else b + b"\x00" * (CHUNK - len(b))
    if len(cache) > 4000: cache.clear()
    cache[k] = b
    return b

def assemble(e, cm, kclust):
    """按列映射拼装文件前 kclust 簇字节流。"""
    parts = []
    for rr in e["lcn_runs"]:
        for c in range(rr[1]):
            if len(parts) >= kclust:
                return b"".join(parts)
            rin = ((VB + (rr[0] + c) * MB) % GB) // MB
            for jc in range(4):
                s = cm.get(data_cols(rin)[jc])
                if s is None: return None
                parts.append(chunk_of(s, rin))
    return b"".join(parts)

def judge(e, cm, kclust):
    """返回 (strength, detail)。strength: 2=au/tc零坏差 1=结构验证 0=失败。"""
    ext = e["name"].rsplit(".", 1)[-1].lower()
    buf = assemble(e, cm, kclust)
    if not buf: return 0, ""
    if ext in ("mkv", "mp4"):
        aus, _ = hevc_au_scan_blind(buf)
        s, m = au_score(aus)
        if m == "normal" and len(aus) >= 8 and s == 1.0:
            return 2, f"au(n={len(aus)})"
        if ext == "mkv":
            tr = mkv_block_tc_scan(buf)
            st, _n, nt = block_tc_score(tr)
            if nt >= 200 and st == 1.0:
                return 2, f"block_tc(n={nt})"
        # 结构性兜底（mp4 box 链 / mkv cluster）
        vf = VERIFY.get(ext)
        if vf and vf(buf): return 1, f"struct-{ext}"
        return 0, ""
    # 非时序流：结构验证器
    vf = VERIFY.get(ext)
    if vf and vf(buf): return 1, f"struct-{ext}"
    return 0, ""

# ---------------- B 类筛选 ----------------
targets = []
for E in unbound:
    fs = [e for e in deleted if file_E(e) == E]
    has_anchor_cluster = False
    for e in fs:
        ext = e["name"].rsplit(".", 1)[-1].lower()
        flag = EXT_MAGIC.get(ext)
        if flag is None: continue
        rin_h = ((VB + e["lcn_runs"][0][0] * MB) % GB) // MB
        for s in magic.get((rin_h, flag), ()):
            if slab2groups.get(s): has_anchor_cluster = True; break
        if has_anchor_cluster: break
    if has_anchor_cluster:
        targets.append((E, fs))
P(f"B 类（有头锚+含锚簇）E {len(targets)}")

# ---------------- 逐 E 裁决 ----------------
solved = {}
for idx, (E, fs) in enumerate(targets):
    t0 = time.time()
    P(f"\n[{idx+1}/{len(targets)}] E{E} 文件{len(fs)} "
      f"扩展名{dict(Counter(e['name'].rsplit('.',1)[-1].lower() for e in fs))}")

    # 头锚：col -> slab（多文件可固定多列），并记录所属簇
    anchor_by_grp = defaultdict(dict)   # gi -> {col: slab}
    for e in fs:
        ext = e["name"].rsplit(".", 1)[-1].lower()
        flag = EXT_MAGIC.get(ext)
        if flag is None: continue
        rin_h = ((VB + e["lcn_runs"][0][0] * MB) % GB) // MB
        col_h = data_cols(rin_h)[0]
        for s in magic.get((rin_h, flag), ()):
            for gi in slab2groups.get(s, ()):
                anchor_by_grp[gi].setdefault(col_h, s)

    if not anchor_by_grp:
        P("  ✗ 无锚簇"); continue

    best = None   # (strength, detail, cm)
    tried_grp = tried_perm = 0
    # 先做视频文件（强判据优先）——同一 E 内按 mk v/mp4 排序
    fs_video = sorted([e for e in fs if e["name"].rsplit(".", 1)[-1].lower() in ("mkv", "mp4")],
                      key=lambda e: (not e["name"].lower().endswith(".mkv"), -e.get("size", 0)))
    fs_all = fs_video + [e for e in fs if e not in fs_video]

    for gi, anch in sorted(anchor_by_grp.items(), key=lambda kv: -len(kv[1])):
        gslabs = [(s["disk"], s["phys"]) for s in groups[gi]["slabs"]]
        used = set(anch.values())
        rest = [x for x in gslabs if x not in used]
        freecols = [c for c in range(NCOLS) if c not in anch]
        if len(rest) != len(freecols): continue
        tried_grp += 1
        for perm in permutations(rest):
            cm = dict(anch)
            for c, s in zip(freecols, perm): cm[c] = s
            tried_perm += 1
            for e in fs_all:
                for kclust in (16, 8, 32):
                    st, detail = judge(e, cm, kclust)
                    if st == 2:
                        best = (2, detail + f" {e['name'][:20]} k{kclust}", cm)
                        break
                if best and best[0] == 2: break
            if best and best[0] == 2: break
        if best and best[0] == 2: break

    if best:
        st, detail, cm = best
        solved[str(E)] = dict(colmap={str(c): list(s) for c, s in cm.items()},
                              score=96, E=E, src="rebuild_b", how=detail)
        P(f"  ✓ E{E} 解出 [{detail}] 组试{tried_grp} 排列{tried_perm} "
          f"用时{time.time()-t0:.0f}s colmap={cm}")
    else:
        P(f"  ✗ E{E} 无强解 组试{tried_grp} 排列{tried_perm} 用时{time.time()-t0:.0f}s")

json.dump(dict(solved=solved),
          open(os.path.join(OUT, "group_maps_rebuild_b.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
P(f"\n== 完成：解出 {len(solved)}/{len(targets)}  总用时 {time.time()-t_start:.0f}s ==")
P("[+] tools/out/group_maps_rebuild_b.json")
