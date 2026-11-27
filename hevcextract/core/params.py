"""参数集借用：从同批次 moov 完好的 MP4 中提取 hvcC 内的 VPS/SPS/PPS。

DJI 等录像的 moov 被覆盖后，带内无 VPS/SPS/PPS 的裸流无法解码
（ffprobe 报 "PPS id out of range"）。同型号/同录制参数的录像参数集一致，
可从同目录另一份完好 MP4 的 hvcC 借用并注入流头。

hvcC 结构见 ISO/IEC 14496-15；box 路径 moov/trak/mdia/minf/stbl/stsd/hev1/hvcC。
"""
from __future__ import annotations

from pathlib import Path

from .mp4 import CONTAINERS, _read_box, check_moov, locate_mdat

START4 = b"\x00\x00\x00\x01"


def _walk_boxes(buf, pos, end):
    """遍历 box 树，产出一棵平面表；递归下钻容器 / stsd / SampleEntry。"""
    while pos + 8 <= end:
        h = _read_box(buf, pos, end)
        if not h:
            return
        typ, hdr, size = h
        if size is None or size < 8 or pos + size > end:
            return
        yield typ, pos, hdr, size
        if typ == b"stsd":
            # stsd: version/flags(4) + entry_count(4) 后才是子 box
            yield from _walk_boxes(buf, pos + hdr + 8, pos + size)
        elif typ in (b"hvc1", b"hev1", b"avc1", b"encv"):
            # VisualSampleEntry：8B 头 + 78B 固定字段后才是子 box
            yield from _walk_boxes(buf, pos + hdr + 78, pos + size)
        elif typ in CONTAINERS:
            yield from _walk_boxes(buf, pos + hdr, pos + size)
        pos += size


def find_hvcC(path):
    """从单个 MP4 提取 hvcC payload bytes。moov 缺失/损坏时返回 None。"""
    path = Path(path)
    try:
        fsz = path.stat().st_size
        loc = locate_mdat(path)
        expected = None
        if loc.get("found") and loc.get("declared_size"):
            expected = loc["data_start"] - loc.get("header", 8) \
                + loc["declared_size"]
        moov = check_moov(path, fsz, expected)
        start = moov.get("start")
        if start is None or moov.get("status") not in ("intact", "truncated"):
            return None
        span = min(moov.get("size") or (fsz - start), 256 * (1 << 20), fsz - start)
        with open(path, "rb") as f:
            f.seek(start)
            buf = f.read(span)
        for typ, pos, hdr, size in _walk_boxes(buf, 0, len(buf)):
            if typ == b"hvcC":
                return bytes(buf[pos + hdr: pos + size])
    except OSError:
        pass
    return None


def parse_hvcC(payload):
    """hvcC payload → {nal_type: [nal bytes]}；解析失败返回 None。"""
    if len(payload) < 23 or payload[0] != 1:
        return None
    nals = {}
    pos = 23
    num_arrays = payload[22]
    for _ in range(num_arrays):
        if pos + 3 > len(payload):
            break
        nal_type = payload[pos] & 0x3F
        pos += 1
        num = int.from_bytes(payload[pos:pos + 2], "big")
        pos += 2
        for _ in range(num):
            if pos + 2 > len(payload):
                break
            L = int.from_bytes(payload[pos:pos + 2], "big")
            pos += 2
            if pos + L > len(payload):
                break
            nals.setdefault(nal_type, []).append(payload[pos:pos + L])
            pos += L
    return nals if nals else None


def donor_params(folder, exclude=None, limit=12):
    """在 folder 内搜索 moov 完好的 MP4，返回第一个含 VPS/SPS/PPS 的
    {32:[...], 33:[...], 34:[...]} 及其来源文件名；None 表示没找到。
    先按文件大小升序（小文件读起来快）。"""
    folder = Path(folder)
    exclude = Path(exclude).resolve() if exclude else None
    cands = sorted(
        (p for p in folder.glob("*.mp4")
         if exclude is None or p.resolve() != exclude),
        key=lambda p: p.stat().st_size)
    for p in cands[:limit]:
        payload = find_hvcC(p)
        if not payload:
            continue
        nals = parse_hvcC(payload)
        if nals and 32 in nals and 33 in nals and 34 in nals:
            return nals, p
    return None


def param_annexb(nals):
    """把 {32/33/34: [...]} 转成可拼在裸流开头的 AnnexB 字节串
    （顺序固定 VPS → SPS → PPS）。"""
    out = bytearray()
    for t in (32, 33, 34):
        for nal in nals.get(t, []):
            out += START4 + nal
    return bytes(out)
