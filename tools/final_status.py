# -*- coding: utf-8 -*-
"""final_status.py — 当前已删除文件所在组的最终状态统计（只读，纯json）。"""
import json, os, glob, re
from collections import Counter, defaultdict
OUT = 'tools/out'
GB, MB, GVB, VB = 1<<30, 1<<20, 4, 0x2B77FF00000

def load(fn):
    p=os.path.join(OUT,fn)
    return json.load(open(p,encoding='utf-8')) if os.path.exists(p) else {}

scan = load('r_scan.json')
# 合并所有绑定源（后者覆盖同名gi），复现 extract_session 的最终 group_col / group_E
groups = {}   # gi -> dict(E, colmap, src, score)
def merge(fn, secs, label):
    d=load(fn)
    for sec in secs:
        for k,r in d.get(sec,{}).items():
            cm=r.get('colmap')
            if not cm: continue
            groups[int(k)]=dict(E=r.get('E'),cm={int(c):tuple(s) for c,s in cm.items()},
                                src=label,score=r.get('score'))
merge('group_maps_solved.json',['full','solved'],'solved')
merge('group_maps_tail.json',['solved'],'tail')
merge('group_maps_pocfix.json',['solved'],'pocfix')
merge('group_maps_chain.json',['solved'],'chain')
merge('group_maps_recheck.json',['solved'],'recheck')
merge('group_maps_e11376.json',['solved'],'e11376')
merge('group_maps_rebuild.json',['solved'],'rebuild')
merge('group_maps_rebuild_b.json',['solved'],'rebuild_b')
merge('group_maps_stream.json',['solved'],'stream')
merge('group_maps_type4.json',['solved'],'type4')

full = {gi:g for gi,g in groups.items() if len(g['cm'])==5 and g['E'] is not None and len(set(g['cm'].values()))==5}
bound_E = {g['E'] for g in full.values()}
print(f"完整5列映射组（已绑定组）: {len(full)}")
print(f"覆盖的不同 E（虚拟组）: {len(bound_E)}")

# 已删除文件使用的 E（真实组号，per-row）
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
print(f"\n已删除文件使用的 E 总数: {len(need_E)}")
print(f"  其中已绑定: {len(need_E & bound_E)}")
print(f"  其中未绑定: {len(need_E - bound_E)}")

# 文件级覆盖
full_cnt=part=none=0
for e in deleted:
    Es=file_Es(e)
    if not Es: continue
    if Es<=bound_E: full_cnt+=1
    elif Es & bound_E: part+=1
    else: none+=1
print(f"\n文件级: 全组绑定 {full_cnt} / 部分 {part} / 全无 {none} / 总 {full_cnt+part+none}")

# 未绑定的 E 列表
missing=sorted(need_E-bound_E)
print(f"\n未绑定 E 列表（共{len(missing)}）:")
print(' ',missing)

# 文件头未恢复：头块所在列 slab 不在 magic 索引里
# magic_by_(rin,flag) -> set of slabs
magic_index = defaultdict(set)
import numpy as np
from magic_compat import normalize_flag          # 混版索引位定义兼容
for f in glob.glob(os.path.join(OUT,'content_index','disk_*.npz')):
    d=np.load(f);dk=int(os.path.basename(f).split('_')[1].split('.')[0])
    for si,ph in enumerate(d['slabs']):
        mag=d['mag'][si]
        for rin in np.nonzero(mag)[0]:
            flag=normalize_flag(int(mag[rin]), dk)
            for bit,name in [(0x1,'jpg'),(0x2,'mkv'),(0x4,'dng'),(0x8,'zip'),(0x10,'par2'),(0x20,'mp4')]:
                if flag & bit:
                    magic_index[(int(rin),bit)].add((dk,int(ph)))

from solve_bind import EXT_MAGIC
no_head=[]
for e in deleted:
    ext=e['name'].rsplit('.',1)[-1].lower()
    flag=EXT_MAGIC.get(ext)
    if flag is None: continue
    lcn=e['lcn_runs'][0][0]
    if lcn<0: continue
    rin=((VB+lcn*MB)%GB)//MB
    if rin not in [r for r,_ in magic_index]:
        hit=False
    else:
        hit=len(magic_index.get((rin,flag),set()))>0
    if not hit:
        no_head.append(e)
print(f"\n文件头魔数未在索引中找到的文件: {len(no_head)}")
for e in no_head[:50]:
    E=((VB+e['lcn_runs'][0][0]*MB)//GB)*GVB
    print(f"  {e['name'][:48]:48} E={E} {'已绑' if E in bound_E else '未绑'} size={e['size']//(1<<20)}MB")

# 分类汇总
cat=Counter()
for e in no_head:
    ext=e['name'].rsplit('.',1)[-1].lower()
    E=((VB+e['lcn_runs'][0][0]*MB)//GB)*GVB
    cat[(ext, '组已绑' if E in bound_E else '组未绑')]+=1
print(f"\n=== 无头文件分类 ===")
for k,v in sorted(cat.items()):
    print(f"  {k}: {v}")
both=[e for e in no_head if ((VB+e['lcn_runs'][0][0]*MB)//GB)*GVB not in bound_E]
print(f"\n既无文件头、所在组也未绑定（完全无法定位）: {len(both)}")
# 按E聚合这些文件的组号
byE=Counter((((VB+e['lcn_runs'][0][0]*MB)//GB)*GVB) for e in both)
print("  按E分布:",sorted(byE.items()))
