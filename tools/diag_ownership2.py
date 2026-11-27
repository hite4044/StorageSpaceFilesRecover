# -*- coding: utf-8 -*-
"""diag_ownership2 — 追踪 gi35 被贴 E11140/E11548 的来龙去脉：
哪些删除文件的 LCN 序列跨越 gi35 对应的虚拟 E？chain 为何贴两标签？"""
import sys;sys.path.insert(0,'tools')
import json,os
OUT='tools/out';GB,MB,GVB,VB=1<<30,1<<20,4,0x2B77FF00000
g0=json.load(open(OUT+'/xor0_groups.json',encoding='utf-8'))
# chain 输出（当前 merged）和旧版
cur=json.load(open(os.path.join(OUT,'group_maps_chain.json'),encoding='utf-8'))['solved']
old=json.load(open(os.path.join(OUT,'group_maps_chain.pre_expand.bak.json'),encoding='utf-8'))['solved']
scan=json.load(open(os.path.join(OUT,'r_scan.json'),encoding='utf-8'))
def file_Es(e):
    s=[]
    for r in e.get('lcn_runs',[]):
        if r[0]<0:continue
        for c in range(r[1]):
            E=((VB+(r[0]+c)*MB)//GB)*GVB
            if not s or s[-1]!=E:s.append(E)
    return s
# gi35 colmap 对应的两个 E
for E,label in [(11140,'OLD gi35'),(11548,'NEW gi35')]:
    print('\n=== %s = E%d ==='%(label,E))
    fs=[e for e in scan['entries'] if e.get('deleted') and e.get('lcn_runs') and all(r[0]>=0 for r in e['lcn_runs'])]
    for e in fs:
        seq=file_Es(e)
        if E in seq:
            i=seq.index(E)
            prev=seq[i-1] if i>0 else None
            nxt=seq[i+1] if i+1<len(seq) else None
            print('  %-40s seq=[...%s | E%d | %s...] size=%dMB'%(
                e['name'][:40],prev,E,nxt,e['size']>>20))
