# -*- coding: utf-8 -*-
"""audit_stream_final — 审计 stream v2 的 10 个 solved 组：
1) 直接按 colmap 装行0-255 的 +1 占比（解码序证据，独立于文件）；
2) E 冲突（同一 E 被多组认领）；3) 与已绑簇 slab 集重复。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
from stream_bind import hevc_au_scan_blind
GB,MB,GVB,VB,SLAB,CHUNK=1<<30,1<<20,4,0x2B77FF00000,1<<28,1<<18
LF=open(os.path.join(OUT,"audit_stream_final.log"),"w",encoding="utf-8",buffering=1)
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
def plus1(cm,nrows=256):
    parts=[]
    for rin in range(nrows):
        for jc in range(4):parts.append(chunk(cm[data_cols(rin)[jc]],rin))
    aus,_=hevc_au_scan_blind(b"".join(parts))
    if len(aus)<8:return 0,0.0
    ds=[b-a for a,b in zip(aus,aus[1:])]
    return len(aus),sum(1 for d in ds if d==1)/len(ds)
d=json.load(open(os.path.join(OUT,"group_maps_stream.json"),encoding="utf-8"))
# 已绑 slab 集
bound=set()
for fn in ["solved","chain","recheck","rebuild","rebuild_b"]:
    p=os.path.join(OUT,"group_maps_%s.json"%fn)
    if not os.path.exists(p):continue
    dd=json.load(open(p,encoding="utf-8"))
    for sec in ["full","solved"]:
        for k,r in dd.get(sec,{}).items():
            if r.get("colmap"):bound.add(frozenset(tuple(s) for s in r["colmap"].values()))
P("=== 10 solved 组直装 +1 占比 ===")
good=[]
for gi,r in d["solved"].items():
    cm={int(c):tuple(s) for c,s in r["colmap"].items()}
    n,ratio=plus1(cm)
    sset=frozenset(cm.values())
    dup = sset in bound
    verdict = "✓有效" if ratio>=0.35 and not dup else "✗存疑"
    if verdict.startswith("✓"):good.append(gi)
    P(f"  gi{gi} E{r['E']}: au n={n} +1占比={ratio:.3f} 与已绑重复={dup} {verdict}")
P(f"\n有效组 {len(good)}/{len(d['solved'])}: {good}")
# E 冲突
from collections import Counter
ec=Counter(r["E"] for r in d["solved"].values())
P("E 冲突:",{e:c for e,c in ec.items() if c>1})
P("DONE")
