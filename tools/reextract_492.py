# -*- coding: utf-8 -*-
"""reextract_fix3.py — 用 au 判据修正后的 colmap 重提 3 个 A✗ 文件并验证。"""
import json, os, sys, hashlib
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
from stream_bind import hevc_au_scan_blind, au_score, find_mdat_start
CHUNK,MB,GB,SLAB,GVB=1<<18,1<<20,1<<30,1<<28,4
VB=0x2B77FF00000
_LF=open(os.path.join(OUT,"reextract_fix3.txt"),"w",encoding="utf-8",buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a);print(s,flush=True);_LF.write(s+"\n")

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
    if len(cache)>3000:cache.clear()
    cache[k]=b;return b

def load(fn):
    p=os.path.join(OUT,fn);return json.load(open(p,encoding='utf-8')) if os.path.exists(p) else {}
# 合并绑定（含新 recheck 的 3 修正）+ 信任度排序（同 extract_session）
groups={}
def merge(fn,secs,label):
    d=load(fn)
    for sec in secs:
        for k,r in d.get(sec,{}).items():
            cm=r.get('colmap')
            if not cm:continue
            groups[int(k)]=dict(E=r.get('E'),cm={int(c):tuple(s) for c,s in cm.items()},src=label)
merge('group_maps_solved.json',['full','solved'],'solved')
merge('group_maps_tail.json',['solved'],'tail')
merge('group_maps_pocfix.json',['solved'],'pocfix')
merge('group_maps_chain.json',['solved'],'chain')
merge('group_maps_recheck.json',['solved'],'recheck')
merge('group_maps_e11376.json',['solved'],'e11376')
merge('group_maps_rebuild.json',['solved'],'rebuild')
trust={}
sb=load('group_maps_solved.json')
for k,r in list(sb.get('full',{}).items())+list(sb.get('solved',{}).items()):
    trust[int(k)]=99 if k in sb.get('full',{}) else r.get('score',0)
for k in load('group_maps_tail.json').get('solved',{}):trust[int(k)]=90
for k in load('group_maps_pocfix.json').get('solved',{}):trust[int(k)]=85
for k in load('group_maps_chain.json').get('solved',{}):trust[int(k)]=92
rc=load('group_maps_recheck.json')
for k in rc.get('solved',{}):
    b=trust.get(int(k),0);trust[int(k)]=max(b,2) if b<2 else b
# rebuild 组（key=E）最高信任，覆盖同 E 的其它 colmap
for k in load('group_maps_rebuild.json').get('solved',{}):
    trust[int(k)]=97
e2g={}
for gi in sorted(groups,key=lambda g:-trust.get(g,0)):
    E=groups[gi]['E']
    if E is not None and E not in e2g:e2g[E]=gi

scan=json.load(open(os.path.join(OUT,"r_scan.json"),encoding="utf-8"))
OLD=r'D:\Recovery_R\recovered_freed'
KEYS=['2026-01-24 19-45-30']
for key in KEYS:
    e=next(x for x in scan['entries'] if key in x['name'])
    gf=[x for x in os.listdir(OLD) if key in x]
    f=os.path.join(OLD,gf[0]) if gf else os.path.join(OLD,e['name'])
    P(key,'期望',e['size'])
    parts=[]
    for r in e['lcn_runs']:
        for c in range(r[1]):
            voff=VB+(r[0]+c)*MB;g=(voff//GB)*GVB;gi=e2g.get(g)
            rin=(voff%GB)//MB
            cm=groups[gi]['cm'] if gi is not None else {}
            for jc in range(4):
                s=cm.get(data_cols(rin)[jc])
                parts.append(chunk_of(s,rin) if s else b'\x00'*CHUNK)
    data=b''.join(parts)[:e['size']]
    open(f,'wb').write(data)
    # au 验证
    aus,_=hevc_au_scan_blind(data[:64<<20])
    s_au,mode=au_score(aus)
    P('  写入',os.path.getsize(f),'md5',hashlib.md5(data).hexdigest()[:10])
    P('  au样本',len(aus),'score=%.3f'%s_au,'mode=',mode,'au前10:',aus[:10])
P('DONE')
