# -*- coding: utf-8 -*-
"""diag_span_head — 确认 span 文件中途 E 的 head_ok 预检误杀。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
from ssrecover.rawdisk import RawDevice
from ssrecover.engine import RecoveryEngine
GB,MB,GVB,VB,SLAB,CHUNK=1<<30,1<<20,4,0x2B77FF00000,1<<28,1<<18
LF=open(os.path.join(OUT,"diag_span_head.log"),"w",encoding="utf-8",buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a);print(s,flush=True);LF.write(s+"\n")
eng=RecoveryEngine(error_sink=lambda r:None);pool=eng.scan_local_pool()
pm={d.disk_id:d.device_path for d in pool.disks};ps={d.disk_id:d.partition_start for d in pool.disks}
dev={}
def chunk(s,rin):
    dk,ph=s;off=ps[dk]+(ph+2)*SLAB+rin*CHUNK
    if dk not in dev:dev[dk]=RawDevice(pm[dk])
    b=dev[dk].read(off,CHUNK);return b if len(b)==CHUNK else b+b"\x00"*(CHUNK-len(b))
scan=json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
e=next(x for x in scan["entries"] if "2026-02-10 19-29-42" in x["name"])
rin_h=((VB+e["lcn_runs"][0][0]*MB)%GB)//MB
P(f"文件头 rin_h={rin_h} head_col={data_cols(rin_h)[0]}")
# 各 E 的绑定
bmap={}
for fn in ["solved","chain","recheck"]:
    d=json.load(open(os.path.join(OUT,"group_maps_%s.json"%fn),encoding="utf-8"))
    for k,r in d.get("solved",{}).items():
        if r.get("E") in range(11564,11581,4) and r.get("colmap"):
            bmap[r["E"]]={int(c):tuple(s) for c,s in r["colmap"].items()}
# 对每个 E：用 rin_h 的 head col 取块 vs 用该 E 段起始 rin 取块
for E in sorted(bmap):
    cm=bmap[E]
    # 段起始 rin
    seg_rin=None
    for r in e["lcn_runs"]:
        for c in range(r[1]):
            voff=VB+(r[0]+c)*MB
            if ((voff//GB)*GVB)==E:
                seg_rin=(voff%GB)//MB;break
        if seg_rin is not None:break
    # 预检用的块（rin_h, head_col）
    s_pre=cm.get(data_cols(rin_h)[0])
    pre=chunk(s_pre,rin_h)[:16].hex() if s_pre else "?"
    # 段起始的块
    s_seg=cm.get(data_cols(seg_rin)[0])
    seg=chunk(s_seg,seg_rin)[:16].hex() if s_seg else "?"
    P(f"E{E}: seg_rin={seg_rin} 预检(rin{rin_h})块={pre} 段起始(rin{seg_rin})块={seg} (mkv头=1a45dfa3)")
P("DONE")
