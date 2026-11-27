# -*- coding: utf-8 -*-
"""verify_rebuild_b — 独立复验 group_maps_rebuild_b.json 的 12 个 colmap：
用 extract_session 合并逻辑，对每个 E 的代表文件跑 au 零坏差；并检测 E 冲突。"""
import json, os, sys, glob
from collections import defaultdict
import numpy as np
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols, EXT_MAGIC
from stream_bind import hevc_au_scan_blind, au_score
MB, GB, GVB, VB, SLAB, CHUNK = 1<<20, 1<<30, 4, 0x2B77FF00000, 1<<28, 1<<18
LF = open(os.path.join(OUT, "verify_rebuild_b.log"), "w", encoding="utf-8", buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a); print(s,flush=True); LF.write(s+"\n")

# E -> [(gi, colmap, src)] 冲突检测
e2g = defaultdict(list)
for fn, secs in [("group_maps_solved.json",["full","solved"]),
                 ("group_maps_tail.json",["solved"]),("group_maps_pocfix.json",["solved"]),
                 ("group_maps_chain.json",["solved"]),("group_maps_recheck.json",["solved"]),
                 ("group_maps_e11376.json",["solved"]),("group_maps_rebuild.json",["solved"]),
                 ("group_maps_rebuild_b.json",["solved"])]:
    p=os.path.join(OUT,fn)
    if not os.path.exists(p): continue
    d=json.load(open(p,encoding="utf-8"))
    for sec in secs:
        for k,r in d.get(sec,{}).items():
            if r.get("colmap") and r.get("E") is not None:
                e2g[r["E"]].append((int(k),fn,{int(c):tuple(s) for c,s in r["colmap"].items()}))
conf=[(E,v) for E,v in e2g.items() if len(v)>1 and len({tuple(sorted(x[2].items())) for x in v})>1]
P(f"E 冲突（不同 colmap）: {len(conf)}")
for E,v in conf[:20]: P(f"  E{E}: {[(g,f) for g,f,_ in v]}")

from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng=RecoveryEngine(error_sink=lambda r:None); pool=eng.scan_local_pool()
pm={d.disk_id:d.device_path for d in pool.disks}
ps={d.disk_id:d.partition_start for d in pool.disks}
dev={}
def chunk(s,rin):
    dk,ph=s; off=ps[dk]+(ph+2)*SLAB+rin*CHUNK
    if dk not in dev: dev[dk]=RawDevice(pm[dk])
    b=dev[dk].read(off,CHUNK); return b if len(b)==CHUNK else b+b"\x00"*(CHUNK-len(b))

rb=json.load(open(os.path.join(OUT,"group_maps_rebuild_b.json"),encoding="utf-8"))["solved"]
scan=json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
P(f"\n=== 复验 {len(rb)} 个 rebuild_b colmap ===")
for E_str,rec in rb.items():
    E=int(E_str); cm={int(c):tuple(s) for c,s in rec["colmap"].items()}
    fs=[e for e in scan["entries"] if e.get("deleted") and e.get("lcn_runs")
        and ((VB+e["lcn_runs"][0][0]*MB)//GB)*GVB==E
        and e["name"].lower().endswith((".mkv",".mp4"))]
    fs.sort(key=lambda e:-e.get("size",0))
    best=None
    for e in fs[:3]:
        parts=[]
        for rr in e["lcn_runs"]:
            for c in range(rr[1]):
                if len(parts)>=32: break
                rin=((VB+(rr[0]+c)*MB)%GB)//MB
                for jc in range(4):
                    s=cm.get(data_cols(rin)[jc])
                    parts.append(chunk(s,rin) if s else b"\x00"*CHUNK)
            if len(parts)>=32: break
        aus,_=hevc_au_scan_blind(b"".join(parts))
        s,m=au_score(aus)
        if m=="normal" and len(aus)>=8 and (best is None or s>best[0]): best=(s,len(aus),e["name"])
    if best: P(f"  E{E}: au n={best[1]} score={best[0]:.4f} {'✓' if best[0]==1.0 else '✗'} {best[2][:30]}")
    else: P(f"  E{E}: 无 au 样本（非视频/样本不足）")
P("DONE")
