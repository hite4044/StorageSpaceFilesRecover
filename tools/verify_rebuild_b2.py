# -*- coding: utf-8 -*-
"""verify_rebuild_b2 — 对 E11340/E11872 遍历所有文件×窗口，确认是否存在 au 零坏差组合。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT); sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
from stream_bind import hevc_au_scan_blind, au_score
MB,GB,GVB,VB,SLAB,CHUNK=1<<20,1<<30,4,0x2B77FF00000,1<<28,1<<18
LF=open(os.path.join(OUT,"verify_rebuild_b2.log"),"w",encoding="utf-8",buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a); print(s,flush=True); LF.write(s+"\n")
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
for E_str in ["11340","11872"]:
    rec=rb[E_str]; cm={int(c):tuple(s) for c,s in rec["colmap"].items()}
    E=int(E_str)
    fs=[e for e in scan["entries"] if e.get("deleted") and e.get("lcn_runs")
        and ((VB+e["lcn_runs"][0][0]*MB)//GB)*GVB==E
        and e["name"].lower().endswith((".mkv",".mp4"))]
    fs.sort(key=lambda e:-e.get("size",0))
    P(f"\nE{E} colmap={cm} 文件{len(fs)}")
    for e in fs[:6]:
        for kclust in (8,16,32):
            parts=[]
            for rr in e["lcn_runs"]:
                for c in range(rr[1]):
                    if len(parts)>=kclust: break
                    rin=((VB+(rr[0]+c)*MB)%GB)//MB
                    for jc in range(4):
                        s=cm.get(data_cols(rin)[jc])
                        parts.append(chunk(s,rin) if s else b"\x00"*CHUNK)
                if len(parts)>=kclust: break
            aus,_=hevc_au_scan_blind(b"".join(parts))
            s,m=au_score(aus)
            mark=" <<< ZERO-BAD" if m=="normal" and len(aus)>=8 and s==1.0 else ""
            P(f"  {e['name'][:32]:32} k{kclust:<3} n={len(aus):<4} score={s:.4f} {m}{mark}")
P("DONE")
