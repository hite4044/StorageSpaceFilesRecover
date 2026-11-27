# -*- coding: utf-8 -*-
"""compare_data_volume — 对比两种口径的数据量：
A) 按"已配对E数/文件所占E数"比例理论估算；
B) 按 extract_session.json 的实际 cov（写出字节占比）计算实际提取量。
并分析差异原因。"""
import sys;sys.path.insert(0,'tools')
import json,os
OUT='tools/out';GB,MB,GVB,VB=1<<30,1<<20,4,0x2B77FF00000

# 合并所有绑定源 → bound_E（与 final_status 同口径，含 type4）
groups={}
def merge(fn,secs):
    p=os.path.join(OUT,fn)
    if not os.path.exists(p):return
    d=json.load(open(p,encoding='utf-8'))
    for sec in secs:
        for k,r in d.get(sec,{}).items():
            cm=r.get('colmap')
            if cm and len(cm)==5 and r.get('E') is not None:
                groups[int(k)]=r['E']
for fn in ['group_maps_solved.json','group_maps_tail.json','group_maps_pocfix.json',
           'group_maps_chain.json','group_maps_recheck.json','group_maps_e11376.json',
           'group_maps_rebuild.json','group_maps_rebuild_b.json','group_maps_stream.json',
           'group_maps_type4.json']:
    merge(fn,['full','solved'])
bound_E=set(groups.values())

scan=json.load(open(OUT+'/r_scan.json',encoding='utf-8'))
deleted=[e for e in scan['entries'] if e.get('deleted') and e.get('size') and e.get('lcn_runs')]

def file_Es(e):
    s=set()
    for r in e.get('lcn_runs',[]):
        if r[0]<0:continue
        for c in range(r[1]):s.add(((VB+(r[0]+c)*MB)//GB)*GVB)
    return s

# 口径A：按 E 配对比例（按簇数加权更准确）
totalA=0
for e in deleted:
    cc={}
    for r in e['lcn_runs']:
        if r[0]<0:continue
        for c in range(r[1]):
            E=((VB+(r[0]+c)*MB)//GB)*GVB
            cc[E]=cc.get(E,0)+1
    tot=sum(cc.values())
    matched=sum(n for E,n in cc.items() if E in bound_E)
    totalA += e['size']*matched/tot if tot else 0

# 口径A2：按 E 个数比例（简单口径）
totalA2=0
for e in deleted:
    Es=file_Es(e)
    if not Es:continue
    frac=len(Es&bound_E)/len(Es)
    totalA2+=e['size']*frac

# 口径B：实际 cov（从 session）
ses=json.load(open(OUT+'/extract_session.json',encoding='utf-8'))['done']
ref2size={}
for e in deleted:ref2size[str(e.get('mft_ref',e.get('ref')))]=e['size']
totalB=0; filesB=0
for k,v in ses.items():
    cov=v.get('cov',0)
    sz=v.get('size',0)
    totalB += sz*cov/100
    if cov>0:filesB+=1

print(f'=== 数据量对比（GB / GiB）===')
print(f'A) E配对比例理论(按簇加权): {totalA/1e9:.2f} GB ({totalA/GB:.2f} GiB)')
print(f'A2) E配对比例理论(按E个数): {totalA2/1e9:.2f} GB ({totalA2/GB:.2f} GiB)')
print(f'B) 实际提取(cov加权, {filesB}文件): {totalB/1e9:.2f} GB ({totalB/GB:.2f} GiB)')
print(f'差值 A-B: {(totalA-totalB)/1e9:.2f} GB ; B/A: {totalB/totalA*100:.1f}%')
print(f'差值 A2-B: {(totalA2-totalB)/1e9:.2f} GB')

# 全量总大小
allS=sum(e['size'] for e in deleted)
print(f'全部已删除文件总大小: {allS/1e9:.2f} GB ({allS/GB:.2f} GiB)')

# 找差异最大的文件（理论高但实际低）
print(f'\n=== 理论(E配对)高但实际cov低的文件 top15 ===')
gaps=[]
by_name={e['name']:e for e in deleted}
for k,v in ses.items():
    nm=v.get('name','');cov=v.get('cov',0);sz=v.get('size',0)
    e=by_name.get(nm)
    if not e:continue
    cc={}
    for r in e['lcn_runs']:
        if r[0]<0:continue
        for c in range(r[1]):
            E=((VB+(r[0]+c)*MB)//GB)*GVB;cc[E]=cc.get(E,0)+1
    tot=sum(cc.values());matched=sum(n for E,n in cc.items() if E in bound_E)
    theory=100*matched/tot if tot else 0
    gaps.append((theory-cov,nm[:44],round(theory,1),round(cov,1),sz>>20,[(E,'✓' if E in bound_E else '✗') for E in cc]))
for g in sorted(gaps,reverse=True)[:15]:
    print(f'  差{g[0]:5.1f}% 理论{g[2]:5.1f}% 实际{g[3]:5.1f}% {g[4]:5}MB {g[1]}')
    print(f'     E: {g[5]}')

# 实际高于理论的（XOR重建贡献）
print(f'\n=== 实际cov高于理论(E配对)的文件（XOR重建/跨组补列）===')
hi=[g for g in gaps if g[0]<-5]
print(f'数量 {len(hi)}')
for g in sorted(hi,key=lambda x:x[0])[:10]:
    print(f'  理论{g[2]:.1f}% 实际{g[3]:.1f}% {g[4]}MB {g[1]}')
