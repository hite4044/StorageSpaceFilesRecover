# -*- coding: utf-8 -*-
"""diag_cluster_ownership — 解释"同一物理簇被多个 E 竞争"：
对 gi35（被贴 E11140 和 E11548 两标签），查两 E 各自文件的 magic 头锚定到哪个簇，
以及 MFT LCN 给出的虚拟位置，揭示 chain 用边界推断 vs 真实归属的冲突。"""
import sys;sys.path.insert(0,'tools')
import json,glob,numpy as np,os
from collections import defaultdict
OUT='tools/out';GB,MB,GVB,VB=1<<30,1<<20,4,0x2B77FF00000
from solve_bind import EXT_MAGIC
from magic_compat import normalize_flag

g0=json.load(open(OUT+'/xor0_groups.json',encoding='utf-8'))
groups=g0['groups']
gi35=[(s['disk'],s['phys']) for s in groups[35]['slabs']]
print('gi35 的 5 个 slab:',gi35)
s2g=defaultdict(list)
for gi,g in enumerate(groups):
    for s in g['slabs']:s2g[(s['disk'],s['phys'])].append(gi)

# magic 索引（归一后）
mi=defaultdict(set)
for f in glob.glob(OUT+'/content_index/disk_*.npz'):
    d=np.load(f);dk=int(os.path.basename(f).split('_')[1].split('.')[0])
    for si,ph in enumerate(d['slabs']):
        for rin in np.nonzero(d['mag'][si])[0]:
            fl=normalize_flag(int(d['mag'][si][rin]),dk)
            if fl: mi[(int(rin),fl)].add((dk,int(ph)))

scan=json.load(open(OUT+'/r_scan.json',encoding='utf-8'))
def files_of_E(E):
    out=[]
    for e in scan['entries']:
        if not e.get('deleted') or not e.get('lcn_runs') or e['lcn_runs'][0][0]<0:continue
        Es=set()
        for r in e['lcn_runs']:
            for c in range(r[1]):Es.add(((VB+(r[0]+c)*MB)//GB)*GVB)
        if E in Es:out.append(e)
    return out

for E in [11140,11548]:
    fs=files_of_E(E)
    print('\n=== E%d: %d 个文件 ==='%(E,len(fs)))
    for e in fs[:5]:
        ext=e['name'].rsplit('.',1)[-1].lower();flag=EXT_MAGIC.get(flag if False else ext)
        lcn0=e['lcn_runs'][0][0]
        headE=((VB+lcn0*MB)//GB)*GVB
        rin=((VB+lcn0*MB)%GB)//MB
        hit_slabs=mi.get((rin,flag),set()) if flag else set()
        hit_gis=set()
        for s in hit_slabs:hit_gis.update(s2g.get(s,[]))
        print('  %-36s size=%dMB headE=%d rin=%d flag=%s'%(e['name'][:36],e['size']>>20,headE,rin,flag))
        print('     头 magic slab=%s -> 簇=%s  %s'%(
            list(hit_slabs)[:3],sorted(hit_gis)[:6],
            '<<< 含 gi35!' if 35 in hit_gis else ''))
