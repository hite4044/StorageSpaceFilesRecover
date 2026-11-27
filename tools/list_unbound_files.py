# -*- coding: utf-8 -*-
"""list_unbound_files — 列出未全组绑定的文件明细（部分绑定 / 全无），纯 json 只读。

对每个已删除文件，按 LCN runs 求其占用的 E 集合，与"全部绑定源合并后的 bound_E"
比对，输出：文件、大小、占用 E、缺失 E、缺失簇数占比（≈数据丢失比例）。
"""
import sys;sys.path.insert(0,'tools')
import json, os
from collections import Counter, defaultdict
OUT='tools/out';GB,MB,GVB,VB=1<<30,1<<20,4,0x2B77FF00000
LF=open(os.path.join(OUT,'list_unbound_files.log'),'w',encoding='utf-8',buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a);print(s,flush=True);LF.write(s+"\n")

# 合并所有绑定源（与 final_status 同口径）
groups={}
def merge(fn,secs,label):
    p=os.path.join(OUT,fn)
    if not os.path.exists(p):return
    d=json.load(open(p,encoding='utf-8'))
    for sec in secs:
        for k,r in d.get(sec,{}).items():
            cm=r.get('colmap')
            if cm and len(cm)==5 and r.get('E') is not None:
                groups[int(k)]=r['E']
for fn,secs in [('group_maps_solved.json',['full','solved']),
                ('group_maps_tail.json',['solved']),('group_maps_pocfix.json',['solved']),
                ('group_maps_chain.json',['solved']),('group_maps_recheck.json',['solved']),
                ('group_maps_e11376.json',['solved']),('group_maps_rebuild.json',['solved']),
                ('group_maps_rebuild_b.json',['solved']),('group_maps_stream.json',['solved'])]:
    merge(fn,secs,fn)
bound_E=set(groups.values())

scan=json.load(open(os.path.join(OUT,'r_scan.json'),encoding='utf-8'))
deleted=[e for e in scan['entries'] if e.get('deleted') and e.get('size')
         and e.get('lcn_runs') and all(r[0]>=0 for r in e['lcn_runs'])]

def e_clusters(e):
    """返回 [(E, 簇数)] —— 每个 E 占多少个 1MB 簇。"""
    c=Counter()
    for r in e['lcn_runs']:
        for i in range(r[1]):
            voff=VB+(r[0]+i)*MB
            c[((voff//GB)*GVB)]+=1
    return c

part=[];none=[]
for e in deleted:
    cc=e_clusters(e)
    if not cc:continue
    miss=[E for E in cc if E not in bound_E]
    tot=sum(cc.values());missing=sum(cc[E] for E in miss)
    rec=dict(name=e['name'],size=e['size']>>20,ext=e['name'].rsplit('.',1)[-1].lower(),
             nE=len(cc),missE=miss,missing=missing,tot=tot,
             ratio=missing/tot if tot else 0)
    if len(miss)==len(cc):none.append(rec)
    elif miss:part.append(rec)

P(f"=== 部分绑定文件 {len(part)}（有些组绑定、有些未绑）===")
P("格式: 大小MB | 扩展名 | 占用E数 | 缺失E数 | 缺失数据占比 | 缺失E列表 | 文件名")
for r in sorted(part,key=lambda x:-x['ratio']):
    P(f"  {r['size']:6}MB .{r['ext']:<4} E{r['nE']:>2} 缺{len(r['missE']):>2} "
      f"{r['ratio']*100:5.0f}% {str(r['missE']):<40} {r['name'][:52]}")

P(f"\n=== 全无绑定文件 {len(none)}（所有组都未绑）===")
P("格式: 大小MB | 扩展名 | 缺失数据占比 | 文件名")
for r in sorted(none,key=lambda x:-x['size']):
    P(f"  {r['size']:6}MB .{r['ext']:<4} {r['ratio']*100:5.0f}% {r['name'][:60]}")

# 汇总
P(f"\n=== 汇总 ===")
P(f"部分绑定 {len(part)}  全无 {len(none)}  合计未全组绑定 {len(part)+len(none)}")
extp=Counter(r['ext'] for r in part);extn=Counter(r['ext'] for r in none)
P(f"部分绑定按类型: {dict(extp)}")
P(f"全无按类型: {dict(extn)}")
# 缺失 E 的频次（哪些 E 导致最多文件不完整）
missE=Counter()
for r in part+none:
    for E in r['missE']:missE[E]+=1
P(f"导致文件不完整的 E（频次 top20）: {missE.most_common(20)}")
