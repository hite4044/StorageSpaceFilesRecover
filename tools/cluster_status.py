# -*- coding: utf-8 -*-
"""cluster_status.py — 已删除文件的每个组是否都找到了5个slab（XOR-0聚类成功）？
区分：① 聚类成功（存在5-slab XOR-0组）；② 绑定到E（确定了虚拟组号+列映射）。
"""
import json, os, glob
from collections import defaultdict, Counter
import numpy as np
OUT='tools/out'; GB,MB,GVB,VB=1<<30,1<<20,4,0x2B77FF00000

def load(fn):
    p=os.path.join(OUT,fn);return json.load(open(p,encoding='utf-8')) if os.path.exists(p) else {}
scan=load('r_scan.json')
gj=load('xor0_groups.json')
groups_xor=gj['groups']   # 3085个聚类组，每组5个slab
print(f"XOR-0 聚类组总数: {len(groups_xor)}")

# slab -> 所属聚类组gi（可能多个）
slab2gi=defaultdict(set)
for gi,g in enumerate(groups_xor):
    for s in g['slabs']:
        slab2gi[(int(s['disk']),int(s['phys']))].add(gi)

# 已删除文件使用的E
def file_Es(e):
    Es=set()
    for r in e.get('lcn_runs',[]):
        if r[0]<0:continue
        for c in range(r[1]):Es.add(((VB+(r[0]+c)*MB)//GB)*GVB)
    return Es
deleted=[e for e in scan['entries'] if e.get('deleted') and e.get('size') and e.get('lcn_runs')]
need_E=set()
for e in deleted:need_E|=file_Es(e)
print(f"已删除文件使用 E: {len(need_E)}")

# 绑定源
bind_E=set()
for fn in ['group_maps_solved.json','group_maps_tail.json','group_maps_pocfix.json',
           'group_maps_chain.json','group_maps_recheck.json','group_maps_e11376.json']:
    for r in load(fn).get('solved',{}).values():
        if r.get('E') is not None:bind_E.add(r['E'])
    for r in load(fn).get('full',{}).values():
        if r.get('E') is not None:bind_E.add(r['E'])

# magic index: (rin, flag)->set of slabs
from sys import path
path.insert(0,'tools')
from solve_bind import EXT_MAGIC
magic=defaultdict(set)
for f in glob.glob(os.path.join(OUT,'content_index','disk_*.npz')):
    d=np.load(f);dk=int(os.path.basename(f).split('_')[1].split('.')[0])
    for si,ph in enumerate(d['slabs']):
        mag=d['mag'][si]
        for rin in np.nonzero(mag)[0]:
            fl=int(mag[rin])
            for bit in [0x1,0x2,0x4,0x8,0x10,0x20]:
                if fl&bit:magic[(int(rin),bit)].add((dk,int(ph)))

# 对每个need_E：找头锚slab -> 聚类组（聚类成功？）
E_clustered=set()   # 有头锚且锚到某个xor0组
E_noanchor=set()    # 找不到头锚
E_head_gi=defaultdict(set)
for e in deleted:
    ext=e['name'].rsplit('.',1)[-1].lower();flag=EXT_MAGIC.get(ext)
    if flag is None:continue
    for r in e['lcn_runs']:
        if r[0]<0:continue
        for c in range(r[1]):
            E=((VB+(r[0]+c)*MB)//GB)*GVB
            rin=((VB+(r[0]+c)*MB)%GB)//MB
            slabs=magic.get((rin,flag),set())
            gis=set()
            for s in slabs:gis|=slab2gi.get(s,set())
            if gis:
                E_clustered.add(E);E_head_gi[E]|=gis
            else:
                E_noanchor.add(E)

print(f"\n=== 需要恢复的 {len(need_E)} 个 E ===")
print(f"  已绑定E: {len(need_E & bind_E)}")
print(f"  有头锚→聚类组（聚类成功线索）: {len(E_clustered & need_E)}")
print(f"  完全无头锚（连线索都没有）: {len(E_noanchor & need_E)}")
unbound=need_E-bind_E
print(f"\n=== 未绑定的 {len(unbound)} 个 E 细分 ===")
print(f"  其中聚类组存在（有头锚但未绑定）: {len(unbound & E_clustered)}")
print(f"  其中连头锚都没有: {len(unbound & E_noanchor)}")
# 两者交集
both=(unbound & E_clustered) & E_noanchor
print(f"  （注：同一E不同文件可能有的有锚有的无锚，重叠 {len((unbound&E_clustered)&(unbound&E_noanchor))}）")

print("\n未绑定但有聚类线索的E（前30）:")
for E in sorted(unbound & E_clustered)[:30]:
    print(f"  E{E}: 头锚候选组 {sorted(E_head_gi[E])[:6]}")
