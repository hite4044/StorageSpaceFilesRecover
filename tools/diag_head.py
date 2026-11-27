# -*- coding: utf-8 -*-
"""诊断 head_of 失败：分阶段计数 + 样本详情。"""
import json
import os
import sys
from collections import defaultdict, Counter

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
from stream_bind import find_mdat_start, probe_length_size

log_f = open(os.path.join(OUT, "diag_head.log"), "w", encoding="utf-8",
             buffering=1)


def log(m):
    print(m, flush=True)
    log_f.write(m + "\n")


def main():
    from ssrecover.engine import RecoveryEngine
    from ssrecover.rawdisk import RawDevice

    sb = json.load(open(os.path.join(OUT, "group_maps_solved.json"),
                        encoding="utf-8"))
    tail = json.load(open(os.path.join(OUT, "group_maps_tail.json"),
                          encoding="utf-8"))
    bindings = {}
    src_of = {}
    for name, src in (("solved", sb), ("tail", tail)):
        for k, rec in list(src.get("full", {}).items()) + \
                list(src.get("solved", {}).items()):
            E = rec["E"]
            cm = {int(c): tuple(s) for c, s in rec["colmap"].items()}
            if len(cm) == 5 and E not in bindings:
                bindings[E] = cm
                src_of[E] = (name, k, rec.get("score"))

    scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))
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

    deleted = [e for e in scan["entries"]
               if e.get("deleted") and e.get("size") and e.get("lcn_runs")
               and all(r[0] >= 0 for r in e["lcn_runs"])]
    dbg = Counter()
    samples = []
    seen_E = set()
    for e in deleted:
        lcn0 = e["lcn_runs"][0][0]
        voff = VOL_BASE + lcn0 * MB
        E_h, rin_h = (voff // GB) * GVB, (voff % GB) // MB
        if E_h not in bindings:
            dbg["E-unbound"] += 1
            continue
        if E_h in seen_E:
            dbg["dup-head-E"] += 1
            continue
        seen_E.add(E_h)
        cm = bindings[E_h]
        col_h = (5 - rin_h) % 5
        slab = cm.get(col_h)
        if slab is None:
            dbg["col-missing"] += 1
            continue
        hb = chunk_of(slab, rin_h)
        m = find_mdat_start(hb)
        if m is None:
            dbg["mdat-not-found"] += 1
            if len(samples) < 8:
                samples.append((e["name"][:40], E_h, rin_h, col_h, slab,
                                src_of.get(E_h), hb[:32].hex()))
            continue
        pr = probe_length_size(hb, m[0], len(hb))
        if pr is None:
            dbg["probe-fail"] += 1
            if len(samples) < 8:
                samples.append((e["name"][:40], E_h, rin_h, col_h, slab,
                                src_of.get(E_h), "mdat-ok probe-fail"))
            continue
        dbg["ok"] += 1
    log(f"分阶段: {dict(dbg)}")
    log(f"绑定来源: {dict(Counter(v[0] for v in src_of.values()))}")
    log(f"绑定 score 分布: {dict(Counter(str(v[2]) for v in src_of.values()))}")
    for s in samples:
        log(f"  样本: {s}")


if __name__ == "__main__":
    main()
