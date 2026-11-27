# -*- coding: utf-8 -*-
"""diag_492_perm2.py — 用已导出文件前1MB的4个256KB块做排列检验（纯文件，无需管理员）。"""
import os, sys, itertools
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from stream_bind import mkv_chain
p = r"D:\Recovery_R\recovered_freed\492_电脑视频_日常 2026.2.13_实况 2026-01-24 19-45-30.mkv"
with open(p, "rb") as f:
    head = f.read(1 << 20)
C = 1 << 18
chunks = [head[i*C:(i+1)*C] for i in range(4)]
print("导出文件首16字节:", head[:16].hex(" "))
print("各256KB块首16字节:")
for i,c in enumerate(chunks):
    print(f"  blk{i}: {c[:16].hex(' ')}")
print("\n当前顺序 (0,1,2,3) mkv_chain:", mkv_chain(head, 0)[:2])
res = []
for perm in itertools.permutations(range(4)):
    buf = b"".join(chunks[i] for i in perm)
    if not buf.startswith(b"\x1a\x45\xdf\xa3"):
        continue
    steps, end, cl, nb = mkv_chain(buf, 0)
    res.append((steps, end, perm))
res.sort(key=lambda t: -t[0])
print("以EBML头起始的排列:")
for steps, end, perm in res:
    print(f"  perm={perm} steps={steps} end={end}")
