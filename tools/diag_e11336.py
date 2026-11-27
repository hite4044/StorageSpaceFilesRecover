# -*- coding: utf-8 -*-
"""diag_e11336.py — 判定 E11336 哪个 colmap 正确：gi2566(当前) vs gi2213(recheck)。
用 mkv(POC) + mp4(COMMENT尾签名) 双重验证。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
from stream_bind import mkv_poc_score
CHUNK,MB,GB,SLAB=1<<18,1<<20,1<<30,1<<28
VB=0x2B77FF00000
SIG=b"-preset p5 -tune uhq"
_LF=open(os.path.join(OUT,"diag_e11336.txt"),"w",encoding="utf-8",buffering=1)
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

def assemble(e,cm,kclust=16):
    parts=[]
    for r in e["lcn_runs"]:
        for c in range(r[1]):
            if len(parts)>=kclust:return b"".join(parts)
            rin=((VB+(r[0]+c)*MB)%GB)//MB
            for jc in range(4):
                if len(parts)>=kclust:return b"".join(parts)
                s=cm.get(data_cols(rin)[jc])
                if s is None:return None
                parts.append(chunk_of(s,rin))
    return b"".join(parts)
def assemble_tail(e,cm,rows=3):
    lcn=e["lcn_runs"][0][0];cnt=sum(r[1] for r in e["lcn_runs"] if r[0]>=0)
    rin_last=((VB+(lcn+cnt-1)*MB)%GB)//MB
    parts=[]
    for rin in range(max(0,rin_last-rows+1),rin_last+1):
        for jc in range(4):
            s=cm.get(data_cols(rin)[jc]);
            if s is None:return None
            parts.append(chunk_of(s,rin))
    return b"".join(parts)

sb=json.load(open(os.path.join(OUT,"group_maps_solved.json"),encoding="utf-8"))
cm2566={int(c):tuple(s) for c,s in sb['solved']['2566']['colmap'].items()}
cb=json.load(open(os.path.join(OUT,"group_maps_chain.json"),encoding="utf-8"))
rc=json.load(open(os.path.join(OUT,"group_maps_recheck.json"),encoding="utf-8"))
cm2213={int(c):tuple(s) for c,s in rc['solved']['2213']['colmap'].items()}
scan=json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))

mkv=next(x for x in scan['entries'] if '2026-01-25 16-16-10' in x['name'])
mp4=next(x for x in scan['entries'] if '20260721114102' in x['name'])
P("mkv:",mkv['name'][:45],"mp4:",mp4['name'][:45])
for label,cm in [('gi2566(当前)',cm2566),('gi2213(recheck)',cm2213)]:
    st=assemble(mkv,cm)
    if st:
        b,fr,ps,lg,tc=mkv_poc_score(st)
        P(f"{label} mkv: blocks={b} frames={fr} ps={ps:.3f} 首16={st[:8].hex(' ')}")
    else:
        P(f"{label} mkv: 组装失败")
    tl=assemble_tail(mp4,cm)
    P(f"{label} mp4: COMMENT={'命中' if tl and SIG in tl else '未命中'} 尾16={tl[-8:].hex(' ') if tl else None}")
P("DONE")
