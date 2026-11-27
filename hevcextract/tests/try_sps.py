"""SPS 轮试评分：对每组候选参数集注入裸流，解码首帧并量化画面质量。

判据：
- ffprobe 分辨率（须非 0）
- 解码帧数（须 >0）
- 首帧 4x4 网格各块的像素 std / 唯一色数：
  - 正常画面：各块都有内容，std 普遍 >15，唯一色数 >200
  - SPS 分辨率偏大：大部分块平坦（std<5），内容挤在左上小块
  - SPS 不匹配：解码失败或 std 异常分布

用法：python hevcextract/tests/try_sps.py <裸流.h265> <sps_groups.json> [测试秒数]
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.params import param_annexb  # noqa: E402

START4 = b"\x00\x00\x00\x01"
WS = L = 3840
HS = H = 2880


def decode_first_frame(path, exe_ffmpeg, w, h):
    """按该组 SPS 声明的宽高解析解码帧。"""
    cp = subprocess.run(
        [exe_ffmpeg, "-y", "-v", "error", "-i", str(path),
         "-map", "0:v:0", "-frames:v", "1", "-f", "rawvideo",
         "-pix_fmt", "rgb24", "-"],
        capture_output=True, timeout=300)
    frame_size = w * h * 3
    if len(cp.stdout) < frame_size:
        return None
    import numpy as np
    img = np.frombuffer(cp.stdout[:frame_size], dtype=np.uint8).reshape(h, w, 3)
    return img


def score_frame(img):
    """4x4 网格统计，返回 (平均分块 std, 平均唯一色数, 平坦块数, 内容覆盖率)。"""
    import numpy as np
    h, w, _ = img.shape
    stds, uniqs = [], []
    flat = 0
    for r in range(4):
        for c in range(4):
            tile = img[r * h // 4:(r + 1) * h // 4,
                       c * w // 4:(c + 1) * w // 4].astype(float)
            std = tile.std(axis=(0, 1)).mean()
            uniq = len(np.unique(tile.reshape(-1, 3)[::211], axis=0))
            stds.append(std)
            uniqs.append(uniq)
            if std < 5 or uniq < 20:
                flat += 1
    return (sum(stds) / len(stds), sum(uniqs) / len(uniqs), flat,
            (16 - flat) / 16)


def main():
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("stream")
    ap.add_argument("groups_json")
    ap.add_argument("-o", "--out", default=None, help="候选文件输出目录")
    args = ap.parse_args(sys.argv[1:])

    exe = shutil.which("ffmpeg")
    if not exe:
        raise SystemExit("需要 ffmpeg 在 PATH")
    raw = Path(args.stream).read_bytes()
    groups = json.loads(Path(args.groups_json).read_text(encoding="utf-8"))
    outdir = Path(args.out) if args.out else Path(args.stream).parent / "sps_trials"
    outdir.mkdir(parents=True, exist_ok=True)

    outdir = Path(args.out) if args.out else Path(args.stream).parent / "sps_trials"
    outdir.mkdir(parents=True, exist_ok=True)
    import base64

    results = []
    for md5, g in groups.items():
        label = f"{g['width']}x{g['height']}"
        nals = None
        if g.get("nals_b64"):
            nals = {int(t): [base64.b64decode(s) for s in seq]
                    for t, seq in g["nals_b64"].items()}
        if not nals:
            print(f"[{md5}] {label}: json 无 NAL 字节，跳过（请用新版 probe_sps 重新采集）")
            continue
        prefix = param_annexb(nals)
        cand = outdir / f"sps_{md5}_{label.replace('x', '_')}.h265"
        cand.write_bytes(prefix + raw)
        try:
            img = decode_first_frame(cand, exe, g["width"], g["height"])
        except subprocess.TimeoutExpired:
            img = None
        if img is None:
            results.append((md5, label, -1, 0.0, 0.0, 16, -1.0))
            print(f"[{md5}] {label}: 解码失败")
            continue
        avg_std, avg_uniq, flat, cov = score_frame(img)
        score = cov * 100 + avg_std - flat * 5
        results.append((md5, label, 1, avg_std, avg_uniq, flat, score))
        print(f"[{md5}] {label}: std={avg_std:5.1f} uniq={avg_uniq:7.0f} "
              f"flat={flat:2d} cov={cov:.2f} score={score:6.1f}")

    print("\n===== 排序（高→低）=====")
    for md5, label, ok, avg_std, avg_uniq, flat, score in sorted(
            results, key=lambda x: -x[6]):
        print(f"  {score:7.1f}  {label:12s} {md5} std={avg_std:5.1f} flat={flat}")


if __name__ == "__main__":
    main()
