# -*- coding: utf-8 -*-
"""diag_control.py — 对照实验：用已知可播mkv的colmap组装16MB，验证组装方法+POC。
若正确样本得高分→组装方法对→492是数据问题；若正确样本也低分→组装方法有bug。
"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
from stream_bind import mkv_poc_score
CHUNK,MB,GB,SLAB=1<<18,1<<20,1<<30,1<<28
VB=0x2B77FF00000
_LF=open(os.path.join(OUT,"diagcontrol.txt"),"w",encoding="utf-8",buffering=1)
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
bind={}
for sec in ['full','solved']:
    for k,r in sb.get(sec,{}).items():
        E=r.get('E')
        if E is not None and E not in bind:
            bind[E]={int(c):tuple(s) for c,s in r['colmap'].items()}

def assemble(e,cm,kclust=16):
    parts=[]
    for r in e["lcn_runs"]:
        for c in range(r[1]):
            if len(parts)>=kclust:return b"".join(parts)
            voff=VB+(r[0]+c)*MB;rin=((voff)%GB)//MB
            for jc in range(4):
                if len(parts)>=kclust:return b"".join(parts)
                s=cm.get(data_cols(rin)[jc])
                if s is None:return None
                parts.append(chunk_of(s,rin))
    return b"".join(parts)

# 对照：501号 mkv（导出文件POC=1.0）
targets=[('2026-02-10 18-13-38', '501'),('2026-01-24 19-45-30','492')]
for key,label in targets:
    e=next((x for x in scan["entries"] if key in x["name"]),None)
    if not e:P(label,"文件未找到");continue
    lcn=e["lcn_runs"][0][0];Eh=((VB+lcn*MB)//GB)*4
    cm=bind.get(Eh)
    if not cm:P(label,"E",Eh,"无绑定");continue
    st=assemble(e,cm)
    if not st:P(label,"组装失败");continue
    b,fr,ps,lg,tc=mkv_poc_score(st)
    P(f"{label} E={Eh} 组装{len(st)//MB}MB blocks={b} frames={fr} ps={ps:.3f} tc={tc}")
    P(f"   首16: {st[:16].hex(' ')}")
P("DONE")
