# -*- coding: utf-8 -*-
"""diag_unpaired2.py — 假说判定：预测偏移 vs 真实覆盖。
对每个无配对 E，在预测 phys ±4 的 9^5 组合里搜 XOR=0（行0 与 行512 分别判）。
命中 → 分配器偏移（可重建）；未命中 → 覆盖破坏（证据毁）。
"""
import json, os, sys, itertools
from collections import defaultdict, Counter
import numpy as np
OUT='tools/out'; GB,MB,GVB,VB=1<<30,1<<20,4,0x2B77FF00000
sys.path.insert(0,'tools')
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

def load(fn):
    p=os.path.join(OUT,fn);return json.load(open(p,encoding='utf-8')) if os.path.exists(p) else {}

groups={}
def merge(fn,secs):
    d=load(fn)
    for sec in secs:
        for k,r in d.get(sec,{}).items():
            cm=r.get('colmap')
            if not cm or len(cm)!=5:continue
            groups[int(k)]=dict(E=r.get('E'),cm={int(c):tuple(s) for c,s in cm.items()})
merge('group_maps_solved.json',['full','solved'])
merge('group_maps_tail.json',['solved'])
merge('group_maps_pocfix.json',['solved'])
merge('group_maps_chain.json',['solved'])
rc=load('group_maps_recheck.json')
merge('group_maps_recheck.json',['solved'])
for gi in set(int(k) for k in rc.get('rejected',{})):groups.pop(gi,None)
merge('group_maps_e11376.json',['solved'])
full={gi:g for gi,g in groups.items() if g['E'] is not None and len(set(g['cm'].values()))==5}
bound_E={g['E'] for g in full.values()}

scan=load('r_scan.json')
need_E=set()
for e in scan['entries']:
    if not(e.get('deleted') and e.get('size') and e.get('lcn_runs')):continue
    for r in e['lcn_runs']:
        if r[0]<0:continue
        for c in range(r[1]):need_E.add(((VB+(r[0]+c)*MB)//GB)*GVB)
unbound=sorted(need_E-bound_E)

disk_E=defaultdict(list)
for g in full.values():
    for dk,ph in g['cm'].values():disk_E[dk].append((g['E'],ph))
for dk in disk_E:disk_E[dk].sort()
def predict(E):
    ref=next(iter(disk_E))
    prevE=max([x for x in disk_E[ref] if x[0]<E],default=None)
    nextE=min([x for x in disk_E[ref] if x[0]>E],default=None)
    if prevE is not None:
        d=(E-prevE[0])//4
        return {dk:ph+d for dk,lst in disk_E.items() for e,ph in lst if e==prevE[0]}
    if nextE is not None:
        d=(nextE[0]-E)//4
        return {dk:ph-d for dk,lst in disk_E.items() for e,ph in lst if e==nextE[0]}
    return None

d=np.load(os.path.join(OUT,'fp_v2.npz'))
keys,fpx=d['keys'],d['fpx']
key2i={}
for i,(a,b,s) in enumerate(keys.tolist()):
    key2i.setdefault((int(a),int(b)),i)
# 每盘的 phys->指纹 表（用于邻域查询）
by_disk=defaultdict(dict)
for i,(a,b,s) in enumerate(keys.tolist()):
    by_disk[int(a)][int(b)]=(int(fpx[i,0]),int(fpx[i,1]))
DISKS=sorted(by_disk)
# 全表按盘分组为 (phys 排序数组, 指纹矩阵) 供反查
disk_fp={}
for dk in DISKS:
    items=sorted(by_disk[dk].items())
    disk_fp[dk]=(np.array([p for p,_ in items],dtype=np.int64),
                 np.array([v for _,v in items],dtype=np.uint64))

W=4
result=Counter()
hits=[]
for E in unbound:
    exp=predict(E)
    if not exp:
        result['no-predict']+=1;continue
    # 每盘候选：phys-4..phys+4 中存在于索引的指纹
    cands=[]
    ok=True
    for dk in sorted(exp):
        ph=exp[dk]
        lo,hi=ph-W,ph+W
        parr,farr=disk_fp[dk]
        mask=(parr>=lo)&(parr<=hi)
        sub=farr[mask]
        if len(sub)==0:ok=False;break
        cands.append(sub)
    if not ok:
        result['cand-missing']+=1;continue
    # 5 盘组合 XOR：向量化累积
    acc=cands[0]
    for k in range(1,5):
        acc=(acc[:,None,:]^cands[k][None,:,:]).reshape(-1,2)
    z0=(acc[:,0]==0);z512=(acc[:,1]==0)
    hit_both=int((z0&z512).sum())
    hit_r0=int(z0.sum())
    if hit_both:
        result['shift-hit-both']+=1
        hits.append((E,'both',hit_both))
    elif hit_r0:
        result['shift-hit-r0']+=1
        hits.append((E,'r0',hit_r0))
    else:
        result['covered']+=1
        hits.append((E,'covered',0))

print("假说判定结果：")
for k,v in sorted(result.items(),key=lambda t:-t[1]):print(f"  {k}: {v}")
print("\n命中/覆盖明细（前 30）：")
for E,m,h in hits[:30]:print(f"  E{E}: {m} (命中组合 {h})")
