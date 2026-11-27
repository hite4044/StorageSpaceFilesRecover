# -*- coding: utf-8 -*-
"""verify_chain_conflict2 — 用跨组大文件的 au 判据裁决 gi35/gi50 的 E 归属。
簇只能属于一个 E；对旧/新两个 E 各自的 colmap，从跨该 E 的大文件流做 au 零坏差。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
from stream_bind import hevc_au_scan_blind, au_score
MB,GB,GVB,VB,SLAB,CHUNK=1<<20,1<<30,4,0x2B77FF00000,1<<28,1<<18
LF=open(os.path.join(OUT,"verify_chain_conflict2.log"),"w",encoding="utf-8",buffering=1)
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

def file_Es(e):
    s=set()
    for r in e.get("lcn_runs",[]):
        if r[0]<0:continue
        for c in range(r[1]): s.add(((VB+(r[0]+c)*MB)//GB)*GVB)
    return s
scan=json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
allE=[e for e in scan["entries"] if e.get("deleted") and e.get("size") and e.get("lcn_runs") and all(r[0]>=0 for r in e["lcn_runs"])]

def check(E,cm):
    """找所有跨 E 的视频文件，取该 E 段的行拼装，au 判据。"""
    best=None
    for e in allE:
        if not e["name"].lower().endswith((".mkv",".mp4")):continue
        if E not in file_Es(e):continue
        parts=[]
        for r in e["lcn_runs"]:
            for c in range(r[1]):
                voff=VB+(r[0]+c)*MB
                if ((voff//GB)*GVB)!=E:continue
                rin=(voff%GB)//MB
                for jc in range(4):
                    s=cm.get(data_cols(rin)[jc]);parts.append(chunk(s,rin) if s else b"\x00"*CHUNK)
        if len(parts)<32:continue
        aus,_=hevc_au_scan_blind(b"".join(parts[:64]))
        s,m=au_score(aus)
        if m=="normal" and len(aus)>=8 and (best is None or s>best[0]):best=(s,len(aus),e["name"])
    return best

old=json.load(open(os.path.join(OUT,"group_maps_chain.pre_expand.bak.json"),encoding="utf-8"))["solved"]
new=json.load(open(os.path.join(OUT,"group_maps_chain.json",),encoding="utf-8"))["solved"]
for gi,Eo,En in [(35,11140,11548),(50,11624,11620)]:
    P(f"\ngi={gi} 旧 E{Eo} vs 新 E{En}")
    for E,src,lbl in [(Eo,old,"OLD"),(En,new,"NEW")]:
        r=src.get(str(gi))
        if not r or r.get("E")!=E:P(f"  {lbl}: 无记录");continue
        cm={int(c):tuple(s) for c,s in r["colmap"].items()}
        P(f"  {lbl} E{E}: au={check(E,cm)}")
P("DONE")
