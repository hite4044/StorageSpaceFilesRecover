# -*- coding: utf-8 -*-
"""verify_chain_conflict — 对 chain 扩张后 E 被改派的簇，用 au 判据判定哪个 E 正确。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
from stream_bind import hevc_au_scan_blind, au_score
MB,GB,GVB,VB,SLAB,CHUNK=1<<20,1<<30,4,0x2B77FF00000,1<<28,1<<18
LF=open(os.path.join(OUT,"verify_chain_conflict.log"),"w",encoding="utf-8",buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a);print(s,flush=True);LF.write(s+"\n")
import traceback
def _hook(t,v,tb):
    s="".join(traceback.format_exception(t,v,tb));print(s,flush=True);LF.write(s+"\n");LF.flush()
sys.excepthook=_hook
from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng=RecoveryEngine(error_sink=lambda r:None);pool=eng.scan_local_pool()
pm={d.disk_id:d.device_path for d in pool.disks}
ps={d.disk_id:d.partition_start for d in pool.disks}
dev={}
def chunk(s,rin):
    dk,ph=s;off=ps[dk]+(ph+2)*SLAB+rin*CHUNK
    if dk not in dev:dev[dk]=RawDevice(pm[dk])
    b=dev[dk].read(off,CHUNK);return b if len(b)==CHUNK else b+b"\x00"*(CHUNK-len(b))
scan=json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
def files_of_E(E):
    return [e for e in scan["entries"] if e.get("deleted") and e.get("lcn_runs")
            and ((VB+e["lcn_runs"][0][0]*MB)//GB)*GVB==E
            and e["name"].lower().endswith((".mkv",".mp4"))]
def au_of(E,cm):
    fs=files_of_E(E);fs.sort(key=lambda e:-e.get("size",0))
    best=None
    for e in fs[:3]:
        parts=[];rin0=((VB+e["lcn_runs"][0][0]*MB)%GB)//MB
        for rin in range(rin0,min(rin0+16,1024)):
            for jc in range(4):
                s=cm.get(data_cols(rin)[jc]);parts.append(chunk(s,rin) if s else b"\x00"*CHUNK)
        aus,_=hevc_au_scan_blind(b"".join(parts));s,m=au_score(aus)
        if m=="normal" and len(aus)>=8 and (best is None or s>best[0]):best=(s,len(aus),e["name"])
    return best
old=json.load(open(os.path.join(OUT,"group_maps_chain.pre_expand.bak.json"),encoding="utf-8"))["solved"]
new=json.load(open(os.path.join(OUT,"group_maps_chain.json"),encoding="utf-8"))["solved"]
cases=[(35,11140,11548),(50,11624,11620)]
for gi,Eold,Enew in cases:
    P(f"\ngi={gi}: 旧 E{Eold} vs 新 E{Enew}")
    for E,label,src in [(Eold,"OLD",old),(Enew,"NEW",new)]:
        r=src.get(str(gi))
        if not r or r.get("E")!=E: P(f"  {label} E{E}: 记录不存在");continue
        cm={int(c):tuple(s) for c,s in r["colmap"].items()}
        b=au_of(E,cm)
        P(f"  {label} E{E}: au={b}")
P("DONE")
