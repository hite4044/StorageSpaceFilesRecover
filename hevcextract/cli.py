"""hevcextract 命令行入口。

用法（在项目根目录）：
  .venv\\Scripts\\python.exe hevcextract\\cli.py <mp4...> [-o 输出目录]
  可选：--no-ffprobe / --resync-kb N / --gap-mb N / --quiet
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.extractor import ExtractOptions, extract_file       # noqa: E402


def main(argv=None):
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(
        description="从尾部 moov 损坏的 MP4 中提取 HEVC 码流（AnnexB）")
    ap.add_argument("inputs", nargs="+", help="MP4 文件路径（可多个）")
    ap.add_argument("-o", "--out-dir", default=None, help="输出目录（默认与源文件同目录）")
    ap.add_argument("--resync-kb", type=int, default=64,
                    help="SEI 锚定/字节步进 resync 半径（KB，默认 64）")
    ap.add_argument("--gap-mb", type=int, default=1,
                    help="重锚定倍增步距上限（MB，默认 1）")
    ap.add_argument("--no-ffprobe", action="store_true",
                    help="提取后不用 ffprobe 校验")
    ap.add_argument("--no-borrow-params", action="store_true",
                    help="不从同目录完好 MP4 借 VPS/SPS/PPS")
    ap.add_argument("--quiet", action="store_true", help="只输出最终摘要")
    args = ap.parse_args(argv)

    opts = ExtractOptions(out_dir=args.out_dir,
                          resync_radius=args.resync_kb * 1024,
                          gap_radius=args.gap_mb * (1 << 20),
                          ffprobe=not args.no_ffprobe,
                          borrow_params=not args.no_borrow_params)

    ok = err = 0
    for p in args.inputs:
        msg = None if args.quiet else (lambda m: print(m, flush=True))
        r = extract_file(p, opts, message_cb=msg)
        print("-" * 72)
        print(r.summary())
        if r.ffprobe:
            print(f"  ffprobe：{r.ffprobe}")
        if r.status in ("ok", "degenerate"):
            ok += 1
        else:
            err += 1
    print(f"\n完成：成功 {ok}，失败 {err}")
    return 0 if err == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
