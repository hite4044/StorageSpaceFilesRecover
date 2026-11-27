# -*- coding: utf-8 -*-
"""链式锚定求解器（chain_anchor.py）。

背景：55 个中途 E 的组存在于聚类输出（v2 确认组集）中，数据完好，
但没有文件头魔数可锚——锚定盲区。本求解器用"流跨组边界的连续性"
把它们接回 E 序列：

  文件顺序写（482/484 单 run）→ 组序列 E_h, E_h+4, ... 连续。
  已解头组 A 的 colmap 已知 → A 尾部（末 4 行）拼出边界前的真实流。
  从 A 尾部 resync 找合法 NAL 链起点 → 走链到组边界 → 边界状态
  （干净 | NAL 跨界剩余 d 字节, 末 VCL POC）。
  候选组 B（无锚组）行 0 的 5 块 → 120 种列排列 → 在状态处延续
  ≥2 个合法 NAL 且 POC 锯齿连续 → 绑定。剩余 slab = col4（elimination）。

  错组/错排列下链必断——跨组边界的延续性带绝对位置约束，移位流在此
  必断（"同文件移位流"盲区的破解点）。

输出 tools/out/group_maps_chain.json（与 solved 同构，提取器并入）。
需要管理员（读盘）。
"""
import json
import os
import sys
import time
from collections import defaultdict, Counter
from itertools import permutations

import numpy as np

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
CHUNK, MB, GB = 1 << 18, 1 << 20, 1 << 30
NCOLS, GVB = 5, 4
VOL_BASE = 0x2B77FF00000
SLAB = 1 << 28
ROWS_TAIL = 4                    # A 尾部用于 walk 的行数

sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
from stream_bind import (find_mdat_start, probe_length_size, nal_chain,
                         find_video_resync, mkv_segment_start, mkv_chain)

log_f = open(os.path.join(OUT, "chain_anchor.log"), "w", encoding="utf-8",
             buffering=1)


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


def load_bindings():
    """E → colmap {col: slab}（已解组）。返回 (bindings, gi_of_E)。

    优先级：pocfix（POC 重裁决修复版）> tail（moov 验证 score=99）>
    solved（score>=2）。score<2 的 solved 组为弱验证（曾被同文件移位
    流欺骗），不作为链起点。"""
    def load(name):
        p = os.path.join(OUT, f"group_maps_{name}.json")
        if not os.path.exists(p):
            return {}
        return json.load(open(p, encoding="utf-8"))

    # 起点不排除 recheck 判死组：判死的是"colmap 错列"，但 XOR-0 组本身
    # 有效，walk 的内容级判据（POC/au/Timecode）会验证尾部——错 colmap
    # 自然走不出链，无需预设排除（预设排除反而丢 10 个关键跳板 E）。
    bindings = {}
    gi_of = {}
    for name in ("pocfix", "tail", "solved"):
        srcj = load(name)
        for k, rec in list(srcj.get("full", {}).items()) + \
                list(srcj.get("solved", {}).items()):
            # score=1 弱验证组也纳入：walk 的 POC/au 判据是内容级验证，
            # 错 colmap → 尾部垃圾 → walk 必失败 → 无害。
            E = rec.get("E")
            cm = {int(c): tuple(s) for c, s in rec["colmap"].items()}
            if len(cm) == NCOLS and E is not None and E not in bindings:
                bindings[E] = cm
                gi_of[E] = int(k)
    # rebuild 新确证的组作为额外链起点（优先级最高，覆盖旧错绑）
    # 含 rebuild_b（magic 混版修复后新解 28 组）——它们是大量中途组文件
    # 唯一可用的头 E 跳板，不纳入则这些文件的链根本无法起步。
    for name in ("rebuild_b", "rebuild", "recheck"):
        for k, rec in load(name).get("solved", {}).items():
            E = rec.get("E")
            cm = rec.get("colmap")
            if E is None or not cm or len(cm) != NCOLS:
                continue
            bindings[E] = {int(c): tuple(s) for c, s in cm.items()}
            gi_of[E] = int(k)
    return bindings, gi_of


def load_confirmed_unanchored(gi_of):
    """v2 确认组 - 已解组 = 无锚候选。返回 {gi: [5 slabs]}。"""
    gj = json.load(open(os.path.join(OUT, "xor0_groups.json"),
                        encoding="utf-8"))
    d = np.load(os.path.join(OUT, "fp_v2.npz"))
    keys, fpx = d["keys"], d["fpx"]
    key2i = {(int(a), int(b)): i for i, (a, b, s) in enumerate(keys.tolist())}
    solved_gis = set(gi_of.values())
    unanch = {}
    n_drop = 0
    for gi, g in enumerate(gj["groups"]):
        if gi in solved_gis:
            continue
        idxs = [key2i.get((int(s["disk"]), int(s["phys"]))) for s in g["slabs"]]
        if any(x is None for x in idxs):
            n_drop += 1
            continue
        if not all(int(np.bitwise_xor.reduce([fpx[x, ri] for x in idxs])) == 0
                   for ri in range(fpx.shape[1])):
            n_drop += 1
            continue                      # v2 复核丢回
        unanch[gi] = [(int(s["disk"]), int(s["phys"])) for s in g["slabs"]]
    log(f"无锚候选组 {len(unanch)}（v2 复核丢回/缺索引 {n_drop}）")
    return unanch


def main():
    sys.stdout = Tee(sys.stdout, log_f)
    sys.stderr = Tee(sys.stderr, log_f)
    t0 = time.time()
    from ssrecover.engine import RecoveryEngine
    from ssrecover.rawdisk import RawDevice

    bindings, gi_of = load_bindings()
    log(f"== 链式锚定：已解组 {len(bindings)} ==")
    unanch = load_confirmed_unanchored(gi_of)

    scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))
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
        if len(cache) > 20000:
            cache.clear()
        cache[key] = b
        return b

    # ------------------------------------------------ Phase 1: 行 0 缓存
    log("== Phase 1: 读无锚组行 0 ==")
    row0 = {}
    t1 = time.time()
    for gi, slabs in unanch.items():
        row0[gi] = [chunk_of(s, 0) for s in slabs]
        if len(row0) % 400 == 0:
            log(f"  {len(row0)}/{len(unanch)}  {time.time()-t1:.0f}s")
    # 已解组行 0（代际冲突检验）
    row0_solved = {}
    for E, cm in bindings.items():
        row0_solved[E] = [chunk_of(cm[c], 0) for c in range(NCOLS)]
    log(f"行 0 缓存完成 {time.time()-t1:.0f}s")

    # ------------------------------------------------ 文件与 E 序列
    deleted = [e for e in scan["entries"]
               if e.get("deleted") and e.get("size") and e.get("lcn_runs")
               and all(r[0] >= 0 for r in e["lcn_runs"])]
    by_head = defaultdict(list)
    n_img = 0
    for e in deleted:
        ext = e["name"].rsplit(".", 1)[-1].lower()
        if ext not in ("mp4", "mkv"):
            n_img += 1
            continue          # 图片无 mdat；同头 E 的三联拍各文件独立处理
        E_h = ((VOL_BASE + e["lcn_runs"][0][0] * MB) // GB) * GVB
        if E_h in bindings:
            by_head[E_h].append(e)
    log(f"视频文件（头组已解）{sum(len(v) for v in by_head.values())}，"
        f"跳过图片 {n_img}（{len(by_head)} 个头 E）")

    # 头块分析缓存：file ref → (ls, codec, mdat_start_off)
    head_info = {}

    def head_of(e):
        if e["ref"] in head_info:
            return head_info[e["ref"]]
        lcn0 = e["lcn_runs"][0][0]
        voff = VOL_BASE + lcn0 * MB
        E_h, rin_h = (voff // GB) * GVB, (voff % GB) // MB
        cm = bindings[E_h]
        hb = chunk_of(cm[(5 - rin_h) % 5], rin_h)
        ext = e["name"].rsplit(".", 1)[-1].lower()
        if ext == "mkv":
            from stream_bind import mkv_segment_start
            seg = mkv_segment_start(hb)
            info = None
            if seg is not None:
                info = dict(ls=4, codec="mkv",
                            mdat_file_off=(E_h // GVB) * GB + voff % GB + seg,
                            E_h=E_h, rin_h=rin_h)
            head_info[e["ref"]] = info
            return info
        m = find_mdat_start(hb)
        if m is None:
            head_info[e["ref"]] = None
            return None
        pr = probe_length_size(hb, m[0], len(hb))
        if pr is None:
            head_info[e["ref"]] = None
            return None
        _, ls, codec, _, moff = pr
        info = dict(ls=ls, codec=codec,
                    mdat_file_off=(E_h // GVB) * GB + voff % GB + m[0] + moff,
                    E_h=E_h, rin_h=rin_h)
        head_info[e["ref"]] = info
        return info

    # ------------------------------------------------ 边界 walk
    def walk_boundary(e, info, A_E, cur):
        """A 组尾部 walk → 边界状态列表。
        状态 = dict(pending=int 跨界字节数, last_poc=int|None, nals=int)"""
        cm = cur[A_E]
        sz = e["size"]
        lcn0 = e["lcn_runs"][0][0]
        file_start = VOL_BASE + lcn0 * MB
        # 边界虚拟地址 = A 组末尾
        g = A_E // GVB
        boundary_voff = (g + 1) * GB
        # 文件在边界处的流位置（mdat 内）
        bpos_stream = boundary_voff - info["mdat_file_off"]
        if bpos_stream <= 0 or bpos_stream > sz:
            return None
        # A 尾部：末 N 行流序拼装（mkv 的 Cluster 2-12MB，需 16 行
        # 才有足够 Cluster 起点；mp4 4 行足够）
        n_tail = 16 if info["codec"] == "mkv" else ROWS_TAIL
        parts = []
        for rin in range(1024 - n_tail, 1024):
            pcol = (4 - rin) % 5
            for j in range(4):
                parts.append(chunk_of(cm[(pcol + 1 + j) % 5], rin))
        tail = b"".join(parts)
        b_off = len(tail)                    # 边界在 tail 缓冲中的位置
        ls, codec = info["ls"], info["codec"]
        # A 组尾部 au 采样（跨组线性续接判据；mkv/mp4 通用）
        from stream_bind import hevc_au_scan_blind
        tail_aus, _tail_dpb = hevc_au_scan_blind(tail)
        tail_last_au = tail_aus[-1] if tail_aus else None
        states = {}
        if codec == "mkv":
            # mkv：Cluster ID（0x1F43B675）是天然重同步点；
            # Cluster Timecode（int16 ms）跨界必须延续——强判别
            from stream_bind import _vint
            import re as _re
            states_l = []
            for cpos in [m.start() for m in
                         _re.finditer(b"\x1f\x43\xb6\x75", tail)]:
                steps, end, cl, nb = mkv_chain(tail, cpos)
                if steps < 3 or cl < 1:
                    continue
                # 收集 walk 路径上各 Cluster 的 Timecode
                tcs = []
                q = cpos
                ok_walk = True
                while q + 8 <= len(tail):
                    r = _vint(tail, q)
                    if not r:
                        ok_walk = False
                        break
                    idv, ilen = r
                    r2 = _vint(tail, q + ilen)
                    if not r2:
                        ok_walk = False
                        break
                    szv, slen = r2
                    q += ilen + slen
                    if idv == 0x0F43B675:
                        cend = min(q + szv, len(tail))
                        ip = q
                        tc_here = None
                        while ip + 4 <= cend:
                            r3 = _vint(tail, ip)
                            if not r3:
                                break
                            idv2, ilen2 = r3
                            r4 = _vint(tail, ip + ilen2)
                            if not r4:
                                break
                            szv2, slen2 = r4
                            ip2 = ip + ilen2 + slen2
                            if idv2 == 0x67 and 2 <= szv2 <= 4:
                                tc_here = int.from_bytes(
                                    tail[ip2:ip2 + szv2], "big")
                                break
                            ip = ip2 + szv2
                        if tc_here is not None:
                            tcs.append(tc_here)
                        q = cend
                        continue
                    if q + szv > len(tail):
                        break
                    q += szv
                if not ok_walk or len(tcs) < 2:
                    continue
                bad = False
                for a, b in zip(tcs, tcs[1:]):
                    dd = (b - a) % 65536
                    if dd == 0 or dd > 30000:  # 回绕感知；簇间隔 0.1-30s
                        bad = True
                        break
                if bad:
                    continue                  # Timecode 断裂 = 假链
                q = end
                pending = 0
                r = _vint(tail, q) if q < len(tail) else None
                if r:
                    idv, ilen = r
                    r2 = _vint(tail, q + ilen)
                    if r2:
                        szv, slen = r2
                        L = ilen + slen + szv
                        if q + L > b_off:
                            pending = q + L - b_off
                states_l.append((pending, tcs[-1], steps))
            for pending, marker, steps in states_l:
                st = (pending, marker)
                states[st] = states.get(st, 0) + 1
        else:
            # 密集锚点：每 256KB 一个，64KB 半径 → 覆盖率 25%
            anchors = list(range(0, b_off - 0x8000, 0x40000)) or [0]
            for p in anchors:
                rs = find_video_resync(tail, p, ls, codec)
                if rs is None:
                    continue
                steps, end, types = nal_chain(tail, rs, ls, codec, len(tail))
                if steps < 3:
                    continue
                # walk 的 POC 锯齿一致性验证（真链的 VCL POC 连贯；假锚断裂）
                lp = None
                if codec == "h265":
                    from stream_bind import hevc_slice_poc_lsb
                    pocs = []
                    q = rs
                    while q + ls + 2 <= len(tail):
                        L = int.from_bytes(tail[q:q + ls], "big")
                        if L < 2 or q + ls + L > len(tail) or L > 16 * MB:
                            break
                        b0 = tail[q + ls]
                        nt = (b0 >> 1) & 0x3F
                        if nt <= 21:
                            poc, _ = hevc_slice_poc_lsb(tail[q + ls:q + ls + L],
                                                        nt, 8)
                            if poc == "err":
                                break
                            if poc is not None:
                                pocs.append(poc)
                        q += ls + L
                    if len(pocs) < 3:
                        continue
                    good = sum(1 for a, b in zip(pocs, pocs[1:])
                               if min((b - a) % 256, 256 - (b - a) % 256) <= 16)
                    if good < max(1, len(pocs) - 2):
                        continue                 # POC 断裂 = 假锚
                    lp = pocs[-1]
                # 末 NAL 跨界判定（大 NAL 跨越缓冲末端是常态——pending 机制处理）
                L = int.from_bytes(tail[end:end + ls], "big") \
                    if end + ls <= len(tail) else 0
                nal_end = end + ls + L if 2 <= L <= 16 * MB else None
                pending = (nal_end - b_off) if nal_end and nal_end > b_off else 0
                st = (pending, lp if lp is not None else -1)
                states[st] = states.get(st, 0) + 1
        out = []
        for st, cnt in states.items():
            pending, marker = st
            if codec == "mkv":
                out.append(dict(pending=pending, last_tc=marker,
                                last_poc=None, last_au=tail_last_au,
                                codec=codec, ls=ls))
            else:
                out.append(dict(pending=pending,
                                last_poc=None if marker < 0 else marker,
                                last_au=tail_last_au,
                                codec=codec, ls=ls))
        return out

    def check_candidate(state, chunks5, slabs_list, chunks_of_slabs=None):
        """候选组在边界状态处的延续检验（120 排列）。

        mp4：行 0 拼装，NAL 链延续 >=6 步 + 覆盖半行 + POC 锯齿连续。
        mkv：缓冲按 pending 动态扩展（跨界 Cluster 剩余可达 10MB+），
             Timecode 跨界连续预检前置（廉价），通过者再做全量平铺终检。
        返回通过的排列（col0..col3 的 slab 下标序列）或 None。"""
        pending = state["pending"]
        ls, codec = state["ls"], state["codec"]
        last_poc = state.get("last_poc")
        last_tc = state.get("last_tc")

        for c in chunks5:
            w = np.frombuffer(c, dtype="<u8")
            if np.count_nonzero(w) < 0.3 * w.size:
                return None

        if codec == "mkv":
            from stream_bind import mkv_chain, _vint
            if pending >= 12 * MB:
                return None
            rows_needed = pending // MB + 6
            # 预测版候选仅 ~5 个，无需 viable0 预检（物理块开头非元素边界会误杀）
            for perm in permutations(range(5), 4):
                colmap = {}
                used = set()
                for j, pi in enumerate(perm):
                    colmap[j] = slabs_list[pi]
                    used.add(slabs_list[pi])
                for s in slabs_list:
                    if s not in used:
                        colmap[4] = s
                parts = []
                for rin in range(rows_needed):
                    pcol = (4 - rin) % 5
                    for j in range(4):
                        parts.append(chunk_of(colmap[(pcol + 1 + j) % 5],
                                              rin))
                buf = b"".join(parts)
                if pending >= len(buf):
                    continue
                steps, end, cl, nb = mkv_chain(buf, pending)
                if steps < 12 or end < len(buf) // 2:
                    continue
                # ---- Block TC + Cluster TC 联合判据（完美连续 + 恒定速率）----
                # 从 pending 扫 Cluster TC 与 SimpleBlock abs_tc；两层联合：
                #   cluster 层：绝对毫秒全正差分 + 速率恒定（无文件边界大跳）；
                #   block 层：音频 track 流序 abs_tc 严格等差（21/22ms），
                #             众数±1 邻域占比；视频显示序 B 帧重排被自然淘汰。
                # 任一层样本充足却 <1.0 → 错列判死；均不足 → 交 mkv_chain 结构判据。
                from stream_bind import mkv_tc_scan, mkv_tc_joint_score
                cl_tcs, cl_tracks = mkv_tc_scan(buf, pending)
                jscore, jmode, jdetail = mkv_tc_joint_score(cl_tcs, cl_tracks)
                if jmode != "insufficient" and jscore < 1.0:
                    continue                       # 联合 TC 非完美连续 → 错列

                # 跨组 Cluster TC 续接：候选首簇 TC 须紧接 A 尾部 last_tc
                # （绝对毫秒线性；0..30s 合理簇间隔；文件边界处 A 尾 TC 可能缺失，
                #  此时 jmode 已由块层保证流内自洽，不强求续接）
                if last_tc is not None and cl_tcs:
                    dd = cl_tcs[0] - last_tc
                    if dd < 0 or dd > 30000:
                        continue
                return perm
            return None

        buf0 = b"".join(chunks5)
        MIN_COVER = len(buf0) // 2
        for perm in permutations(range(5), 4):
            buf = b"".join(chunks5[i] for i in perm)
            start = pending
            if start + ls + 2 > len(buf):
                continue
            steps, end, types = nal_chain(buf, start, ls, codec, len(buf))
            if steps < 6 or end < MIN_COVER:
                continue
            # ---- au 升为主判据（h265）----
            # 从 start(pending) 起的续接流盲扫 pic_timing SEI：零坏差(score==1.0,
            # 样本>=8) → 直接通过；au 明确判死(normal 但 score<1.0) → 拒绝
            # （POC 更弱，不能回退覆盖 au 的结论）；frozen/样本不足 → 回退 POC。
            if codec == "h265":
                from stream_bind import hevc_au_scan_blind, au_score
                aus, _ = hevc_au_scan_blind(buf[start:])
                s_au, m_au = au_score(aus)
                if m_au == "normal" and len(aus) >= 8:
                    if s_au == 1.0:
                        return perm                 # au 主判据通过
                    continue                        # au 判死 → 错列，拒绝
                # frozen / 样本不足 → 落到这里回退 POC
            if last_poc is not None and codec == "h265":
                from stream_bind import hevc_slice_poc_lsb
                pocs = []
                q = start
                while q + ls + 2 <= len(buf):
                    L = int.from_bytes(buf[q:q + ls], "big")
                    if L < 2 or q + ls + L > len(buf) or L > 16 * MB:
                        break
                    b0 = buf[q + ls]
                    nt = (b0 >> 1) & 0x3F
                    if nt <= 21:
                        poc, _ = hevc_slice_poc_lsb(buf[q + ls:q + ls + L],
                                                    nt, 8)
                        if poc == "err":
                            break
                        if poc is not None:
                            pocs.append(poc)
                    q += ls + L
                if len(pocs) < 3:
                    continue
                good = sum(1 for a, b in zip(pocs, pocs[1:])
                           if min((b - a) % 256, 256 - (b - a) % 256) <= 16)
                if good < len(pocs) - 1:
                    continue
            return perm
        return None

    # ------------------------------------------------ Phase 2: 链式推进
    log("== Phase 2: 链式推进 ==")
    chain_bindings = {}                  # E → (gi, colmap)
    bound_E = set(bindings)
    boundaries_tested = 0
    t2 = time.time()

    def all_bindings():
        b = dict(bindings)
        b.update({E: cm for E, (gi, cm) in chain_bindings.items()})
        return b

    # 迭代推进（一轮链出后，新组可作下一轮的 A）
    # 放宽到 12 轮：magic 混版修复后跳板增多，链式传播可延伸更远
    dbg = Counter()
    for rounds in range(12):
        cur = all_bindings()
        progressed = 0
        for E_h, files in sorted(by_head.items()):
            for e in files:
                info = head_of(e)
                if info is None:
                    dbg["no-headinfo"] += 1
                    continue
                seq = []
                for r in e["lcn_runs"]:
                    for c in range(r[1]):
                        voff = VOL_BASE + (r[0] + c) * MB
                        E = (voff // GB) * GVB
                        if not seq or seq[-1] != E:
                            seq.append(E)
                if len(seq) < 2:
                    dbg["single-group-file"] += 1
                    continue
                # 逐相邻对
                for i in range(len(seq) - 1):
                    A_E, B_E = seq[i], seq[i + 1]
                    if B_E in cur:
                        dbg["B-bound"] += 1
                        continue          # 已绑（含代际检验可扩展）
                    if A_E not in cur:
                        dbg["A-unbound"] += 1
                        continue          # A 未绑（前向依赖，下一轮）
                    if B_E - A_E != 4:
                        dbg["E-jump"] += 1
                        continue          # 非连续（跨 run/E 跳变）
                    if info["codec"] not in ("h265", "h264", "mkv"):
                        dbg["codec"] += 1
                        continue
                    dbg["tested"] += 1
                    boundaries_tested += 1
                    states = walk_boundary(e, info, A_E, cur)
                    if not states:
                        dbg["no-states"] += 1
                        continue
                    # 候选：分层预测（放宽范围，强判据裁决保安全）
                    # 分配器局部性：84% 取同盘下一块，但存在 -5~-16 偏移
                    # （magic 混版修复后 unlock 的中途组 E↔phys 非线性更强）。
                    # 分层评分：精确 phys+1 命中权重最高；近邻窗口 ±32 兜底；
                    # 阈值降到 >=2（原 >=3），让偏移大的真簇也能进候选。
                    # 内容级强判据（au 零坏差 / 联合 TC）会剔除错簇——放宽候选不误绑。
                    hit = None
                    bound_gis = {g for g, _ in chain_bindings.values()}
                    A_slabs = list(cur[A_E].values())
                    pred = {(d, p + 1) for (d, p) in A_slabs}
                    cands = []
                    for gi, slabs in unanch.items():
                        if gi in bound_gis:
                            continue
                        sset = set(slabs)
                        n_pred = len(sset & pred)                    # 精确 phys+1
                        near = sum(1 for (d, p) in sset
                                   for (pd, pp) in pred
                                   if d == pd and abs(p - pp) <= 32)  # 放宽窗口
                        score = n_pred * 10 + near
                        if n_pred >= 2 or near >= 2:
                            cands.append((gi, slabs, score))
                    cands.sort(key=lambda t: -t[2])
                    dbg["cands"] = len(cands)
                    for gi, slabs, n_pred in cands[:24]:
                        chunks5 = row0.get(gi)
                        if chunks5 is None:
                            chunks5 = [chunk_of(s, 0) for s in slabs]
                            row0[gi] = chunks5
                        for st in states:
                            perm = check_candidate(st, chunks5, slabs,
                                                   slabs)
                            if perm:
                                hit = (gi, slabs, perm, st)
                                break
                        if hit:
                            break
                    if not hit and B_E in bindings:
                        # 代际检验：文件流延续进已解组？
                        cm = bindings[B_E]
                        chunks5 = row0_solved[B_E]
                        for st in states:
                            perm = check_candidate(st, chunks5, slabs, slabs)
                            if perm:
                                hit = (gi_of[B_E], [cm[c] for c in range(NCOLS)],
                                       None, st)
                                break
                    if hit:
                        gi, slabs, perm, st = hit
                        if perm is not None:
                            colmap = {}
                            used = set()
                            for j, pi in enumerate(perm):
                                colmap[j] = slabs[pi]
                                used.add(slabs[pi])
                            for s in slabs:
                                if s not in used:
                                    colmap[4] = s
                            chain_bindings[B_E] = (gi, colmap)
                        else:
                            chain_bindings[B_E] = (gi, bindings[B_E])
                        log(f"  ✓ E{B_E} ← 组{gi}（文件 {e['name'][:30]} "
                            f"A=E{A_E} pending={st['pending']}）")
                        progressed += 1
                        cur = all_bindings()
        log(f"-- 第 {rounds + 1} 轮: 新绑 {progressed}  "
            f"总链绑 {len(chain_bindings)}  诊断 {dict(dbg)}  "
            f"用时 {time.time()-t2:.0f}s")
        if progressed == 0:
            break

    # ------------------------------------------------ Phase 3: 输出
    out = dict(solved={})
    for E, (gi, cm) in chain_bindings.items():
        out["solved"][str(gi)] = dict(
            colmap={str(c): list(s) for c, s in cm.items()},
            score=9, E=E, src="chain")
    json.dump(out, open(os.path.join(OUT, "group_maps_chain.json"), "w",
                        encoding="utf-8"), ensure_ascii=False, indent=1)

    # 覆盖评估
    need_E = set()
    for e in deleted:
        for r in e["lcn_runs"]:
            if r[0] >= 0:
                for c in range(r[1]):
                    need_E.add(((VOL_BASE + (r[0] + c) * MB) // GB) * GVB)
    covered = need_E & (set(bindings) | set(chain_bindings))
    log(f"\n== 链式锚定完成：新绑 {len(chain_bindings)} 组 / "
        f"边界检验 {boundaries_tested} ==")
    log(f"需求 E 覆盖: {len(covered)}/{len(need_E)} "
        f"（此前 {len(need_E & set(bindings))}）")
    log(f"总用时 {time.time()-t0:.0f}s")
    log("[+] tools/out/group_maps_chain.json")


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        import traceback
        tb = traceback.format_exc()
        open(os.path.join(OUT, "chain_anchor_crash.txt"), "w",
             encoding="utf-8").write(tb)
        print(tb, file=sys.stderr)
        sys.exit(2)
