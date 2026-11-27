# -*- coding: utf-8 -*-
"""池状态快速探测：虚拟盘挂载状态、分区、盘符。"""
import sys
import os

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

log = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "out", "probe_state.log"), "w", encoding="utf-8", buffering=1)
sys.stdout = log
sys.stderr = log
from ssrecover.engine import RecoveryEngine

engine = RecoveryEngine(error_sink=lambda rec: None)
pool = engine.scan_local_pool()
print(f"物理盘 {len(pool.disks)}:")
for d in pool.disks:
    print(f"  disk {d.disk_id}: {d.device_path}  pstart={d.partition_start:#x}")
print(f"虚拟盘 {len(pool.virtual_disks)}:")
for v in pool.virtual_disks:
    print(f"  vd: windows_vd_number={v.windows_vd_number}  id={getattr(v, 'vd_id', '?')}")
print(f"分区 {len(engine.partitions)}:")
for p in engine.partitions:
    print(f"  {p.drive_letter}: offset_vd={p.offset_vd:#x}")
