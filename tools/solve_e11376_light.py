# -*- coding: utf-8 -*-
"""solve_e11376_light.py — 轻量求解 E11376 colmap（无全排列，缓存有上限）。

原理：每个 DNG 头块的魔数 slab 唯一确定它所在列 data_cols(rin_h)[0]。
16 个文件的头锚直接给出 colmap 各列的 slab（多数表决），不读多余块。
"""
import json, os, sys, glob
from collections import defaultdict, Counter
import numpy as np
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols
CHUNK, MB, GB, SLAB, GVB = 1<<18, 1<<20, 1<<30, 1<<28, 4
VB = 0x2B77FF00000
E_TARGET = 11376
_LF = open(os.path.join(OUT, "solve_e11376.txt"), "w", encoding="utf-8", buffering=1)
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); _LF.write(s+"\n")

# magic index（仅取 DNG 标记列，内存可控）
col_votes = defaultdict(Counter)
scan = json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
files = [e for e in scan['entries'] if e['name'].lower().endswith('.dng')
         and ((VB+e['lcn_runs'][0][0]*MB)//GB)*GVB == E_TARGET]
P("E11376 DNG文件:",len(files))
rin_of = {}
for e in files:
    rin_of[e['name']] = ((VB+e['lcn_runs'][0][0]*MB)%GB)//MB

# 逐盘 npz，只查这些 rin 行
target_rins = set(rin_of.values())
for f in glob.glob(os.path.join(OUT,"content_index","disk_*.npz")):
    d=np.load(f);dk=int(os.path.basename(f).split('_')[1].split('.')[0])
    mag_all,slabs=d['mag'],d['slabs']
    for si,ph in enumerate(slabs):
        mag=mag_all[si]
        for rin in target_rins:
            if rin<len(mag) and (int(mag[rin])&0x4)==0x4:
                col_votes[rin][(dk,int(ph))]+=1

# 每个 rin → 头列 → slab
cm_votes = defaultdict(Counter)
for name,rin in rin_of.items():
    col = data_cols(rin)[0]
    for s,n in col_votes[rin].items():
        cm_votes[col][s]+=n

P("=== 各列投票 ===")
cm = {}
for c in range(5):
    votes = cm_votes.get(c, {})
    if votes:
        s,n = votes.most_common(1)[0]
        cm[c] = s
        P(f"  col{c}: {s} (票{n}, 全部{dict(votes)})")
    else:
        P(f"  col{c}: 无锚")
P("拼出 colmap:",cm)

# 验证：物理盘只读少量块，缓存上限
if len(cm)==5:
    from ssrecover.engine import RecoveryEngine
    from ssrecover.rawdisk import RawDevice
    eng=RecoveryEngine(error_sink=lambda r:None);pool=eng.scan_local_pool()
    pm={d.disk_id:d.device_path for d in pool.disks}
    pstart={d.disk_id:d.partition_start for d in pool.disks}
    dev,cache={},{}
    def chunk_of(s,rin):
        k=(tuple(s),rin)
        if k in cache:return cache[k]
        dk,ph=s;off=pstart[dk]+(ph+2)*SLAB+rin*CHUNK
        if dk not in dev:dev[dk]=RawDevice(pm[dk])
        b=dev[dk].read(off,CHUNK);b=b if len(b)==CHUNK else b+b"\x00"*(CHUNK-len(b))
        if len(cache)>2000:cache.clear()
        cache[k]=b;return b
    ok=0
    for e in files[:6]:
        lcn=e['lcn_runs'][0][0]
        # 组头行（文件第一簇所在行）
        rin=((VB+lcn*MB)%GB)//MB
        hc=chunk_of(cm[data_cols(rin)[0]],rin)
        good = hc[:4]==b"II*\x00"
        ok+=int(good)
        P(f"  {e['name'][:36]} 头魔数={'OK' if good else 'FAIL'} {hc[:8].hex(' ')}")
    P(f"头验证 {ok}/6")
    if ok>=4:
        json.dump({"solved":{"1337":dict(colmap={str(c):list(s) for c,s in cm.items()},
                  score=88,E=E_TARGET,src="e11376-solve")}},
                  open(os.path.join(OUT,"group_maps_e11376.json"),"w",encoding="utf-8"),
                  ensure_ascii=False,indent=1)
        P("[+] group_maps_e11376.json")
P("DONE")
