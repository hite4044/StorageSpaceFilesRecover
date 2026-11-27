# -*- coding: utf-8 -*-
"""diag_ownership3 — 裁决 gi35 究竟属于哪个 E：用两个跨组大文件各自穿过 gi35 时的 au。
 gi35 无自身文件头，只能靠"哪个文件的流在 gi35 的 slab 上连续"来定归属。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
_LF=open(os.path.join(OUT,"diag_ownership3.log"),"w",encoding="utf-8",buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a);print(s,flush=True);_LF.write(s+"\n")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
from stream_bind import hevc_au_scan_blind, au_score
GB,MB,GVB,VB,SLAB,CHUNK=1<<30,1<<20,4,0x2B77FF00000,1<<28,1<<18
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
g0=json.load(open(os.path.join(OUT,"xor0_groups.json"),encoding="utf-8"))
slabs35=[(s["disk"],s["phys"]) for s in g0["groups"][35]["slabs"]]
scan=json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
# gi35 的两个候选 colmap（旧 E11140 / 新 E11548），slabs 相同但列序可能不同
old=json.load(open(os.path.join(OUT,"group_maps_chain.pre_expand.bak.json"),encoding="utf-8"))["solved"]["35"]
new=json.load(open(os.path.join(OUT,"group_maps_chain.json"),encoding="utf-8"))["solved"]["35"]
P("old colmap",old["colmap"])
P("new colmap",new["colmap"])
# 对每个跨 gi35 的 E，取该 E 的全部行，用两个 colmap 分别拼装算 au
def file_Es(e):
    s=set()
    for r in e.get("lcn_runs",[]):
        if r[0]<0:continue
        for c in range(r[1]):s.add(((VB+(r[0]+c)*MB)//GB)*GVB)
    return s
def au_at_E(E,cm):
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
        if len(parts)<64:continue
        aus,_=hevc_au_scan_blind(b"".join(parts[:128]))
        sc,m=au_score(aus)
        if m=="normal" and len(aus)>=8 and (best is None or sc>best[0]):best=(round(sc,4),len(aus),e["name"][:30])
    return best
for label,cmraw in [("OLD(E11140)",old["colmap"]),("NEW(E11548)",new["colmap"])]:
    cm={int(c):tuple(s) for c,s in cmraw.items()}
    P("\ncolmap",label)
    for E in [11140,11548]:
        P("  E%d au=%s"%(E,au_at_E(E,cm)))
