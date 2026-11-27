# -*- coding: utf-8 -*-
"""reextract_e11376.py — 用修正colmap重提全部E11376 DNG到新目录，对比哈希。

只读源盘；输出 D:\Recovery_R\recovered_dng_v2\*.dng 与哈希对比报告。
"""
import json, os, sys, re, glob, hashlib
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols
CHUNK, MB, GB, SLAB, GVB = 1<<18, 1<<20, 1<<30, 1<<28, 4
VB = 0x2B77FF00000
E_TARGET = 11376
DEST = r"D:\Recovery_R\recovered_dng_v2"
_LF = open(os.path.join(OUT, "reextract_e11376.txt"), "w", encoding="utf-8", buffering=1)
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); _LF.write(s+"\n")

from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng = RecoveryEngine(error_sink=lambda r: None)
pool = eng.scan_local_pool()
pm = {d.disk_id: d.device_path for d in pool.disks}
pstart = {d.disk_id: d.partition_start for d in pool.disks}
dev, cache = {}, {}
def chunk_of(s, rin):
    k = (tuple(s), rin)
    if k in cache: return cache[k]
    dk, ph = s; off = pstart[dk]+(ph+2)*SLAB+rin*CHUNK
    if dk not in dev: dev[dk]=RawDevice(pm[dk])
    b = dev[dk].read(off, CHUNK)
    b = b if len(b)==CHUNK else b+b"\x00"*(CHUNK-len(b))
    if len(cache)>3000: cache.clear()
    cache[k]=b; return b

cm = {int(c): tuple(s) for c,s in
      json.load(open(os.path.join(OUT,"group_maps_e11376.json"),encoding="utf-8"))
      ["solved"]["1337"]["colmap"].items()}
P("修正 colmap:", cm)

def did(n):
    m=re.search(r'DJI_(\d{14}_\d{4})',n);return m.group(1) if m else None
scan=json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
targets=[e for e in scan['entries'] if e['name'].lower().endswith('.dng')
         and ((VB+e['lcn_runs'][0][0]*MB)//GB)*GVB==E_TARGET]
P("E11376 DNG总数:",len(targets))
os.makedirs(DEST,exist_ok=True)
# 旧文件索引
old={}
for f in glob.glob(r'D:\Recovery_R\recovered_freed\*.dng'):
    i=did(os.path.basename(f))
    if i:old[i]=f

report=[]
for e in targets:
    i=did(e['name'])
    parts=[]
    for r in e['lcn_runs']:
        for c in range(r[1]):
            voff=VB+(r[0]+c)*MB; rin=((voff)%GB)//MB
            for jc in range(4):
                s=cm.get(data_cols(rin)[jc])
                parts.append(chunk_of(s,rin) if s else b"\x00"*CHUNK)
    data=b"".join(parts)[:e['size']]
    out=os.path.join(DEST, e['name'])
    open(out,'wb').write(data)
    hnew=hashlib.md5(data).hexdigest()
    hold=None; same=None
    if i in old:
        hold=hashlib.md5(open(old[i],'rb').read()).hexdigest()
        same=(hnew==hold)
    ok = data[:4]==b'II*\x00'
    report.append(dict(name=e['name'],size=e['size'],md5=hnew,old=hold,same=same,head=ok))
    P(f"  {e['name'][:38]} 头{'OK' if ok else 'BAD'} md5={hnew[:10]} "
      f"{'相同' if same else ('不同<<<' if same is False else '无旧文件')}")

n_diff=sum(1 for r in report if r['same'] is False)
n_same=sum(1 for r in report if r['same'] is True)
P(f"\n== 重提 {len(report)} 个：变化 {n_diff}，相同 {n_same}，头OK {sum(1 for r in report if r['head'])} ==")
json.dump(report,open(os.path.join(OUT,"reextract_e11376.json"),"w",encoding="utf-8"),
          ensure_ascii=False,indent=1)
P("DONE")
