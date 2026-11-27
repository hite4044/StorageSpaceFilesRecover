# -*- coding: utf-8 -*-
"""verify_type4 — 用 au 判据验证 type4 的 6 个需求E colmap 是否正确（只读）。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
from stream_bind import hevc_au_scan_blind, au_score
GB,MB,GVB,VB,SLAB,CHUNK=1<<30,1<<20,4,0x2B77FF00000,1<<28,1<<18
LF=open(os.path.join(OUT,"verify_type4.log"),"w",encoding="utf-8",buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a);print(s,flush=True);LF.write(s+"\n")
from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng=RecoveryEngine(error_sink=lambda r:None);pool=eng.scan_local_pool()
pm={d.disk_id:d.device_path for d in pool.disks};ps={d.disk_id:d.partition_start for d in pool.disks}
dev={}
def chunk(s,rin):
    dk,ph=s;off=ps[dk]+(ph+2)*SLAB+rin*CHUNK
    if dk not in dev:dev[dk]=RawDevice(pm[dk])
    b=dev[dk].read(off,CHUNK);return b if len(b)==CHUNK else b+b"\x00"*(CHUNK-len(b))
scan=json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
def file_Es(e):
    s=set()
    for r in e.get("lcn_runs",[]):
        if r[0]<0:continue
        for c in range(r[1]):s.add(((VB+(r[0]+c)*MB)//GB)*GVB)
    return s
def au_at(E,cm):
    best=None
    for e in scan["entries"]:
        if not e.get("deleted") or not e.get("lcn_runs") or not e["name"].lower().endswith((".mkv",".mp4")):continue
        if E not in file_Es(e):continue
        parts=[]
        for r in e["lcn_runs"]:
            for c in range(r[1]):
                voff=VB+(r[0]+c)*MB
                if ((voff//GB)*GVB)!=E:continue
                rin=(voff%GB)//MB
                for jc in range(4):
                    s=cm.get(data_cols(rin)[jc]);parts.append(chunk(s,rin) if s else b"\x00"*CHUNK)
            if len(parts)>=64:break
        if len(parts)<32:continue
        aus,_=hevc_au_scan_blind(b"".join(parts[:64]))
        sc,m=au_score(aus)
        if m=="normal" and len(aus)>=8 and (best is None or sc>best[0]):best=(round(sc,4),len(aus),e["name"][:30])
    return best
t4=json.load(open(os.path.join(OUT,"group_maps_type4.json"),encoding="utf-8"))["solved"]
for E_str,r in sorted(t4.items(),key=lambda x:int(x[0])):
    E=int(E_str);cm={int(c):tuple(s) for c,s in r["colmap"].items()}
    P(f"E{E}: type4 au={au_at(E,cm)}")
P("DONE")
