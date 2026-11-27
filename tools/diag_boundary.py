# -*- coding: utf-8 -*-
"""单边界诊断：E11544 → E11548（实况 2026-02-10 14-13-29.mkv）。

逐步打印：A colmap、预测 slab、候选列表、walk states、
每个候选在各检验阶段的通过情况。
"""
import json
import os
import sys
import re
from collections import defaultdict
from itertools import permutations

import numpy as np

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
CHUNK, MB, GB = 1 << 18, 1 << 20, 1 << 30
GVB = 4
VOL_BASE = 0x2B77FF00000
SLAB = 1 << 28
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
from stream_bind import mkv_chain, _vint

lf = open(os.path.join(OUT, "diag_boundary.log"), "w", encoding="utf-8",
          buffering=1)


def log(m):
    print(m, flush=True)
    lf.write(m + "\n")
    lf.flush()


def main():
    from ssrecover.engine import RecoveryEngine
    from ssrecover.rawdisk import RawDevice

    # 载入绑定
    sb = json.load(open(os.path.join(OUT, "group_maps_solved.json"),
                        encoding="utf-8"))
    bindings = {}
    for k, rec in list(sb.get("full", {}).items()) + \
            list(sb.get("solved", {}).items()):
        E = rec.get("E")
        cm = {int(c): tuple(s) for c, s in rec["colmap"].items()}
        if E is not None and len(cm) == 5 and E not in bindings:
            bindings[E] = cm
    A_E, B_E = 11544, 11548
    log(f"A colmap: {bindings[A_E]}")

    gj = json.load(open(os.path.join(OUT, "xor0_groups.json"),
                        encoding="utf-8"))
    d = np.load(os.path.join(OUT, "fp_v2.npz"))
    keys, fpx = d["keys"], d["fpx"]
    key2i = {(int(a), int(b)): i for i, (a, b, s) in enumerate(keys.tolist())}
    # 确认组
    confirmed = []
    for gi, g in enumerate(gj["groups"]):
        idxs = [key2i.get((int(s["disk"]), int(s["phys"])))
                for s in g["slabs"]]
        if any(x is None for x in idxs):
            continue
        if all(int(np.bitwise_xor.reduce([fpx[x, ri] for x in idxs])) == 0
               for ri in range(fpx.shape[1])):
            confirmed.append((gi, [(int(s["disk"]), int(s["phys"]))
                                   for s in g["slabs"]]))
    log(f"v2 确认组 {len(confirmed)}")

    engine = RecoveryEngine(error_sink=lambda rec: None)
    pool = engine.scan_local_pool()
    path_map = {d.disk_id: d.device_path for d in pool.disks}
    pstart = {d.disk_id: d.partition_start for d in pool.disks}
    dev = {}

    def chunk_of(slab, rin):
        dk, ph = slab
        off = pstart[dk] + (ph + 2) * SLAB + rin * CHUNK
        if dk not in dev:
            dev[dk] = RawDevice(path_map[dk])
        b = dev[dk].read(off, CHUNK)
        return b if len(b) == CHUNK else b + b"\x00" * (CHUNK - len(b))

    A_slabs = list(bindings[A_E].values())
    pred = {(d, p + 1) for (d, p) in A_slabs}
    log(f"预测 B slab (phys+1): {sorted(pred)}")

    # 候选
    solved_gis = set()
    for k, rec in list(sb.get("full", {}).items()) + \
            list(sb.get("solved", {}).items()):
        solved_gis.add(int(k))
    cands = []
    for gi, slabs in confirmed:
        if gi in solved_gis:
            continue
        sset = set(slabs)
        n_pred = len(sset & pred)
        near = sum(1 for (d, p) in sset for (pd, pp) in pred
                   if d == pd and abs(p - pp) <= 8)
        if n_pred >= 3 or near >= 3:
            cands.append((gi, slabs, n_pred, near))
    cands.sort(key=lambda t: -t[2])
    log(f"候选 {len(cands)}:")
    for c in cands[:10]:
        log(f"  组{c[0]} n_pred={c[2]} near={c[3]} slabs={c[1]}")
    # 目标组 2224 是否在内
    t2224 = [x for x in cands if x[0] == 2224]
    log(f"组2224 在候选内: {bool(t2224)}")

    # 读该文件的头块分析（取文件）
    scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))
    fe = None
    for e in scan["entries"]:
        if "2026-02-10 14-13-29" in e.get("name", ""):
            fe = e
            break
    if fe is None:
        log("找不到文件")
        return
    lcn0 = fe["lcn_runs"][0][0]
    voff = VOL_BASE + lcn0 * MB
    E_h, rin_h = (voff // GB) * GVB, (voff % GB) // MB
    log(f"文件头 E={E_h} rin={rin_h}")

    # A 尾部 16 行
    cm = bindings[A_E]
    parts = []
    for rin in range(1024 - 16, 1024):
        pcol = (4 - rin) % 5
        for j in range(4):
            parts.append(chunk_of(cm[(pcol + 1 + j) % 5], rin))
    tail = b"".join(parts)
    b_off = len(tail)

    # walk states（与 chain_anchor 相同的逻辑简化版）
    states = {}
    for cpos in [m.start() for m in re.finditer(b"\x1f\x43\xb6\x75", tail)]:
        steps, end, cl, nb = mkv_chain(tail, cpos)
        if steps < 3 or cl < 1:
            continue
        tcs = []
        q = cpos
        while q + 8 <= len(tail):
            r = _vint(tail, q)
            if not r:
                break
            idv, ilen = r
            r2 = _vint(tail, q + ilen)
            if not r2:
                break
            szv, slen = r2
            q += ilen + slen
            if idv == 0x0F43B675:
                cend = min(q + szv, len(tail))
                ip = q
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
                        tcs.append(int.from_bytes(tail[ip2:ip2 + szv2], "big"))
                        break
                    ip = ip2 + szv2
                q = cend
                continue
            if q + szv > len(tail):
                break
            q += szv
        if len(tcs) < 2:
            continue
        q = end
        pending = 0
        r = _vint(tail, q) if q < len(tail) else None
        if r:
            idv, ilen = r
            r2 = _vint(tail, q + ilen)
            if r2:
                szv, slen = r2
                if q + ilen + slen + szv > b_off:
                    pending = q + ilen + slen + szv - b_off
        st = (pending, tcs[-1], len(tcs))
        states[st] = states.get(st, 0) + 1
    log(f"walk states: {list(states.items())[:10]}")

    # 每个候选 × 每个 state 的检验详情
    for gi, slabs, n_pred, near in cands[:6]:
        chunks5 = [chunk_of(s, 0) for s in slabs]
        dense = all(np.count_nonzero(np.frombuffer(c, dtype="<u8"))
                    >= 0.3 * (CHUNK // 8) for c in chunks5)
        log(f"\n组{gi} 密度={dense}")
        for (pending, last_tc, ntcs), cnt in list(states.items())[:4]:
            if pending >= 12 * MB:
                log(f"  pending={pending} 过大 → 跳过")
                continue
            rows_needed = pending // MB + 6
            ok = False
            reason = "?"
            for perm in permutations(range(5), 4):
                colmap = {}
                used = set()
                for j, pi in enumerate(perm):
                    colmap[j] = slabs[pi]
                    used.add(slabs[pi])
                for s in slabs:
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
                    reason = "buf短"
                    continue
                steps, end, cl, nb = mkv_chain(buf, pending)
                if steps < 12:
                    reason = f"steps={steps}"
                    continue
                if end < len(buf) // 2:
                    reason = f"cover={end}/{len(buf)}"
                    continue
                ok = True
                reason = f"OK perm={perm} steps={steps}"
                break
            log(f"  pending={pending} tc={last_tc} ntcs={ntcs} → {reason}")


if __name__ == "__main__":
    main()
