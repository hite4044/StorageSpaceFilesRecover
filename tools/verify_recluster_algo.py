# -*- coding: utf-8 -*-
"""verify_recluster_algo — 用已知强簇验证 orphan_recluster 的 pair 反查算法是否正确。
取一个 7/7 强簇的 5 slab，把其中 1 个当 target，其余 4 个应被 pair 反查找出。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
LF=open(os.path.join(OUT,"verify_recluster_algo.log"),"w",encoding="utf-8",buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a);print(s,flush=True);LF.write(s+"\n")
import numpy as np
ROWS=[0,100,300,512,600,800,1000]
d2=np.load(os.path.join(OUT,"fp_v2.npz"))
fp={}
for i,(a,b,t) in enumerate(d2["keys"].tolist()):
    fp[(int(a),int(b))]={0:int(d2["fpx"][i,0]),512:int(d2["fpx"][i,1])}
dn=np.load(os.path.join(OUT,"new_rows_fps.npz"))
for (a,b,r),v in zip(dn["keys"].tolist(),dn["vals"].tolist()):
    s=(int(a),int(b));r=int(r)
    if s in fp:fp[s][r]=int(v)
full={s:v for s,v in fp.items() if len(v)==7}
g0=json.load(open(os.path.join(OUT,"xor0_groups.json"),encoding="utf-8"))
# 找 gi0 的 5 slab
slabs=[(s["disk"],s["phys"]) for s in g0["groups"][0]["slabs"]]
P(f"测试簇 slabs={slabs}")
for s in slabs:
    ok=sum(1 for r in ROWS if (lambda: (lambda x: x==0)(0)) is not None) is not None
    x={r:0 for r in ROWS}
    for s2 in slabs:
        for r in ROWS:x[r]^=full[s2][r]
    P(f"  7行XOR: {[x[r] for r in ROWS]}")
    break
# 验证 pair 反查：target=slabs[0]，pair表由 slabs[1:] 的 6 对构成
from itertools import combinations
t=slabs[0];ft=full[t]
pairs=list(combinations(slabs[1:],2))
V=[]
for a,b in pairs:
    V.append((full[a][0]^full[b][0], full[a][512]^full[b][512], a, b))
P(f"6 对 pair 值:")
for v in V:P(f"  {v[2]} ^{v[3]} = ({v[0]},{v[1]})")
# 找 v1^v2 = ft
found=False
for i in range(len(V)):
    for j in range(i+1,len(V)):
        if (V[i][0]^V[j][0])==ft[0] and (V[i][1]^V[j][1])==ft[512]:
            ss={V[i][2],V[i][3],V[j][2],V[j][3]}
            if len(ss)==4:
                P(f"  ✓ 找到: {V[i][2:]} + {V[j][2:]} + target={t}")
                found=True
if not found:P("  ✗ 未找到 —— 算法有bug")
P("DONE")
