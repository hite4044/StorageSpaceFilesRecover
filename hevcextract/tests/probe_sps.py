"""采集目录内所有完好 MP4 的 hvcC 参数集，按 SPS MD5 去重分组。

用法：python hevcextract/tests/probe_sps.py <目录> [输出JSON]
"""
from __future__ import annotations

import base64
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.hevc import parse_sps                      # noqa: E402
from core.params import find_hvcC, parse_hvcC        # noqa: E402


def main():
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    folder = Path(sys.argv[1])
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else None

    files = sorted(folder.glob("*.mp4"))
    print(f"扫描 {len(files)} 个 MP4…", flush=True)
    groups = {}          # sps_md5 → {...}
    no_hvcC = 0
    for i, p in enumerate(files):
        payload = find_hvcC(p)
        if not payload:
            no_hvcC += 1
            continue
        nals = parse_hvcC(payload)
        if not nals or 33 not in nals:
            no_hvcC += 1
            continue
        sps_bytes = nals[33][0]
        md5 = hashlib.md5(sps_bytes).hexdigest()[:12]
        info = parse_sps(sps_bytes) or {}
        g = groups.setdefault(md5, {
            "sps_md5": md5,
            "width": info.get("width"), "height": info.get("height"),
            "bit_depth": info.get("bit_depth_luma"),
            "log2_poc": info.get("log2_max_poc_lsb"),
            "vps_md5": hashlib.md5(nals.get(32, [b""])[0]).hexdigest()[:12],
            "pps_md5": hashlib.md5(nals.get(34, [b""])[0]).hexdigest()[:12],
            "nals_b64": {str(t): [base64.b64encode(n).decode("ascii")
                                 for n in seq] for t, seq in nals.items()},
            "files": [],
        })
        g["files"].append(p.name)
        if (i + 1) % 50 == 0:
            print(f"  已扫 {i + 1}/{len(files)}…", flush=True)

    print(f"\n无 hvcC: {no_hvcC}；参数集分组: {len(groups)}\n", flush=True)
    for md5, g in sorted(groups.items(), key=lambda kv: -len(kv[1]["files"])):
        print(f"[{md5}] {g['width']}x{g['height']} bitdepth={g['bit_depth']} "
              f"log2poc={g['log2_poc']}  VPS={g['vps_md5']} PPS={g['pps_md5']} "
              f"文件数={len(g['files'])}")
        print(f"   例: {', '.join(g['files'][:3])}")

    if out:
        out.write_text(json.dumps(groups, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        print(f"\n已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
