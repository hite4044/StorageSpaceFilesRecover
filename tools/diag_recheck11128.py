# -*- coding: utf-8 -*-
"""diag_recheck11128.py — 诊断 E11128 强判据为何未通过（管理员）。"""
import json, os, sys
from itertools import permutations
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
_LF = open(os.path.join(OUT, "diag11128.txt"), "w", encoding="utf-8", buffering=1)
def P(*a):
    s = " ".join(str(x) for x in a)
    print(s, flush=True)
    _LF.write(s + "\n")
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols, NCOLS
from stream_bind import mkv_poc_score
CHUNK, MB, GB, SLAB, GVB = 1<<18, 1<<20, 1<<30, 1<<28, 4
VB = 0x2B77FF00000

from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng = RecoveryEngine(error_sink=lambda r: None)
pool = eng.scan_local_pool()
pm = {d.disk_id: d.device_path for d in pool.disks}
ps = {d.disk_id: d.partition_start for d in pool.disks}
dev, cache = {}, {}
def chunk_of(s, rin):
    k=(tuple(s),rin)
    if k in cache: return cache[k]
    dk,ph=s; off=ps[dk]+(ph+2)*SLAB+rin*CHUNK
    if dk not in dev: dev[dk]=RawDevice(pm[dk])
    b=dev[dk].read(off,CHUNK); b=b if len(b)==CHUNK else b+b"\x00"*(CHUNK-len(b))
    cache[k]=b; return b

sb=json.load(open(os.path.join(OUT,"group_maps_solved.json"),encoding="utf-8"))
cands=[(int(k),{int(c):tuple(s) for c,s in r["colmap"].items()})
       for k,r in sb["solved"].items() if r.get("E")==11128 and r.get("score",99)<=1]
scan=json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
e=next(x for x in scan["entries"] if "2026-01-24 19-45-30" in x["name"])
lcn=e["lcn_runs"][0][0]; rin_h=((VB+lcn*MB)%GB)//MB
head_col=data_cols(rin_h)[0]
P("文件 rin_h=",rin_h," head_col=",head_col,"候选数=",len(cands))

def assemble(cm):
    parts=[]
    for r in e["lcn_runs"]:
        for c in range(r[1]):
            if len(parts)>=16: return b"".join(parts)
            voff=VB+(r[0]+c)*MB; rin=(voff%GB)//MB
            for jc in range(4):
                if len(parts)>=16: return b"".join(parts)
                s=cm.get(data_cols(rin)[jc])
                if s is None: return None
                parts.append(chunk_of(s,rin))
    return b"".join(parts)

seen=set()
for gi,cm in cands:
    others=[(c,cm[c]) for c in range(5) if c!=head_col]
    cols=[c for c in range(5) if c!=head_col]
    best=(0,0.0,None)
    key=tuple(cm[c] for c in range(5))
    for perm in permutations(range(4)):
        trial={head_col:cm[head_col]}
        for j,i in enumerate(perm): trial[cols[j]]=others[i][1]
        tk=tuple(trial[c] for c in range(5))
        if tk in seen: continue
        seen.add(tk)
        st=assemble(trial)
        if not st: continue
        _,fr,ps,_,_=mkv_poc_score(st)
        if (fr,ps)>best[:2]: best=(fr,ps,perm)
    P(f"gi{gi} head_slab={cm[head_col]} best frames={best[0]} ps={best[1]:.3f} perm={best[2]}")
    # 打印该候选组装流开头
    st=assemble(cm)
    P("   原colmap组装首16:",st[:16].hex(" ") if st else None)
