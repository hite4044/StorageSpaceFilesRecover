# -*- coding: utf-8 -*-
"""check_restored_quality — 用 au 判据检查恢复出的 span 文件各 E 段的内容质量。
对导出文件按 LCN 映射回各 E 段，直接盲扫导出文件的 au 序列，统计 +1 占比。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from stream_bind import hevc_au_scan_blind
LF=open(os.path.join(OUT,"check_restored_quality.log"),"w",encoding="utf-8",buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a);print(s,flush=True);LF.write(s+"\n")
# 读导出文件，按 1MB 块统计 au +1 占比随时间/块位置的变化
ses=json.load(open(os.path.join(OUT,"extract_session.json"),encoding="utf-8"))["done"]
f=None
for k,v in ses.items():
    if "19-29-42" in v["name"]:f=v["file"];break
P(f"文件 {f}")
sz=os.path.getsize(f)
P(f"大小 {sz} ({sz>>20}MB)")
# 分 16 个窗口读 au
import numpy as np
win=sz//16
for i in range(16):
    off=i*win
    with open(f,"rb") as fh:
        fh.seek(off);buf=fh.read(min(win,8<<20))
    aus,_=hevc_au_scan_blind(buf)
    if len(aus)>=4:
        ds=[b-a for a,b in zip(aus,aus[1:])]
        p1=sum(1 for d in ds if d==1)/len(ds)
        neg=sum(1 for d in ds if d<0)
        P(f"  窗口{i} off={off>>20}MB: au n={len(aus)} 前={aus[:4]} +1占比={p1:.2f} 负差={neg}")
    else:
        P(f"  窗口{i} off={off>>20}MB: au n={len(aus)} (无样本)")
P("DONE")
