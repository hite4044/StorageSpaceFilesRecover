# -*- coding: utf-8 -*-
"""cluster_refine_full — 对 7 行打分仍平局的 28 个多重归属 slab，
读物理盘均匀 64 行算 XOR 自洽率，裁决竞争簇归属（只读）。

对 cluster_refine.json 的 ambiguous slab：其竞争簇 gis 得分相同。
对每个竞争簇读 5 slab × 64 均匀行，统计 XOR=0 行数/64 = 自洽率。
最高者胜；若最高 <0.5 标记 low_score 并沿用旧簇；>=0.8 确认。
"""
import json, os, sys, time
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
LF=open(os.path.join(OUT,"cluster_refine_full.log"),"w",encoding="utf-8",buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a);print(s,flush=True);LF.write(s+"\n")
import traceback
def _hook(t,v,tb):P("!! CRASH","".join(traceback.format_exception(t,v,tb)))
sys.excepthook=_hook

import numpy as np
CHUNK,SLAB=1<<18,1<<28
ROWS=64                      # 均匀采样行数
t0=time.time()
P("== cluster_refine_full 启动 ==")

from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng=RecoveryEngine(error_sink=lambda r:None);pool=eng.scan_local_pool()
pm={d.disk_id:d.device_path for d in pool.disks}
ps={d.disk_id:d.partition_start for d in pool.disks}
dev,cache={},{}
def chunk(s,rin):
    k=(tuple(s),rin)
    if k in cache:return cache[k]
    dk,ph=s;off=ps[dk]+(ph+2)*SLAB+rin*CHUNK
    if dk not in dev:dev[dk]=RawDevice(pm[dk])
    b=dev[dk].read(off,CHUNK)
    b=b if len(b)==CHUNK else b+b"\x00"*(CHUNK-len(b))
    if len(cache)>3000:cache.clear()
    cache[k]=b;return b

g0=json.load(open(os.path.join(OUT,"xor0_groups.json"),encoding="utf-8"))
groups=g0["groups"]
def fp_of(s,rin):
    """整块 uint64 XOR 指纹（v2 定义）。"""
    c=chunk(s,rin)
    a=np.frombuffer(c,dtype="<u8")
    return int(np.bitwise_xor.reduce(a))

def consistency(gi, sample_rows):
    slabs=[(s["disk"],s["phys"]) for s in groups[gi]["slabs"]]
    ok=0
    for rin in sample_rows:
        x=0
        for s in slabs:x^=fp_of(s,rin)
        if x==0:ok+=1
    return ok/len(sample_rows)

cr=json.load(open(os.path.join(OUT,"cluster_refine.json"),encoding="utf-8"))
amb=cr["ambiguous_detail"]
P(f"平局 slab {len(amb)} 个，每簇读 {ROWS} 行")
sample_rows=np.linspace(0,1023,ROWS,dtype=int).tolist()

results=[]
for idx,a in enumerate(amb):
    slab=tuple(a["slab"]);gis=a["gis"]
    # 逐竞争簇算自洽率
    scores=[]
    for gi in gis:
        r=consistency(gi,sample_rows)
        scores.append((r,gi))
    scores.sort(reverse=True)
    best_r,best_gi=scores[0]
    second_r=scores[1][0] if len(scores)>1 else 0
    if best_r>=0.8:
        verdict="确认"
    elif best_r>=0.5:
        verdict="存疑"
    else:
        verdict="低分-沿用旧簇"
    results.append(dict(slab=list(slab),gis=gis[:10],best_gi=best_gi,
                        best=round(best_r,3),second=round(second_r,3),
                        verdict=verdict,n_cands=len(gis)))
    P(f"  [{idx+1}/{len(amb)}] slab{slab}: 胜gi{best_gi} 自洽{best_r:.3f} "
      f"(次{second_r:.3f}) {verdict} 候选{len(gis)}")
    if (idx+1)%5==0:P(f"    进度 {idx+1}/{len(amb)} {time.time()-t0:.0f}s")

json.dump(dict(rows=sample_rows,results=results),
          open(os.path.join(OUT,"cluster_refine_full.json"),"w",encoding="utf-8"),
          ensure_ascii=False,indent=1)
P(f"\n== 完成 用时{time.time()-t0:.0f}s ==")
P(f"确认 {sum(1 for r in results if r['verdict']=='确认')} "
  f"存疑 {sum(1 for r in results if r['verdict']=='存疑')} "
  f"低分 {sum(1 for r in results if r['verdict'].startswith('低分'))}")
P("[+] tools/out/cluster_refine_full.json")
