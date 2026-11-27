# -*- coding: utf-8 -*-
"""diag_g1325 — gi1343 的 slabs 到底是谁的数据？对所有可能的 E 收集 au 一致性。
若某 E 下 au 全程 +1 且无 reset，则那才是真归属；否则这些 slab 是被覆盖/损坏的。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
from stream_bind import hevc_au_scan_blind
GB,MB,GVB,VB,SLAB,CHUNK=1<<30,1<<20,4,0x2B77FF00000,1<<28,1<<18
LF=open(os.path.join(OUT,"diag_g1343.log"),"w",encoding="utf-8",buffering=1)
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
cm={int(c):tuple(s) for c,s in json.load(open(os.path.join(OUT,"group_maps_stream.json"),encoding="utf-8"))["solved"]["1343"]["colmap"].items()}
# 直接按 gi1343 colmap 装行 0-255，看 au 的整体连贯性（不看具体文件，看这些 slab 的字节）
parts=[]
for rin in range(256):
    for jc in range(4):parts.append(chunk(cm[data_cols(rin)[jc]],rin))
aus,_=hevc_au_scan_blind(b"".join(parts))
P(f"gi1343 colmap 装行0-255: au 样本 {len(aus)}")
P(f"  前40: {aus[:40]}")
# 统计相邻差
from collections import Counter
ds=[b-a for a,b in zip(aus,aus[1:])]
P(f"  差分众数: {Counter(ds).most_common(6)}")
P(f"  +1占比: {sum(1 for d in ds if d==1)/max(1,len(ds)):.3f}")
P("DONE")
