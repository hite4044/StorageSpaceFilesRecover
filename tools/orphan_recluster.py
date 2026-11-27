# -*- coding: utf-8 -*-
"""orphan_recluster — 扔掉 v1 假簇，对无强簇归属的 slab 用 7 行 v2 XOR 指纹重新聚类（只读，CPU 向量化）。

方法（pair 表 + searchsorted 反查）：
1. 候选池 = 不属于任何"7行全过强簇"的 slab（孤立 2063 + v1假簇成员）。
2. pair 值 v = fa^fb（行0,行512 两行），全部候选对建结构化数组并排序。
3. 对目标 slab t（优先有 magic 头的），补值 comp = v ^ ft；用 searchsorted 在 pair 表
   查 comp 是否存在 → 两对 XOR=ft → 5 slab XOR=0。
4. 命中后用全部 7 行验证；7/7 全过 → 新真簇。
"""
import json, os, sys, time
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
LF=open(os.path.join(OUT,"orphan_recluster.log"),"w",encoding="utf-8",buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a);print(s,flush=True);LF.write(s+"\n")
import traceback
def _hook(t,v,tb):P("!! CRASH","".join(traceback.format_exception(t,v,tb)))
sys.excepthook=_hook

import numpy as np
from collections import Counter
t0=time.time()
P("== orphan_recluster 启动 ==")
ROWS=[0,100,300,512,600,800,1000]

# 指纹
d2=np.load(os.path.join(OUT,"fp_v2.npz"))
fp={}
for i,(a,b,t) in enumerate(d2["keys"].tolist()):
    fp[(int(a),int(b))]={0:int(d2["fpx"][i,0]),512:int(d2["fpx"][i,1])}
dn=np.load(os.path.join(OUT,"new_rows_fps.npz"))
for (a,b,r),v in zip(dn["keys"].tolist(),dn["vals"].tolist()):
    s=(int(a),int(b));r=int(r)
    if s in fp:fp[s][r]=int(v)
full={s:v for s,v in fp.items() if len(v)==7}
P(f"7行指纹 slab {len(full)}")

# 强簇占用 slab（7行全过）
g0=json.load(open(os.path.join(OUT,"xor0_groups.json"),encoding="utf-8"))
groups=g0["groups"]
strong=set()
for g in groups:
    ss=[(s["disk"],s["phys"]) for s in g["slabs"]]
    x_by_row={r:0 for r in ROWS}
    for s in ss:
        if s not in full:break
        for r in ROWS:x_by_row[r]^=full[s][r]
    if all(v==0 for v in x_by_row.values()):strong.update(ss)
P(f"强真簇占用 slab {len(strong)}")

# 候选池 = 无强簇归属
pool=sorted(set(full)-strong)
pool_idx={s:i for i,s in enumerate(pool)}
P(f"候选池 slab {len(pool)}（孤立+假簇成员）")

# 有 magic 头的候选 slab（目标优先）
import glob
from magic_compat import normalize_flag
magic=set()
for f in glob.glob(os.path.join(OUT,"content_index","disk_*.npz")):
    dd=np.load(f);dk=int(os.path.basename(f).split("_")[1].split(".")[0])
    for si,ph in enumerate(dd["slabs"]):
        for rin in np.nonzero(dd["mag"][si])[0]:
            if normalize_flag(int(dd["mag"][si][rin]),dk):magic.add((dk,int(ph)))
targets=[s for s in pool if s in magic]
P(f"有头目标 slab {len(targets)}")

# pair 表（候选池内所有对）
P("构建 pair 结构化数组…")
n=len(pool)
fa0=np.array([full[s][0] for s in pool],dtype=np.uint64)
fa5=np.array([full[s][512] for s in pool],dtype=np.uint64)
I,J=np.triu_indices(n,1)
v0=(fa0[I]^fa0[J]);v1=(fa5[I]^fa5[J])
dt=np.dtype([('a','<i8'),('b','<i8')])
V=np.empty(len(I),dtype=dt)
V['a']=v0.view(np.int64);V['b']=v1.view(np.int64)
order=np.lexsort((V['b'],V['a']))
V=V[order];I=I[order];J=J[order]
P(f"pair 数 {len(V)}  {time.time()-t0:.0f}s")

# 反查
new_clusters={}
TARGETS=targets if targets else pool[:50]
P(f"反查目标 {len(TARGETS)} 个")
for ti,t in enumerate(TARGETS):
    ft=full[t]
    t0i=np.uint64(ft[0]);t5i=np.uint64(ft[512])
    # comp = v ^ ft
    q0=(v0^t0i);q1=(v1^t5i)
    Q=np.empty(len(q0),dtype=dt);Q['a']=q0.view(np.int64);Q['b']=q1.view(np.int64)
    pos=np.searchsorted(V,Q)
    ok=(pos<len(V))
    hitidx=np.nonzero(ok)[0]
    # 验证命中：V[pos]==Q
    if len(hitidx):
        good=hitidx[((V['a'][pos[hitidx]]==Q['a'][hitidx]) &
                     (V['b'][pos[hitidx]]==Q['b'][hitidx]))]
    else:good=hitidx
    found=None
    for k in good[:50]:
        pi=k;pj=pos[k]
        # 两对: (I[pi],J[pi]) 和 (I[pj],J[pj])
        pair1=(int(I[pi]),int(J[pi]));pair2=(int(I[pj]),int(J[pj]))
        ss={pair1[0],pair1[1],pair2[0],pair2[1],pool_idx[t]}
        if len(ss)<5:continue
        sl=sorted(pool[i] for i in ss)
        if any(x in strong for x in sl):continue
        okrows=0
        for r in ROWS:
            x=0
            for s in sl:x^=full[s][r]
            if x==0:okrows+=1
        if okrows==7:
            found=sl;break
    if found:
        key=tuple(sorted(found))
        new_clusters[key]=found
    if (ti+1)%10==0:P(f"  进度 {ti+1}/{len(TARGETS)} 新簇{len(new_clusters)} {time.time()-t0:.0f}s")

P(f"\n新 XOR-0 簇（7行全过）{len(new_clusters)}")
for c in list(new_clusters.values())[:10]:P(f"  {c}")
json.dump(dict(new_clusters=[list(c) for c in new_clusters.values()],
                n_pool=len(pool),n_targets=len(TARGETS),rows=ROWS),
          open(os.path.join(OUT,"orphan_recluster.json"),"w",encoding="utf-8"),
          ensure_ascii=False,indent=1)
P(f"== 完成 用时{time.time()-t0:.0f}s ==")
P("[+] tools/out/orphan_recluster.json")
