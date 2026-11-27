# -*- coding: utf-8 -*-
"""debug_mkv_scan — 定位 mkv_tc_scan 在测试缓冲上的解析情况。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT); sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
from stream_bind import (mkv_tc_scan, mkv_block_tc_scan, mkv_segment_start,
                         mkv_chain, _vint, mkv_tc_joint_score)
MB,GB,GVB,VB,SLAB,CHUNK=1<<20,1<<30,4,0x2B77FF00000,1<<28,1<<18
LF=open(os.path.join(OUT,"debug_mkv_scan.log"),"w",encoding="utf-8",buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a); print(s,flush=True); LF.write(s+"\n")
from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng=RecoveryEngine(error_sink=lambda r:None); pool=eng.scan_local_pool()
pm={d.disk_id:d.device_path for d in pool.disks}
ps={d.disk_id:d.partition_start for d in pool.disks}
dev={}
def chunk(s,rin):
    dk,ph=s; off=ps[dk]+(ph+2)*SLAB+rin*CHUNK
    if dk not in dev: dev[dk]=RawDevice(pm[dk])
    b=dev[dk].read(off,CHUNK); return b if len(b)==CHUNK else b+b"\x00"*(CHUNK-len(b))
def load_cm(E):
    for fn in ["group_maps_chain.json","group_maps_recheck.json","group_maps_solved.json"]:
        d=json.load(open(os.path.join(OUT,fn),encoding="utf-8"))
        for sec in ["solved","full"]:
            for k,r in d.get(sec,{}).items():
                if r.get("E")==E and r.get("colmap"):
                    return {int(c):tuple(s) for c,s in r["colmap"].items()}
    return None
def assemble(e,cm,nrows=16):
    parts=[]; rin0=((VB+e["lcn_runs"][0][0]*MB)%GB)//MB
    for rin in range(rin0,min(rin0+nrows,1024)):
        for jc in range(4):
            s=cm.get(data_cols(rin)[jc]); parts.append(chunk(s,rin) if s else b"\x00"*CHUNK)
    return b"".join(parts)
scan=json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
for key in ["2026-02-10 18-13-38","实况 2026-02-10 20-31-05"]:
    e=next((x for x in scan["entries"] if key in x["name"] and x["name"].lower().endswith(".mkv")),None)
    if not e: P(f"{key}: 未找到 mkv"); continue
    E=((VB+e["lcn_runs"][0][0]*MB)//GB)*GVB
    cm=load_cm(E)
    if not cm: P(f"{key} E{E}: 无 colmap"); continue
    buf=assemble(e,cm)
    P(f"{key[:30]} E{E} buf={len(buf)} head={buf[:16].hex()}")
    seg=mkv_segment_start(buf)
    P(f"  segment_start={seg}  head16={buf[:4].hex()}")
    # cluster magic 出现次数
    P(f"  cluster magic count={buf.count(bytes([0x1f,0x43,0xb6,0x75]))}")
    for start,lbl in [(0,"start0"),(seg if seg else 0,"seg")]:
        cl,tr=mkv_tc_scan(buf,start)
        s,mode,det=mkv_tc_joint_score(cl,tr)
        P(f"  mkv_tc_scan({lbl}={start}): cl={len(cl)} tracks={[len(v) for v in tr.values()]} joint={s:.3f} mode={mode} det={det}")
    tr2=mkv_block_tc_scan(buf)
    P(f"  mkv_block_tc_scan: tracks={[len(v) for v in tr2.values()]}")
P("DONE")
