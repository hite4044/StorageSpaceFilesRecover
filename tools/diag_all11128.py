# -*- coding: utf-8 -*-
"""diag_all11128.py — 搜所有含头块slab的 XOR-0 组，全排列强判据（管理员）。"""
import json, os, sys
from itertools import permutations
import numpy as np
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols
from stream_bind import mkv_poc_score
CHUNK, MB, GB, SLAB, GVB = 1<<18, 1<<20, 1<<30, 1<<28, 4
VB = 0x2B77FF00000
_LF = open(os.path.join(OUT, "diagall11128.txt"), "w", encoding="utf-8", buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a); print(s,flush=True); _LF.write(s+"\n")

import traceback
def _excepthook(t, v, tb):
    _LF.write("CRASH: " + "".join(traceback.format_exception(t, v, tb)) + "\n")
    _LF.flush()
sys.excepthook = _excepthook

from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng=RecoveryEngine(error_sink=lambda r:None); pool=eng.scan_local_pool()
pm={d.disk_id:d.device_path for d in pool.disks}; ps={d.disk_id:d.partition_start for d in pool.disks}
dev,cache={},{}
def chunk_of(s,rin):
    k=(tuple(s),rin)
    if k in cache: return cache[k]
    dk,ph=s; off=ps[dk]+(ph+2)*SLAB+rin*CHUNK
    if dk not in dev: dev[dk]=RawDevice(pm[dk])
    b=dev[dk].read(off,CHUNK); b=b if len(b)==CHUNK else b+b"\x00"*(CHUNK-len(b))
    cache[k]=b; return b

gj=json.load(open(os.path.join(OUT,"xor0_groups.json"),encoding="utf-8"))
d=np.load(os.path.join(OUT,"fp_v2.npz")); keys,fpx=d["keys"],d["fpx"]
k2i={(int(a),int(b)):i for i,(a,b,s) in enumerate(keys.tolist())}
HEAD=(191,889)
# 所有含 HEAD 的 v2 确认 XOR-0 组
groups=[]
for gi,g in enumerate(gj["groups"]):
    slabs=[(int(s["disk"]),int(s["phys"])) for s in g["slabs"]]
    if HEAD not in slabs: continue
    groups.append((gi,slabs))
P("含HEAD的全部XOR-0组(不过滤v2):",len(groups),[g[0] for g in groups])

scan=json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
e=next(x for x in scan["entries"] if "2026-01-24 19-45-30" in x["name"])
lcn=e["lcn_runs"][0][0]; rin_h=((VB+lcn*MB)%GB)//MB; hc=data_cols(rin_h)[0]
P("rin_h=",rin_h,"head_col=",hc)
def assemble(cm):
    parts=[]
    for r in e["lcn_runs"]:
        for c in range(r[1]):
            if len(parts)>=16: return b"".join(parts)
            rin=((VB+(r[0]+c)*MB)%GB)//MB
            for jc in range(4):
                if len(parts)>=16: return b"".join(parts)
                s=cm.get(data_cols(rin)[jc])
                if s is None: return None
                parts.append(chunk_of(s,rin))
    return b"".join(parts)

for gi,slabs in groups:
    others=[s for s in slabs if s!=HEAD]
    cols=[c for c in range(5) if c!=hc]
    best=(0,0.0,None)
    for perm in permutations(range(4)):
        trial={hc:HEAD}
        for j,i in enumerate(perm): trial[cols[j]]=others[i]
        st=assemble(trial)
        if not st: continue
        _,fr,ps,_,_=mkv_poc_score(st)
        if (fr,ps)>best[:2]: best=(fr,ps,perm)
    P(f"gi{gi} best frames={best[0]} ps={best[1]:.3f} slabs={slabs}")
P("DONE")
