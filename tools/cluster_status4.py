# -*- coding: utf-8 -*-
"""cluster_status4.py — 已删除文件占用组中，已异或配对但未建列映射的精确统计。

口径：
- need_E：已删除文件占用的虚拟组（155）
- bound_E：当前绑定（extract_session 合并口径，含 rejected 清零后的存活组）
- 未绑定 E 的候选簇：分配器线性模型（相邻已绑定 E 每盘 phys ± ΔE/4）匹配 XOR-0 簇
- 分类：① 配对存在未建映射（可尝试 au/tc 重建）② 连配对都没有
- 可判性：该 E 内是否有 mkv/mp4（au/tc 适用）vs 纯图片
"""
import json, os, sys
from collections import defaultdict
OUT='tools/out'
sys.path.insert(0,'tools')
GB,MB,GVB,VB=1<<30,1<<20,4,0x2B77FF00000

def load(fn):
    p=os.path.join(OUT,fn);return json.load(open(p,encoding='utf-8')) if os.path.exists(p) else {}

scan=load('r_scan.json'); gj=load('xor0_groups.json')
xor=[]
for g in gj['groups']:
    xor.append(tuple(sorted((int(s['disk']),int(s['phys'])) for s in g['slabs'])))
xor_set=set(xor)

# 当前绑定（合并 + rejected 清零）
groups={}
def merge(fn,secs,label):
    d=load(fn)
    for sec in secs:
        for k,r in d.get(sec,{}).items():
            cm=r.get('colmap')
            if not cm or len(cm)!=5:continue
            groups[int(k)]=dict(E=r.get('E'),cm={int(c):tuple(s) for c,s in cm.items()})
merge('group_maps_solved.json',['full','solved'],'solved')
merge('group_maps_tail.json',['solved'],'tail')
merge('group_maps_pocfix.json',['solved'],'pocfix')
merge('group_maps_chain.json',['solved'],'chain')
rc=load('group_maps_recheck.json')
merge('group_maps_recheck.json',['solved'],'recheck')
rejected=set(int(k) for k in rc.get('rejected',{}))
for gi in rejected:groups.pop(gi,None)
merge('group_maps_e11376.json',['solved'],'e11376')

full={gi:g for gi,g in groups.items() if g['E'] is not None and len(set(g['cm'].values()))==5}
bound_E={g['E'] for g in full.values()}

need_E=set()
file_by_E=defaultdict(list)
for e in scan['entries']:
    if not(e.get('deleted') and e.get('size') and e.get('lcn_runs')):continue
    for r in e['lcn_runs']:
        if r[0]<0:continue
        for c in range(r[1]):
            E=((VB+(r[0]+c)*MB)//GB)*GVB
            need_E.add(E)
    lcn=e['lcn_runs'][0][0]
    if lcn>=0:
        file_by_E[((VB+lcn*MB)//GB)*GVB].append(e)

# rejected 清零前曾被占位绑定的 E（判死组唯一候选的 E）
pre_bound_E=set()
for k,r in load('group_maps_solved.json').get('solved',{}).items():
    if r.get('E') is not None:pre_bound_E.add(r['E'])
lost_by_reject=sorted((need_E & pre_bound_E) - bound_E)
unbound=sorted(need_E-bound_E)
print(f"need_E {len(need_E)}  已绑定 {len(need_E & bound_E)}  未绑定 {len(unbound)}")
print(f"  其中 rejected 清零后失去占位绑定的 E: {len(lost_by_reject)} -> {lost_by_reject}")

# 分配器线性预测匹配 XOR-0 簇
disk_E=defaultdict(list)
for E,slabs in [(g['E'],g['cm']) for g in full.values()]:
    for dk,ph in slabs.values():disk_E[dk].append((E,ph))
for dk in disk_E:disk_E[dk].sort()

def predict(E):
    ref=next(iter(disk_E))                   # 任一盘的 (E,phys) 序列作锚
    prevE=max([x for x in disk_E[ref] if x[0]<E],default=None)
    nextE=min([x for x in disk_E[ref] if x[0]>E],default=None)
    if prevE is not None:
        d=(E-prevE[0])//4
        return {dk:ph+d for dk,lst in disk_E.items() for e,ph in lst if e==prevE[0]}
    if nextE is not None:
        d=(nextE[0]-E)//4
        return {dk:ph-d for dk,lst in disk_E.items() for e,ph in lst if e==nextE[0]}
    return None

def match_cluster(exp,tol=2):
    best=None
    for g in xor_set:
        gd=dict(g)
        if set(gd)!=set(exp):continue
        if all(abs(gd[d]-exp[d])<=tol for d in gd):
            best=g;break
    return best

paired=0;nopair=0;canverify=0;imgonly=0
paired_E=[];nopair_E=[]
for E in unbound:
    exp=predict(E)
    g=match_cluster(exp) if exp else None
    vids=[e for e in file_by_E.get(E,[]) if e['name'].lower().endswith(('.mkv','.mp4'))]
    if g:
        paired+=1;paired_E.append(E)
        if vids:canverify+=1
        else:imgonly+=1
    else:
        nopair+=1;nopair_E.append(E)
        if vids:canverify+=1
        else:imgonly+=1

print(f"\n未绑定 {len(unbound)} 个 E 中：")
print(f"  ① XOR-0 配对存在（分配器预测命中簇）: {paired}")
print(f"     其中含视频文件（au/tc 可判）: {canverify}   纯图片: {imgonly}")
print(f"  ② 连配对都没匹配到: {nopair}")
print(f"     其中含视频文件: {len(nopair_E)-0}")
print(f"\n① 配对存在未建映射的 E:")
print(' ',paired_E)
print(f"\n② 无配对的 E:")
print(' ',nopair_E)
