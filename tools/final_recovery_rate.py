# -*- coding: utf-8 -*-
"""final_recovery_rate — 按纯字节数据计算最终恢复率（纯 json，只读）。

口径：
1) 全部已删除文件（有完整 LCN runs）的总字节 = 分母
2) 实际写出字节 = Σ(文件大小 × cov%) = 分子
3) 分解：完全恢复 / 部分恢复 / 完全失败 各占多少字节
"""
import sys;sys.path.insert(0,'tools')
import json,os
OUT='tools/out';GB=1<<30
scan=json.load(open(OUT+'/r_scan.json',encoding='utf-8'))
deleted=[e for e in scan['entries'] if e.get('deleted') and not e.get('is_dir')
         and e.get('size') and e.get('lcn_runs') and all(r[0]>=0 for r in e['lcn_runs'])]
by_name={e['name']:e for e in deleted}
total_all=sum(e['size'] for e in deleted)

ses=json.load(open(OUT+'/extract_session.json',encoding='utf-8'))['done']
written=0; full_b=part_b=0; full_n=part_n=0
detail=[]
for k,v in ses.items():
    nm=v.get('name','');sz=v.get('size',0);cov=v.get('cov',0)
    w=sz*cov/100;written+=w
    if cov>=99.9:full_b+=w;full_n+=1
    else:part_b+=w;part_n+=1
    detail.append((nm,sz,cov,w))

# 完全没提的文件（在 deleted 但不在 done，或被 head_bad 删）
done_names={v.get('name') for v in ses.values()}
failed=[e for e in deleted if e['name'] not in done_names]
fail_b=sum(e['size'] for e in failed)

print('=== 纯数据恢复率 ===')
print(f'已删除文件总数(有完整runs): {len(deleted)}')
print(f'  全部总大小: {total_all/GB:.2f} GiB ({total_all/1e9:.2f} GB)')
print()
print(f'实际写出字节: {written/GB:.2f} GiB ({written/1e9:.2f} GB)')
print(f'  → 恢复率 = 写出/总量 = {written/total_all*100:.2f}%')
print()
print('=== 分解 ===')
print(f'完全恢复(cov=100%): {full_n} 文件, {full_b/GB:.2f} GiB, 占总数据 {full_b/total_all*100:.1f}%')
print(f'部分恢复(0<cov<100): {part_n} 文件, {part_b/GB:.2f} GiB, 占总数据 {part_b/total_all*100:.1f}%')
print(f'完全失败(cov=0/未提): {len(failed)} 文件, {fail_b/GB:.2f} GiB, 占总数据 {fail_b/total_all*100:.1f}%')
print(f'校验: {full_b/GB+part_b/GB+fail_b/GB:.2f} GiB 应≈ {total_all/GB:.2f} GiB')
print()
print('=== 其它参考口径 ===')
print(f'文件级完全恢复率: {full_n}/{len(deleted)} = {full_n/len(deleted)*100:.1f}%')
print(f'若只算"有数据的文件"(排除完全失败): {written/(total_all-fail_b)*100:.2f}%')
print()
print('=== 完全失败的大文件 top10 ===')
for e in sorted(failed,key=lambda x:-x['size'])[:10]:
    print(f'  {e["size"]>>20:6}MB  {e["name"][:60]}')
