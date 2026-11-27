"""锚点实验：41 个已导出文件的内容与收割 JPEG 的关联。

  A. 27 张已导出 .jpg 的整体 sha256[:16] vs 收割 hash
  B. 已导出 mp4/mkv 字节流中 FFD8FF..FFD9 ≥100KB 段的 hash vs 收割 hash
  C. 收割 JPEG 的 EXIF DateTimeOriginal 抽样（用于文件名时间匹配）
"""
import hashlib
import json
import re
import struct
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
exp = json.loads((ROOT / "tools" / "out" / "export_mapped.json").read_text(encoding="utf-8"))
har = json.loads((ROOT / "tools" / "out" / "harvest.json").read_text(encoding="utf-8"))
hmap = {h["hash"]: h for h in har["results"]}
print(f"收割 JPEG {len(hmap)}")

def carve_jpegs(data: bytes, min_size=100 * 1024):
    """FFD8FF..FFD9 完整段（≥min_size）。返回 [(off, size, sha16)]。"""
    out = []
    start = 0
    while True:
        i = data.find(b"\xff\xd8\xff", start)
        if i < 0:
            break
        j = data.find(b"\xff\xd9", i + 3)
        if j < 0:
            break
        n = j + 2 - i
        if n >= min_size:
            out.append((i, n, hashlib.sha256(data[i:j + 2]).hexdigest()[:16]))
            start = j + 2
        else:
            start = i + 3
    return out

# ---- A. 导出 .jpg 整文件 hash ----
print("\n== A. 导出 .jpg 整体 hash ==")
hit_a = 0
for o in exp["outputs"]:
    p = Path(o)
    if p.suffix.lower() != ".jpg" or not p.exists():
        continue
    h = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    m = hmap.get(h)
    if m:
        hit_a += 1
        print(f"  ✓ {p.name[:40]} → 盘{m['disk']}/p{m['phys']} @off {m['off']:#x} ({m['size']}B)")
    else:
        print(f"  ✗ {p.name[:40]} ({p.stat().st_size}B)")
print(f"A 整文件命中: {hit_a}")

# ---- B. 视频内嵌 JPEG 段 ----
print("\n== B. 视频(mkv/mp4)内嵌 JPEG 段 hash ==")
hit_b = 0
total_seg = 0
for o in exp["outputs"]:
    p = Path(o)
    if p.suffix.lower() not in (".mp4", ".mkv") or not p.exists():
        continue
    data = p.read_bytes()
    segs = carve_jpegs(data)
    total_seg += len(segs)
    hits = [s for s in segs if s[2] in hmap]
    hit_b += len(hits)
    print(f"  {p.name[:45]}: 内嵌段 {len(segs)}, 命中 {len(hits)}")
    for off, n, h in hits[:3]:
        m = hmap[h]
        print(f"    ✓ 文件内偏移 {off:#x} size {n} → 盘{m['disk']}/p{m['phys']} @off {m['off']:#x}")
print(f"B 内嵌段总 {total_seg}, 命中 {hit_b}")

# ---- C. 收割 JPEG EXIF 抽样 ----
print("\n== C. 收割 JPEG EXIF 抽样 ==")
import struct

def exif_datetime(data: bytes):
    """极简 EXIF DateTimeOriginal 提取。"""
    if not data.startswith(b"\xff\xd8\xff\xe1"):
        return None
    try:
        ife = struct.unpack(">H", data[4:6])[0]
        body = data[10:10 + ife - 8]
        if body[0:6] != b"Exif\x00\x00":
            return None
        tiff = body[6:]
        bo = ">" if tiff[0:2] == b"II" else "<"
        off0 = struct.unpack(bo + "I", tiff[4:8])[0]
        # 扫 IFD0 → ExifIFD 指针
        def entries(off):
            n = struct.unpack(bo + "H", tiff[off:off + 2])[0]
            for k in range(n):
                e = off + 2 + k * 12
                tag, typ, cnt = struct.unpack(bo + "HHI", tiff[e:e + 8])
                val = tiff[e + 8:e + 12]
                yield tag, typ, cnt, val
        sub = None
        for tag, typ, cnt, val in entries(off0):
            if tag == 0x8769:
                sub = struct.unpack(bo + "I", val)[0]
        if sub is None:
            return None
        for tag, typ, cnt, val in entries(sub):
            if tag == 0x9003:  # DateTimeOriginal
                n = struct.unpack(bo + "I", val)[0]
                s = tiff[n:n + 19]
                return s.decode("ascii", "replace")
    except Exception:
        return None
    return None

import random
random.seed(1)
files = random.sample(har["results"], 120)
have = 0
for m in files:
    p = Path(m["file"])
    if not p.exists():
        continue
    head = p.read_bytes()[:256 * 1024]
    dt = exif_datetime(head)
    if dt:
        have += 1
        if have <= 8:
            print(f"  {p.name[:38]}: {dt}  (盘{m['disk']}/p{m['phys']} 行{m['off'] // 262144})")
print(f"EXIF DateTimeOriginal: {have}/120")
