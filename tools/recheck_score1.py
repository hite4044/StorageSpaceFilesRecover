# -*- coding: utf-8 -*-
"""score=1 弱绑定组跨块强判据复核（recheck_score1.py）。

机理：score=1 绑定仅靠头块结构 / 尾 slack 判别。当同 E 的多个候选组共享
锚定头块所在列（如 E=11128 的 12 个候选 col2 全为 [191,889]），头块对所有
候选一致 → 弱判据失去判别力，错列被当成正确绑定（文件 492 解码崩）。

强判据：按候选 colmap 拼装文件前 KCLUST=16MB 全长流，用编码层 POC 连贯性
判别（mkv_poc_score / hevc_poc_score）。真排列 frames≥20 且 pscore≥0.8，
错排列跨入第二块即断、frames≈0（已在导出文件 492 上验证：frames=0）。

用法（须管理员权限直读物理盘）：
  python tools/recheck_score1.py
输出：tools/out/group_maps_recheck.json  {solved:{gi:{colmap,score=95,E,src}}}
      tools/out/recheck_score1.log
API：run(progress_cb=None) -> report dict（供 GUI 调用）。
"""
import json
import os
import sys
import time
from itertools import permutations

import numpy as np

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
from solve_bind import data_cols, NCOLS          # noqa: E402
from stream_bind import (mkv_poc_score, hevc_poc_score,  # noqa: E402
                         find_mdat_start, probe_length_size,
                         mkv_segment_start, hevc_au_scan_blind, au_score,
                         mkv_block_tc_scan, block_tc_score)

CHUNK, MB, GB = 1 << 18, 1 << 20, 1 << 30
SLAB, GVB = 1 << 28, 4
VOL_BASE = 0x2B77FF00000
KCLUST = 16
MIN_FRAMES, MIN_PS = 20, 0.8


def _log_f():
    return open(os.path.join(OUT, "recheck_score1.log"), "w",
                encoding="utf-8", buffering=1)


def run(progress_cb=None, log=print):
    """执行复核。progress_cb(done, total, msg) 可选。返回报告 dict。"""
    from ssrecover.engine import RecoveryEngine
    from ssrecover.rawdisk import RawDevice

    # ---- 1. 收集同 E 全部候选（含 score>=2/chain 等强组——au 判据需对
    #         同 E 所有候选裁决，防止高信任度错组压制零坏差正确组）----
    sb = json.load(open(os.path.join(OUT, "group_maps_solved.json"),
                        encoding="utf-8"))
    by_E = {}                       # E -> [(gi, colmap)]
    for k, rec in list(sb.get("full", {}).items()) + \
            list(sb.get("solved", {}).items()):
        E = rec.get("E")
        if E is None:
            continue
        cm = {int(c): tuple(s) for c, s in rec["colmap"].items()}
        if len(cm) != NCOLS:
            continue
        by_E.setdefault(E, []).append((int(k), cm))
    for fn, secs in [("group_maps_tail.json", ("solved",)),
                     ("group_maps_pocfix.json", ("solved",)),
                     ("group_maps_chain.json", ("solved",)),
                     ("group_maps_e11376.json", ("solved",))]:
        pth = os.path.join(OUT, fn)
        if not os.path.exists(pth):
            continue
        d2 = json.load(open(pth, encoding="utf-8"))
        for sec in secs:
            for k, rec in d2.get(sec, {}).items():
                E = rec.get("E")
                cm2 = rec.get("colmap")
                if E is None or not cm2 or len(cm2) != NCOLS:
                    continue
                cm2 = {int(c): tuple(s2) for c, s2 in cm2.items()}
                by_E.setdefault(E, [])
                if all(g != int(k) for g, _ in by_E[E]):
                    by_E[E].append((int(k), cm2))
    by_E = {E: v for E, v in by_E.items() if v}
    log(f"复核候选（全源）：{sum(len(v) for v in by_E.values())} 个 / "
        f"{len(by_E)} 个 E；歧义 E："
        f"{[E for E, v in by_E.items() if len(v) > 1]}")

    # ---- 2. 视频文件按头 E 索引 ----
    scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))
    vid_by_E = {}
    for e in scan["entries"]:
        if not (e.get("deleted") and e.get("lcn_runs")):
            continue
        nm = e.get("name", "").lower()
        if not nm.endswith((".mkv", ".mp4")):
            continue
        lcn = e["lcn_runs"][0][0]
        if lcn < 0:
            continue
        Eh = ((VOL_BASE + lcn * MB) // GB) * GVB
        if Eh in by_E:
            vid_by_E.setdefault(Eh, []).append(e)

    # ---- 3. 物理盘只读访问 ----
    engine = RecoveryEngine(error_sink=lambda rec: None)
    pool = engine.scan_local_pool()
    path_map = {d.disk_id: d.device_path for d in pool.disks}
    pstart = {d.disk_id: d.partition_start for d in pool.disks}
    dev, cache = {}, {}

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
        if len(cache) > 30000:
            cache.clear()
        cache[key] = b
        return b

    def assemble(e, colmap):
        """按候选 colmap 拼装文件前 KCLUST 簇字节流（与 solve_bind.assemble 同）。"""
        parts = []
        for r in e["lcn_runs"]:
            for c in range(r[1]):
                if len(parts) >= KCLUST:
                    return b"".join(parts)
                voff = VOL_BASE + (r[0] + c) * MB
                rin = (voff % GB) // MB
                for jc in range(NCOLS - 1):
                    if len(parts) >= KCLUST:
                        return b"".join(parts)
                    s = colmap.get(data_cols(rin)[jc])
                    if s is None:
                        return None
                    parts.append(chunk_of(s, rin))
        return b"".join(parts)

    # mp4 尾签名（©too Lavf + ©cmt 固定编码参数串）：moov 在尾组，
    # 正确列映射下该签名距文件尾固定偏移出现；h264/moov-tail 文件 POC 判据失效时的强补充。
    COMMENT_SIG = b"-preset p5 -tune uhq"

    def assemble_tail(e, colmap, rows=3):
        """组装文件末尾 rows 行的流序数据（用于 moov/COMMENT 尾判据）。"""
        lcn0 = e["lcn_runs"][0][0]
        cnt = sum(r[1] for r in e["lcn_runs"] if r[0] >= 0)
        rin_last = ((VOL_BASE + (lcn0 + cnt - 1) * MB) % GB) // MB
        parts = []
        for rin in range(max(0, rin_last - rows + 1), rin_last + 1):
            for jc in range(NCOLS - 1):
                s = colmap.get(data_cols(rin)[jc])
                if s is None:
                    return None
                parts.append(chunk_of(s, rin))
        return b"".join(parts)

    def tail_verify(e, colmap):
        """mp4 尾签名强判据：返回 True 若 COMMENT 完整出现在组装的尾部流。"""
        st = assemble_tail(e, colmap)
        if not st or COMMENT_SIG not in st:
            return False
        # 完整签名（含 ©cmt data 头）进一步确认 moov 结构自洽
        return b"\xa9cmt" in st and b"data" in st

    def strong_verify(stream, nm):
        """跨块强判据：返回 (frames, pscore)。
        mp4 h265：优先 au_cpb_removal_delay 判据（16 位解码序计数器，
        65536 帧回绕、无锯齿；错列→大跳变），POC 兜底；
        au frozen（长文件 >36min 饱和段）/样本不足 → POC 回退。"""
        if not stream or len(stream) < 2 * MB:
            return 0, 0.0
        if nm.endswith(".mkv"):
            if not stream.startswith(b"\x1a\x45\xdf\xa3"):
                return 0, 0.0
            # 三层判据：
            # ① EBML 层（块级 tc）：音频块流序等差 21ms；整段错列→EBML 在
            #    错块处断裂（样本骤减）或 tc 跳变。少量错块 EBML 可跳过修复
            #    → 此层盲，交 ② 解码层。
            # ② 解码层（au 盲扫）：错块内 SEI au 错位 → 乱序检出。
            # ③ POC：两者都不可用（frozen/样本不足）时兜底。
            tr = mkv_block_tc_scan(stream)
            s_tc, _tn, n_tc = block_tc_score(tr)
            if n_tc >= 200:
                if s_tc < 1.0:
                    return 0, 0.0                 # ① tc 跳变判死（正常流零坏差）
            elif n_tc > 0:
                return 0, 0.0                     # ① EBML 断裂判死（错列特征）
            # n_tc==0：EBML 全断，交 ②/③
            aus, _dpbs = hevc_au_scan_blind(stream)
            s_au, mode_au = au_score(aus)
            if mode_au == "normal" and len(aus) >= 8:
                if s_au == 1.0:
                    return MIN_FRAMES, 1.0        # ② au 零坏差 → 强判据通过
                return 0, 0.0                     # ② au 判死
            _, frames, ps, _, _ = mkv_poc_score(stream)
            return frames, ps                     # ③ 兜底
        # mp4：定位 mdat → h265 走 au 判据（POC 兜底）；h264 仅 box 链
        m = find_mdat_start(stream)
        if m is None:
            return 0, 0.0
        pr = probe_length_size(stream, m[0], len(stream))
        if pr is None:
            return 0, 0.0
        _, ls, codec, _, moff = pr
        if codec != "h265":
            return 0, 0.0
        aus, _dpbs = hevc_au_scan_blind(stream[m[0] + moff:])
        s_au, mode_au = au_score(aus)
        if mode_au == "normal" and len(aus) >= 8:
            if s_au == 1.0:
                return MIN_FRAMES, 1.0        # au 零坏差 → 强判据通过
            return 0, 0.0                     # au 判死（缺口/乱序 = 错列）
        # frozen / insufficient → POC 回退
        _, frames, ps, _ = hevc_poc_score(stream[m[0] + moff:], ls)
        return frames, ps

    # ---- 4. 逐 E 强复核 ----
    solved = {}
    rejected = {}                # gi -> {E, why}：au/tc 判死的原绑定
    report = {"total_E": len(by_E), "checked": 0, "passed": 0,
              "changed": 0, "unresolved": [], "detail": {}}
    items = sorted(by_E.items())
    t0 = time.time()
    for di, (E, cands) in enumerate(items):
        files = vid_by_E.get(E, [])
        if not files:
            report["unresolved"].append([E, "无视频头锚定"])
            continue
        # 代表文件：优先 mkv，其次体积最大
        files = sorted(files, key=lambda e: (not e["name"].lower().endswith(".mkv"),
                                             -e.get("size", 0)))
        e0 = files[0]
        lcn0 = e0["lcn_runs"][0][0]
        voff = VOL_BASE + lcn0 * MB
        rin_h = (voff % GB) // MB
        head_col = data_cols(rin_h)[0]
        nm = e0["name"].lower()
        best = None                  # (frames, ps, gi, colmap, how)
        for gi, cm in cands:
            # 原绑定先过强判据（快路径：绝大多数组 changed=False 到此即通过）
            stream = assemble(e0, cm)
            fr, ps = strong_verify(stream, nm)
            if fr >= MIN_FRAMES and ps >= MIN_PS:
                if best is None or (fr, ps) > (best[0], best[1]):
                    best = (fr, ps, gi, cm, "str")
                continue
            # 原绑定判死 → 记 rejected；搜排列找零坏差替代
            rejected[gi] = dict(E=E, why="orig-strong-fail")
            head_slab = cm.get(head_col)
            others = [(c, cm[c]) for c in range(NCOLS) if c != head_col]
            other_cols = [c for c in range(NCOLS) if c != head_col]
            for perm in permutations(range(len(others))):
                trial = {head_col: head_slab}
                for j, idx in enumerate(perm):
                    trial[other_cols[j]] = others[idx][1]
                stream = assemble(e0, trial)
                fr, ps = strong_verify(stream, nm)
                if fr >= MIN_FRAMES and ps >= MIN_PS:
                    if best is None or (fr, ps) > (best[0], best[1]):
                        best = (fr, ps, gi, trial, "str-perm")
                    rejected.pop(gi, None)     # 排列翻案
                    break
            # COMMENT 尾签名仅作最后手段（弱判据，仅 h264 等无 au 场景可达）
            if best is None:
                for e_cmt in files:
                    if not e_cmt["name"].lower().endswith(".mp4"):
                        continue
                    if tail_verify(e_cmt, cm):
                        best = (98, 1.0, gi, cm, "comment-tail")
                        rejected.pop(gi, None)
                        break
        report["checked"] += 1
        if best is None:
            report["unresolved"].append([E, f"{len(cands)}候选强判据未通过"])
            if progress_cb:
                progress_cb(di + 1, len(items), f"E{E} 未通过")
            continue
        fr, ps, gi, trial, how = best
        # 与原绑定比较
        orig = next(cm for g, cm in cands if g == gi)
        changed = any(trial[c] != orig.get(c) for c in range(NCOLS))
        solved[str(gi)] = dict(colmap={str(c): list(trial[c]) for c in range(NCOLS)},
                               score=95, E=E, src="recheck")
        report["passed"] += 1
        report["changed"] += int(changed)
        report["detail"][str(E)] = dict(gi=gi, frames=fr, pscore=round(ps, 3),
                                        changed=changed, how=how)
        if progress_cb:
            progress_cb(di + 1, len(items), f"E{E} ✓ gi{gi} {how} ps={ps:.2f}")
        log(f"  ✓ E{E} gi{gi} {how} frames={fr} ps={ps:.3f} changed={changed}")

    out = {"solved": solved, "rejected": rejected}
    json.dump(out, open(os.path.join(OUT, "group_maps_recheck.json"), "w",
                        encoding="utf-8"), ensure_ascii=False, indent=1)
    report["rejected"] = len(rejected)
    report["elapsed_s"] = round(time.time() - t0, 1)
    log(f"\n== 复核完成：{report['passed']}/{report['checked']} 通过，"
        f"{report['changed']} 修正，判死 {len(rejected)}，"
        f"{len(report['unresolved'])} 未决，{report['elapsed_s']}s ==")
    return report


class Tee:
    def __init__(self, a, b):
        self.a, self.b = a, b

    def write(self, s):
        self.a.write(s)
        self.b.write(s)

    def flush(self):
        self.a.flush()
        self.b.flush()


def main():
    lf = _log_f()
    sys.stdout = Tee(sys.stdout, lf)
    sys.stderr = Tee(sys.stderr, lf)
    print("== score=1 组跨块强判据复核 ==")
    rep = run()
    print("[+] tools/out/group_maps_recheck.json")


if __name__ == "__main__":
    main()
