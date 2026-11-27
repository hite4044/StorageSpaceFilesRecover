# -*- coding: utf-8 -*-
"""diag_xref11128.py — 用E11128内所有文件的头魔数锚定5列（管理员）。
机理：group_col 由各文件头 magic 所在 slab + data_cols(rin_h)[0] 确定列。
"""
import json, os, sys
import numpy as np
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols, EXT_MAGIC
CHUNK,MB,GB,SLAB=1<<18,1<<20,1<<30,1<<28
VB=0x2B77FF00000;GVB=4
_LF=open(os.path.join(OUT,"diagxref11128.txt"),"w",encoding="utf-8",buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a);print(s,flush=True);_LF.write(s+"\n")

# 从 content_index 重建 magic_index（每个slab每行的magic标记）
magic={}  # (disk,phys) -> np.array[1024] of magic flags
import glob
for f in glob.glob(os.path.join(OUT,"content_index","disk_*.npz")):
    d=np.load(f);dk=int(os.path.basename(f).split('_')[1].split('.')[0])
    mag,fps,slabs=d["mag"],d["fps"],d["slabs"]
    for si,ph in enumerate(slabs):
        magic[(dk,int(ph))]=mag[si]
P("magic slabs:",len(magic))

scan=json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
E=11128
files=[]
for e in scan["entries"]:
    if not(e.get("deleted") and e.get("lcn_runs")):continue
    lcn=e["lcn_runs"][0][0]
    if lcn<0:continue
    Eh=((VB+lcn*MB)//GB)*GVB
    if Eh!=E:continue
    files.append(e)
P("E11128 文件数:",len(files))
colmap={}
for e in files:
    nm=e["name"];ext=nm.rsplit(".",1)[-1].lower()
    flag=EXT_MAGIC.get(ext)
    lcn=e["lcn_runs"][0][0]
    rin=((VB+lcn*MB)%GB)//MB
    col=data_cols(rin)[0]
    hits=[]
    for (dk,ph),mag in magic.items():
        if rin<len(mag) and (mag[rin] & flag)==flag:
            hits.append((dk,ph))
    P(f"  {nm[:45]} ext={ext} rin={rin} col={col} 魔数候选slab={hits}")
    for s in hits:
        colmap.setdefault(col,set()).add(s)
P("=== 按列汇总 ===")
for c in range(5):
    P(f"  col{c}: {sorted(colmap.get(c,[]))}")
