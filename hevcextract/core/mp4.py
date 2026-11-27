"""MP4 box 链遍历、mdat 定位、尾部 moov 诊断。

mdat 定位公式沿用往期结论（docs/技术路线.md §3.8）：
  mdat 数据起点 = 头块 box 链读出
  moov 起点文件偏移 = mdat 数据起点 + mdat size
moov 诊断用 box 链递归验证（mvhd/trak/mdia/stbl 嵌套自洽、尺寸闭合），
借鉴 tools/solve_tail.py 的验证思路。
"""
from __future__ import annotations

import os

MB = 1 << 20

# moov 诊断时递归进入的容器 box
CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts", b"dinf",
              b"mvex", b"moof", b"traf", b"mfra", b"udta", b"iprp", b"ipco"}


def _read_box(buf, pos, end):
    """读 buf[pos:end] 处 box 头。返回 (typ, header, size) 或 None。
    size==1 → 64-bit largesize；size==0 → None（延伸到容器尾/文件尾）。"""
    if pos + 8 > end:
        return None
    size = int.from_bytes(buf[pos:pos + 4], "big")
    typ = buf[pos + 4:pos + 8]
    if size == 1:
        if pos + 16 > end:
            return None
        size = int.from_bytes(buf[pos + 8:pos + 16], "big")
        return typ, 16, size
    if size == 0:
        return typ, 8, None
    return typ, 8, size


def _typ_ok(typ):
    return len(typ) == 4 and all(32 <= b < 127 or b == 0xA9 for b in typ)


def walk_chain(buf, pos, end):
    """在 buf[pos:end] 内走顶层 box 链。
    返回 (boxes, reason, last, last_box)：
      boxes    走到的 box（含最后越界的 box）
      reason   closed / extends / invalid / trailing / to_end
      last     停止位置（buf 内相对偏移）
      last_box 停止时涉及的 box（可能 None）"""
    boxes = []
    p = pos
    while p < end:
        h = _read_box(buf, p, end)
        if h is None:
            return boxes, "trailing", p, None
        typ, hdr, size = h
        if len(typ) != 4 or not _typ_ok(typ):
            return boxes, "invalid", p, None
        if size is None:
            boxes.append((typ, p, hdr, size))
            # size==0：延伸到缓冲尾，无法继续走
            return boxes, "to_end", p, (typ, p, hdr, size)
        if size < 8:
            return boxes, "invalid", p, None
        if p + size > end:
            boxes.append((typ, p, hdr, size))
            return boxes, "extends", p, (typ, p, hdr, size)
        boxes.append((typ, p, hdr, size))
        p += size
    return boxes, "closed", p, None


def locate_mdat(path, first_mb=4, max_mb=256):
    """走头块 box 链定位第一个 mdat。返回 dict：
      found / data_start / declared_size(None=size==0) / header /
      head_boxes / reason / dubious(声明尺寸超出文件，存疑)
    链走不通时退化为在头部 max_mb 内搜 b'mdat' 签名。"""
    fsz = os.path.getsize(path)
    res = {"found": False, "data_start": 0, "declared_size": None, "header": 8,
           "head_boxes": [], "reason": ""}
    if fsz < 16:
        res["reason"] = "文件过小"
        return res
    win = min(first_mb * MB, fsz)
    scan_cap = min(max_mb * MB, fsz)
    with open(path, "rb") as f:
        buf = bytearray(f.read(win))
        pos = 0
        while True:
            boxes, reason, last, last_box = walk_chain(buf, pos, len(buf))
            for typ, start, hdr, size in boxes:
                if typ == b"mdat":
                    res.update(found=True, data_start=start + hdr,
                               declared_size=size, header=hdr,
                               reason="box 链")
                    if size is not None and start + size > fsz:
                        res["dubious"] = True
                    return res
            res["head_boxes"] = [t.decode("latin1") for t, _, _, _ in boxes][:16]
            if reason == "closed":
                if len(buf) >= fsz:
                    res["reason"] = "box 链走完全文件未见 mdat"
                    break
                pos = last
            elif reason == "extends":
                if len(buf) >= scan_cap:
                    res["reason"] = (f"大 box({last_box[0].decode('latin1')}) "
                                     f"越界且已达 {scan_cap // MB}MB 扫描上限")
                    break
                pos = last_box[1]
            else:
                res["reason"] = f"链断于 +{last}（{reason}）"
                break
            add = min(max(len(buf) * 2, win), scan_cap) - len(buf)
            if add <= 0:
                res["reason"] = res.get("reason") or "扩容到顶仍未见 mdat"
                break
            buf += f.read(add)
        # ---- 退化：签名搜索（buf 已 ≤ scan_cap）
        sig = buf.find(b"mdat", 4)
        while sig >= 0:
            start = sig - 4
            if start >= 0:
                h = _read_box(buf, start, len(buf))
                if h and h[0] == b"mdat" and (h[2] is None or h[2] >= 8):
                    ds = start + h[1]
                    if ds < fsz:
                        res.update(found=True, data_start=ds,
                                   declared_size=h[2], header=h[1],
                                   reason="mdat 签名退化搜索")
                        if h[2] is not None and start + h[2] > fsz:
                            res["dubious"] = True
                        return res
            sig = buf.find(b"mdat", sig + 1)
        res["reason"] = res["reason"] or "头部未发现 mdat"
        return res


# ---------------------------------------------------------------- moov 诊断
def _walk_region(buf, pos, end, depth, stats):
    """递归验证 box 区域（容器下钻、叶子计数）。返回 (ok, fail_at, fail_msg)。"""
    while pos < end:
        if pos + 8 > end:
            return False, pos, f"尾随 {end - pos} 字节不足以构成 box 头"
        h = _read_box(buf, pos, end)
        if h is None:
            return False, pos, "largesize 头被截断"
        typ, hdr, size = h
        if len(typ) != 4 or not _typ_ok(typ):
            return False, pos, f"非法 box 类型 {bytes(typ)!r}"
        if size is None:
            stats["boxes"] += 1
            return True, None, None          # size==0：到容器尾
        if size < 8:
            return False, pos, f"非法 size={size}"
        child_end = pos + size
        if child_end > end:
            return False, pos, f"子 box 越界（size={size} 超出区域）"
        stats["boxes"] += 1
        stats["depth"] = max(stats["depth"], depth + 1)
        if typ in CONTAINERS and depth < 8:
            ok, fat, fmsg = _walk_region(buf, pos + hdr, child_end, depth + 1,
                                         stats)
            if not ok:
                return False, fat, fmsg
        pos = child_end
    return True, None, None


def validate_moov(buf):
    """验证从 moov box 头开始的缓冲。返回诊断 dict。
    调用方保证 buf 覆盖 [moov 起点, min(声明终点, 文件尾)]。"""
    h = _read_box(buf, 0, len(buf))
    if not h or h[0] != b"moov" or (h[2] is not None and h[2] < 8):
        return {"ok": False, "header_ok": False, "boxes": 0, "depth": 0,
                "declared_size": None, "fail_at": 0, "fail_msg": "moov 头不合法"}
    declared, hdr = h[2], h[1]
    stats = {"boxes": 0, "depth": 0}
    avail_end = len(buf) if declared is None else min(0 + declared, len(buf))
    ok, fat, fmsg = _walk_region(buf, hdr, avail_end, 0, stats)
    return {"ok": ok, "header_ok": True, "boxes": stats["boxes"],
            "depth": stats["depth"], "declared_size": declared,
            "fail_at": fat, "fail_msg": fmsg}


def check_moov(path, fsz, expected_start=None, tail_window=8 * MB):
    """尾部 moov 诊断（预期起点 = mdat 起点 + 声明 size）。
    返回 dict(status, start, size, detail, boxes, depth)，
    status ∈ intact / truncated / damaged / missing。"""
    res = {"status": "missing", "start": None, "size": None, "detail": "",
           "boxes": 0, "depth": 0}
    if fsz < 16:
        res["detail"] = "文件过小"
        return res
    tail_len = min(tail_window, fsz)
    with open(path, "rb") as f:
        f.seek(fsz - tail_len)
        tail = f.read(tail_len)
    tail_start = fsz - tail_len

    cands = []  # (abs_pos, declared_size|None, priority)

    def probe_header(abs_pos):
        if abs_pos >= tail_start:
            h = _read_box(tail, abs_pos - tail_start, len(tail))
        else:
            with open(path, "rb") as f2:
                f2.seek(abs_pos)
                b16 = f2.read(16)
            h = _read_box(b16, 0, len(b16))
        if h and h[0] == b"moov" and (h[2] is None or h[2] >= 8):
            return h
        return None

    if expected_start is not None and 0 <= expected_start <= fsz - 8:
        h = probe_header(expected_start)
        if h:
            cands.append((expected_start, h[2], 0))
    i = 0
    while True:
        j = tail.find(b"moov", i)
        if j < 0:
            break
        i = j + 1
        abs_pos = tail_start + j - 4
        if abs_pos < tail_start or abs_pos > fsz - 8:
            continue
        if expected_start is not None and abs_pos == expected_start:
            continue
        h = probe_header(abs_pos)
        if h:
            cands.append((abs_pos, h[2], 1))

    best = None
    for abs_pos, declared, prio in cands:
        if abs_pos < tail_start:
            continue                            # moov 主体在尾窗之外，仅头已知：只报头
        buf_from = tail[abs_pos - tail_start:]
        declared_end = None if declared is None else abs_pos + declared
        stats = {"boxes": 0, "depth": 0}
        if declared is not None and declared_end > fsz:
            st = "truncated"
            why = (f"声明 {declared}B > 文件剩余 {fsz - abs_pos}B"
                   f"（文件在 moov 中途被截断）")
            ok = False
        else:
            ok, fat, fmsg = _walk_region(buf_from, 8,
                                         min(declared or len(buf_from),
                                             len(buf_from)), 0, stats)
            st = "intact" if ok else "damaged"
            why = "" if ok else f"链断于 +{fat}: {fmsg}"
        rank = {"intact": 0, "truncated": 1, "damaged": 2}[st]
        key = (rank, prio, -stats["boxes"])
        info = {"status": st, "start": abs_pos, "size": declared,
                "detail": why, "boxes": stats["boxes"], "depth": stats["depth"]}
        if best is None or key < best[0]:
            best = (key, info)
    if best:
        return best[1]
    res["detail"] = f"尾部 {tail_len // MB}MB 内未发现可辨认的 moov"
    return res


def resolve_mdat_end(loc, moov, fsz):
    """mdat 提取终点 = min(声明终点, 合法 moov 起点, 文件尾)。
    返回 (end, reason)。注意：声明 size 含 box 头，
    mdat 终点 = (data_start - 头长) + size = box 起点 + size。"""
    data_start = loc.get("data_start", 0)
    declared = loc.get("declared_size")
    header = loc.get("header", 8)
    moov_start = moov.get("start") if moov.get("status") in ("intact",
                                                            "truncated") else None
    if declared:
        d_end = data_start - header + declared
        if data_start < d_end <= fsz:
            if moov_start is not None:
                if moov_start == d_end:
                    return d_end, "declared（与 moov 起点吻合）"
                if moov_start < d_end:
                    return moov_start, "moov 起点（声明终点越过 moov，弃用）"
                return d_end, "declared"
            return d_end, "declared"
    if moov_start is not None:
        return moov_start, "moov 起点"
    return fsz, "文件尾"
