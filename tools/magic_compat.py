# -*- coding: utf-8 -*-
"""magic_compat — magic 索引混版兼容层（只读）。

content_index/disk_*.npz 由两个扫描器版本生成，flag 位定义不兼容：
  旧 scan_content_index.py (disk 191/193/194): jpg1 mkv2 tiff_le4 tiff_be8 par216 zip32 mp4=64
  新 scan_content_index2.py (其余盘):          jpg1 mkv2 dng/tiff4 zip8 par216 mp4=32

统一策略：在构建 magic_index 时，把旧版 flag64→新版32（mp4），flag32→新版8（zip），
flag8→新版4（tiff_be，作为 dng 的兼容），从而全工程按新版 EXT_MAGIC 查询即可。
按磁盘 ID 判定版本（OLD_INDEX_DISKS），避免误伤新版的 flag32(mp4)/flag8(zip)。
"""
from collections import defaultdict
import glob
import numpy as np
import os

# 旧版扫描器生成的磁盘（scan_content_index.py，08:57-09:04）
OLD_INDEX_DISKS = {191, 193, 194}


def normalize_flag(flag, disk_id):
    """把该盘的原始 mag 值归一到新版 EXT_MAGIC 位定义。"""
    if disk_id not in OLD_INDEX_DISKS or flag == 0:
        return flag
    # 旧版位 → 新版位
    out = 0
    if flag & 0x01: out |= 0x01   # jpg
    if flag & 0x02: out |= 0x02   # mkv
    if flag & 0x04: out |= 0x04   # tiff_le → dng
    if flag & 0x08: out |= 0x04   # tiff_be → dng(新版统一4)
    if flag & 0x10: out |= 0x10   # par2
    if flag & 0x20: out |= 0x08   # zip(旧32) → 新版8
    if flag & 0x40: out |= 0x20   # mp4(旧64) → 新版32
    return out


def build_magic_index(out_dir, exact=True):
    """构建 {(rin, flag) -> set(slab)}，flag 已归一到新版定义。

    exact=True：键用精确 flag 值（供 solve_bind/extract_session 用 get((rin,flag))）；
    exact=False：键用 (rin, 单个bit)，供 final_status 等按位查询用。
    返回 dict。
    """
    idx = defaultdict(set if not exact else list)
    for path in sorted(glob.glob(os.path.join(out_dir, "content_index", "disk_*.npz"))):
        d = np.load(path)
        dk = int(os.path.basename(path).split("_")[1].split(".")[0])
        slabs = d["slabs"]
        mag = d["mag"]
        for si, ph in enumerate(slabs):
            nz = np.nonzero(mag[si])[0]
            for rin in nz:
                raw = int(mag[si][rin])
                fl = normalize_flag(raw, dk)
                if not fl:
                    continue
                if exact:
                    idx[(int(rin), fl)].append((dk, int(ph)))
                else:
                    for bit in (1, 2, 4, 8, 16, 32):
                        if fl & bit:
                            idx[(int(rin), bit)].add((dk, int(ph)))
    return dict(idx)
