# -*- coding: utf-8 -*-
"""reextract_two.py — 针对性重提被截断的 502/503 两个 mkv（完整大小）。"""
import json, os, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT=os.path.join(ROOT,"tools","out")
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,"tools"))
from solve_bind import data_cols
CHUNK,MB,GB,SLAB,GVB=1<<18,1<<20,1<<30,1<<28,4
VB=0x2B77FF00000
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

# 完整绑定（合并所有源，后者覆盖）
def load(fn):
    p=os.path.join(OUT,fn);return json.load(open(p,encoding='utf-8')) if os.path.exists(p) else {}
groups={}
for fn,secs in [('group_maps_solved.json',['full','solved']),('group_maps_tail.json',['solved']),
                ('group_maps_pocfix.json',['solved']),('group_maps_chain.json',['solved']),
                ('group_maps_recheck.json',['solved']),('group_maps_e11376.json',['solved'])]:
    d=load(fn)
    for sec in secs:
        for k,r in d.get(sec,{}).items():
            cm=r.get('colmap')
            if cm:groups[int(k)]=(r.get('E'),{int(c):tuple(s) for c,s in cm.items()})
# 复现 extract_session 信任度排序（后者覆盖同名gi，recheck<=2，chain92/tail90/pfx85/full99/solved=score）
def load2(fn):
    p=os.path.join(OUT,fn);return json.load(open(p,encoding='utf-8')) if os.path.exists(p) else {}
sb=load2('group_maps_solved.json');tb=load2('group_maps_tail.json');pf=load2('group_maps_pocfix.json')
cb=load2('group_maps_chain.json');rc=load2('group_maps_recheck.json');e76=load2('group_maps_e11376.json')
trust={}
for k,r in list(sb.get('full',{}).items())+list(sb.get('solved',{}).items()):
    trust[int(k)]=99 if k in sb.get('full',{}) else r.get('score',0)
for k in tb.get('solved',{}):trust[int(k)]=90
for k in pf.get('solved',{}):trust[int(k)]=85
for k in cb.get('solved',{}):trust[int(k)]=92
for k in rc.get('solved',{}):
    b=trust.get(int(k),0);trust[int(k)]=max(b,2) if b<2 else b
e2g={}
for gi in sorted(groups,key=lambda g:-trust.get(g,0)):
    E,cm=groups[gi]
    if E is not None:e2g.setdefault(E,gi)
scan=json.load(open(OUT+'/r_scan.json',encoding='utf-8'))
OLD=r'D:\Recovery_R\recovered_freed'
for key in ['2026-02-10 19-29-42','2026-02-10 20-31-05']:  # 502,503
    e=next(x for x in scan['entries'] if key in x['name'])
    f=os.path.join(OLD,[x for x in os.listdir(OLD) if key in x][0])
    print(e['name'][:50],'size',e['size'])
    parts=[]
    for r in e['lcn_runs']:
        for c in range(r[1]):
            voff=VB+(r[0]+c)*MB;g=(voff//GB)*GVB;gi=e2g.get(g)
            rin=(voff%GB)//MB
            cm=groups[gi][1] if gi in groups else {}
            for jc in range(4):
                s=cm.get(data_cols(rin)[jc])
                parts.append(chunk_of(s,rin) if s else b'\x00'*CHUNK)
    data=b''.join(parts)[:e['size']]
    open(f,'wb').write(data)
    import hashlib
    print('  写入',os.path.getsize(f),'md5',hashlib.md5(data).hexdigest()[:12],'(期望',e['size'],')')
print('DONE')
