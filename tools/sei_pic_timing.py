# -*- coding: utf-8 -*-
"""sei_pic_timing.py — 从 HEVC AnnexB 流解析 pic_timing SEI 的
au_cpb_removal_delay_minus1 序列，验证其作为"解码序帧计数器"的判别力。

用法: python tools/sei_pic_timing.py <流文件> [采样次数] [每次MB]
"""
import sys, os

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# ---------- BitReader（同 stream_bind.py） ----------
class BitReader:
    def __init__(self, data):
        self.d = data
        self.p = 0                     # bit 位置

    def u(self, n):
        v = 0
        for _ in range(n):
            byte = self.d[self.p >> 3]
            bit = (byte >> (7 - (self.p & 7))) & 1
            v = (v << 1) | bit
            self.p += 1
        return v


def unescape_rbsp(ebsp):
    """去除 emulation prevention 0x03（00 00 03 → 00 00）。"""
    out = bytearray()
    i = 0
    n = len(ebsp)
    zeros = 0
    while i < n:
        b = ebsp[i]
        if zeros == 2 and b == 0x03:
            zeros = 0
            i += 1
            continue
        if b == 0:
            zeros += 1
        else:
            zeros = 0
        out.append(b)
        i += 1
    return bytes(out)


def iter_annexb_nals(data):
    """AnnexB 起始码扫描，产出 (offset, nal含头)。"""
    pos = 0
    n = len(data)
    find = data.find
    sc = b"\x00\x00\x01"
    while pos < n - 4:
        i = find(sc, pos)
        if i < 0:
            return
        start = i + 3
        j = find(sc, start)
        if j < 0:
            end = n
        else:
            # 回退多余的 0（00 00 00 01 起始码）
            end = j
            while end > start and data[end - 1] == 0:
                end -= 1
        if end > start:
            yield i, data[start:end]
        pos = start


def parse_pic_timing(nal):
    """PREFIX_SEI(type39) 里找 pic_timing(type1)，返回
    (au_cpb_removal_delay_minus1, pic_dpb_output_delay) 或 None。"""
    if len(nal) < 2 or (nal[0] >> 1) & 0x3F != 39:
        return None
    rbsp = unescape_rbsp(nal[2:])
    pos = 0
    n = len(rbsp)
    while pos < n:
        # payload type（ff 扩展）
        ptype = 0
        while pos < n and rbsp[pos] == 0xFF:
            ptype += 255
            pos += 1
        if pos >= n:
            break
        ptype += rbsp[pos]; pos += 1
        # payload size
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
        if ptype != 1 or psize < 2:
            continue                     # 只取 pic_timing
        br = BitReader(payload)
        au = br.u(16)                    # au_cpb_removal_delay_minus1 (SPS: len15 → u16)
        dpb = br.u(8)                    # pic_dpb_output_delay (len7 → u8)
        return au, dpb
    return None


def scan_stream(path, windows):
    """windows: [(offset, nbytes)] 对各窗口解析 SEI pic_timing。"""
    res = {}
    with open(path, "rb") as f:
        for off, nb in windows:
            f.seek(off)
            data = f.read(nb)
            seq = []
            for _, nal in iter_annexb_nals(data):
                r = parse_pic_timing(nal)
                if r is not None:
                    seq.append(r)
            res[off] = seq
    return res


def main():
    path = sys.argv[1]
    wins = [(0, 6 << 20), (128 << 20, 6 << 20), (400 << 20, 6 << 20)]
    sz = os.path.getsize(path)
    wins = [w for w in wins if w[0] + w[1] <= sz]
    res = scan_stream(path, wins)
    print(f"{os.path.basename(path)} ({sz/(1<<20):.0f}MB)")
    for off, seq in res.items():
        if not seq:
            print(f"  @0x{off:x}: 无 pic_timing SEI")
            continue
        aus = [a for a, d in seq]
        dpbs = [d for a, d in seq]
        # 递增检查
        inc = sum(1 for a, b in zip(aus, aus[1:]) if b == (a + 1) & 0xFFFF)
        wrap = sum(1 for a, b in zip(aus, aus[1:]) if b == 0 and a == 0xFFFF)
        print(f"  @0x{off:x}: {len(seq)} 帧  au首={aus[0]} au末={aus[-1]} "
              f"+1连续率={inc}/{max(1,len(seq)-1)} 回绕={wrap}")
        print(f"    dpb: min={min(dpbs)} max={max(dpbs)} 值集={sorted(set(dpbs))[:8]}")
        print(f"    au序列前12: {aus[:12]}")
        bad = [(i, a, b) for i, (a, b) in enumerate(zip(aus, aus[1:]))
               if b != (a + 1) & 0xFFFF]
        if bad:
            print(f"    非连续处(前5): {bad[:5]}")


if __name__ == "__main__":
    main()
