# -*- coding: utf-8 -*-
"""stat_magic_vs_files — magic 索引类型统计 vs 已删除文件类型统计（纯 npz/json）。"""
import sys;sys.path.insert(0,'tools')
import json,glob,numpy as np,os
from collections import defaultdict,Counter
OUT='tools/out';GB,MB,GVB,VB=1<<30,1<<20,4,0x2B77FF00000
from solve_bind import EXT_MAGIC

# ---------- 1. magic 索引统计 ----------
# head_check 位定义（scan_content_index2.py）
BIT={1:'jpg(ffd8ff)',2:'mkv(1a45dfa3)',4:'dng/tiff(II*\0)',8:'zip(PK0304)',
     16:'par2(PAR2PKT)',32:'mp4(ftyp)'}
flag_count=Counter()   # 精确 flag 值 -> 出现次数(chunk数)
bit_count=Counter()    # 各 bit 出现的 chunk 数
slabs_with=defaultdict(set)
per_disk=Counter()
for f in glob.glob(OUT+'/content_index/disk_*.npz'):
    d=np.load(f);dk=int(os.path.basename(f).split('_')[1].split('.')[0])
    mag=d['mag']
    vals,cnts=np.unique(mag[mag>0],return_counts=True)
    for v,c in zip(vals,cnts):
        v=int(v);flag_count[v]+=int(c)
        for bit in [1,2,4,8,16,32]:
            if v&bit: bit_count[bit]+=int(c)
    nz=np.nonzero(mag)
    for si,row in zip(*nz):
        v=int(mag[si,row])
        for bit in [1,2,4,8,16,32]:
            if v&bit: slabs_with[bit].add((dk,int(d['slabs'][si])))
    per_disk[dk]+=int(np.count_nonzero(mag))

print('=== magic 索引统计（13,701 新组合之外的 content_index）===')
print('总命中 chunk 数:',sum(flag_count.values()))
print('精确 flag 值分布 (flag: chunk数):')
for v,c in sorted(flag_count.items()):
    bits='+'.join(BIT[b] for b in [1,2,4,8,16,32] if v&b) or f'未知v{v}'
    print(f'  flag={v:3d}: {c:6d}  [{bits}]')
print('\n各类型 bit 出现 chunk 数 / 命中 slab 数:')
for b in [1,2,4,8,16,32]:
    print(f'  bit {b:2d} {BIT[b]:18}: chunk={bit_count[b]:6d}  slab={len(slabs_with[b]):4d}')

# ---------- 2. 已删除文件类型统计 ----------
scan=json.load(open(OUT+'/r_scan.json',encoding='utf-8'))
deleted=[e for e in scan['entries'] if e.get('deleted') and not e.get('is_dir')]
ext_count=Counter(e['name'].rsplit('.',1)[-1].lower() for e in deleted if '.' in e['name'])
print('\n=== 已删除文件类型统计 ===')
print('已删除文件总数(含目录项):',len(deleted))
print('扩展名分布:')
for ext,c in ext_count.most_common():
    inmap='EXT_MAGIC有' if ext in EXT_MAGIC else '——无magic映射'
    print(f'  .{ext:8}: {c:4d}  {inmap}')

# ---------- 3. 哪些文件头"找不到" ----------
# 复现 magic_index: key=(rin, flag精确值)
mi=defaultdict(set)
for f in glob.glob(OUT+'/content_index/disk_*.npz'):
    d=np.load(f);dk=int(os.path.basename(f).split('_')[1].split('.')[0])
    for si,ph in enumerate(d['slabs']):
        for rin in np.nonzero(d['mag'][si])[0]:
            mi[(int(rin),int(d['mag'][si][rin]))].add((dk,int(ph)))

no_head=Counter()   # 扩展名 -> 头 magic 未在索引找到
head_ok=Counter()
with_runs=0
for e in deleted:
    if e.get('is_dir') or not e.get('size') or not e.get('lcn_runs'): continue
    ext=e['name'].rsplit('.',1)[-1].lower()
    flag=EXT_MAGIC.get(ext)
    if flag is None: continue
    if not e['lcn_runs'] or e['lcn_runs'][0][0]<0: continue
    with_runs+=1
    rin=((VB+e['lcn_runs'][0][0]*MB)%GB)//MB
    if any(k[0]==rin and (k[1]&flag) for k in mi):
        head_ok[ext]+=1
    else:
        no_head[ext]+=1
print('\n=== 有 LCN 的文件：头 magic 是否命中索引 ===')
print(f'参与统计文件数: {with_runs}   命中: {sum(head_ok.values())}   未命中: {sum(no_head.values())}')
print('未命中按扩展名:')
for ext,c in no_head.most_common():
    print(f'  .{ext:8}: 未命中 {c:4d}  (命中 {head_ok[ext]:4d})')

# 头块是否恰好在 chunk 边界的问题：看文件头 LCN 是否 MB 对齐
misalign=Counter()
for e in deleted:
    if not e.get('size') or not e.get('lcn_runs') or e['lcn_runs'][0][0]<0: continue
    ext=e['name'].rsplit('.',1)[-1].lower()
    if ext not in EXT_MAGIC: continue
    lcn=e['lcn_runs'][0][0]
    # MB = 4 chunk；文件起点在 voff，检查相对 group 的字节偏移是否 256KB 对齐
    voff=VB+lcn*MB
    rem=voff%(1<<18)   # 相对 chunk 边界
    if rem: misalign[ext]+=1
print('\n文件起点不在 256KB 边界的（head_check 只看 chunk 前16字节 → 必漏）:',sum(misalign.values()))
