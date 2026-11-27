"""端到端自测：构造"尾部 moov 损坏"样本 → 提取 → 与对照比对。

流程：
1) 取根目录最小的 .h265 样本流，切头部 128MB；
2) ffmpeg remux 成 MP4（-c copy，moov 在尾）→ intact.mp4（对照）；
3) 造两种损坏变体：
   - trunc.mp4  ：截断到 moov 起点 +64B（文件在 moov 中途被切）；
   - zeroed.mp4 ：moov 前 4KB 清零（moov 头/内容损坏）；
4) 对三个文件跑 core.extractor.extract_file；
5) 断言：三个都 status=ok；trunc/zeroed 的 ffprobe 宽高与对照一致，
   帧数与对照接近（±5）。

用法（项目根目录）：
  .venv\\Scripts\\python.exe hevcextract\\tests\\selftest.py
产物在 hevcextract/tests/out/，测试后可整个删除。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))          # hevcextract/

from core.extractor import ExtractOptions, extract_file   # noqa: E402
from core.mp4 import locate_mdat                          # noqa: E402
from core.validate import ffprobe_check                   # noqa: E402

ROOT = HERE.parents[1]
OUT = HERE / "out"
CUT_MB = 128


def decode_frames(path):
    """ffmpeg 真解码帧数（stderr 末尾 frame=N）。
    注意：mp4 容器的 nb_read_frames 是 sample 数（SEI/参数集也算独立
    sample），不等于解码帧数，不能作对照。"""
    exe = shutil.which("ffmpeg")
    if not exe:
        return None
    import re
    cp = subprocess.run(
        [exe, "-v", "info", "-i", str(path), "-map", "0:v:0", "-f", "null", "-"],
        capture_output=True, text=True, timeout=900,
        encoding="utf-8", errors="replace")
    m = re.findall(r"frame=\s*(\d+)", cp.stderr or "")
    return int(m[-1]) if m else None


def make_samples():
    """返回 [(名称, 路径)]；前提 ffmpeg 可用且根目录有 .h265 样本。"""
    srcs = sorted(ROOT.glob("*.h265"), key=lambda p: p.stat().st_size)
    if not srcs:
        raise SystemExit("根目录未找到 .h265 样本流，无法构造测试样本")
    src = srcs[0]
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("PATH 上未找到 ffmpeg，无法 remux 测试样本")
    OUT.mkdir(parents=True, exist_ok=True)

    cut = OUT / "sample_cut.h265"
    if not cut.exists() or cut.stat().st_size != CUT_MB * (1 << 20):
        with open(src, "rb") as f:
            data = f.read(CUT_MB * (1 << 20))
        cut.write_bytes(data)
    intact = OUT / "intact.mp4"
    if not intact.exists():
        cp = subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", str(cut), "-c", "copy",
             str(intact)],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        if cp.returncode != 0 or not intact.exists():
            raise SystemExit(f"ffmpeg remux 失败：{cp.stderr[-500:]}")

    loc = locate_mdat(intact)
    assert loc["found"], "对照样本居然定位不到 mdat？"
    moov_start = loc["data_start"] - loc.get("header", 8) \
        + (loc["declared_size"] or 0)      # size 含 box 头
    blob = intact.read_bytes()

    trunc = OUT / "trunc.mp4"
    trunc.write_bytes(blob[: moov_start + 64])          # moov 被拦腰截断

    zeroed = OUT / "zeroed.mp4"
    bad = bytearray(blob)
    n = min(4096, len(bad) - moov_start)
    bad[moov_start: moov_start + n] = b"\x00" * n       # moov 头/内容清零
    zeroed.write_bytes(bad)
    return [("intact（对照，moov 完好）", intact),
            ("trunc（moov 截断）", trunc),
            ("zeroed（moov 清零）", zeroed)]


def main():
    samples = make_samples()
    ext_dir = OUT / "extracted"
    opts = ExtractOptions(out_dir=str(ext_dir), ffprobe=True)
    results = {}
    for name, path in samples:
        print(f"=== 提取 {name}: {path.name}", flush=True)
        r = extract_file(path, opts,
                         message_cb=lambda m: print(f"  | {m}", flush=True))
        results[name] = r
        print(r.summary(), flush=True)

    print("\n===== 断言 =====", flush=True)
    fails = []

    def check(cond, label):
        print(("PASS  " if cond else "FAIL  ") + label, flush=True)
        if not cond:
            fails.append(label)

    ri = results.get("intact（对照，moov 完好）")
    rt = results.get("trunc（moov 截断）")
    rz = results.get("zeroed（moov 清零）")
    check(ri is not None and ri.status == "ok", "对照样本提取 ok")
    check(rt is not None and rt.status == "ok", "moov 截断样本提取 ok")
    check(rz is not None and rz.status == "ok", "moov 清零样本提取 ok")
    check(ri is not None and ri.moov.get("status") == "intact",
          "对照样本 moov 诊断=intact")
    check(rt is not None and rt.moov.get("status") == "truncated",
          "trunc 样本 moov 诊断=truncated")
    check(rz is not None and rz.moov.get("status") in ("damaged", "missing"),
          "zeroed 样本 moov 不可辨认（damaged/missing 均可）")

    base = decode_frames(OUT / "intact.mp4")
    check(bool(base), "对照 mp4 解码计数成功")
    if base:
        check(abs(ri.frames - base) <= 5,
              f"对照提取帧数=解码帧数（提取 {ri.frames} vs 解码 {base}）")
        for r in (rt, rz):
            if r is None or r.status != "ok":
                continue
            rr = r.ffprobe or {}
            check(rr.get("ok") and rr.get("width") == 1920
                  and rr.get("height") == 1080,
                  f"{Path(r.input).name} ffprobe 宽高一致（1920x1080）")
            check(abs(r.frames - base) <= 5,
                  f"{Path(r.input).name} 帧数接近（提取 {r.frames} vs 解码 {base}）")
        if ri:
            check(ri.resyncs == 0 and ri.gaps == 0,
                  f"对照样本零 resync 零 gap（resync={ri.resyncs}, gap={ri.gaps}）")

    print(f"\n结果：{'全部通过' if not fails else f'{len(fails)} 项失败'}",
          flush=True)
    return 0 if not fails else 1


if __name__ == "__main__":
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
