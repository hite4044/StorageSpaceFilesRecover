# -*- coding: utf-8 -*-
"""moov 尾读求解器（solve_tail.py）：跨组大 MP4 的尾组列映射求解。

原理：DJI 录像 mp4 的 moov 在文件尾。头组已解时：
    mdat 数据起点 = 头块内 box 链读出
    mdat size     = mdat box 头（头块内读出）
    moov 起点文件偏移 = mdat 数据起点 + mdat size
moov 区域落在尾组内。对尾组聚类组做排列枚举：
    每个排列拼装 moov 起点至文件尾（或 moov_size 上限）的字节流
    → moov box 链解析（mvhd/trak/mdia/stbl 原子嵌套，结构自洽性）
    → 链完整走通且原子嵌套合法的排列 = 尾组列映射。

moov 的判别力：box 链每层原子有类型+尺寸嵌套约束，错误排列下原子
边界错位 256KB，链在一两层内断裂；正确排列可走完整 moov（几 MB）。
"""
import json
import os
import sys
import time
from collections import Counter, defaultdict
from itertools import permutations

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
CHUNK, MB, GB = 1 << 18, 1 << 20, 1 << 30
NCOLS, GVB = 5, 4
VOL_BASE = 0x2B77FF00000
SLAB = 1 << 28

log_f = open(os.path.join(OUT, "solve_tail.log"), "w", encoding="utf-8", buffering=1)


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


# ---------------------------------------------------------------- moov 解析
def box_walk(buf, start=0, depth=0, max_depth=4):
    """moov 的 box 链递归验证。
    返回 (成功原子数, 是否完整走通)。容器 box 递归验证其内部。"""
    CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts",
                  b"mvex", b"moof", b"traf", b"udta", b"ilst"}
    pos, n = start, len(buf)
    ok_boxes = 0
    complete = False
    while pos + 8 <= n:
        size = int.from_bytes(buf[pos:pos + 4], "big")
        typ = buf[pos + 4:pos + 8]
        if size == 1:
            if pos + 16 > n:
                return ok_boxes, False
            size = int.from_bytes(buf[pos + 8:pos + 16], "big")
            hdr = 16
        elif size == 0:
            return ok_boxes, True        # 延伸到文件尾的 box
        else:
            hdr = 8
        if size < hdr or pos + size > n:
            return ok_boxes, False       # 尺寸越界 = 断链
        if not typ.isascii() or not typ.isalnum():
            return ok_boxes, False
        pos += hdr
        if typ in CONTAINERS and depth < max_depth:
            sub_ok, sub_comp = box_walk(buf[pos:pos + size - hdr], 0,
                                        depth + 1, max_depth)
            if sub_ok == 0:
                return ok_boxes, False
            ok_boxes += sub_ok
        else:
            ok_boxes += 1
        pos += size - hdr
    complete = pos >= n - 8
    return ok_boxes, complete


# ---------------------------------------------------------------- 主流程
def main():
    sys.stdout = Tee(sys.stdout, log_f)
    sys.stderr = Tee(sys.stderr, log_f)
    import numpy as np
    from pathlib import Path

    gj = json.load(open(os.path.join(OUT, "xor0_groups.json"), encoding="utf-8"))
    scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))
    sb = json.load(open(os.path.join(OUT, "group_maps_solved.json"), encoding="utf-8"))

    colmaps = {}
    for k, rec in list(sb.get("full", {}).items()) + list(sb.get("solved", {}).items()):
        colmaps[int(k)] = {int(c): tuple(s) for c, s in rec["colmap"].items()}
    solved_E = {rec["E"] for rec in sb.get("full", {}).values()}
    solved_E |= {rec["E"] for rec in sb.get("solved", {}).values()}
    partial_E = {rec["E"]: int(k) for k, rec in sb.get("partial", {}).items()}

    # 聚类组：gi -> slabs；E -> [gi]
    slab2gi = defaultdict(list)
    group_slabs = {}
    for gi, g in enumerate(gj["groups"]):
        slabs = [(s["disk"], s["phys"]) for s in g["slabs"]]
        group_slabs[gi] = slabs
        for s in slabs:
            slab2gi[s].append(gi)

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
        if len(cache) > 8192:
            cache.clear()
        cache[key] = b
        return b

    def head_block_info(e):
        """头块内容与头簇 (E, rin)。"""
        lcn0 = e["lcn_runs"][0][0]
        voff = VOL_BASE + lcn0 * MB
        E_h, rin_h = (voff // GB) * GVB, (voff % GB) // MB
        return E_h, rin_h

    deleted = [e for e in scan["entries"]
               if e.get("deleted") and not e.get("is_dir") and e.get("size")
               and e.get("lcn_runs") and all(r[0] >= 0 for r in e["lcn_runs"])]

    # 目标：mp4 文件，头组已解（能读头块定位 mdat），但文件跨组且
    # 尾组未解
    targets = []
    for e in deleted:
        if not e["name"].lower().endswith(".mp4"):
            continue
        E_h, _ = head_block_info(e)
        if E_h not in solved_E:
            continue
        # 尾簇
        sz = e["size"]
        acc, tail_E = 0, None
        for r in e["lcn_runs"]:
            if acc + r[1] > sz // MB:
                tail_E = ((VOL_BASE + (r[0] + (sz // MB - acc)) * MB) // GB) * GVB
                break
            acc += r[1]
        if tail_E is None:
            tail_E = ((VOL_BASE + (e["lcn_runs"][-1][0] +
                                   (sz // MB - acc) - 0) * MB) // GB) * GVB
        if tail_E in solved_E:
            continue                     # 尾组已解
        if tail_E not in partial_E:
            continue
        targets.append((e, E_h, tail_E))
    log(f"== moov 尾读：目标 {len(targets)} 个 mp4（头组已解，尾组未解）==")

    out_solved = {}
    t0 = time.time()
    done_tail_E = set()
    for ti, (e, E_h, tail_E) in enumerate(targets):
        if tail_E in done_tail_E:
            continue
        done_tail_E.add(tail_E)
        gi_h = None
        for k, rec in list(sb.get("full", {}).items()) + list(sb.get("solved", {}).items()):
            if rec["E"] == E_h:
                gi_h = int(k)
                break
        if gi_h is None:
            continue
        colmap_h = colmaps[gi_h]
        sz = e["size"]

        # 1. 头块 → mdat 起点/尺寸 → moov 起点偏移
        lcn0 = e["lcn_runs"][0][0]
        voff = VOL_BASE + lcn0 * MB
        E_h2, rin_h = (voff // GB) * GVB, (voff % GB) // MB
        hb = chunk_of(colmap_h[(5 - rin_h) % 5], rin_h)   # dcols(rin_h)[0] 头块列
        pos, n = 0, len(hb)
        mdat_start_file = None
        mdat_size = None
        for _ in range(16):
            if pos + 8 > n:
                break
            size = int.from_bytes(hb[pos:pos + 4], "big")
            typ = hb[pos + 4:pos + 8]
            if size == 1 and pos + 16 <= n:
                size = int.from_bytes(hb[pos + 8:pos + 16], "big")
                hdr = 16
            else:
                hdr = 8
            if size == 0:
                break
            if pos + size > n:
                if typ == b"mdat":
                    mdat_start_file = voff % GB + pos + hdr
                    mdat_size = size
                break
            if not typ.isascii() or not typ.isalnum():
                break
            pos += size
        if mdat_start_file is None:
            log(f"  [{ti}] {e['name'][:40]}: 头块 mdat 未定位 → 跳过")
            continue
        moov_off_file = mdat_start_file + mdat_size
        moov_len = min(sz - (moov_off_file - (voff % GB)), 8 * MB)
        log(f"  [{ti}] {e['name'][:40]}: mdat@{mdat_start_file/1e9:.2f}GB "
            f"size={mdat_size/1e6:.0f}MB → moov@文件偏移 "
            f"{moov_off_file - (voff % GB):.0f}B（组内）尾组 E{tail_E}")

        # 2. moov 区域的块位置
        # 尾组基：组基 E = tail_E → 组虚拟起点 = (tail_E / GVB) * GB
        gstart = (tail_E // GVB) * GB
        rin0 = (moov_off_file - (voff % GB) - (moov_off_file - (voff % GB)) % MB) // MB
        # moov 起点的组内偏移（字节）
        off_in_group = (moov_off_file - (voff % GB)) - (tail_E // GVB) * GB
        rin_m = off_in_group // MB
        j0 = (off_in_group % MB) // CHUNK
        # moov 覆盖的行数
        nrows = (moov_len + MB - 1) // MB + 1
        # 该组的引用排列：头锚（若有）
        gslabs = group_slabs[partial_E[tail_E]]
        # 列锚：partial 组的 cols 记录
        anch = {}
        rec_p = sb["partial"].get(str(partial_E[tail_E]), {})
        # partial 记录只有 cols 列表无 slab——从 magic 锚重建太重；
        # 直接全排列（24 种上限）
        freecols = list(range(NCOLS))
        used_slabs = []
        best = None
        best_score = -1
        cnt = 0
        for perm in permutations(gslabs):
            cand = {c: s for c, s in zip(freecols, perm)}
            # 拼装 moov 区域：行 rin_m 起 nrows 行 × 4 数据块（列轮转）
            parts = []
            fpos = off_in_group
            for r in range(rin_m, min(rin_m + nrows, 1024)):
                dcols = [(4 - r) % 5 for _ in range(0)]
                pcol = (4 - r) % 5
                for j in range(4):
                    col = (pcol + 1 + j) % 5
                    s = cand[col]
                    b = chunk_of(s, r)
                    parts.append(b)
            stream = b"".join(parts)
            skip = (moov_off_file - (voff % GB)) - ((tail_E // GVB) * GB) - rin_m * MB
            stream = stream[skip:skip + moov_len]
            if len(stream) < 1024:
                continue
            nb, comp = box_walk(stream, 0, 0, 4)
            score = nb + (100 if comp else 0)
            cnt += 1
            if score > best_score:
                best, best_score = cand, score
                if comp and nb > 50:
                    break                    # 完整走通 = 强信号，提前停
        log(f"      排列 {cnt} 个，最佳 score={best_score}")
        if best is not None and best_score >= 30:
            gi_t = partial_E[tail_E]
            out_solved[str(gi_t)] = dict(
                colmap={str(c): list(s) for c, s in best.items()},
                score=min(best_score, 99), E=tail_E, src="moov-tail")
            log(f"      ✓ 尾组 E{tail_E} 求解成功")
        else:
            log(f"      ✗ 尾组 E{tail_E} 未求解")

    json.dump(dict(solved=out_solved),
              open(os.path.join(OUT, "group_maps_tail.json"), "w",
                   encoding="utf-8"), ensure_ascii=False, indent=1)
    log(f"\n== 完成：尾组求解 {len(out_solved)} / {len(done_tail_E)} ==")
    log("[+] tools/out/group_maps_tail.json")


if __name__ == "__main__":
    main()
