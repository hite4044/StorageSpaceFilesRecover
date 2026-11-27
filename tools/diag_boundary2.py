# -*- coding: utf-8 -*-
"""diag_boundary2 — 看未绑 E 边界处 rin0 各候选 slab 的 au，判断严格判据为何全失败。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from stream_bind import hevc_au_scan_blind
GB,MB,GVB,VB,SLAB,CHUNK=1<<30,1<<20,4,0x2B77FF00000,1<<28,1<<18
LF=open(os.path.join(OUT,"diag_boundary2.log"),"w",encoding="utf-8",buffering=1)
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
# 弱判据曾绑的 E11784 gi27 的列（看这些 slab 在 rin0 的 au）
cm={0:(1,31),1:(127,50),2:(194,744)}
for rin in [0,1,2,3]:
    for j in range(3):
        aus,_=hevc_au_scan_blind(chunk(cm[j],rin))
        P(f"E11784 rin{rin} col{j} slab{cm[j]}: au前8={aus[:8]} n={len(aus)}")
P("DONE")
