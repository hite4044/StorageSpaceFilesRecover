# -*- coding: utf-8 -*-
"""SDBB 多盘副本一致性检验：逐盘读 SDBB，比较各副本的 type4 分配集。

背景：slots_dump(06:04) 与 content_index(12:30) 两个快照对 11,609 个 slab
的归属判断相反。dump_slots 只读单个盘的 best 副本——若 8 盘副本不同步，
"freed/allocated"结论取决于读到哪个副本。

输出：各盘 type4 记录数、两两差异、与 slots_dump 的一致性。
"""
import json
import os
import sys
from collections import defaultdict

import numpy as np

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, ROOT)

log_f = open(os.path.join(OUT, "sdbb_replica_check.log"), "w", encoding="utf-8",
             buffering=1)


def log(m):
    print(m, flush=True)
    log_f.write(m + "\n")
    log_f.flush()


def main():
    from dump_slots import dump_disk
    engine = RecoveryEngine(error_sink=lambda rec: None)
    pool = engine.scan_local_pool()

    per_disk = {}
    for d in pool.disks:
        try:
            r = dump_disk(d.device_path)
        except OSError as e:
            log(f"盘{d.disk_id}: 读失败 {e}")
            continue
        if r is None:
            log(f"盘{d.disk_id}: 无 store")
            continue
        pstart, n_slots, slots = r
        buckets = defaultdict(list)
        for rec_no, entry_no, payload in slots:
            if entry_no:
                buckets[entry_no].append((rec_no, payload))
        t4 = set()
        n_t4 = 0
        for entry_no, frags in buckets.items():
            frags.sort(key=lambda x: x[0])
            payload = b"".join(f for _, f in frags)
            try:
                from ssrecover.spaceport import parse_type4
                dd = parse_type4(payload)
            except Exception:
                continue
            if dd and dd.get("D") == 143:
                t4.add((dd["disk"], dd["phys"]))
            n_t4 += 1
        per_disk[d.disk_id] = t4
        log(f"盘{d.disk_id}: 槽 {n_slots}, type4 记录 {n_t4}, D=143 slab {len(t4)}")

    disks = sorted(per_disk)
    ref = per_disk[disks[0]] if disks else set()
    log(f"== 副本两两比较（参照盘{disks[0]}，{len(ref)} slab）==")
    for dk in disks[1:]:
        diff = ref ^ per_disk[dk]
        log(f"  盘{dk}: {len(per_disk[dk])} slab, 与参照差 {len(diff)}")
        if diff and len(diff) <= 20:
            log(f"    差异: {sorted(diff)}")

    dump = json.load(open(os.path.join(OUT, "slots_dump.json"), encoding="utf-8"))
    old = set()
    for rec in dump["t4"]:
        _, D, E, seq, disk, phys = rec
        if D == 143:
            old.add((disk, phys))
    log(f"== 与 slots_dump.json（旧快照 {len(old)} slab）比较 ==")
    for dk in disks:
        diff = old ^ per_disk[dk]
        log(f"  盘{dk}: 与旧快照差 {len(diff)}")
    log("[+] 完成")


if __name__ == "__main__":
    main()
