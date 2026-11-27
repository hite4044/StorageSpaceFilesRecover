# -*- coding: utf-8 -*-
"""compare_reextract.py — 流式对比 recovered_all_v2 与原目录的哈希（内存安全）。"""
import os, glob, hashlib, json, sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
OLD = r"D:\Recovery_R\recovered_freed"
NEW = r"D:\Recovery_R\recovered_all_v2"
LF = open("tools/out/compare_reextract.txt", "w", encoding="utf-8", buffering=1)
def P(*a):
    s=" ".join(str(x) for x in a); print(s, flush=True); LF.write(s+"\n")

def md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(4<<20), b""):
            h.update(chunk)
    return h.hexdigest()

old = {os.path.basename(f): f for f in glob.glob(os.path.join(OLD, "*")) if os.path.isfile(f)}
new = {os.path.basename(f): f for f in glob.glob(os.path.join(NEW, "*")) if os.path.isfile(f)}
P("原目录",len(old),"v2",len(new))
both = set(old) & set(new)
P("可比对",len(both))
diff=[]; same=0
for i,n in enumerate(sorted(both)):
    try:
        a=md5(old[n]); b=md5(new[n])
        if a==b: same+=1
        else: diff.append((n,a,b,os.path.getsize(old[n])))
    except Exception as ex:
        P("  ERR",n[:40],str(ex)[:50])
    if (i+1)%100==0:P(f"  [{i+1}/{len(both)}] same={same} diff={len(diff)}")
P(f"\n== 对比完成: 相同 {same}, 不同 {len(diff)} ==")
for n,a,b,sz in diff:
    P(f"  差异 {n[:55]} size={sz//(1<<20)}MB old={a[:10]} new={b[:10]}")
json.dump([dict(name=n,old=a,new=b,size=sz) for n,a,b,sz in diff],
          open("tools/out/compare_reextract.json","w",encoding="utf-8"),
          ensure_ascii=False,indent=1)
P("DONE")
