# -*- coding: utf-8 -*-
"""solve_e11376.py — 用 DNG 头魔数锚 + 全排列求解 E11376 的正确 colmap。

E11376 现有绑定 gi1337 重复 slab (191,1352) 明显错误，导致16个DNG被跳过。
用组内 DNG 文件的头魔数 slab 作锚，试 5! 排列，用 DNG 结构(头魔数+IFD)验证。
输出 group_maps_e11376.json。
"""
import json, os, sys, glob
from itertools import permutations
import numpy as np
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols, NCOLS
CHUNK, MB, GB, SLAB, GVB = 1<<18, 1<<20, 1<<30, 1<<28, 4
VB = 0x2B77FF00000
E_TARGET = 11376
_LF = open(os.path.join(OUT, "solve_e11376.txt"), "w", encoding="utf-8", buffering=1)
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); _LF.write(s+"\n")

from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng = RecoveryEngine(error_sink=lambda r: None)
pool = eng.scan_local_pool()
pm = {d.disk_id: d.device_path for d in pool.disks}
pstart = {d.disk_id: d.partition_start for d in pool.disks}
dev, cache = {}, {}
def chunk_of(s, rin):
    k = (tuple(s), rin)
    if k in cache: return cache[k]
    dk, ph = s; off = pstart[dk]+(ph+2)*SLAB+rin*CHUNK
    if dk not in dev: dev[dk]=RawDevice(pm[dk])
    b = dev[dk].read(off, CHUNK)
    b = b if len(b)==CHUNK else b+b"\x00"*(CHUNK-len(b))
    cache[k]=b; return b

# magic index
magic = {}
for f in glob.glob(os.path.join(OUT,"content_index","disk_*.npz")):
    d=np.load(f);dk=int(os.path.basename(f).split('_')[1].split('.')[0])
    for si,ph in enumerate(d['slabs']):magic[(dk,int(ph))]=d['mag'][si]

scan = json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
# E11376 的 DNG 文件
files = []
for e in scan['entries']:
    if not e['name'].lower().endswith('.dng'):continue
    lcn=e['lcn_runs'][0][0]
    E=((VB+lcn*MB)//GB)*GVB
    if E==E_TARGET:files.append(e)
P("E11376 DNG文件:",len(files))

# 头锚：每个文件的 (rin_h, 魔数slab, data_cols(rin_h)[0]=头列)
anchors = []
for e in files:
    lcn=e['lcn_runs'][0][0];rin=((VB+lcn*MB)%GB)//MB
    col=data_cols(rin)[0]
    hits=[s for s,mag in magic.items() if rin<len(mag) and (mag[rin]&0x4)==0x4]
    if len(hits)==1:
        anchors.append((e,rin,col,hits[0]))
P("唯一头锚:",len(anchors))
for e,rin,col,s in anchors[:6]:
    P(f"  {e['name'][:36]} rin={rin} col={col} slab={s}")

# 候选 slab 集：从 XOR-0 组里找与头锚一致的
gj=json.load(open(os.path.join(OUT,"xor0_groups.json"),encoding="utf-8"))
head_slabs={s for _,_,_,s in anchors}
groups=[]
for gi,g in enumerate(gj['groups']):
    slabs=[(int(x['disk']),int(x['phys'])) for x in g['slabs']]
    if any(s in head_slabs for s in slabs):
        groups.append((gi,slabs))
P("含头锚slab的XOR-0组:",len(groups),[g[0] for g in groups][:20])

# DNG 结构验证：头块 II*\x00，且 IFD 偏移合理
def dng_ok(ch):
    if ch[:4]!=b"II*\x00":return False
    ifd=int.from_bytes(ch[4:8],'little')
    return 8<=ifd<CHUNK-8

def assemble(e,cm,kclust=8):
    parts=[]
    for r in e['lcn_runs']:
        for c in range(r[1]):
            if len(parts)>=kclust:return b"".join(parts)
            rin=((VB+(r[0]+c)*MB)%GB)//MB
            for jc in range(4):
                if len(parts)>=kclust:return b"".join(parts)
                s=cm.get(data_cols(rin)[jc])
                if s is None:return None
                parts.append(chunk_of(s,rin))
    return b"".join(parts)

best=None
for gi,slabs in groups:
    slabset=set(slabs)
    # 固定头锚列
    fixed={col:s for _,rin,col,s in anchors if s in slabset}
    if not fixed:continue
    fixed_cols=set(fixed.values())
    rest=[s for s in slabs if s not in fixed_cols]
    rest_cols=[c for c in range(5) if c not in {col for col in fixed}]
    if len(rest)!=len(rest_cols):continue
    for perm in permutations(rest):
        cm=dict(fixed)
        for c,s in zip(rest_cols,perm):cm[c]=s
        # 用多个文件验证 DNG 头
        ok=0
        for e,rin,col,s in anchors[:6]:
            st=assemble(e,cm,2)
            if st and dng_ok(st):ok+=1
        if best is None or ok>best[0]:
            best=(ok,gi,cm)
        if ok>=len(anchors[:6]):break
    if best and best[0]>=len(anchors[:6]):break

if best:
    ok,gi,cm=best
    P(f"最佳: gi{gi} 头验证{ok}/{min(6,len(anchors))} colmap={cm}")
    json.dump({"solved":{str(gi):dict(colmap={str(c):list(s) for c,s in cm.items()},
              score=88,E=E_TARGET,src="e11376-solve")}},
              open(os.path.join(OUT,"group_maps_e11376.json"),"w",encoding="utf-8"),
              ensure_ascii=False,indent=1)
    P("[+] group_maps_e11376.json")
else:
    P("未找到解")
P("DONE")
