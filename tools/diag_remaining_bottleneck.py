# -*- coding: utf-8 -*-
"""diag_remaining_bottleneck — 对剩余未绑定 E 分类瓶颈（纯 json/npz，无物理盘）。

对每个未绑定 E，逐项检查：
  A 头魔数锚点是否在 magic 索引中找到（无头 → 无法确定列序）
  B 头 slab 是否落在已有 3085 个 XOR-0 簇中（聚类遗漏→需重建）
  C 头 slab 是否落在 13701 个新组合中（新组合已枚举→待裁决列序）
  D 文件是否有时序流（mkv/mp4 h265 → au/tc 可用；纯 DNG/JPG → 无判据）
"""
import json, os, glob
from collections import Counter, defaultdict
import numpy as np

OUT = 'tools/out'
GB, MB, GVB, VB = 1<<30, 1<<20, 4, 0x2B77FF00000

def load(fn):
    p=os.path.join(OUT,fn)
    return json.load(open(p,encoding='utf-8')) if os.path.exists(p) else {}

scan=load('r_scan.json')
# --- 合并所有绑定源（含 rebuild）---
groups={}
def merge(fn,secs,label):
    d=load(fn)
    for sec in secs:
        for k,r in d.get(sec,{}).items():
            cm=r.get('colmap')
            if not cm: continue
            groups[int(k)]=dict(E=r.get('E'),cm={int(c):tuple(s) for c,s in cm.items()},src=label)
merge('group_maps_solved.json',['full','solved'],'solved')
merge('group_maps_tail.json',['solved'],'tail')
merge('group_maps_pocfix.json',['solved'],'pocfix')
merge('group_maps_chain.json',['solved'],'chain')
merge('group_maps_recheck.json',['solved'],'recheck')
merge('group_maps_e11376.json',['solved'],'e11376')
merge('group_maps_rebuild.json',['solved'],'rebuild')
full={gi:g for gi,g in groups.items() if len(g['cm'])==5 and g['E'] is not None and len(set(g['cm'].values()))==5}
bound_E={g['E'] for g in full.values()}

def file_Es(e):
    Es=set()
    for r in e.get('lcn_runs',[]):
        if r[0]<0: continue
        for c in range(r[1]):
            Es.add(((VB+(r[0]+c)*MB)//GB)*GVB)
    return Es
deleted=[e for e in scan['entries'] if e.get('deleted') and e.get('size') and e.get('lcn_runs')]
need_E=set()
for e in deleted: need_E |= file_Es(e)
missing=sorted(need_E-bound_E)

# --- magic 索引 (rin,flag) -> set(slab) ---
from solve_bind import EXT_MAGIC
magic_index=defaultdict(set)
for f in glob.glob(os.path.join(OUT,'content_index','disk_*.npz')):
    d=np.load(f);dk=int(os.path.basename(f).split('_')[1].split('.')[0])
    for si,ph in enumerate(d['slabs']):
        mag=d['mag'][si]
        for rin in np.nonzero(mag)[0]:
            flag=int(mag[rin])
            for bit,name in [(0x1,'jpg'),(0x2,'mkv'),(0x4,'dng'),(0x8,'zip'),(0x10,'par2'),(0x20,'mp4')]:
                if flag & bit:
                    magic_index[(int(rin),bit)].add((dk,int(ph)))

# --- 已有 XOR-0 簇：slab -> group_idx ---
g0=load('xor0_groups.json')
slab2grp=defaultdict(list)
for gi,gr in enumerate(g0['groups']):
    for s in gr['slabs']:
        slab2grp[(s['disk'],s['phys'])].append(gi)

# --- 新组合：slab -> set of combos ---
nc=load('new_rows_combos.json')
new_combos=[tuple(map(tuple,c)) for c in nc.get('combos',[])]
slab2new=defaultdict(list)
for ci,c in enumerate(new_combos):
    for s in c: slab2new[tuple(s)].append(ci)

# --- 每个未绑定 E 分类 ---
print("未绑定 E 总数:",len(missing))
stats=Counter()
rows=[]
for E in missing:
    fs=[e for e in deleted if E in file_Es(e)]
    heads=[]  # (name, ext, rin, flag, slab_candidates)
    for e in fs:
        ext=e['name'].rsplit('.',1)[-1].lower()
        flag=EXT_MAGIC.get(ext)
        lcn=e['lcn_runs'][0][0]
        if lcn<0 or flag is None: continue
        rin=((VB+lcn*MB)%GB)//MB
        cands=magic_index.get((rin,flag),set())
        heads.append((e['name'],ext,rin,flag,cands))
    n_head=sum(1 for h in heads if h[4])
    # 头 slab 是否落在已有簇/新组合
    in_old=in_new=0
    for h in heads:
        for s in h[4]:
            if s in slab2grp: in_old+=1
            if s in slab2new: in_new+=1
    # 时序流可用性
    exts=Counter(h[1] for h in heads)
    has_video=any(x in ('mkv','mp4') for x in exts)
    has_stream=has_video
    if n_head==0: cat='A-无头锚'
    elif in_old>0: cat='B-已有簇待裁决'
    elif in_new>0: cat='C-新组合待裁决'
    elif not has_stream: cat='D-无头且无时序流'
    else: cat='E-有头无簇(覆盖?)'
    stats[cat]+=1
    rows.append((E,len(fs),n_head,in_old,in_new,has_stream,dict(exts),cat))

print("\n=== 分类汇总 ===")
for k,v in sorted(stats.items()): print(f"  {k}: {v}")

print("\n=== 明细（E | 文件数 | 头锚 | 旧簇命中 | 新组合命中 | 时序流 | 扩展名 | 分类）===")
for r in rows:
    E,nf,nh,io,inn,hs,ex,cat=r
    print(f"  E{E} f={nf} head={nh} old={io} new={inn} stream={'Y' if hs else 'N'} ex={ex} {cat}")
