# -*- coding: utf-8 -*-
"""diag_unpaired3.py — covered 32 个 E 的深挖：±16 窗口，4 盘全组合 + 第 5 盘反查。
命中 → 远偏移；未命中 → 行0/512 采样行被覆盖（数据级重建另议）。
"""
import json, os, sys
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
by_disk=defaultdict(dict)
for i,(a,b,s) in enumerate(keys.tolist()):
    by_disk[int(a)][int(b)]=(int(fpx[i,0]),int(fpx[i,1]))
DISKS=sorted(by_disk)
disk_fp={}
for dk in DISKS:
    items=sorted(by_disk[dk].items())
    disk_fp[dk]=(np.array([p for p,_ in items],dtype=np.int64),
                 np.array([v for _,v in items],dtype=np.uint64))
# 行0 指纹 -> (phys, 行512) 反查表
rev={}
for dk in DISKS:
    parr,farr=disk_fp[dk]
    rev[dk]={int(r0):(int(p),int(r512)) for p,(r0,r512) in zip(parr,farr)}

# 上轮 covered 名单（重算）
W4=4
covered=[]
for E in unbound:
    exp=predict(E)
    if not exp:continue
    cands=[]
    ok=True
    for dk in sorted(exp):
        ph=exp[dk];parr,farr=disk_fp[dk]
        mask=(parr>=ph-W4)&(parr<=ph+W4)
        sub=farr[mask]
        if len(sub)==0:ok=False;break
        cands.append(sub)
    if not ok:
        covered.append((E,exp));continue
    acc=cands[0]
    for k in range(1,5):
        acc=(acc[:,None,:]^cands[k][None,:,:]).reshape(-1,2)
    if not int(((acc[:,0]==0)&(acc[:,1]==0)).sum()):
        covered.append((E,exp))
print(f"±4 covered: {len(covered)}")

# ±16 反查：4 盘全组合 + 第 5 盘 rev 查
W16=16
res=Counter();detail=[]
for E,exp in covered:
    dk5=max(sorted(exp),key=lambda d:abs(exp[d]-exp[d]))  # 任取；用字典最大的盘
    dk5=sorted(exp)[0]
    others=[dk for dk in sorted(exp) if dk!=dk5]
    arrs=[]
    ok=True
    for dk in others:
        ph=exp[dk];parr,farr=disk_fp[dk]
        mask=(parr>=ph-W16)&(parr<=ph+W16)
        sub=farr[mask]
        if len(sub)==0:ok=False;break
        arrs.append((dk,sub))
    if not ok:
        res['cand-missing']+=1;continue
    # 4 盘组合 XOR（行0/512）
    acc=np.zeros((1,2),dtype=np.uint64)
    total=1
    for dk,sub in arrs:
        acc=(acc[:,None,:]^sub[None,:,:]).reshape(-1,2)
    # 第 5 盘反查：行0 target ∈ rev[dk5] 且行512 也匹配
    hit=0
    r5=by_disk[dk5]
    for row in acc:
        t0=int(row[0]);t512=int(row[1])
        if t0 in rev[dk5]:
            p,r512v=rev[dk5][t0]
            if r512v==t512:
                hit+=1
                if hit==1:
                    off5=p-exp[dk5]
                    detail.append((E,f'命中! 盘{dk5} phys={p} 偏移={off5:+d}'))
    if hit:
        res['far-shift-hit']+=1
    else:
        res['truly-covered']+=1
        detail.append((E,'±16 无 XOR=0 组合 → 采样行覆盖'))

print(f"\n±16 反查结果：")
for k,v in sorted(res.items(),key=lambda t:-t[1]):print(f"  {k}: {v}")
print("\n明细：")
for E,info in detail:print(f"  E{E}: {info}")
