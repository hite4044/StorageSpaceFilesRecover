"""提取结果验证：ffprobe 封装（au/POC 评分在 extractor 内随提取统计）。"""
from __future__ import annotations

import json
import shutil
import subprocess


def ffprobe_check(path, timeout=300):
    """ffprobe -v error 校验输出裸流。返回 dict(ok, codec, profile, width,
    height, error)；ffprobe 不在 PATH 时返回 ok=False + error。"""
    exe = shutil.which("ffprobe")
    if not exe:
        return {"ok": False, "error": "PATH 上未找到 ffprobe"}
    cmd = [exe, "-v", "error",
           "-show_entries", "stream=codec_name,profile,width,height,pix_fmt",
           "-of", "json", str(path)]
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True,
                            timeout=timeout, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"ffprobe 超时（>{timeout}s）"}
    except OSError as e:
        return {"ok": False, "error": f"ffprobe 启动失败：{e}"}
    if cp.returncode != 0:
        err = (cp.stderr or "").strip().splitlines()
        return {"ok": False, "error": err[-1] if err else f"exit={cp.returncode}"}
    try:
        streams = json.loads(cp.stdout or "{}").get("streams", [])
    except json.JSONDecodeError:
        return {"ok": False, "error": "ffprobe 输出解析失败"}
    if not streams:
        return {"ok": False, "error": "ffprobe 未识别出码流"}
    s = streams[0]
    w, h = s.get("width"), s.get("height")
    if not w or not h:
        # 无 SPS/VPS 的裸流：ffprobe 可能"识别"为 hevc 却给不出分辨率，
        # 此时播放器同样无法初始化解码器，必须视为失败
        return {"ok": False, "codec": s.get("codec_name"),
                "width": w, "height": h,
                "error": "ffprobe 未解析出分辨率（缺 VPS/SPS/PPS？）"}
    return {"ok": True, "codec": s.get("codec_name"),
            "profile": s.get("profile"), "width": w,
            "height": h, "pix_fmt": s.get("pix_fmt")}
