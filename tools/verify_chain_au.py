# -*- coding: utf-8 -*-
"""verify_chain_au.py — 验证 chain_anchor au 判据的判别力（只读物理盘）。

构造：取一个已知的跨组边界（A 组尾部 + B 组行 0），
对 B 组正确 colmap 与打乱 colmap 分别跑 hevc_au_scan_blind + au_score，
确认正确→零坏差、错列→乱序。
"""
import json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols
from stream_bind import hevc_au_scan_blind, au_score
CHUNK, SLAB = 1 << 18, 1 << 28
LF = open(os.path.join(OUT, "verify_chain_au.log"), "w", encoding="utf-8", buffering=1)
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
GB, MB, GVB, VB = 1 << 30, 1 << 20, 4, 0x2B77FF00000
# 取 501（B✓ mkv, au frozen — 应走 block_tc 回退）和 500（au 正常）
for key, label in [("2026-02-10 17-13-28", "500"), ("2026-02-10 18-13-38", "501")]:
    e = next((x for x in scan["entries"] if key in x["name"]), None)
    if not e: continue
    lcn0 = e["lcn_runs"][0][0]
    E0 = ((VB + lcn0 * MB) // GB) * GVB
    # 正确 colmap：从已绑定来源找 E0
    cm = None
    for fn in ["group_maps_chain.json", "group_maps_recheck.json",
               "group_maps_solved.json"]:
        p = os.path.join(OUT, fn)
        if not os.path.exists(p): continue
        d = json.load(open(p, encoding="utf-8"))
        for sec in ["solved", "full"]:
            for k, r in d.get(sec, {}).items():
                if r.get("E") == E0 and r.get("colmap"):
                    cm = {int(c): tuple(s) for c, s in r["colmap"].items()}
                    break
            if cm: break
        if cm: break
    if not cm:
        P(f"{label} E{E0}: 无绑定 colmap"); continue
    rin0 = ((VB + lcn0 * MB) % GB) // MB
    # 组装 16 行（从文件头 rin）
    def asm(cmap):
        parts = []
        for rin in range(rin0, rin0 + 16):
            for jc in range(4):
                parts.append(chunk(cmap[data_cols(rin)[jc]], rin))
        return b"".join(parts)
    good = asm(cm)
    aus, _ = hevc_au_scan_blind(good)
    s, mode = au_score(aus)
    P(f"{label} E{E0} rin0={rin0}: 正确 colmap au 样本={len(aus)} score={s:.3f} mode={mode}")
    # 打乱：交换两个数据列的 slab
    bad = dict(cm)
    bad[0], bad[1] = cm[1], cm[0]
    aus2, _ = hevc_au_scan_blind(asm(bad))
    s2, m2 = au_score(aus2)
    P(f"   交换 col0/1: 样本={len(aus2)} score={s2:.3f} mode={m2} "
      f"{'判死✓' if s2 != 1.0 else '漏检✗'}")
P("DONE")
