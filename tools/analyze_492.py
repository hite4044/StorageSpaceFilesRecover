# -*- coding: utf-8 -*-
"""analyze_492.py — 文件492 绑定质量 + 实际字节 corruption 定位（只读）。"""
import json, os, sys, re
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
GB, MB = 1 << 30, 1 << 20
GVB = 4
VOL_BASE = 0x2B77FF00000

# gi=1836 的绑定来源与分数
for fn in ["group_maps_solved.json", "group_maps.json"]:
    d = json.load(open(os.path.join(OUT, fn), encoding="utf-8"))
    for sec in ["full", "solved", "partial", "group_col", "group_E"]:
        if sec in d and "1836" in d[sec]:
            print(fn, sec, "1836 =>", json.dumps(d[sec]["1836"], ensure_ascii=False)[:300])

# 155 子集：只算视频文件
scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))
vid_E, all_E = set(), set()
for e in scan["entries"]:
    n = e.get("name", "")
    runs = e.get("lcn_runs") or []
    if not runs: continue
    Es = set()
    for lcn, cnt in runs:
        v0 = VOL_BASE + lcn * MB
        v1 = v0 + cnt * MB - 1
        Es |= set(range((v0 // GB) * GVB, (v1 // GB) * GVB + 1))
    all_E |= Es
    if n.lower().endswith((".mkv", ".mp4")):
        vid_E |= Es
print("\n视频文件使用 E:", len(vid_E), "/ 全部 E:", len(all_E))

# 绑定的 E 中有多少属于视频
bind_E = {}
for fn, key in [("group_maps_solved.json","full"),("group_maps_solved.json","solved"),
                ("group_maps_chain.json","solved"),("group_maps_tail.json","solved"),
                ("group_maps_pocfix.json","solved")]:
    d = json.load(open(os.path.join(OUT, fn), encoding="utf-8"))
    for k, rec in d.get(key, {}).items():
        if rec.get("E") is not None:
            bind_E.setdefault(rec["E"], (int(k), rec.get("score"), rec.get("src", fn)))
print("绑定 E 命中视频:", len(set(bind_E) & vid_E), "/", len(vid_E))
print("绑定 E 命中非视频:", len(set(bind_E) - vid_E))

# 文件 492 的实际输出字节：找 0 块 / 非零密度
p = r"D:\Recovery_R\recovered_freed\492_电脑视频_日常 2026.2.13_实况 2026-01-24 19-45-30.mkv"
import numpy as np
sz = os.path.getsize(p)
print("\n文件实际大小:", sz, "= %.1f MB" % (sz/MB))
with open(p, "rb") as f:
    head = f.read(4 * MB)
w = np.frombuffer(head, dtype="<u8")
block = 256 * 1024 // 8
for i in range(0, len(w), block):
    seg = w[i:i+block]
    nz = np.count_nonzero(seg) / seg.size * 100
    off = i * 8
    flag = "  <<< 零块/低熵" if nz < 10 else ""
    print(f"  偏移 {off:>9} (0x{off:07x}) 非零率 {nz:5.1f}%{flag}")

# EBML 元素头在 0x439b4 附近的字节
with open(p, "rb") as f:
    f.seek(0x43900)
    b = f.read(0x200)
print("\n0x439b4 附近字节(hex):", b[0xb4-16:0xb4+16].hex(" "))
