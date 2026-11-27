# -*- coding: utf-8 -*-
"""diag_unpaired.py — 实证 41 个无配对 E 的聚类失败原因（纯离线，npz 数据）。

对每个无配对 E 的分配器预测 5 盘 phys：
  a. slab 是否在 fp_v2 索引内（采集缺失？）
  b. 若在：行0/512 指纹是否为 0（全零块）、5 盘同行 XOR 是否非 0（覆盖破坏）
  c. 行0/512 的 mag 魔数（新文件头 = 覆盖证据）
  d. ±2 邻域搜 XOR=0 组合（分配器跳变？）
"""
import json, os, sys, glob
from collections import defaultdict, Counter
import numpy as np
OUT='tools/out'; GB,MB,GVB,VB=1<<30,1<<20,4,0x2B77FF00000
sys.path.insert(0,'tools')
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

def load(fn):
    p=os.path.join(OUT,fn);return json.load(open(p,encoding='utf-8')) if os.path.exists(p) else {}

# XOR-0 簇集合
gj=load('xor0_groups.json')
xor_set=set(tuple(sorted((int(s['disk']),int(s['phys'])) for s in g['slabs']))
            for g in gj['groups'])

# 绑定（合并 + rejected 清零）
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
rejected=set(int(k) for k in rc.get('rejected',{}))
for gi in rejected:groups.pop(gi,None)
merge('group_maps_e11376.json',['solved'])
full={gi:g for gi,g in groups.items() if g['E'] is not None and len(set(g['cm'].values()))==5}
bound_E={g['E'] for g in full.values()}

# 无配对 E（复用 cluster_status4 输出口径，重新计算）
scan=load('r_scan.json')
need_E=set();file_by_E=defaultdict(list)
for e in scan['entries']:
    if not(e.get('deleted') and e.get('size') and e.get('lcn_runs')):continue
    for r in e['lcn_runs']:
        if r[0]<0:continue
        for c in range(r[1]):need_E.add(((VB+(r[0]+c)*MB)//GB)*GVB)
    lcn=e['lcn_runs'][0][0]
    if lcn>=0:file_by_E[((VB+lcn*MB)//GB)*GVB].append(e)
unbound=sorted(need_E-bound_E)
# cluster_status4 的 ② 类（无配对）——重算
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
nopair=[]
for E in unbound:
    exp=predict(E);g=None
    if exp:
        for gg in xor_set:
            gd=dict(gg)
            if set(gd)==set(exp) and all(abs(gd[d]-exp[d])<=2 for d in gd):g=gg;break
    if g is None:nopair.append((E,exp))

# fp_v2 索引
d=np.load(os.path.join(OUT,'fp_v2.npz'))
keys,fpx=d['keys'],d['fpx']
key2i={}
for i,(a,b,s) in enumerate(keys.tolist()):
    key2i.setdefault((int(a),int(b)),i)
src_of={i:int(s) for i,(a,b,s) in enumerate(keys.tolist())}

# mag 索引（行0/512 魔数）
magmap={}
for f in glob.glob(os.path.join(OUT,'content_index','disk_*.npz')):
    dd=np.load(f);dk=int(os.path.basename(f).split('_')[1].split('.')[0])
    for si,ph in enumerate(dd['slabs']):
        magmap[(dk,int(ph))]=dd['mag'][si]

cause=Counter=defaultdict(int)
detail=[]
for E,exp in nopair:
    if not exp:
        cause['no-predict']+=1;detail.append((E,'无预测锚',''));continue
    idxs=[key2i.get((dk,ph)) for dk,ph in sorted(exp.items())]
    if any(x is None for x in idxs):
        miss=[dk for dk,ph in sorted(exp.items()) if key2i.get((dk,ph)) is None]
        cause['fp-missing']+=1;detail.append((E,f'指纹缺失盘{miss}',''));continue
    r0=[int(fpx[x,0]) for x in idxs];r512=[int(fpx[x,1]) for x in idxs]
    x0=0
    for v in r0:x0^=v
    x512=0
    for v in r512:x512^=v
    zero0=sum(1 for v in r0 if v==0);zero512=sum(1 for v in r512 if v==0)
    # 行0/512 的魔数（覆盖证据）
    maghits=0
    for dk,ph in exp.items():
        m=magmap.get((dk,ph))
        if m is not None:
            if int(m[0]):maghits+=1
            if len(m)>512 and int(m[512]):maghits+=1
    srcs=[src_of.get(x) for x in idxs]
    if zero0+zero512>=3:
        c='all-zero-blocks'
    elif x0!=0 and x512!=0:
        c='xor-broken-both-rows'
    elif x0!=0 or x512!=0:
        c='xor-broken-one-row'
    else:
        c='xor-ok-but-unpaired'
    cause[c]+=1
    detail.append((E,c,f'xor0={x0!=0} xor512={x512!=0} zero={zero0}/{zero512} mag={maghits} src={srcs}'))

print(f"无配对 E {len(nopair)} 个的原因分布：")
for k,v in sorted(cause.items(),key=lambda t:-t[1]):print(f"  {k}: {v}")
print("\n抽样明细（前 25）：")
for E,c,info in detail[:25]:
    print(f"  E{E}: {c}  {info}")
