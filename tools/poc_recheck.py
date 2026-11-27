# -*- coding: utf-8 -*-
"""POC 重新裁决（poc_recheck.py）：对 B✗ 视频的头组重新求解。

背景：B 指标（CUDA 解码前 2s）暴露的 38 个 B✗ 文件，其头组多为
score=1 弱验证组——slack/跨块证据被"同文件移位流"欺骗过。

方法：对每个 B✗ 文件的头组，以头块列为零误报锚（magic/harvest），
其余 4 列做 24 种排列；每个排列拼装文件前 16MB 字节流 → mdat 定位
→ NAL 链 + POC 采样（hevc_poc_score）。
  - 存在排列 frames≥20 且 poc_score≥0.8 → 该排列 = 正确 colmap
    （若与当前不同 → 错绑确认，输出修复映射）
  - 所有排列不过 → 组假或数据真坏（数据真坏的旁证：当前映射
    POC 高分但 ffmpeg 仍报错，需另行分析）

输出 tools/out/group_maps_pocfix.json（修复的 colmap）+ 分类报告。
需要管理员（读盘）。
"""
import json
import os
import sys
import time
from collections import defaultdict, Counter
from itertools import permutations

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
CHUNK, MB, GB = 1 << 18, 1 << 20, 1 << 30
NCOLS, GVB = 5, 4
VOL_BASE = 0x2B77FF00000
SLAB = 1 << 28
KMB = 16                       # 评分窗口：文件前 16MB

log_f = open(os.path.join(OUT, "poc_recheck.log"), "w", encoding="utf-8",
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


sys.path.insert(0, ROOT)
from stream_bind import (find_mdat_start, probe_length_size, hevc_poc_score,
                         mkv_poc_score)


def score_stream(stream, ext):
    """按扩展名评分。返回 (步数/块数, 帧数, 评分占比)。
    mkv 走编码层 POC 判别（SimpleBlock 帧数据 → NAL → slice header），
    与 mp4 同判据，Timecode 单调性仅作信息提示。"""
    if ext == "mkv":
        bs, frames, pscore, _, _ = mkv_poc_score(stream)
        return bs, frames, pscore
    m = find_mdat_start(stream)
    if m is None:
        return 0, 0, 0.0
    pr = probe_length_size(stream, m[0], len(stream))
    if pr is None or pr[2] != "h265":
        return 0, 0, 0.0
    ls, moff = pr[1], pr[4]
    steps, frames, pscore, _ = hevc_poc_score(stream[m[0] + moff:], ls)
    return steps, frames, pscore


def main():
    sys.stdout = Tee(sys.stdout, log_f)
    sys.stderr = Tee(sys.stderr, log_f)
    import numpy as np
    from pathlib import Path

    vav = json.load(open(os.path.join(OUT, "verify_av.json"), encoding="utf-8"))
    sess = json.load(open(os.path.join(OUT, "extract_session.json"), encoding="utf-8"))
    sb = json.load(open(os.path.join(OUT, "group_maps_solved.json"), encoding="utf-8"))
    scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))
    gj = json.load(open(os.path.join(OUT, "xor0_groups.json"), encoding="utf-8"))

    colmaps = {}
    for k, rec in list(sb.get("full", {}).items()) + list(sb.get("solved", {}).items()):
        colmaps[int(k)] = {int(c): tuple(s) for c, s in rec["colmap"].items()}
    # moov 尾读的 8 组也纳入（B✗ 可能是尾读组的文件）
    try:
        tailj = json.load(open(os.path.join(OUT, "group_maps_tail.json"),
                               encoding="utf-8"))
        for k, rec in tailj.get("solved", {}).items():
            colmaps[int(k)] = {int(c): tuple(s) for c, s in rec["colmap"].items()}
    except FileNotFoundError:
        pass
    group_slabs = {int(k): [(s["disk"], s["phys"]) for s in g["slabs"]]
                   for k, g in enumerate(gj["groups"])}

    # ref → 文件条目（lcn_runs/size/name）
    by_ref = {str(e["ref"]): e for e in scan["entries"]
              if e.get("deleted") and e.get("size") and e.get("lcn_runs")}

    # B✗ 文件 → ref → 头组
    name2ref = {}
    for ref, vv in sess["done"].items():
        f = vv.get("file")
        if f:
            name2ref[os.path.basename(f)] = (ref, vv)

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
        if len(cache) > 16384:
            cache.clear()
        cache[key] = b
        return b

    bfail = [k for k, r in vav["results"].items() if r["A"] and not r["B"]]
    log(f"== POC 重新裁决：{len(bfail)} 个 B✗ 文件 ==")

    fixes = {}                      # gi → 新 colmap
    verdicts = Counter()
    t0 = time.time()
    seen_gi = set()
    for fi, k in enumerate(bfail):
        info = name2ref.get(k)
        if not info:
            verdicts["no-ref"] += 1
            continue
        ref, vv = info
        e = by_ref.get(ref)
        g = vv.get("groups")
        gi = g[0] if g and isinstance(g[0], int) else (
            g[0][1] if g and isinstance(g[0], list) and g else None)
        if e is None or gi is None:
            verdicts["no-entry"] += 1
            continue
        if gi not in colmaps:
            verdicts["no-colmap"] += 1
            continue
        cur = colmaps[gi]
        slabs = group_slabs.get(gi, [])
        if len(slabs) != NCOLS:
            verdicts["bad-group"] += 1
            continue
        sz = e["size"]
        lcn0 = e["lcn_runs"][0][0]
        voff = VOL_BASE + lcn0 * MB
        E_h, rin_h = (voff // GB) * GVB, (voff % GB) // MB
        if fi % 5 == 0:
            log(f"  [{fi}/{len(bfail)}] 用时 {time.time()-t0:.0f}s  "
                f"修复 {len(fixes)}")
        # 首个文件才详细打印（同组多文件共享裁决）
        verbose = gi not in seen_gi
        seen_gi.add(gi)
        if verbose:
            log(f"  {k[:46]} 头组 {gi} (E{sb.get('solved', {}).get(str(gi), {}).get('E', '?')})")

        # 头 16MB 块表：全在头组（16MB < 1GB）
        nblk = min(KMB * MB // MB, sz // MB + (1 if sz % MB else 0))
        blocks = []                 # (rin, col)
        for kk in range(nblk):
            rin = rin_h + kk
            if rin >= 1024:
                break
            pcol = (4 - rin) % 5
            for j in range(4):
                blocks.append((rin, (pcol + 1 + j) % 5))

        # 头块列锚（零误报）：col_head = dcols(rin_h)[0] = (5-rin_h)%5
        col_head = (5 - rin_h) % 5
        anchor_slab = cur.get(col_head)
        rest = [s for s in slabs if s != anchor_slab]
        freecols = [c for c in range(NCOLS) if c != col_head]
        if len(rest) != len(freecols):
            verdicts["bad-group"] += 1
            continue

        best = None                 # (score_sum, perm, frames, pscore)
        results = []
        for perm in permutations(rest):
            cand = {col_head: anchor_slab}
            cand.update(dict(zip(freecols, perm)))
            # 拼装前 16MB
            parts = []
            for (rin, col) in blocks:
                parts.append(chunk_of(cand[col], rin))
            stream = b"".join(parts)
            ext = e["name"].rsplit(".", 1)[-1].lower()
            steps, fr_or_cl, frac = score_stream(stream, ext)
            results.append((perm, fr_or_cl, frac, cand))
            s_sum = fr_or_cl * frac
            if best is None or s_sum > best[0]:
                best = (s_sum, perm, fr_or_cl, frac)

        if verbose:
            top3 = sorted(results, key=lambda x: -(x[1] * x[2]))[:3]
            for p_, f_, s_, _ in top3:
                log(f"      排列 {tuple(x[0] for x in p_)}: 帧 {f_}  POC {s_:.0%}")

        ext = e["name"].rsplit(".", 1)[-1].lower()
        min_cnt = 20
        valid = [(f_, s_, c_) for _, f_, s_, c_ in results
                 if f_ >= min_cnt and s_ >= 0.8]
        cur_score = next((f_ * s_ for _, f_, s_, c_ in results
                          if c_ == cur), 0)
        cur_frames = next((f_ for _, f_, s_, c_ in results if c_ == cur), 0)
        cur_pscore = next((s_ for _, f_, s_, c_ in results if c_ == cur), 0.0)
        if valid:
            f_, s_, cand = max(valid, key=lambda x: x[0] * x[1])
            if cand == cur:
                verdicts["poc-pass-但B✗"] += 1
                if verbose:
                    log(f"      当前映射 POC {cur_pscore:.0%}({cur_frames}帧) "
                        f"通过 → ffmpeg B✗ 另有原因（音频/sample 表/数据坏）")
            else:
                fixes[str(gi)] = dict(
                    colmap={str(c): list(s) for c, s in cand.items()},
                    score=8, E=sb.get("solved", {}).get(str(gi), {}).get(
                        "E") or sb.get("full", {}).get(str(gi), {}).get("E"),
                    src="poc-fix",
                    old_score=cur_pscore)
                verdicts["错绑已修"] += 1
                if verbose:
                    log(f"      ✓ 错绑确认：当前 POC {cur_pscore:.0%} → "
                        f"新排列 {cur_pscore:.0%}→{s_:.0%}({f_}帧)")
            # 旁证：当前映射评分与最佳对比
            if verbose and cand != cur and cur_frames >= 20 and cur_pscore < 0.8:
                log(f"      当前映射 POC 仅 {cur_pscore:.0%}（移位流特征）")
        else:
            if cur_frames >= 20 and cur_pscore >= 0.8:
                verdicts["poc-pass-但B✗"] += 1
            else:
                verdicts["无排列通过(假组/数据坏)"] += 1
                if verbose:
                    log(f"      ✗ 无排列通过 POC 门槛（最高帧 {max(f_ for _, f_, _, _ in results) if results else 0}）")

    log(f"\n== 裁决结果 ==")
    for k2, c2 in verdicts.most_common():
        print(f"  {k2}: {c2}")
    log(f"修复 colmap {len(fixes)} 组")
    json.dump(dict(solved=fixes),
              open(os.path.join(OUT, "group_maps_pocfix.json"), "w",
                   encoding="utf-8"), ensure_ascii=False, indent=1)
    log("[+] tools/out/group_maps_pocfix.json")


if __name__ == "__main__":
    main()
