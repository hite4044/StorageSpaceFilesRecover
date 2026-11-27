# -*- coding: utf-8 -*-
"""视频双指标完整性验证（verify_av.py）。

指标 A（结构完整性）：ffprobe 打开文件并识别到流信息。
指标 B（解码完整性）：解码音视频轨前 SECS 秒无 error 级输出。
  SECS 默认 20s：MKV Cluster 通常 2-12MB，在典型码率下首个 Cluster 约
  3-15s；仅解 2s 只能证明开头可解，无法覆盖首 Cluster 边界后的错列断裂
  （文件 492 即前半可解、约 270KB 处崩，2s 窗口易漏判）。
  视频轨走 CUDA 硬解（-hwaccel cuda，NVDEC；解码器初始化失败自动
  回退软解并在报告中标注）；音频轨软解。

输出 tools/out/verify_av.json：
  {file: {A: bool, B: bool, codec, B_detail, hw}}
失败清单与两类指标分别统计。
"""
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
DEST = Path(r"D:\Recovery_R\recovered_freed")
OUT = ROOT / "tools" / "out"
FFMPEG = "ffmpeg"
FFPROBE = "ffprobe"
SECS = "20"      # 覆盖首个 MKV Cluster 边界（2-12MB @ 典型码率）


def probe(p):
    """指标 A：ffprobe 打开 + 流信息。返回 (ok, codec, streams) 或 (False, None, None)。"""
    try:
        r = subprocess.run(
            [FFPROBE, "-v", "error", "-show_entries",
             "format=format_name:stream=index,codec_type,codec_name",
             "-of", "json", str(p)],
            capture_output=True, text=True, timeout=60)
        if r.returncode != 0 or not r.stdout.strip():
            return False, None, None
        j = json.loads(r.stdout)
        streams = j.get("streams", [])
        if not streams:
            return False, None, None
        vcodec = next((s.get("codec_name") for s in streams
                       if s.get("codec_type") == "video"), None)
        return True, vcodec, streams
    except Exception as ex:
        return False, None, None


def decode_video(p, vcodec):
    """指标 B 视频：CUDA 硬解前 2s；初始化失败回退软解。返回 (ok, hw)。"""
    base = [FFMPEG, "-v", "error", "-t", SECS, "-i", str(p),
            "-map", "0:v:0", "-f", "null", "-"]
    if vcodec in ("hevc", "h264"):
        hw = [FFMPEG, "-v", "error", "-hwaccel", "cuda", "-t", SECS,
              "-i", str(p), "-map", "0:v:0", "-f", "null", "-"]
        r = subprocess.run(hw, capture_output=True, text=True, timeout=120)
        if r.returncode == 0 and not r.stderr.strip():
            return True, "cuda"
        # 硬解失败：区分初始化失败（回退软解）与数据错误
        if "Impossible" in r.stderr or "Error initializing" in r.stderr:
            pass                                  # 硬解不可用 → 软解
        else:
            return False, "cuda"
    r = subprocess.run(base, capture_output=True, text=True, timeout=120)
    return (r.returncode == 0 and not r.stderr.strip()), "sw"


def decode_audio(p):
    """指标 B 音频：软解前 2s。"""
    try:
        r = subprocess.run(
            [FFMPEG, "-v", "error", "-t", SECS, "-i", str(p),
             "-map", "0:a:0?", "-f", "null", "-"],
            capture_output=True, text=True, timeout=120)
        return r.returncode == 0 and not r.stderr.strip()
    except Exception:
        return False


def main():
    files = sorted(p for p in DEST.iterdir()
                   if p.suffix.lower() in (".mp4", ".mkv") and p.is_file())
    print(f"视频双指标验证：{len(files)} 个文件")
    results = {}
    stats = Counter()
    for i, p in enumerate(files):
        a_ok, codec, streams = probe(p)
        has_audio = bool(streams and any(s.get("codec_type") == "audio"
                                         for s in streams))
        if a_ok:
            v_ok, hw = decode_video(p, codec)
            a_ok_audio = decode_audio(p) if has_audio else True
            b_ok = v_ok and a_ok_audio
            detail = f"v={v_ok}({hw}) a={a_ok_audio}"
        else:
            b_ok, hw, detail = False, "-", "A 未通过"
        results[p.name] = dict(A=a_ok, B=b_ok, codec=codec, hw=hw,
                               detail=detail)
        key = ("A✓B✓" if a_ok and b_ok else
               "A✓B✗" if a_ok else "A✗")
        stats[key] += 1
        if (i + 1) % 10 == 0:
            print(f"  [{i+1}/{len(files)}] {dict(stats)}", flush=True)
    print(f"\n结果: {dict(stats)}")
    fails_a = [k for k, v in results.items() if not v["A"]]
    fails_b = [k for k, v in results.items() if v["A"] and not v["B"]]
    print(f"指标 A 失败 {len(fails_a)}:")
    for k in fails_a[:10]:
        print(f"  A✗ {k[:60]}")
    print(f"指标 B 失败 {len(fails_b)}:")
    for k in fails_b[:20]:
        print(f"  B✗ {k[:60]}  {results[k]['detail']}")
    (OUT / "verify_av.json").write_text(
        json.dumps(dict(results=results, stats=dict(stats)),
                   ensure_ascii=False, indent=1), encoding="utf-8")
    print("[+] tools/out/verify_av.json")


if __name__ == "__main__":
    main()
