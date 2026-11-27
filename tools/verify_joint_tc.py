# -*- coding: utf-8 -*-
"""verify_joint_tc — 验证新判据判别力（只读物理盘）。
mkv：正确 colmap 联合 TC=1.0，交换数据列 <1.0。
mp4：正确 colmap au=1.0（主判据），交换列 <1.0；frozen 文件回退 POC。
"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols
from stream_bind import (mkv_tc_scan, mkv_tc_joint_score, mkv_segment_start,
                         hevc_au_scan_blind, au_score,
                         find_mdat_start, probe_length_size)
MB, GB, GVB, VB, SLAB, CHUNK = 1<<20, 1<<30, 4, 0x2B77FF00000, 1<<28, 1<<18
LF = open(os.path.join(OUT, "verify_joint_tc.log"), "w", encoding="utf-8", buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a); print(s,flush=True); LF.write(s+"\n")
import traceback
def _hook(t,v,tb):
    s="".join(traceback.format_exception(t,v,tb)); print(s,flush=True); LF.write(s+"\n"); LF.flush()
sys.excepthook=_hook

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
    for fn in ["group_maps_chain.json","group_maps_recheck.json","group_maps_solved.json",
               "group_maps_rebuild_b.json","group_maps_rebuild.json"]:
        p=os.path.join(OUT,fn)
        if not os.path.exists(p): continue
        d=json.load(open(p,encoding="utf-8"))
        for sec in ["solved","full"]:
            for k,r in d.get(sec,{}).items():
                if r.get("E")==E and r.get("colmap"):
                    return {int(c):tuple(s) for c,s in r["colmap"].items()}
    return None

def assemble(e,cm,nrows=16):
    parts=[]
    rin0=((VB+e["lcn_runs"][0][0]*MB)%GB)//MB
    for rin in range(rin0,min(rin0+nrows,1024)):
        for jc in range(4):
            s=cm.get(data_cols(rin)[jc])
            parts.append(chunk(s,rin) if s else b"\x00"*CHUNK)
    return b"".join(parts)

scan=json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
def find_file(key, ext=None):
    for e in scan["entries"]:
        if key in e["name"] and (ext is None or e["name"].lower().endswith(ext)):
            return e
    return None

# --- mkv 判据（用 501 au-frozen 的 mkv，验证 TC 层独立有效）---
for key,label in [("2026-02-10 18-13-38","501-mkv-frozen-au")]:
    e=find_file(key,".mkv")
    if not e: P(f"{label}: 文件未找到"); continue
    E=((VB+e["lcn_runs"][0][0]*MB)//GB)*GVB
    cm=load_cm(E)
    if not cm: P(f"{label} E{E}: 无 colmap"); continue
    buf=assemble(e,cm)
    seg=mkv_segment_start(buf) or 0            # 从 EBML Segment 数据起点扫，跳过头
    cl,tr=mkv_tc_scan(buf,seg)
    s,mode,det=mkv_tc_joint_score(cl,tr)
    P(f"{label} E{E}: 正确 colmap joint={s:.4f} mode={mode} detail={det}")
    bad=dict(cm); bad[0],bad[1]=cm[1],cm[0]
    buf2=assemble(e,bad); cl2,tr2=mkv_tc_scan(buf2,seg)
    s2,mode2,det2=mkv_tc_joint_score(cl2,tr2)
    P(f"   交换 col0/1: joint={s2:.4f} mode={mode2} {'判死✓' if s2<1.0 else '漏检✗'} detail={det2}")

# --- mp4 au 主判据（500 正常）---
for key,label in [("2026-02-10 17-13-28","500-mp4")]:
    e=find_file(key,".mp4") or find_file(key)
    if not e: P(f"{label}: 文件未找到"); continue
    E=((VB+e["lcn_runs"][0][0]*MB)//GB)*GVB
    cm=load_cm(E)
    if not cm: P(f"{label} E{E}: 无 colmap"); continue
    buf=assemble(e,cm)
    aus,_=hevc_au_scan_blind(buf); s,m=au_score(aus)
    P(f"{label} E{E}: 正确 colmap au n={len(aus)} score={s:.4f} mode={m}")
    bad=dict(cm); bad[0],bad[1]=cm[1],cm[0]
    aus2,_=hevc_au_scan_blind(assemble(e,bad)); s2,m2=au_score(aus2)
    P(f"   交换 col0/1: au n={len(aus2)} score={s2:.4f} mode={m2} {'判死✓' if s2<1.0 else '漏检✗'}")
P("DONE")
