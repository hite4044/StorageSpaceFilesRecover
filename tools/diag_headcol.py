# -*- coding: utf-8 -*-
"""diag_headcol.py — 确认文件492头块实际所在slab/列，逐个slab查EBML魔数（管理员）。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
CHUNK,MB,GB,SLAB=1<<18,1<<20,1<<30,1<<28
VB=0x2B77FF00000
_LF=open(os.path.join(OUT,"diagheadcol.txt"),"w",encoding="utf-8",buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a);print(s,flush=True);_LF.write(s+"\n")

from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng=RecoveryEngine(error_sink=lambda r:None);pool=eng.scan_local_pool()
pm={d.disk_id:d.device_path for d in pool.disks};ps={d.disk_id:d.partition_start for d in pool.disks}
dev={}
def chunk_of(s,rin):
    dk,ph=s;off=ps[dk]+(ph+2)*SLAB+rin*CHUNK
    if dk not in dev:dev[dk]=RawDevice(pm[dk])
    b=dev[dk].read(off,CHUNK)
    return b if len(b)==CHUNK else b+b"\x00"*(CHUNK-len(b))

scan=json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
e=next(x for x in scan["entries"] if "2026-01-24 19-45-30" in x["name"])
lcn=e["lcn_runs"][0][0];rin=((VB+lcn*MB)%GB)//MB
P("头 rin=",rin," data_cols=",data_cols(rin))
# 15组的所有相关slab
gj=json.load(open(os.path.join(OUT,"xor0_groups.json"),encoding="utf-8"))
HEAD=(191,889)
related=set()
for gi,g in enumerate(gj["groups"]):
    slabs=[(int(s["disk"]),int(s["phys"])) for s in g["slabs"]]
    if HEAD in slabs:
        for s in slabs: related.add(s)
P("相关slab数:",len(related))
# 逐个读 row=rin 块，查 EBML 头 1a45dfa3
for s in sorted(related):
    b=chunk_of(s,rin)
    tag="EBML-HDR" if b[:4]==b"\x1a\x45\xdf\xa3" else ""
    P(f"  slab {s}: {b[:8].hex(' ')} {tag}")
P("DONE")
