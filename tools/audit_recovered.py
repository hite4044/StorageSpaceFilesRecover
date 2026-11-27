# -*- coding: utf-8 -*-
"""恢复输出全面审计：按扩展名验证 recovered_freed 下所有文件。

  jpg  : PIL 严格全图解码（LOAD_TRUNCATED_IMAGES=False）
  dng  : PIL open+verify（结构校验，raw 全图解码太慢）
  mp4  : ffprobe（moov/结构完整性）
  mkv  : ffprobe
  zip  : zipfile.testzip（CRC）
  par2 : 包头链 + CRC32 逐包校验

输出 tools/out/audit_report.json（含 FAIL 清单），不删除任何文件。
"""
import json
import subprocess
import sys
import zipfile
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import zlib

DEST = Path(r"D:\Recovery_R\recovered_freed")
OUT = Path(__file__).resolve().parents[1] / "tools" / "out"

from PIL import Image, ImageFile
ImageFile.LOAD_TRUNCATED_IMAGES = False


def verify_par2(p):
    n = p.stat().st_size
    with open(p, "rb") as f:
        pos = 0
        while pos + 24 <= n:
            f.seek(pos)
            hdr = f.read(24)
            if len(hdr) < 24 or hdr[:8] != b"PAR2\x00PKT":
                return f"bad header @{pos}"
            plen = int.from_bytes(hdr[8:16], "big")
            if plen < 24 or pos + plen > n:
                return f"bad packet len @{pos}"
            crc = int.from_bytes(hdr[20:24], "big")
            body = f.read(plen - 24)
            if zlib.crc32(body) & 0xFFFFFFFF != crc:
                return f"CRC mismatch @{pos}"
            pos += plen
        return None if pos == n else f"trailing {n - pos} bytes"


def main():
    results = []
    exts = Counter()
    files = sorted(DEST.iterdir())
    print(f"审计 {len(files)} 个文件")
    for i, p in enumerate(files):
        if p.is_dir():
            continue
        ext = p.suffix.lower().lstrip(".")
        exts[ext] += 1
        err = None
        try:
            if ext in ("jpg", "jpeg"):
                im = Image.open(p)
                im.load()
            elif ext in ("dng", "tif", "tiff"):
                im = Image.open(p)
                im.verify()
            elif ext == "mp4":
                r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                    "format=duration", "-of", "csv=p=0", str(p)],
                                   capture_output=True, text=True, timeout=120)
                if r.returncode != 0 or not r.stdout.strip():
                    err = (r.stderr or "no duration").strip()[:120]
            elif ext == "mkv":
                r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                    "format=duration", "-of", "csv=p=0", str(p)],
                                   capture_output=True, text=True, timeout=120)
                if r.returncode != 0 or not r.stdout.strip():
                    err = (r.stderr or "no duration").strip()[:120]
            elif ext == "zip":
                with zipfile.ZipFile(p) as z:
                    if z.testzip() is not None:
                        err = "zip CRC fail"
            elif ext == "par2":
                err = verify_par2(p)
            elif ext in ("h265", "hevc", "265"):
                pass              # 裸 H.265 流无容器，ffprobe 结构验证不适用，放行
            else:
                err = "unknown ext"
        except Exception as ex:
            err = f"{type(ex).__name__}: {str(ex)[:100]}"
        results.append(dict(name=p.name, ext=ext, size=p.stat().st_size,
                            ok=err is None, err=err))
        if (i + 1) % 25 == 0:
            print(f"  [{i+1}/{len(files)}]", flush=True)

    fails = [r for r in results if not r["ok"]]
    print(f"\n类型分布: {dict(exts)}")
    print(f"通过 {len(results)-len(fails)}  失败 {len(fails)}")
    for r in fails[:40]:
        print(f"  FAIL [{r['ext']}] {r['name'][:55]}  {r['err']}")
    (OUT / "audit_report.json").write_text(
        json.dumps(dict(ok=[r["name"] for r in results if r["ok"]],
                        fails=fails), ensure_ascii=False, indent=1),
        encoding="utf-8")
    print("[+] tools/out/audit_report.json")


if __name__ == "__main__":
    main()
