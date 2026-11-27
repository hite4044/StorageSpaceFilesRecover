import json, os, glob, hashlib, sys
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0,ROOT);sys.path.insert(0,os.path.join(ROOT,'tools'))
from solve_bind import data_cols
from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
CHUNK,SLAB=1<<18,1<<28
OUT=os.path.join(ROOT,'tools','out')
rb=json.load(open(os.path.join(OUT,'group_maps_rebuild.json'),encoding='utf-8'))
cm={int(c):tuple(s) for c,s in rb['solved']['11128']['colmap'].items()}
f=glob.glob(r'D:\Recovery_R\recovered_freed\*2026-01-24 19-45-30*')[0]
data=open(f,'rb').read(4*CHUNK)
eng=RecoveryEngine(error_sink=lambda r:None);pool=eng.scan_local_pool()
pm={d.disk_id:d.device_path for d in pool.disks};ps={d.disk_id:d.partition_start for d in pool.disks}
dev={}
def chunk(s,rin):
    dk,ph=s;off=ps[dk]+(ph+2)*SLAB+rin*CHUNK
    if dk not in dev:dev[dk]=RawDevice(pm[dk])
    b=dev[dk].read(off,CHUNK)
    return b if len(b)==CHUNK else b+b'\x00'*(CHUNK-len(b))
LF=open(os.path.join(OUT,'diag_chunk_match.log'),'w',encoding='utf-8')
def P(*a):
    s=' '.join(str(x) for x in a);print(s,flush=True);LF.write(s+'\n')
rin=223
cols=data_cols(rin)
P('rin',rin,'data_cols',cols,'colmap',cm)
for jc,c in enumerate(cols):
    s=cm[c]
    phys=chunk(s,rin)
    exp=data[jc*CHUNK:(jc+1)*CHUNK]
    h1=hashlib.md5(phys).hexdigest()[:10];h2=hashlib.md5(exp).hexdigest()[:10]
    P(f'  chunk{jc} col{c} slab{s}: 物理{h1} 导出{h2} {"MATCH" if h1==h2 else "DIFF"}')
P('DONE')
