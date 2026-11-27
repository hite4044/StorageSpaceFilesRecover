# -*- coding: utf-8 -*-
"""diag_stream_trial — 诊断 stream v2 假阳性：对 E11720 跨组文件，
检查它进入该 E 的 LCN run 结构，并把 gi1325 colmap 装配的行 0 前 16 行
逐行 au 打印，看 au 是否真的连续。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
from stream_bind import hevc_au_scan_blind, au_score
GB,MB,GVB,VB,SLAB,CHUNK=1<<30,1<<20,4,0x2B77FF00000,1<<28,1<<18
LF=open(os.path.join(OUT,"diag_stream_trial.log"),"w",encoding="utf-8",buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a);print(s,flush=True);LF.write(s+"\n")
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
scan=json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
cm={int(c):tuple(s) for c,s in json.load(open(os.path.join(OUT,"group_maps_stream.json"),encoding="utf-8"))["solved"]["1325"]["colmap"].items()}
for E in [11720,11360]:
    fs=[e for e in scan["entries"] if e.get("deleted") and e.get("lcn_runs")
        and any(((VB+(r[0]+c)*MB)//GB)*GVB==E for r in e["lcn_runs"] if r[0]>=0 for c in range(r[1]))
        and e["name"].lower().endswith(".mp4")]
    P(f"\n=== E{E}: {len(fs)} 个跨组文件 ===")
    for e in fs[:1]:
        P(f"  文件 {e['name'][:44]} size={e['size']>>20}MB runs={len(e['lcn_runs'])}")
        # 该 E 内的行范围（可能多段）
        rows=[]
        for r in e["lcn_runs"]:
            for c in range(r[1]):
                voff=VB+(r[0]+c)*MB
                if ((voff//GB)*GVB)==E: rows.append((voff%GB)//MB)
        P(f"  在 E{E} 的行: {rows[:8]}...{rows[-4:]} 共{len(rows)}行 连续={rows==list(range(rows[0],rows[0]+len(rows)))}")
        # 用 gi1325 colmap 装前 16 行
        for i,rin in enumerate(rows[:16]):
            parts=[chunk(cm[data_cols(rin)[jc]],rin) for jc in range(4)]
            aus,_=hevc_au_scan_blind(b"".join(parts))
            P(f"    rin{rin}: au前6={aus[:6]} n={len(aus)}")
P("DONE")
