# -*- coding: utf-8 -*-
"""diag_492_break.py — 定位492组装流断点，逐块检查Cluster标记与EBML有效性。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
CHUNK,MB,GB,SLAB=1<<18,1<<20,1<<30,1<<28
VB=0x2B77FF00000
_LF=open(os.path.join(OUT,"diag492break.txt"),"w",encoding="utf-8",buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a);print(s,flush=True);_LF.write(s+"\n")

from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng=RecoveryEngine(error_sink=lambda r:None);pool=eng.scan_local_pool()
pm={d.disk_id:d.device_path for d in pool.disks};pstart={d.disk_id:d.partition_start for d in pool.disks}
dev,cache={},{}
def chunk_of(s,rin):
    k=(tuple(s),rin)
    if k in cache:return cache[k]
    dk,ph=s;off=pstart[dk]+(ph+2)*SLAB+rin*CHUNK
    if dk not in dev:dev[dk]=RawDevice(pm[dk])
    b=dev[dk].read(off,CHUNK);b=b if len(b)==CHUNK else b+b"\x00"*(CHUNK-len(b))
    cache[k]=b;return b

scan=json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
e=next(x for x in scan["entries"] if "2026-01-24 19-45-30" in x["name"])
sb=json.load(open(os.path.join(OUT,"group_maps_solved.json"),encoding="utf-8"))
cm={int(c):tuple(s) for c,s in sb['solved']['1836']['colmap'].items()}
P("492 colmap:",cm)
P("lcn_runs:",e['lcn_runs'][:10],"size",e['size'])

# 拼前8MB，逐256KB块打印 Cluster 标记计数 + 首字节
parts=[]
for r in e["lcn_runs"]:
    for c in range(r[1]):
        if len(parts)>=8:break
        voff=VB+(r[0]+c)*MB;rin=((voff)%GB)//MB
        for jc in range(4):
            if len(parts)>=8:break
            s=cm.get(data_cols(rin)[jc])
            ch=chunk_of(s,rin) if s else b"\x00"*CHUNK
            parts.append(ch)
    if len(parts)>=8:break
P("拼装块数:",len(parts))
for i,ch in enumerate(parts):
    cl=ch.count(b"\x1f\x43\xb6\x75")
    P(f"  chunk{i} (行{223+i//4} data列{jc if False else i%4}) slab={cm.get(data_cols(223+i//4)[i%4])} cluster标记={cl} 首16={ch[:16].hex(' ')}")
