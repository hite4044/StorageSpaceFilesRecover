# -*- coding: utf-8 -*-
"""stat_cluster_state — slab 聚类整体状态盘点（纯 json/npz，只读）。

统计：
1. 物理 slab 总数、有指纹索引的 slab 数
2. XOR-0 簇数、每簇 5 slab、总覆盖 slab 数
3. 已绑定簇 / 未绑定簇
4. 孤立 slab（有指纹但不在任何簇）总数，其中含文件头 magic 的数量
5. E11380 等瓶颈 E 的头 slab 归宿
"""
import sys;sys.path.insert(0,'tools')
import json,glob,numpy as np,os
from collections import defaultdict,Counter
from magic_compat import normalize_flag
OUT='tools/out'
LF=open(os.path.join(OUT,'stat_cluster_state.log'),'w',encoding='utf-8',buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a);print(s,flush=True);LF.write(s+"\n")

# 1. 物理 slab 总数（按各盘 npz 的 slabs 长度）
disk_slabs={}
for f in sorted(glob.glob(OUT+'/content_index/disk_*.npz')):
    d=np.load(f);dk=int(os.path.basename(f).split('_')[1].split('.')[0])
    disk_slabs[dk]=int(len(d['slabs']))
P("=== 物理 slab（content_index 索引）===")
for dk,n in sorted(disk_slabs.items()):P(f"  盘{dk}: {n} slab")
P(f"  合计 {sum(disk_slabs.values())} slab / {len(disk_slabs)} 盘")

# 2. XOR-0 簇
g0=json.load(open(OUT+'/xor0_groups.json',encoding='utf-8'))
groups=g0['groups']
P(f"\n=== XOR-0 簇 ===\n  簇数 {len(groups)}（row={g0.get('row')}, count={g0.get('count')}）")
in_cluster=set()
for gi,g in enumerate(groups):
    for s in g['slabs']:in_cluster.add((s['disk'],s['phys']))
P(f"  簇覆盖 slab 数 {len(in_cluster)}（{len(groups)}×5，去重后）")

# 3. 已绑定簇（按 slab 集）
bindings={}
for fn in ['solved','tail','pocfix','chain','recheck','e11376','rebuild','rebuild_b','stream']:
    p=os.path.join(OUT,'group_maps_%s.json'%fn)
    if not os.path.exists(p):continue
    d=json.load(open(p,encoding='utf-8'))
    for sec in ['full','solved']:
        for k,r in d.get(sec,{}).items():
            cm=r.get('colmap')
            if cm and len(cm)==5 and r.get('E') is not None:
                bindings[frozenset(tuple(s) for s in cm.values())]=r['E']
P(f"\n=== 已绑定 ===\n  已绑定 5-slab 集 {len(bindings)}  覆盖 E {len(set(bindings.values()))}")
# 簇中已绑定的
bound_clusters=0
for gi,g in enumerate(groups):
    ss=frozenset((s['disk'],s['phys']) for s in g['slabs'])
    if ss in bindings:bound_clusters+=1
P(f"  XOR-0 簇中已绑定 {bound_clusters} / {len(groups)}  未绑定 {len(groups)-bound_clusters}")

# 4. 孤立 slab：有指纹但不在任何簇
fps=set()
d=np.load(os.path.join(OUT,'fp_v2.npz'))
for a,b,c in d['keys']:fps.add((int(a),int(b)))
P(f"\n=== 指纹索引 ===\n  fp_v2 有指纹 slab {len(fps)}")
orphan=fps-in_cluster
P(f"  有指纹但不在任何簇（孤立）{len(orphan)}")
not_in_fp=in_cluster-fps
P(f"  在簇但无 fp_v2 指纹 {len(not_in_fp)}")

# 5. 孤立 slab 中有文件头 magic 的
magic=defaultdict(set)
for f in glob.glob(OUT+'/content_index/disk_*.npz'):
    d=np.load(f);dk=int(os.path.basename(f).split('_')[1].split('.')[0])
    for si,ph in enumerate(d['slabs']):
        for rin in np.nonzero(d['mag'][si])[0]:
            fl=normalize_flag(int(d['mag'][si][rin]),dk)
            if fl:magic[(int(rin),fl)].add((dk,int(ph)))
head_slabs=set()
for (rin,fl),ss in magic.items():head_slabs|=ss
orphan_head=orphan&head_slabs
P(f"\n=== 孤立 slab 中的文件头 ===\n  有 magic 头的 slab 总数 {len(head_slabs)}")
P(f"  孤立且有头 {len(orphan_head)}（头找到了但进不了簇）")
P(f"  簇内且有头 {len(head_slabs&in_cluster)}")
byflag=Counter()
for (rin,fl),ss in magic.items():
    for s in ss:
        if s in orphan_head:byflag[fl]+=1
P(f"  孤立头按类型: {dict(byflag)}  (1jpg 2mkv 4dng 8zip 16par2 32mp4)")

# 6. 每个删除文件头 slab 的归宿
scan=json.load(open(OUT+'/r_scan.json',encoding='utf-8'))
GB,MB,GVB,VB=1<<30,1<<20,4,0x2B77FF00000
from solve_bind import EXT_MAGIC
FILE={1:'jpg',2:'mkv',4:'dng',8:'zip',16:'par2',32:'mp4'}
st=defaultdict(Counter)
for e in scan['entries']:
    if not e.get('deleted') or not e.get('lcn_runs') or e['lcn_runs'][0][0]<0:continue
    ext=e['name'].rsplit('.',1)[-1].lower();flag=EXT_MAGIC.get(ext)
    if flag is None:continue
    rin=((VB+e['lcn_runs'][0][0]*MB)%GB)//MB
    for s in magic.get((rin,flag),set()):
        if s in in_cluster:st[FILE.get(flag,flag)]['簇内']+=1
        elif s in fps:st[FILE.get(flag,flag)]['孤立']+=1
        else:st[FILE.get(flag,flag)]['无指纹']+=1
        break
P(f"\n=== 删除文件头 slab 归宿（每文件取一）===")
for ext,c in sorted(st.items()):
    P(f"  {ext}: {dict(c)}")
P("DONE")
