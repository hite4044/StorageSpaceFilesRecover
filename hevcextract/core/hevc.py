"""HEVC/H.264 NAL 判据纯函数库。

判据函数移植自 tools/stream_bind.py（本项目沉淀的码流判据库，见
docs/任务-sei-au-delay判别.md）：nal_chain / probe_length_size /
find_video_resync / BitReader / hevc_slice_poc_lsb / parse_pic_timing_nal /
SEI_PT_PAT / au_score / au_longest_run。按本工具需要做了参数化
（resync 半径可配），并新增 probe_annexb（AnnexB 链探测）与
parse_sps（从流内 SPS 读分辨率等基本信息）。
"""
from __future__ import annotations

MB = 1 << 20

# pic_timing SEI NAL 特征（含 4B length-prefix 时共 12B）：
#   [00 00 00 08] 4E 01 01 03 [au_hi au_lo dpb] 80
# 四重校验：length==8 / NAL 头 4E01 / ptype=1+psize=3 / 尾字节 0x80
SEI_PT_PAT = bytes([0x4E, 0x01, 0x01, 0x03])


# ---------------------------------------------------------------- NAL 链
def nal_chain(buf, pos, ls, codec, hard_end):
    """在 buf[pos:hard_end] 内走 length-prefixed NAL 链。
    返回 (合法 NAL 数, 停止位置, 类型列表)。[移植自 stream_bind]"""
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


def probe_length_size(buf, pos0, hard_end):
    """在锚定块内探测 NAL 长度前缀字节数、编码类型与起始偏移。
    mdat 数据前可能有封装私有字节（实测 DJI 在 mdat+4 才有第一个长度
    前缀），故搜索多个起始偏移，取链走得最远的组合。[移植自 stream_bind]
    返回 (score, length_size, codec, steps, off) 或 None。"""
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
    return best


def find_video_resync(buf, pos, ls, codec, radius=64 * 1024):
    """在音频/非视频数据后搜索下一个能延续 ≥2 NAL 的起点。步进 1 字节。
    正常音视频交错的音频 sample 只有 KB 量级：radius 内找不到 = 数据
    缺失/错位。[移植自 stream_bind，半径参数化]"""
    limit = min(len(buf), pos + radius)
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
                    # 只验证再走 1 个 NAL（2 步门槛）
                    if q + ls + 2 <= len(buf):
                        L2 = int.from_bytes(buf[q:q + ls], "big")
                        if 2 <= L2 <= 16 * MB and q + ls + L2 <= len(buf):
                            b0 = buf[q + ls]
                            if b0 < 0x80:
                                if codec == "h265":
                                    t2 = (b0 >> 1) & 0x3F
                                    if t2 <= 40 and (q + ls + 2 <= len(buf)
                                                     and (buf[q + ls + 1] & 0x07) == 1):
                                        steps += 1
                                else:
                                    t2 = b0 & 0x1F
                                    if 1 <= t2 <= 12:
                                        steps += 1
                    if steps >= 2:
                        return p
        p += 1
    return None


def probe_annexb(buf, pos0, hard_end, min_steps=3):
    """AnnexB（00 00 01 / 00 00 00 01 起始码）链探测。
    返回 (steps, codec, first_start_rel) 或 None。用于 length-prefix
    探测失败时的退化路径（个别封装把 AnnexB 直接放进 mdat）。"""
    n = hard_end
    for codec in ("h265", "h264"):
        steps, first = 0, None
        i = pos0
        find = buf.find
        while i + 3 <= n:
            j = find(b"\x00\x00\x01", i, n)
            if j < 0:
                break
            start = j + 3
            if start < n and buf[start - 1] == 0:   # 4 字节起始码（j 命中的是后 3 字节）
                start = j + 2
            if start >= n:
                break
            b0 = buf[start]
            ok = False
            if b0 < 0x80:
                if codec == "h265":
                    t = (b0 >> 1) & 0x3F
                    ok = t <= 40 and start + 1 < n and (buf[start + 1] & 0x07) == 1
                else:
                    t = b0 & 0x1F
                    ok = 1 <= t <= 9
            if ok:
                if first is None:
                    first = j
                steps += 1
            # 无论合法与否都跳过这个起始码，避免同一点死循环
            i = j + 3
            if steps >= min_steps:
                break
        if steps >= min_steps and first is not None:
            return steps, codec, first
    return None


# ---------------------------------------------------------------- 位读取
class BitReader:
    """MSB-first 位读取（HEVC slice header / SPS 用）。[移植自 stream_bind]"""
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
    separate_colour_plane=0、dependent_slice_segments=0。[移植自 stream_bind]"""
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


def poc_score_from_samples(samples, log2_hint=None):
    """POC 判据（数据来源改为提取时逐帧采样的 [(nt, nal)] 列表，
    判据本身同 stream_bind.hevc_poc_score）：相邻 VCL 帧 POC lsb 差
    （回绕归一）≤16 的占比。返回 (score, log2, used)。"""
    cands = (log2_hint,) if log2_hint else (8, 10, 12, 16)
    best = (0.0, None, 0)
    for log2 in cands:
        pocs = []
        for nt, nal in samples:
            poc, _ = hevc_slice_poc_lsb(nal, nt, log2)
            if poc == "err" or poc is None:
                continue
            pocs.append(poc)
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
            best = (score, log2, len(pocs))
    return best


# ---------------------------------------------------------------- pic_timing
def parse_pic_timing_nal(nal):
    """PREFIX_SEI(type39) → 第一个 pic_timing(type1) 的
    (au_cpb_removal_delay_minus1, pic_dpb_output_delay)；无则 None。
    [移植自 stream_bind]"""
    if len(nal) < 2 or (nal[0] >> 1) & 0x3F != 39:
        return None
    rbsp = unescape_rbsp(nal)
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


def unescape_rbsp(nal):
    """去 emulation prevention（00 00 03 → 00 00）。"""
    out = bytearray()
    zeros = 0
    for b in nal[2:]:
        if zeros == 2 and b == 0x03:
            zeros = 0
            continue
        zeros = zeros + 1 if b == 0 else 0
        out.append(b)
    return bytes(out)


def au_score(aus):
    """pic_timing au 判据。返回 (score, mode)。
    au 是解码序帧计数器：正常流相邻差恒为 1（实测 450-1000 样本零坏差）；
    容忍仅 3 类：d=0（流首 IDR 后双帧）/ 真回绕（a=65535,b=0）/ 极小抖动。
    score=1.0 ⟺ bad==0。[移植自 stream_bind]"""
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
    """au 序列中最长的连续"良好差分"段长度（单位：差分个数）。
    良好差分 = d∈{1,2,3,0} 或 真回绕。[移植自 stream_bind]"""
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


# ---------------------------------------------------------------- SPS
def parse_sps(nal):
    """HEVC SPS（type 33）→ 基本信息 dict 或 None。
    只走位到所需字段（H.265 §7.3.2.2）：宽/高（含 conformance window
    裁剪）、luma 位深、log2_max_pic_order_cnt_lsb（喂 POC 判据）。"""
    if len(nal) < 6 or (nal[0] >> 1) & 0x3F != 33:
        return None
    br = BitReader(unescape_rbsp(nal))
    try:
        br.u(4)                                 # sps_video_parameter_set_id
        max_sub = br.u(3) + 1
        br.u(1)                                 # temporal_id_nesting_flag
        _skip_profile_tier_level(br, max_sub)
        br.ue()                                 # sps_seq_parameter_set_id
        cfidc = br.ue()                         # chroma_format_idc
        if cfidc == 3:
            br.u(1)                             # separate_colour_plane_flag
        w = br.ue()
        h = br.ue()
        crop_x = crop_w = crop_y = crop_h = 0
        if br.u(1):                             # conformance_window_flag
            crop_x = br.ue()
            crop_w = br.ue()
            crop_y = br.ue()
            crop_h = br.ue()
        bd_l = br.ue() + 8                      # bit_depth_luma_minus8
        br.ue()                                 # bit_depth_chroma_minus8
        log2_poc = br.ue() + 4                  # log2_max_pic_order_cnt_lsb_minus4
        sub_w, sub_h = {0: (1, 1), 1: (2, 2), 2: (2, 1), 3: (1, 1)}.get(
            cfidc, (2, 2))
        width = w - (crop_x + crop_w) * sub_w
        height = h - (crop_y + crop_h) * sub_h
        if width <= 0 or height <= 0:
            return None
        return {"width": width, "height": height,
                "bit_depth_luma": bd_l, "log2_max_poc_lsb": log2_poc}
    except (ValueError, IndexError):
        return None


def _skip_profile_tier_level(br, max_sub_layers):
    """跳过 profile_tier_level(maxNumSubLayersMinus1) 全部字段。"""
    br.u(2)                                     # general_profile_space
    br.u(1)                                     # general_tier_flag
    br.u(5)                                     # general_profile_idc
    br.u(32)                                    # compatibility flags
    br.u(48)                                    # 4 源标志 + 43 reserved + inbld
    br.u(8)                                     # general_level_idc
    m1 = max_sub_layers - 1
    if m1 > 0:
        present = [(br.u(1), br.u(1)) for _ in range(m1)]
        for _ in range(8 - max_sub_layers):
            br.u(2)                             # reserved_zero_2bits
        for p, l in present:
            if p:                               # sub-layer profile（88+16 bits）
                br.u(2 + 1 + 5 + 32 + 48)       # 88 bits，同 general 部分
                br.u(16)                        # sub_layer_reserved_zero_16bits
            if l:
                br.u(8)                         # sub_layer_level_idc
