# -*- coding: utf-8 -*-
"""cluster_status3.py — 用分配器局部性+XOR-0簇判断未绑定E的5-slab是否物理存在。
方法：已绑定E有确定的5-slab。相邻E的slab phys连续（84% Δphys=1）。
      对未绑定E，用前后最近已绑定E预测每盘phys，查XOR-0簇中是否有匹配的5-slab组。
"""
import json, os, sys, bisect
from collections import defaultdict
OUT='tools/out'
sys.path.insert(0,'tools')
from solve_bind import data_cols

def load(fn):
    p=os.path.join(OUT,fn);return json.load(open(p,encoding='utf-8')) if os.path.exists(p) else {}

gj=load('xor0_groups.json')
xor_groups=[]
for g in gj['groups']:
    xor_groups.append(tuple(sorted((int(s['disk']),int(s['phys'])) for s in g['slabs'])))
xor_set=set(xor_groups)

# E -> colmap（已绑定，合并所有源）
E_slabs={}
for fn in ['group_maps_solved.json','group_maps_tail.json','group_maps_pocfix.json',
           'group_maps_chain.json','group_maps_recheck.json','group_maps_e11376.json']:
    d=load(fn)
    for sec in ['full','solved']:
        for r in d.get(sec,{}).items():
            r=r[1]
            E=r.get('E');cm=r.get('colmap')
            if E is None or not cm or len(cm)!=5:continue
            E_slabs[E]=tuple(sorted(tuple(s) for s in cm.values()))

# 已删除文件需要的E
scan=load('r_scan.json');GB,MB,GVB,VB=1<<30,1<<20,4,0x2B77FF00000
need_E=set()
for e in scan['entries']:
    if not(e.get('deleted') and e.get('lcn_runs')):continue
    for r in e['lcn_runs']:
        if r[0]<0:continue
        for c in range(r[1]):need_E.add(((VB+(r[0]+c)*MB)//GB)*GVB)

bound=set(E_slabs)
unbound=sorted(need_E-bound)
print(f"需恢复E {len(need_E)}, 已绑 {len(bound & need_E)}, 未绑 {len(unbound)}")

# 相邻已绑定E的slab，按disk组织：disk -> sorted list of (E, phys)
disk_E=defaultdict(list)
for E,slabs in E_slabs.items():
    for dk,ph in slabs:
        disk_E[dk].append((E,ph))
for dk in disk_E:disk_E[dk].sort()

# 找XOR簇里最接近目标的一组：给定每盘预期phys，找是否有xor组每盘phys在±tol内
def nearest_xor(exp_slabs, tol=3):
    # exp_slabs: dict disk->phys
    best=None
    for g in xor_groups:
        gd={d:p for d,p in g}
        if set(gd)!=set(exp_slabs):continue
        ok=all(abs(gd[d]-exp_slabs[d])<=tol for d in gd)
        if ok:
            return g
    return best

# 对每个未绑定E，用最近的已绑定E（前后）预测
found=0;notfound=0;details=[]
for E in unbound:
    prevE=max([x for x in E_slabs if x<E],default=None)
    nextE=min([x for x in E_slabs if x>E],default=None)
    exp=None
    # 用prev：phys随E线性增长（每个E占4个vblock，但phys按分配顺序）
    if prevE is not None:
        dE=(E-prevE)  # vblock差
        # phys增量 ≈ dE/4 (每GB一组4个vblock，每盘一组占1个slab)
        dslab=dE//4
        exp={d:p+dslab for d,p in E_slabs[prevE]}
    g=nearest_xor(exp) if exp else None
    if g is None and nextE is not None:
        dslab=(nextE-E)//4
        exp={d:p-dslab for d,p in E_slabs[nextE]}
        g=nearest_xor(exp)
    if g:
        found+=1
        # 检查该g是否就是E_slabs里某E用的（即其实是已绑的，只是E没对上）
        details.append((E,'找到',g))
    else:
        notfound+=1
        details.append((E,'未找到',exp))

print(f"\n未绑定E中，XOR-0簇里物理存在对应5-slab: {found}")
print(f"未绑定E中，连XOR-0簇都找不到对应5-slab: {notfound}")
print("\n找不到的E（分配器预测位置无XOR簇）:")
for E,st,info in details:
    if st=='未找到':print(f"  E{E}")
print("\n找到5-slab但未绑定的E（有簇、缺E归属确认）:")
for E,st,g in details:
    if st=='找到':print(f"  E{E}: 簇 {g}")
