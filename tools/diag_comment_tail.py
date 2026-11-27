# -*- coding: utf-8 -*-
"""diag_comment_tail.py — 用候选colmap组装文件尾部，验证COMMENT签名可判别列映射。"""
import json, os, sys
from itertools import permutations
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
CHUNK,MB,GB,SLAB=1<<18,1<<20,1<<30,1<<28
VB=0x2B77FF00000
SIG=b'-preset p5 -tune uhq'
_LF=open(os.path.join(OUT,"diagcommenttail.txt"),"w",encoding="utf-8",buffering=1)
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
sb=json.load(open(os.path.join(OUT,"group_maps_solved.json"),encoding="utf-8"))
# E11336 候选
cands=[(int(k),{int(c):tuple(s) for c,s in r['colmap'].items()})
       for k,r in sb['solved'].items() if r.get('E')==11336 and r.get('score',99)<=1]
# 文件58 (20260721114102)
e=next(x for x in scan['entries'] if '20260721114102' in x['name'])
lcn=e['lcn_runs'][0][0];cnt=e['lcn_runs'][0][1]
rin_h=((VB+lcn*MB)%GB)//MB
rin_last=((VB+(lcn+cnt-1)*MB)%GB)//MB
size=e['size'];tail_in_row=size%MB
P(f"文件58 rin_h={rin_h} rin_last={rin_last} 尾行内偏移={tail_in_row} 行数={cnt}")
P(f"候选组数={len(cands)}")

def tail_stream(cm, rows=3):
    """组装最后rows行的流序数据。"""
    parts=[]
    for rin in range(rin_last-rows+1, rin_last+1):
        for jc in range(4):
            s=cm.get(data_cols(rin)[jc])
            parts.append(chunk_of(s,rin) if s else b"\x00"*CHUNK)
    return b"".join(parts)

for gi,cm in cands:
    st=tail_stream(cm)
    p=st.find(SIG)
    # 期望COMMENT在最后一行尾块内的某偏移
    P(f"gi{gi} COMMENT偏移={p} 命中={p>=0} cm={cm}")
P("DONE")
