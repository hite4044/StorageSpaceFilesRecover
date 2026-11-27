# -*- coding: utf-8 -*-
"""verify_stream_v2 — 验证 stream_bind_v2 结果：2 个 solved 组 au 零坏差；
裁决 gi1325 被 E11720 与 E11360 同时认领的冲突（只能一个正确）。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
from stream_bind import hevc_au_scan_blind, au_score, au_longest_run
MB,GB,GVB,VB,SLAB,CHUNK=1<<20,1<<30,4,0x2B77FF00000,1<<28,1<<18
LF=open(os.path.join(OUT,"verify_stream_v2.log"),"w",encoding="utf-8",buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a);print(s,flush=True);LF.write(s+"\n")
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
def file_Es(e):
    s=set()
    for r in e.get("lcn_runs",[]):
        if r[0]<0:continue
        for c in range(r[1]):s.add(((VB+(r[0]+c)*MB)//GB)*GVB)
    return s
def au_at(E,cm,nrows=64):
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
            if len(parts)>=nrows*4:break
        if len(parts)<32:continue
        aus,_=hevc_au_scan_blind(b"".join(parts[:nrows*4]))
        sc,m=au_score(aus); run=au_longest_run(aus)
        if m=="normal" and len(aus)>=8 and (best is None or run>best[0]):best=(run,round(sc,4),len(aus),e["name"][:34])
    return best
d=json.load(open(os.path.join(OUT,"group_maps_stream.json"),encoding="utf-8"))
P("=== solved 组复验 ===")
for gi,r in d["solved"].items():
    cm={int(c):tuple(s) for c,s in r["colmap"].items()}
    P(f"  gi{gi} E{r['E']}: au={au_at(r['E'],cm)}")
P("\n=== gi1325 冲突裁决（同 slabs 贴 E11720 / E11360）===")
cm={int(c):tuple(s) for c,s in d["solved"]["1325"]["colmap"].items()}
for E in [11720,11360]:
    P(f"  E{E}: au={au_at(E,cm)}")
P("DONE")
