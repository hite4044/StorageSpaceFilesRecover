# -*- coding: utf-8 -*-
"""流式追踪绑定求解器（stream_bind.py）。

核心思想（逐块试探，非排列枚举）：沿文件字节流做流级解析，走到"列未
绑定"的块时，对组内候选 slab 逐一试探——用流结构的延续性判定唯一正确
的 slab，动态绑定。每个判定独立且强：

  MP4 (mdat 内)：NAL 单元链（length-prefixed）。
    - H.265: nal_unit_type = (b0>>1)&0x3F（19/20=IDR，1/0=TRAIL，
      32=VPS,33=SPS,34=PPS,39=SEI），b1 低 3 位 temporal_id_plus1 必须为 1
    - H.264: nal_unit_type = b0&0x1F（1-5 帧，7=SPS，8=PPS，9=AUD）
    - lengthSize 由文件自探测（试 4/3/2，取链走得最远者——在已锚定的
      头块内探测，数据正确性有保证）
    - NAL 边界常跨块边界：试探时用"当前块尾部 + 候选块"拼接后走链，
      错块 → 长度字段错 → 链断；对块 → 链延续。
    - 门槛：候选需延续 ≥2 个合法 NAL（lengthSize=3 时 ≥3 个），
      随机数据撞对概率 ~1e-4 以下。

  MKV：EBML 元素链（ID vint + size vint + payload），所有元素自带长度
    链不断；Cluster 的 SimpleBlock Timecode（int16 BE）必须单调不减。

跨组：文件 runs 给出组序列；头组解完后沿流进入下一组，该组 5 个 slab
全部为候选（无先验排除），试探同样适用 → 尾组/新组自动获得列绑定。

输出：tools/out/group_maps_stream.json（与 group_maps_solved.json 同构，
提取器并入）。POC 连贯性验证（最强判别，需 SPS+slice header 熵解码）
留待后续版本。
"""
import json
import os
import sys
import time
from collections import Counter, defaultdict

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
OUT = os.path.join(ROOT, "tools", "out")
CHUNK, MB, GB = 1 << 18, 1 << 20, 1 << 30
NCOLS, GVB = 5, 4
VOL_BASE = 0x2B77FF00000
SLAB = 1 << 28

log_f = open(os.path.join(OUT, "stream_bind.log"), "w", encoding="utf-8", buffering=1)


class Tee:
    def __init__(self, a, b):
        self.a, self.b = a, b

    def write(self, s):
        self.a.write(s)
        self.b.write(s)

    def flush(self):
        self.a.flush()
        self.b.flush()


def log(m):
    print(m, flush=True)


# ---------------------------------------------------------------- 流结构解析
def find_mdat_start(buf):
    """在锚定头块内走 box 链，返回 (mdat 数据起点的块内偏移, mdat_size)。
    大 box（pos+size > len(buf)）视为 mdat（DJI 的 mdat 在前且巨大）。"""
    pos, n = 0, len(buf)
    for _ in range(16):
        if pos + 8 > n:
            return None
        size = int.from_bytes(buf[pos:pos + 4], "big")
        typ = buf[pos + 4:pos + 8]
        if size == 1:
            if pos + 16 > n:
                return None
            size = int.from_bytes(buf[pos + 8:pos + 16], "big")
            hdr = 16
        else:
            hdr = 8
        if size == 0:
            return None
        if pos + size > n:
            if typ == b"mdat":
                return pos + hdr, size
            return None
        if not typ.isascii() or not typ.isalnum():
            return None
        pos += size
    return None


def nal_chain(buf, pos, ls, codec, hard_end):
    """在 buf[pos:hard_end] 内走 NAL 链。
    返回 (合法 NAL 数, 停止位置, 类型列表)。"""
    steps, types = 0, []
    while pos + ls + 2 <= hard_end:
        L = int.from_bytes(buf[pos:pos + ls], "big")
        if L < 2:
            break
        if pos + ls + L > hard_end:
            # 尾部大 NAL 越界（帧跨块/缓冲截断是常态）：长度字段合理且
            # NAL 头合法 → 计 1 步（探测/评分用），然后停止
            if L <= 16 * MB:
                b0 = buf[pos + ls]
                if b0 < 0x80:
                    if codec == "h265":
                        t = (b0 >> 1) & 0x3F
                        if t <= 40 and (pos + ls + 2 <= len(buf)
                                        and (buf[pos + ls + 1] & 0x07) == 1):
                            steps += 1
                    else:
                        t = b0 & 0x1F
                        if 1 <= t <= 12:
                            steps += 1
            break
        b0 = buf[pos + ls]
        if b0 >= 0x80:
            break
        if codec == "h265":
            ntype = (b0 >> 1) & 0x3F
            if ntype > 40:
                break
            if pos + ls + 2 <= hard_end and (buf[pos + ls + 1] & 0x07) != 1:
                break
        else:
            ntype = b0 & 0x1F
            if ntype == 0 or ntype > 9:      # 1-5 帧 / 7 SPS / 8 PPS / 9 AUD
                break
        types.append(ntype)
        pos += ls + L
        steps += 1
        if steps > 8192:
            break
    return steps, pos, types




# ---------------------------------------------------------------- POC 判别器
class BitReader:
    """MSB-first 位读取（HEVC slice header 用）。"""
    __slots__ = ("d", "p", "n")

    def __init__(self, data):
        self.d = data
        self.p = 0
        self.n = len(data) * 8

    def u(self, nbits):
        if self.p + nbits > self.n:
            raise ValueError("bit overflow")
        v = 0
        d, p = self.d, self.p
        for _ in range(nbits):
            v = (v << 1) | ((d[p >> 3] >> (7 - (p & 7))) & 1)
            p += 1
        self.p = p
        return v

    def ue(self):
        zeros = 0
        while self.u(1) == 0:
            zeros += 1
            if zeros > 32:
                raise ValueError("ue runaway")
        return ((1 << zeros) - 1 + self.u(zeros)) if zeros else 0


def hevc_slice_poc_lsb(nal, nal_type, log2_poc):
    """解析 HEVC slice header，返回 (poc_lsb, slice_type)。
    nal = 去掉长度前缀的 NAL 数据（含 2 字节 NAL 头）。
    仅处理 VCL NAL（type 0-21）；IDR（19/20）无 POC 字段返回 None。
    依赖假设（DJI 均满足）：PPS 的 output_flag_present=0、
    separate_colour_plane=0、dependent_slice_segments=0。"""
    if nal_type > 21:
        return None
    br = BitReader(nal[2:])                 # 跳过 NAL 头 2 字节
    try:
        first = br.u(1)                     # first_slice_segment_in_pic_flag
        if 16 <= nal_type <= 23:
            br.u(1)                         # no_output_of_prior_pics_flag
        br.ue()                             # slice_pic_parameter_set_id
        if not first:
            pass                            # dependent_slice_segment_flag 假设无
        slice_type = br.ue()                # slice_type
        if nal_type in (19, 20):
            return None, slice_type         # IDR：POC 重置点
        poc = br.u(log2_poc)
        return poc, slice_type
    except (ValueError, IndexError):
        return "err", None


def hevc_poc_score(stream, ls):
    """对拼接流走 NAL 链并采样 VCL 帧的 POC lsb 序列。
    评分 = 相邻 VCL 帧 POC 差的小步进占比（回绕归一）。
    返回 (nal_steps, vcl_frames, poc_score, best_log2)。
    真流 poc_score 接近 1；错位/乱流接近随机基线。"""
    steps, types = 0, []
    pocs = []
    best = (0.0, None)
    for log2 in (8, 10, 12, 16):      # POC lsb 实际 8-16 bits；小值域判据恒真无意义
        pocs = []
        pos = 0
        n = len(stream)
        st = 0
        while pos + ls + 2 <= n:
            L = int.from_bytes(stream[pos:pos + ls], "big")
            if L < 2 or pos + ls + L > n or L > 16 * MB:
                break
            b0 = stream[pos + ls]
            if b0 >= 0x80:
                break
            nt = (b0 >> 1) & 0x3F
            if nt > 40:
                break
            if (stream[pos + ls + 1] & 0x07) != 1:
                break
            if nt <= 21:                    # VCL NAL：采样 POC
                poc, _ = hevc_slice_poc_lsb(stream[pos + ls:pos + ls + L],
                                            nt, log2)
                if poc == "err":
                    break
                if poc is not None:
                    pocs.append(poc)
            pos += ls + L
            st += 1
            if pos + ls + 2 <= n and pos < n:   # 音频/杂数据 → resync 跳过
                L2 = int.from_bytes(stream[pos:pos + ls], "big")
                if L2 < 2 or L2 > 16 * MB or pos + ls + L2 > n:
                    rs = find_video_resync(stream, pos, ls, "h265")
                    if rs is None:
                        break
                    pos = rs
        if len(pocs) < 8:
            continue
        m = 1 << log2
        good = 0
        for a, b in zip(pocs, pocs[1:]):
            d = (b - a) % m
            d = min(d, m - d)
            if d <= 16:                     # 相邻帧 POC 差 ≤16（GOP 内）
                good += 1
        score = good / max(1, len(pocs) - 1)
        if score > best[0]:
            best = (score, log2, len(pocs), st)
    if best[1] is None:
        return 0, 0, 0.0, None
    return best[3], best[2], best[0], best[1]


def probe_length_size(buf, pos0, hard_end):
    """在锚定块内探测 NAL 长度前缀字节数、编码类型与起始偏移。
    mdat 数据前可能有封装私有字节（实测 DJI 在 mdat+4 才有第一个长度
    前缀），故搜索多个起始偏移，取链走得最远的组合。"""
    best = None
    for off in range(0, 16):
        for codec in ("h265", "h264"):
            for ls in (4, 3, 2):
                steps, _, types = nal_chain(buf, pos0 + off, ls, codec,
                                            hard_end)
                if steps < 2:
                    continue
                vid = sum(1 for t in types
                          if (codec == "h265" and (t <= 10 or t in (19, 20)))
                          or (codec == "h264" and t <= 5))
                score = steps + vid * 2
                if best is None or score > best[0]:
                    best = (score, ls, codec, steps, off)
    return best                       # (score, length_size, codec, steps, off)


def _vint(buf, pos):
    """EBML vint（ID 或 size）。返回 (值, 长度) 或 None。"""
    b0 = buf[pos]
    if b0 == 0:
        return None
    length, mask = 1, 0x80
    while length <= 8 and not (b0 & mask):
        mask >>= 1
        length += 1
    if pos + length > len(buf):
        return None
    v = b0 & (0xFF >> length)
    for k in range(1, length):
        v = (v << 8) | buf[pos + k]
    return v, length




# ---------------------------------------------------------------- mkv 编码层 POC
def annexb_nals(frame):
    """AnnexB 起始码切分（00 00 01 / 00 00 00 01）。返回 NAL 列表。"""
    nals = []
    n = len(frame)
    i = 0
    cur = None
    while i < n - 2:
        if frame[i] == 0 and frame[i + 1] == 0:
            if frame[i + 2] == 1:
                if cur is not None:
                    nals.append(frame[cur:i])
                cur = i + 3
                i += 3
                continue
            if i + 3 < n and frame[i + 2] == 0 and frame[i + 3] == 1:
                if cur is not None:
                    nals.append(frame[cur:i])
                cur = i + 4
                i += 4
                continue
        i += 1
    if cur is not None:
        nals.append(frame[cur:])
    return nals


def nal_frames_from_block(data):
    """SimpleBlock 帧数据 → VCL NAL 列表（自动探测 AnnexB/length-prefixed）。
    返回 [(nal_type, nal_bytes)]（h265）或 None（非视频/无法解析）。"""
    if len(data) < 6:
        return None
    out = []
    if data[0] == 0 and data[1] == 0 and (data[2] == 1 or
                                          (data[2] == 0 and len(data) > 3 and data[3] == 1)):
        for nal in annexb_nals(data):
            if len(nal) < 3:
                continue
            b0 = nal[0]
            if b0 >= 0x80:
                continue
            nt = (b0 >> 1) & 0x3F
            if nt > 40:
                continue
            out.append((nt, nal))
        return out if out else None
    # length-prefixed：试 4/3 字节
    for ls in (4, 3):
        nals = []
        pos = 0
        ok = True
        while pos + ls + 2 <= len(data):
            L = int.from_bytes(data[pos:pos + ls], "big")
            if L < 2 or pos + ls + L > len(data) or L > 16 * MB:
                ok = False
                break
            b0 = data[pos + ls]
            if b0 >= 0x80:
                ok = False
                break
            nt = (b0 >> 1) & 0x3F
            if nt > 40:
                ok = False
                break
            nals.append((nt, data[pos + ls:pos + ls + L]))
            pos += ls + L
        if ok and pos == len(data) and nals:
            return nals
    return None


def mkv_poc_score(stream):
    """mkv 编码层 POC 判别：遍历 Cluster → SimpleBlock（视频轨）→
    帧数据 NAL → slice header POC lsb 序列 → 连贯占比。
    返回 (blocks_seen, frames, poc_score, best_log2, tc_monotonic)。"""
    seg = mkv_segment_start(stream)
    if seg is None:
        return 0, 0, 0.0, None, False
    n = len(stream)
    blocks_seen = 0
    tc_list = []
    samples = []                   # (track, timecode, nals)
    pos = seg
    while pos + 4 <= n:
        r = _vint(stream, pos)
        if not r:
            break
        idv, ilen = r
        r2 = _vint(stream, pos + ilen)
        if not r2:
            break
        sz, slen = r2
        pos += ilen + slen
        if idv == 0x0F43B675:      # Cluster
            inner_end = min(pos + sz, n) if sz else n
            ipos = pos
            while ipos < inner_end:
                r = _vint(stream, ipos)
                if not r:
                    break
                idv2, ilen2 = r
                r2 = _vint(stream, ipos + ilen2)
                if not r2:
                    break
                sz2, slen2 = r2
                ipos += ilen2 + slen2
                if idv2 == 0x67 and sz2 == 2:                 # Timecode
                    pass
                elif idv2 == 0x23:                            # SimpleBlock（0xA3 剥离 marker 后）
                    blk = stream[ipos:ipos + sz2]
                    r3 = _vint(blk, 0)
                    if r3:
                        tn, tln = r3
                        if tln + 3 <= len(blk):
                            tc = int.from_bytes(blk[tln:tln + 2], "big")
                            data = blk[tln + 3:]
                            nals = nal_frames_from_block(data)
                            if nals is not None:
                                blocks_seen += 1
                                samples.append((tn, tc, nals))
                elif idv2 == 0x20:                            # BlockGroup（0xA0 剥离 marker 后）
                    gend = min(ipos + sz2, inner_end)
                    gpos = ipos
                    while gpos < gend:
                        r3 = _vint(stream, gpos)
                        if not r3:
                            break
                        idv3, ilen3 = r3
                        r4 = _vint(stream, gpos + ilen3)
                        if not r4:
                            break
                        sz3, slen3 = r4
                        gpos += ilen3 + slen3
                        if idv3 == 0x21 and gpos + sz3 <= gend:   # Block（0xA1 剥离 marker 后）
                            blk = stream[gpos:gpos + sz3]
                            r5 = _vint(blk, 0)
                            if r5:
                                tn, tln = r5
                                if tln + 3 <= len(blk):
                                    tc = int.from_bytes(blk[tln:tln + 2],
                                                        "big")
                                    data = blk[tln + 3:]
                                    nals = nal_frames_from_block(data)
                                    if nals is not None:
                                        blocks_seen += 1
                                        samples.append((tn, tc, nals))
                        gpos += sz3
                    ipos = gend
                if ipos + sz2 > inner_end:
                    break
                ipos += sz2
            pos = inner_end if inner_end < n else n
        else:
            if pos + sz > n:
                break
            pos += sz
    if not samples:
        return blocks_seen, 0, 0.0, None, False
    # 视频轨 = SimpleBlock 数最多的 track
    cnt = Counter(t for t, _, _ in samples)
    vtrack = cnt.most_common(1)[0][0]
    vsamples = [(tc, nals) for t, tc, nals in samples if t == vtrack]
    # Timecode 单调性（容器层）
    tcs = [tc for tc, _ in vsamples]
    tc_mono = all(b >= a for a, b in zip(tcs, tcs[1:]))
    # POC 采样（编码层）
    best = (0.0, None, 0)
    for log2 in (8, 10, 12, 16):
        pocs = []
        ok_frames = 0
        for tc, nals in vsamples:
            frame_pocs = []
            valid = True
            for nt, nal in nals:
                if nt <= 21:
                    poc, _ = hevc_slice_poc_lsb(nal, nt, log2)
                    if poc == "err":
                        valid = False
                        break
                    if poc is not None:
                        frame_pocs.append(poc)
            if not valid:
                break
            if frame_pocs:
                ok_frames += 1
                pocs.append(frame_pocs[0])    # AU 的代表 POC（首个 VCL）
        if len(pocs) < 8:
            continue
        m = 1 << log2
        good = sum(1 for a, b in zip(pocs, pocs[1:])
                   if min((b - a) % m, m - ((b - a) % m)) <= 16)
        score = good / max(1, len(pocs) - 1)
        if score > best[0]:
            best = (score, log2, ok_frames)
    score, log2, ok_frames = best
    return blocks_seen, ok_frames, score, log2, tc_mono


def mkv_segment_start(buf):
    """EBML header → Segment 头 → Segment 数据起点。"""
    r = _vint(buf, 0)
    if not r:
        return None
    _, ilen = r
    r2 = _vint(buf, ilen)
    if not r2:
        return None
    sz, slen = r2
    pos = ilen + slen + sz               # EBML 头数据结束 = Segment ID 起
    r = _vint(buf, pos)                  # Segment ID (0x18538067)
    if not r:
        return None
    idv, ilen2 = r
    if idv != 0x08538067:
        return None
    r2 = _vint(buf, pos + ilen2)
    if not r2:
        return None
    sz2, slen2 = r2
    return pos + ilen2 + slen2           # Segment 数据起（size 覆盖全文件，不检查超界）


def mkv_chain(buf, pos):
    """EBML 元素链 + Cluster Timecode 单调性。
    返回 (合法元素数, 停止位置, Cluster 数, 链走的总字节数)。
    字节数是主要评分：真流延续跨过 Tracks/Cluster（几十万字节），
    错位数据的"跳读巧合"只有几百字节，量级可区分。"""
    n = len(buf)
    steps = 0
    clusters = 0
    nbytes = 0
    last_tc = None
    while pos < n:
        b0 = buf[pos]
        if b0 == 0:
            break
        length, mask = 1, 0x80
        while length <= 8 and not (b0 & mask):
            mask >>= 1
            length += 1
        if pos + length > n:
            break
        idv = b0 & (0xFF >> length)
        for k in range(1, length):
            idv = (idv << 8) | buf[pos + k]
        pos += length
        # size vint
        if pos >= n:
            break
        b0 = buf[pos]
        if b0 == 0:
            break
        slen, mask = 1, 0x80
        while slen <= 8 and not (b0 & mask):
            mask >>= 1
            slen += 1
        if pos + slen > n:
            break
        sz = b0 & (0xFF >> slen)
        for k in range(1, slen):
            sz = (sz << 8) | buf[pos + k]
        pos += slen
        is_unknown = b0 == 0xFF or (slen <= 8 and sz == (1 << (7 * slen - 1)) - 1)
        if is_unknown:
            sz = 0                    # EBML unknown size：容器，继续进入
        if idv == 0x0F43B675:        # Cluster：递归进入内部元素
            clusters += 1
            inner_end = min(pos + sz, n)
            ipos = pos
            tc_last = None
            while ipos < inner_end:
                r = _vint(buf, ipos)
                if not r:
                    break
                idv2, ilen2 = r
                r2 = _vint(buf, ipos + ilen2)
                if not r2:
                    break
                sz2, slen2 = r2
                ipos += ilen2 + slen2
                if idv2 == 0x67 and sz2 == 2:      # Cluster Timecode (0xE7 剥离后)
                    tc = int.from_bytes(buf[ipos:ipos + 2], "big")
                    if tc_last is not None and tc < tc_last:
                        break
                    tc_last = tc
                if ipos + sz2 > inner_end:
                    ipos = inner_end
                    break
                ipos += sz2
                steps += 1
            nbytes += ipos - (pos - ilen2 - slen2)
            pos = inner_end if inner_end < n else n
            if pos >= n:
                break
            steps += 1
            if steps > 8192:
                break
            continue
        if pos + sz > n:
            nbytes += n - pos            # 尾部元素跨缓冲：计部分字节
            pos = n
            break
        if idv == 0x67 and sz == 2:  # Cluster Timecode（顶层出现时）
            tc = int.from_bytes(buf[pos:pos + 2], "big")
            if last_tc is not None and tc < last_tc:
                break
            last_tc = tc
        pos += sz
        steps += 1
        nbytes += length + slen + sz
        if steps > 8192:
            break
    return steps, pos, clusters, nbytes


def find_video_resync(buf, pos, ls, codec):
    """在音频/非视频数据后搜索下一个能延续 ≥2 NAL 的起点。步进 1 字节。
    搜索半径 64KB：正常音视频交错的音频 sample 只有 KB 量级，
    跳过量超过此值 = 数据缺失/错位（错位流的 resync 落点通常 >256KB），
    收紧半径即利用"跳过量"作为判别约束。"""
    limit = min(len(buf), pos + 64 * 1024)
    p = pos
    while p + ls + 2 <= limit:
        L = int.from_bytes(buf[p:p + ls], "big")
        if 2 <= L <= 16 * MB and p + ls + L <= len(buf):
            b0 = buf[p + ls]
            if b0 < 0x80:
                if codec == "h265":
                    t = (b0 >> 1) & 0x3F
                    ok = t <= 10 or t in (19, 20, 32, 33, 34, 35, 39)
                else:
                    t = b0 & 0x1F
                    ok = 1 <= t <= 9
                if ok:
                    q = p + ls + L
                    steps = 1
                    for _ in range(1):        # 只验证再走 1 个 NAL（2 步门槛）
                        if q + ls + 2 > len(buf):
                            break
                        L2 = int.from_bytes(buf[q:q + ls], "big")
                        if not (2 <= L2 <= 16 * MB) or q + ls + L2 > len(buf):
                            break
                        b0 = buf[q + ls]
                        if b0 >= 0x80:
                            break
                        if codec == "h265":
                            t2 = (b0 >> 1) & 0x3F
                            if t2 > 40 or (q + ls + 2 <= len(buf)
                                           and (buf[q + ls + 1] & 0x07) != 1):
                                break
                        else:
                            t2 = b0 & 0x1F
                            if t2 == 0 or t2 > 12:
                                break
                        q += ls + L2
                        steps += 1
                    if steps >= 2:
                        return p
        p += 1
    return None


def block_stream(blocks, binding, new, chunk_of):
    """块表 → 每块的已绑定字节缓存（未绑定为 None）。"""
    bufs = []
    for (foff, E, rin, col) in blocks:
        s = binding.get(E, {}).get(col) or new.get(E, {}).get(col)
        bufs.append(chunk_of(s, rin) if s is not None else None)
    return bufs


def track_mp4(e, blocks, binding, new, chunk_of, groups_all):
    """MP4 流式追踪（pending 流模型）：链从当前未消费字节开始，
    到块尾断点处 pending = 未消费字节，与下一块拼接继续；
    下一块未绑定时，pending + 各候选块 拼接走链，延续最多者绑定。"""
    bufs = block_stream(blocks, binding, new, chunk_of)
    if bufs[0] is None:
        return {}
    mdat = find_mdat_start(bufs[0])
    if mdat is None:
        return {}
    start_off, mdat_size = mdat
    probe = probe_length_size(bufs[0], start_off, len(bufs[0]))
    if probe is None:
        return {}
    _, ls, codec, psteps, moff = probe
    log(f"    [mp4] mdat@{start_off}+{moff} size={mdat_size/1e6:.0f}MB "
        f"lenSize={ls} codec={codec} 探测步数={psteps}")

    stream = bufs[0][start_off + moff:]   # 头块内 NAL 流起点
    bi = 0                          # 当前块索引（stream 尾对应块 bi）
    bound = 0
    while True:
        steps, endpos, _ = nal_chain(stream, 0, ls, codec, len(stream))
        # 音频/非视频导致链在流内断裂 → resync（只在块内搜索）
        if endpos < len(stream) - CHUNK:   # 断点不在最后一块的边界附近
            rs = find_video_resync(stream, endpos, ls, codec)
            if rs is None:
                break
            stream = stream[rs:]
            continue
        # 链到达当前块尾 → 前进到下一块
        bi += 1
        if bi >= len(blocks):
            break
        pending = stream[endpos:]
        _, E2, rin2, col2 = blocks[bi]
        s2 = binding.get(E2, {}).get(col2) or new.get(E2, {}).get(col2)
        if s2 is not None:
            stream = pending + bufs[bi]
            continue
        gslabs = [tuple(s) for _, slabs in groups_all.get(E2, [])
                  for s in slabs]
        if not gslabs:
            break
        used = set()
        for c in range(NCOLS):
            s = binding.get(E2, {}).get(c) or new.get(E2, {}).get(c)
            if s:
                used.add(tuple(s))
        cands = [tuple(s) for s in gslabs if tuple(s) not in used]
        min_steps = 2 if ls == 4 else 3
        best, best_steps = None, 0
        for s in cands:
            steps2, _, _ = nal_chain(pending + chunk_of(s, rin2), 0, ls,
                                     codec, len(pending) + CHUNK)
            if steps2 > best_steps:
                best, best_steps = s, steps2
        if best is None or best_steps < min_steps:
            log(f"    [mp4] 块{bi}(E{E2},col{col2}) 试探失败：候选{len(cands)}"
                f" 最高 {best_steps} 步（门槛 {min_steps}）→ 停止")
            break
        new.setdefault(E2, {})[col2] = best
        bound += 1
        log(f"    [mp4] ✓ E{E2} col{col2} → slab {best}（{best_steps} NAL 延续）")
        stream = pending + chunk_of(best, rin2)
    return new


def track_mkv(e, blocks, binding, new, chunk_of, groups_all):
    """MKV 流式追踪（重走流模型）：stream = 已绑定块的顺序拼接；
    每次候选试探 = stream + cand 整体重走 EBML 链，评分 = 链延续的
    新增字节数（真流跨过 Tracks/Cluster 达几十万字节，错块增量≈0）。
    元素跨块、pending 在元素中间等情况天然被整流重走处理。"""
    bufs = block_stream(blocks, binding, new, chunk_of)
    if bufs[0] is None:
        return {}
    seg = mkv_segment_start(bufs[0])
    if seg is None:
        log("    [mkv] Segment 头解析失败 → 放弃")
        return {}
    chunks = [bufs[0]]
    bound = 0
    while True:
        stream = b"".join(chunks)
        steps, endpos, cl, nb = mkv_chain(stream, seg)
        bi_next = len(chunks)
        if bi_next >= len(blocks):
            break                        # 流覆盖完所有块
        _, E2, rin2, col2 = blocks[bi_next]
        s2 = binding.get(E2, {}).get(col2) or new.get(E2, {}).get(col2)
        if s2 is not None:
            chunks.append(chunk_of(s2, rin2))
            continue
        gslabs = [tuple(s) for _, slabs in groups_all.get(E2, []) for s in slabs]
        if not gslabs:
            break
        used = set()
        for c in range(NCOLS):
            s = binding.get(E2, {}).get(c) or new.get(E2, {}).get(c)
            if s:
                used.add(tuple(s))
        cands = [s for s in gslabs if s not in used]
        best, best_steps, best_nb = None, 0, 0
        for s in cands:
            st2, _, cl2, nb2 = mkv_chain(stream + chunk_of(s, rin2), seg)
            if st2 > best_steps:
                best, best_steps, best_nb = s, st2, nb2
        gain = best_steps - steps
        # 评分 = 簇内合法元素步数：真流 256KB 内 30+ SimpleBlock，
        # 错位数据的假 ID/size 链撞 Timecode 递减几步内即断
        if best is None or gain < 5:
            log(f"    [mkv] 块{bi_next}(E{E2},col{col2}) 试探失败：元素增量 "
                f"{gain}（最高 {best_steps} 元素）→ 停止")
            break
        new.setdefault(E2, {})[col2] = best
        bound += 1
        log(f"    [mkv] ✓ E{E2} col{col2} → slab {best}（+{gain} 元素/"
            f"{best_steps} 元素/{cl} Cluster）")
        chunks.append(chunk_of(best, rin2))
    return new


def track_file(e, vol_base, chunk_of, groups_all, binding):
    sz = e["size"]
    blocks = []
    acc = 0
    for r in e["lcn_runs"]:
        for c in range(r[1]):
            if acc * MB >= sz:
                break
            voff = vol_base + (r[0] + c) * MB
            E = (voff // GB) * GVB
            rin = (voff % GB) // MB
            pcol = (4 - rin) % 5
            for j in range(4):
                foff = acc * MB + j * CHUNK
                if foff >= sz:
                    break
                blocks.append((foff, E, rin, (pcol + 1 + j) % 5))
            acc += 1
    if not blocks:
        return {}
    ext = e["name"].rsplit(".", 1)[-1].lower()
    new = {}
    if ext == "mkv":
        return track_mkv(e, blocks, binding, new, chunk_of, groups_all)
    if ext == "mp4":
        return track_mp4(e, blocks, binding, new, chunk_of, groups_all)
    return {}


# ---------------------------------------------------------------- 主流程
def main():
    sys.stdout = Tee(sys.stdout, log_f)
    sys.stderr = Tee(sys.stderr, log_f)
    import numpy as np
    from collections import defaultdict
    from pathlib import Path

    gj = json.load(open(os.path.join(OUT, "xor0_groups.json"), encoding="utf-8"))
    scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))
    sb = json.load(open(os.path.join(OUT, "group_maps_solved.json"), encoding="utf-8"))

    slab2gi = defaultdict(list)
    for gi, g in enumerate(gj["groups"]):
        for s in g["slabs"]:
            slab2gi[(s["disk"], s["phys"])].append(gi)

    # 头交叉引用（本地重算）：给所有有头命中的聚类组标注 E
    EXT_MAGIC = {"jpg": 0x1, "mkv": 0x2, "dng": 0x4, "tiff_le": 0x4,
                 "par2": 0x10, "zip": 0x8, "mp4": 0x20}
    from magic_compat import normalize_flag          # 混版索引位定义兼容
    magic_index = defaultdict(list)
    for f in sorted(Path(OUT, "content_index").glob("disk_*.npz")):
        d = np.load(f)
        disk_id = int(f.stem.split("_")[1])
        mag_all = d["mag"]
        for si, ph in enumerate(d["slabs"]):
            mag = mag_all[si]
            for rin in np.nonzero(mag)[0]:
                fl = normalize_flag(int(mag[rin]), disk_id)
                if fl:
                    magic_index[(int(rin), fl)].append((disk_id, int(ph)))
        del mag_all, d

    group_E = {}
    deleted = [e for e in scan["entries"]
               if e.get("deleted") and not e.get("is_dir") and e.get("size")
               and e.get("lcn_runs") and all(r[0] >= 0 for r in e["lcn_runs"])]
    for e in deleted:
        ext = e["name"].rsplit(".", 1)[-1].lower()
        flag = EXT_MAGIC.get(ext)
        if flag is None:
            continue
        lcn0 = e["lcn_runs"][0][0]
        voff = VOL_BASE + lcn0 * MB
        E_h, rin_h = (voff // GB) * GVB, (voff % GB) // MB
        for s in magic_index.get((rin_h, flag), []):
            for gi in slab2gi.get(s, []):
                group_E.setdefault(gi, E_h)
    # 已解/partial 组的 E 权威覆盖
    for k, rec in list(sb.get("full", {}).items()) + list(sb.get("solved", {}).items()) \
            + list(sb.get("partial", {}).items()):
        group_E[int(k)] = rec["E"]

    # E -> [(gi, slabs)]（E 复用多代并存）
    group_slabs = defaultdict(list)
    for gi, E in group_E.items():
        group_slabs[E].append((gi, [(s["disk"], s["phys"])
                                    for s in gj["groups"][gi]["slabs"]]))

    # 绑定状态按 E 键（与追踪/solve_bind 语义一致）
    binding = {}
    for k, rec in list(sb.get("full", {}).items()) + list(sb.get("solved", {}).items()):
        binding[rec["E"]] = {int(c): tuple(s) for c, s in rec["colmap"].items()}

    sys.path.insert(0, ROOT)
    from ssrecover.engine import RecoveryEngine
    from ssrecover.rawdisk import RawDevice
    engine = RecoveryEngine(error_sink=lambda rec: None)
    pool = engine.scan_local_pool()
    path_map = {d.disk_id: d.device_path for d in pool.disks}
    pstart = {d.disk_id: d.partition_start for d in pool.disks}
    dev = {}
    cache = {}

    def chunk_of(slab, rin):
        key = (tuple(slab), rin)
        if key in cache:
            return cache[key]
        dk, ph = slab
        off = pstart[dk] + (ph + 2) * SLAB + rin * CHUNK
        try:
            if dk not in dev:
                dev[dk] = RawDevice(path_map[dk])
            b = dev[dk].read(off, CHUNK)
            b = b if len(b) == CHUNK else b + b"\x00" * (CHUNK - len(b))
        except OSError:
            b = b"\x00" * CHUNK
        if len(cache) > 4096:
            cache.clear()
        cache[key] = b
        return b

    # 目标：有 mp4/mkv 引用且头组尚未完整绑定的文件
    targets = []
    seen = set()
    for e in deleted:
        ext = e["name"].rsplit(".", 1)[-1].lower()
        if ext not in ("mp4", "mkv"):
            continue
        lcn0 = e["lcn_runs"][0][0]
        E_h = ((VOL_BASE + lcn0 * MB) // GB) * GVB
        if E_h not in group_slabs:
            continue
        # 头组尚未完整绑定（按 E 键检查）即为目标
        if len(binding.get(E_h, {})) >= NCOLS:
            continue
        if e["ref"] in seen:
            continue
        seen.add(e["ref"])
        targets.append(e)
    log(f"== 流式追踪：目标文件 {len(targets)}（mp4/mkv，头组未完整绑定）==")

    t0 = time.time()
    all_new = {}
    for ti, e in enumerate(targets):
        if ti % 5 == 0:
            log(f"  [{ti}/{len(targets)}] 已绑定组 {len(all_new)}  用时 "
                f"{time.time()-t0:.0f}s")
        log(f"  {e['name'][:50]}")
        try:
            new = track_file(e, VOL_BASE, chunk_of, group_slabs, binding)
        except Exception as ex:
            import traceback
            log(f"    !! 异常: {type(ex).__name__}: {ex}")
            new = {}
        for E, cm in new.items():
            all_new.setdefault(E, {}).update(cm)
            binding.setdefault(E, {}).update(cm)

    # 输出：绑定 slab 集合反查聚类组号；部分绑定也输出（供提取器补列）
    out = dict(solved={}, partial_bind={})
    for E, cm in sorted(all_new.items()):
        if not cm:
            continue
        sset = {tuple(s) for s in cm.values()}
        match = [gi for gi, slabs in group_slabs.get(E, [])
                 if {tuple(s) for s in slabs} == sset]
        rec = dict(colmap={str(c): list(s) for c, s in cm.items()},
                   E=E, src="stream")
        if len(cm) == NCOLS and len(match) == 1:
            out["solved"][str(match[0])] = dict(rec, score=9)
        elif len(match) == 1:
            out["partial_bind"][str(match[0])] = rec
        else:
            log(f"  !! E{E} 绑定 slab 集不匹配唯一聚类组（match={match}）→ 丢弃")
    json.dump(out, open(os.path.join(OUT, "group_maps_stream.json"), "w",
                        encoding="utf-8"), ensure_ascii=False, indent=1)
    log(f"\n== 追踪完成：新增绑定 {sum(len(c) for c in all_new.values())} 列 / "
        f"完整组 {len(out['solved'])} / 部分绑定 {len(out['partial_bind'])} ==")
    log("[+] tools/out/group_maps_stream.json")


if __name__ == "__main__":
    main()


# ------------------------------------------------ SEI pic_timing 判别器
# au_cpb_removal_delay_minus1：解码序帧计数器，正常段每帧 +1，u(16) 到
# 65535 饱和冻结（不回绕）；比 POC（8 位、256 帧回绕、B 帧锯齿）强一个
# 数量级。位宽由 SPS VUI 决定，本类样本实测均为 u(16)+u(8)（payload 3 字节）。

def parse_pic_timing_nal(nal):
    """PREFIX_SEI(type39) → 第一个 pic_timing(type1) 的
    (au_cpb_removal_delay_minus1, pic_dpb_output_delay)；无则 None。"""
    if len(nal) < 2 or (nal[0] >> 1) & 0x3F != 39:
        return None
    out = bytearray()
    zeros = 0
    for b in nal[2:]:                      # 去 emulation prevention
        if zeros == 2 and b == 0x03:
            zeros = 0
            continue
        zeros = zeros + 1 if b == 0 else 0
        out.append(b)
    rbsp = bytes(out)
    pos, n = 0, len(rbsp)
    while pos < n:
        ptype = 0
        while pos < n and rbsp[pos] == 0xFF:
            ptype += 255
            pos += 1
        if pos >= n:
            break
        ptype += rbsp[pos]; pos += 1
        psize = 0
        while pos < n and rbsp[pos] == 0xFF:
            psize += 255
            pos += 1
        if pos >= n:
            break
        psize += rbsp[pos]; pos += 1
        if pos + psize > n:
            break
        payload = rbsp[pos:pos + psize]
        pos += psize
        if ptype != 1 or psize < 3:
            continue
        v = int.from_bytes(payload[:2], "big")
        d = payload[2] if psize >= 3 else 0
        return v, d
    return None


def hevc_au_scan(buf, pos, ls, hard_end):
    """沿 length-prefix NAL 链采样 pic_timing au 序列。
    链断处（音轨/杂数据/错位）用 find_video_resync 跳接；跳接失败即停
    （错位流的 resync 落点 >64KB 半径 → 采样提前终止，本身就是判别信息）。
    返回 (au_list, dpb_list, resyncs)。"""
    from math import inf
    aus, dpbs = [], []
    resyncs = 0
    n = len(buf)
    while pos + ls + 2 <= hard_end:
        L = int.from_bytes(buf[pos:pos + ls], "big")
        ok = False
        if 2 <= L <= 16 * MB and pos + ls + L <= n:
            b0 = buf[pos + ls]
            if b0 < 0x80:
                t = (b0 >> 1) & 0x3F
                if (t <= 40 and pos + ls + 2 <= n
                        and (buf[pos + ls + 1] & 0x07) == 1):
                    ok = True
                    if t == 39:
                        r = parse_pic_timing_nal(buf[pos + ls:pos + ls + L])
                        if r:
                            aus.append(r[0])
                            dpbs.append(r[1])
                    pos += ls + L
                    continue
        if not ok:
            p2 = find_video_resync(buf, pos + 1, ls, "h265")
            if p2 is None or p2 >= hard_end:
                break
            resyncs += 1
            pos = p2
            if resyncs > 64:
                break
    return aus, dpbs, resyncs


def au_score(aus):
    """pic_timing au 判据。返回 (score, mode)。
    mode='normal'：非冻结段；'frozen'：全 65535（判据回退）；'insufficient'：样本不足。
    au 是解码序帧计数器：正常流相邻差**恒为 1**（实测 450-1000 样本零坏差）；
    容忍仅 3 类：d=0（流首 IDR 后双帧）/ 真回绕（a=65535,b=0）/ 极小抖动。
    任何其他差值（跳帧缺口如 3→50、乱序如 8→7）= 错列特征，bad≥1 即判死。
    score = 1 - bad/tot；score==1.0 ⟺ bad==0。"""
    if len(aus) < 3:
        return 0.0, "insufficient"
    if all(a == 0xFFFF for a in aus):
        return 0.0, "frozen"
    bad = tot = 0
    for a, b in zip(aus, aus[1:]):
        d = (b - a) & 0xFFFF
        tot += 1
        if d == 1:
            continue
        if d == 0xFFFF and a == 0xFFFF:
            continue                          # 真·回绕 65535→0
        if d == 0:
            continue                          # 流首双帧 au=0
        if d in (2, 3):
            continue                          # 极小抖动（实测未出现，保守容忍）
        bad += 1                              # 缺口/乱序 → 错列
    return 1 - bad / max(1, tot), "normal"


def au_longest_run(aus):
    """返回 au 序列中最长的连续“良好差分”段长度（单位：差分个数）。
    良好差分 = d∈{1,2,3,0} 或 真回绕(65535→0)；其余（文件边界 au 归零、
    错列乱序/缺口）视为断点。用途：chain 缓冲区跨多文件时，每个文件边界
    会产生 1 个坏差分使全局 score<1.0，但正确列映射下每个文件内部仍有
    数百帧的连续 +1 段；错列则每段只有 1-3 帧（每 256KB 块≈1 帧）。
    阈值取 12：远大于错列段长，远小于正常文件内段长。"""
    best = cur = 0
    for a, b in zip(aus, aus[1:]):
        d = (b - a) & 0xFFFF
        if d == 1 or d == 0 or d in (2, 3) or (d == 0xFFFF and a == 0xFFFF):
            cur += 1
            if cur > best:
                best = cur
        else:
            cur = 0
    return best


SEI_PT_PAT = bytes([0x4E, 0x01, 0x01, 0x03])
"""pic_timing SEI NAL 特征（含 length-prefix 4B 时共 12B）：
  [00 00 00 08] 4E 01 01 03 [au_hi au_lo dpb] 80
校验四重：length==8 / NAL 头 tid 位 / ptype=1+psize=3 / 尾字节 0x80。
DJI mdat 每帧后夹杂轨（假长度），链式遍历每帧需一次 resync 且上限 64 次
（实测 64MB 仅采到 8 样本即断）→ 改盲扫，不依赖链连续性。"""


def hevc_au_scan_blind(buf, ls=4):
    """全窗口盲扫 pic_timing SEI，返回 (au_list, dpb_list)。
    au=0 且 dpb<=3 时 payload 00 00 0x 需转义（NAL 长 9）——仅流首帧，
    中段 au>0 无转义，L==8 校验在恢复窗口内成立。"""
    aus, dpbs = [], []
    pos, n = 0, len(buf)
    find = buf.find
    while True:
        i = find(SEI_PT_PAT, pos)
        if i < 0 or i + 8 > n:
            break
        pos = i + 1
        if i >= ls:
            L = int.from_bytes(buf[i - ls:i], "big")
            if L != 8:
                continue
        au = int.from_bytes(buf[i + 4:i + 6], "big")
        dpb = buf[i + 6]
        if buf[i + 7] != 0x80:             # rbsp trailing bits 校验
            continue
        aus.append(au)
        dpbs.append(dpb)
    return aus, dpbs


# ------------------------------------------------ MKV 块级 timecode 判据
# SimpleBlock/Block 头 = track VINT + rel_tc(int16 有符号, 相对所属 Cluster
# Timecode) + flags。音频 track 无重排 → 流序 abs_tc = cluster_tc + rel_tc
# 严格等差（21ms@48kHz）；错列把 256KB 块整体搬走 → 块内 ~500 个音频块的
# tc 在流序中大跳变 → EBML 层立即可见（解码层无关，h264 也适用）。
# 视频 track 按"显示序"存储（B 帧乱序）→ 流序差分天然不均匀，不作为判据。

def mkv_block_tc_scan(stream):
    """遍历 Cluster → SimpleBlock/Block，按 track 收集流序绝对时间戳
    abs_tc = cluster_tc + rel_tc。返回 {track: [abs_tc,...]}。
    （仅容器层解析；EBML 断处即停——断链本身由上层 mkv_chain 判据处理。）"""
    seg = mkv_segment_start(stream)
    if seg is None:
        return {}
    tracks = defaultdict(list)
    pos, n = seg, len(stream)
    cluster_tc = None
    while pos + 4 <= n:
        r = _vint(stream, pos)
        if not r:
            break
        idv, ilen = r
        r2 = _vint(stream, pos + ilen)
        if not r2:
            break
        sz, slen = r2
        pos += ilen + slen
        if idv == 0x0F43B675:                       # Cluster
            inner_end = min(pos + sz, n) if sz else n
            ipos = pos
            cluster_tc = None
            while ipos < inner_end:
                r = _vint(stream, ipos)
                if not r:
                    break
                idv2, ilen2 = r
                r2 = _vint(stream, ipos + ilen2)
                if not r2:
                    break
                sz2, slen2 = r2
                ipos += ilen2 + slen2
                if idv2 == 0x67 and 2 <= sz2 <= 4:   # Timecode（绝对 ms）
                    cluster_tc = int.from_bytes(
                        stream[ipos:ipos + sz2], "big")
                elif idv2 in (0x23, 0x21) and cluster_tc is not None:
                    # SimpleBlock(0xA3)/Block(0xA1) 剥离 marker 后
                    blk = stream[ipos:ipos + sz2]
                    r3 = _vint(blk, 0)
                    if r3:
                        tn, tln = r3
                        if tln + 3 <= len(blk):
                            rel = int.from_bytes(blk[tln:tln + 2],
                                                 "big", signed=True)
                            tracks[tn].append(cluster_tc + rel)
                if ipos + sz2 > inner_end:
                    break
                ipos += sz2
            pos = inner_end if inner_end < n else n
        else:
            if pos + sz > n:
                break
            pos += sz
    return dict(tracks)


def block_tc_score(tracks):
    """块级 tc 判据：取各 track 流序差分的最优者（音频 track 正常时≈1.0）。
    返回 (score, track, samples)；样本 <8 → (0.0, None, n)。"""
    best = (0.0, None, 0)
    for tn, seq in tracks.items():
        if len(seq) < 8:
            continue
        good = tot = 0
        for a, b in zip(seq, seq[1:]):
            d = b - a
            tot += 1
            if 0 <= d <= 100:                   # 帧间隔量级（21/33ms）
                good += 1
        s = good / max(1, tot)
        if s > best[0]:
            best = (s, tn, len(seq))
    return best


def mkv_tc_scan(stream, start=0):
    """从 start 起扫描 Cluster，返回 (cluster_tcs, tracks)。
    cluster_tcs = [Cluster Timecode 绝对毫秒]；tracks = {track: [abs_tc=cluster_tc+rel_tc]}。
    与 mkv_block_tc_scan 同解析逻辑，但可从任意字节位置（边界 pending）起步，
    且同时收集 Cluster 层 TC 供联合判据使用。EBML 断处即停。"""
    cluster_tcs = []
    tracks = defaultdict(list)
    pos, n = start, len(stream)
    cluster_tc = None
    while pos + 4 <= n:
        r = _vint(stream, pos)
        if not r:
            break
        idv, ilen = r
        r2 = _vint(stream, pos + ilen)
        if not r2:
            break
        sz, slen = r2
        pos += ilen + slen
        if idv == 0x0F43B675:                       # Cluster
            inner_end = min(pos + sz, n) if sz else n
            ipos = pos
            cluster_tc = None
            while ipos + 4 <= inner_end:
                r = _vint(stream, ipos)
                if not r:
                    break
                idv2, ilen2 = r
                r2 = _vint(stream, ipos + ilen2)
                if not r2:
                    break
                sz2, slen2 = r2
                ipos += ilen2 + slen2
                if idv2 == 0x67 and 2 <= sz2 <= 4:   # Timecode（绝对 ms）
                    cluster_tc = int.from_bytes(
                        stream[ipos:ipos + sz2], "big")
                    cluster_tcs.append(cluster_tc)
                elif idv2 in (0x23, 0x21) and cluster_tc is not None:
                    blk = stream[ipos:ipos + sz2]
                    r3 = _vint(blk, 0)
                    if r3:
                        tn, tln = r3
                        if tln + 3 <= len(blk):
                            rel = int.from_bytes(blk[tln:tln + 2],
                                                 "big", signed=True)
                            tracks[tn].append(cluster_tc + rel)
                if ipos + sz2 > inner_end:
                    break
                ipos += sz2
            pos = inner_end if inner_end < n else n
        else:
            if pos + sz > n:
                break
            pos += sz
    return cluster_tcs, dict(tracks)


def _tc_rate_score(seq, tol=1):
    """完美连续性 + 增长速率恒定性：相邻差分 d>0 且落在众数±tol。
    返回 (score, mode, n)；n<2 → (0.0, None, n)。score==1.0 ⟺ 零坏差。"""
    ds = [b - a for a, b in zip(seq, seq[1:])]
    if len(ds) < 2:
        return 0.0, None, len(seq)
    pos = [d for d in ds if d > 0]
    if not pos:
        return 0.0, None, len(seq)
    mode = Counter(pos).most_common(1)[0][0]
    good = sum(1 for d in ds if mode - tol <= d <= mode + tol)
    return good / len(ds), mode, len(seq)


def mkv_tc_joint_score(cluster_tcs, tracks, min_clus=2, min_block=8):
    """Cluster TC + SimpleBlock TC 联合判据。返回 (score, mode, detail)。

    - cluster 层：Cluster Timecode 是簇起始绝对毫秒，簇间隔=GOP 时长（随
      关键帧分布变化，非恒定帧率）→ 只要求**完美连续性**：相邻差分全正、
      <=30s（无回绕/文件边界大跳）。速率恒定不适用于此层。
    - block 层：SimpleBlock 流序 abs_tc 的**恒定速率**（按帧率决定）——音频
      track 严格等差 21/22ms@48kHz-1024，众数±1 邻域占比；视频显示序 B 帧
      重排会被此层自然淘汰。用 _tc_rate_score（要求 d>0 且落众数±1）。
    - joint = min(可用层分数)；某层样本不足则不参与。
    mode: 'joint' 两层都用 / 'cluster' / 'block' / 'insufficient'。
    """
    detail = {}
    layers = []
    if len(cluster_tcs) >= min_clus:
        ds = [b - a for a, b in zip(cluster_tcs, cluster_tcs[1:])]
        good = sum(1 for d in ds if 0 < d <= 30000)
        cs = good / len(ds)
        layers.append(cs)
        detail["cluster"] = dict(score=round(cs, 4), n=len(cluster_tcs),
                                 diffs=ds[:8])
    best_bs = 0.0
    best_info = None
    for tn, seq in tracks.items():
        bs, bmode, bn = _tc_rate_score(seq, tol=1)
        if bn >= min_block and bs > best_bs:
            best_bs, best_info = bs, dict(track=tn, score=round(bs, 4),
                                          mode=bmode, n=bn)
    if best_info:
        layers.append(best_bs)
        detail["block"] = best_info
    if not layers:
        return 0.0, "insufficient", detail
    mode = "joint" if len(layers) == 2 else ("cluster" if "cluster" in detail else "block")
    return min(layers), mode, detail
