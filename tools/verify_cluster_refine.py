# -*- coding: utf-8 -*-
"""verify_cluster_refine — 校验 cluster_refine_full 的自洽率计算正确性：
对已知强簇(7/7通过)算 64 行自洽率，应接近 1.0；对存疑簇应低。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
LF=open(os.path.join(OUT,"verify_cluster_refine.log"),"w",encoding="utf-8",buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a);print(s,flush=True);LF.write(s+"\n")
import numpy as np
CHUNK,SLAB=1<<18,1<<28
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
def fp(s,rin):
    return int(np.bitwise_xor.reduce(np.frombuffer(chunk(s,rin),dtype="<u8")))
g0=json.load(open(os.path.join(OUT,"xor0_groups.json"),encoding="utf-8"));groups=g0["groups"]
sample=np.linspace(0,1023,64,dtype=int).tolist()
cr=json.load(open(os.path.join(OUT,"cluster_refine.json"),encoding="utf-8"))
# 强簇（7/7）
strong=[gi for gi in range(len(groups)) if cr.get('score_hist',{}).get('7')]
P(f"7/7强簇数 {len(strong)}")
for gi in strong[:5]:
    slabs=[(s['disk'],s['phys']) for s in groups[gi]['slabs']]
    ok=0
    for r in sample:
        x=0
        for s in slabs:x^=fp(s,r)
        if x==0:ok+=1
    P(f"  强簇 gi{gi} 64行自洽率 {ok/64:.3f}")
# 对比：一个 ambiguous 竞争簇
amb=cr['ambiguous_detail'][0]
gi=amb['gis'][0]
slabs=[(s['disk'],s['phys']) for s in groups[gi]['slabs']]
ok=0
for r in sample:
    x=0
    for s in slabs:x^=fp(s,r)
    if x==0:ok+=1
P(f"  存疑竞争簇 gi{gi} 64行自洽率 {ok/64:.3f}")
P("DONE")
