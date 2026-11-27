# -*- coding: utf-8 -*-
"""cluster_status2.py — 精确统计：155个E中，每个是否找到了属于它的5个slab。
口径：以文件头（lcn_runs[0][0]）为锚。文件头 magic slab 属于哪个 XOR-0 组，
      该组就是该 E 的 5-slab 候选。
"""
import json, os, glob, sys
from collections import defaultdict, Counter
import numpy as np
OUT='tools/out'; GB,MB,GVB,VB=1<<30,1<<20,4,0x2B77FF00000
sys.path.insert(0,'tools')
from solve_bind import EXT_MAGIC

def load(fn):
    p=os.path.join(OUT,fn);return json.load(open(p,encoding='utf-8')) if os.path.exists(p) else {}
scan=load('r_scan.json'); gj=load('xor0_groups.json')
groups_xor=gj['groups']
print(f"XOR-0 聚类组: {len(groups_xor)}")

# slab -> XOR-0组gi
slab2gi=defaultdict(set)
for gi,g in enumerate(groups_xor):
    for s in g['slabs']:slab2gi[(int(s['disk']),int(s['phys']))].add(gi)

# magic: (rin,bit)->slabs
magic=defaultdict(set)
for f in glob.glob(os.path.join(OUT,'content_index','disk_*.npz')):
    d=np.load(f);dk=int(os.path.basename(f).split('_')[1].split('.')[0])
    for si,ph in enumerate(d['slabs']):
        mag=d['mag'][si]
        for rin in np.nonzero(mag)[0]:
            fl=int(mag[rin])
            for bit in [0x1,0x2,0x4,0x8,0x10,0x20]:
                if fl&bit:magic[(int(rin),bit)].add((dk,int(ph)))

# 每个E需要的组：以文件头落在E内的文件为锚
deleted=[e for e in scan['entries'] if e.get('deleted') and e.get('size') and e.get('lcn_runs')]
need_E=set()
head_by_E=defaultdict(list)
for e in deleted:
    lcn=e['lcn_runs'][0][0]
    if lcn<0:continue
    v0=VB+lcn*MB;E=(v0//GB)*GVB
    # 文件跨越的所有E
    for r in e['lcn_runs']:
        if r[0]<0:continue
        for c in range(r[1]):need_E.add(((VB+(r[0]+c)*MB)//GB)*GVB)
    head_by_E[E].append(e)

# 绑定E
bind_E=set()
for fn in ['group_maps_solved.json','group_maps_tail.json','group_maps_pocfix.json',
           'group_maps_chain.json','group_maps_recheck.json','group_maps_e11376.json']:
    d=load(fn)
    for sec in ['full','solved']:
        for r in d.get(sec,{}).values():
            if r.get('E') is not None:bind_E.add(r['E'])

# 对每个E：看头锚slab是否属于XOR-0组
E_found=set(); E_notfound=set(); E_gi=defaultdict(set)
for E in need_E:
    gis_all=set()
    for e in head_by_E.get(E,[]):
        ext=e['name'].rsplit('.',1)[-1].lower();flag=EXT_MAGIC.get(ext)
        if flag is None:continue
        lcn=e['lcn_runs'][0][0];rin=((VB+lcn*MB)%GB)//MB
        for s in magic.get((rin,flag),set()):
            gis_all|=slab2gi.get(s,set())
    if gis_all:
        E_found.add(E);E_gi[E]=gis_all
    else:
        E_notfound.add(E)

print(f"\n需要恢复的 E: {len(need_E)}")
print(f"  已绑定(colmap确定): {len(need_E & bind_E)}")
print(f"  头锚命中XOR-0组(找到5-slab): {len(E_found)}")
print(f"  头锚未命中(没找到5-slab): {len(E_notfound)}")
print(f"\n未绑定的{len(need_E-bind_E)}个E中:")
print(f"  头锚其实命中了XOR-0组(有5-slab候选但未消歧): {len((need_E-bind_E)&E_found)}")
print(f"  头锚也没命中(连5-slab都没有): {len((need_E-bind_E)&E_notfound)}")

print("\n=== 头锚未命中XOR-0组的E（连5个slab都没找到）===")
for E in sorted(E_notfound):
    nf=len(head_by_E.get(E,[]))
    print(f"  E{E}: 该E内文件头数={nf}")

print("\n=== 有5-slab候选但未绑定的E（头锚命中，缺消歧）===")
for E in sorted((need_E-bind_E)&E_found)[:40]:
    print(f"  E{E}: 候选XOR-0组 {sorted(E_gi[E])[:8]} (共{len(E_gi[E])}个候选)")
