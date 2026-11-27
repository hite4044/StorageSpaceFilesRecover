# -*- coding: utf-8 -*-
"""diag_try15.py — 测试15个含头块slab的XOR-0组，逐组组装+POC（含异常捕获）。"""
import json, os, sys, traceback
from itertools import permutations
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
from stream_bind import mkv_poc_score
CHUNK,MB,GB,SLAB=1<<18,1<<20,1<<30,1<<28
VB=0x2B77FF00000
_LF=open(os.path.join(OUT,"diagtry15.txt"),"w",encoding="utf-8",buffering=1)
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
lcn=e["lcn_runs"][0][0];rin_h=((VB+lcn*MB)%GB)//MB;hc=data_cols(rin_h)[0]
HEAD=(191,889)
gj=json.load(open(os.path.join(OUT,"xor0_groups.json"),encoding="utf-8"))
groups=[]
for gi,g in enumerate(gj["groups"]):
    slabs=[(int(s["disk"]),int(s["phys"])) for s in g["slabs"]]
    if HEAD in slabs:groups.append((gi,slabs))
P("groups:",len(groups),"rin_h",rin_h,"hc",hc)

def assemble(cm):
    parts=[]
    for r in e["lcn_runs"]:
        for c in range(r[1]):
            if len(parts)>=16:return b"".join(parts)
            rin=((VB+(r[0]+c)*MB)%GB)//MB
            for jc in range(4):
                if len(parts)>=16:return b"".join(parts)
                s=cm.get(data_cols(rin)[jc])
                if s is None:return None
                parts.append(chunk_of(s,rin))
    return b"".join(parts)

for gi,slabs in groups:
    others=[s for s in slabs if s!=HEAD]
    cols=[c for c in range(5) if c!=hc]
    best=(0,0.0,None)
    for perm in permutations(range(4)):
        trial={hc:HEAD}
        for j,i in enumerate(perm):trial[cols[j]]=others[i]
        try:
            st=assemble(trial)
            if not st:continue
            _,fr,pscore,_,_=mkv_poc_score(st)
            if (fr,pscore)>best[:2]:best=(fr,pscore,perm)
        except Exception as ex:
            P(f"  gi{gi} perm{perm} EXC {type(ex).__name__}: {ex}")
            continue
    P(f"gi{gi} best frames={best[0]} ps={best[1]:.3f} perm={best[2]} slabs={slabs}")
P("DONE")
