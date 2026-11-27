"""顺序读取速度测试：每块池成员盘读 2GB 连续区域（16MB 块），8 盘并行。

- 读取区域 = 各盘最长连续 freed slab 段的开头（与真实扫描 I/O 模式一致）
- 记录每盘 MB/s + 慢块（单次 16MB 读 >1.5s = 坏道停顿特征）
- 全程只读。需要管理员。
"""
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys_path = str(ROOT)
sys_path and None

import sys
sys.path.insert(0, sys_path)

CHUNK = 1 << 18
MB = 1 << 20
GB = 1 << 30
TEST_BYTES = 2 * GB
READ = 16 * MB
PSTART = 0x8100000
DISK_DEV = {1: "2", 2: "6", 127: "7", 191: "4", 192: "9", 193: "5", 194: "3", 195: "8"}

results = {}
_lock = threading.Lock()


def test(disk_id, pd, run):
    from ssrecover.rawdisk import RawDevice
    phys0 = run[0]
    base = PSTART + (phys0 + 2) * 0x10000000
    n_bytes = min(TEST_BYTES, len(run) * CHUNK)
    try:
        dev = RawDevice(f"\\\\.\\PhysicalDrive{pd}")
    except OSError as e:
        with _lock:
            results[disk_id] = dict(error=f"open: {e}")
        return
    t0 = time.time()
    slow = []
    off = 0
    try:
        while off < n_bytes:
            n = min(READ, n_bytes - off)
            t1 = time.time()
            try:
                dev.read(base + off, n)
            except OSError as e:
                with _lock:
                    results[disk_id] = dict(error=f"read@{off // MB}MB: {e}")
                return
            dt = time.time() - t1
            if dt > 1.5:
                slow.append((off // MB, round(dt, 2)))
            off += n
        el = time.time() - t0
        with _lock:
            results[disk_id] = dict(mbps=round(n_bytes / el / MB, 1),
                                    elapsed=round(el, 1), slow=len(slow),
                                    slow_detail=slow[:6])
    finally:
        dev.close()


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cache = np.load(ROOT / "tools" / "out" / "xor0_cache.npz")
    vals, keys = cache["vals"], cache["keys"]
    per_disk = {}
    for i in range(len(vals)):
        if vals[i] == 0:
            continue
        per_disk.setdefault(int(keys[i, 0]), []).append(int(keys[i, 1]))

    runs = {}
    for dk, slabs in per_disk.items():
        slabs = sorted(set(slabs))
        best = cur = [slabs[0]]
        for p in slabs[1:]:
            if p == cur[-1] + 1:
                cur.append(p)
            else:
                if len(cur) > len(best):
                    best = cur
                cur = [p]
        if len(cur) > len(best):
            best = cur
        runs[dk] = best

    print(f"各盘最长连续 freed 段（slab 数）: "
          f"{ {dk: len(runs[dk]) for dk in sorted(runs)} }", flush=True)
    threads = []
    t0 = time.time()
    for dk, pd in DISK_DEV.items():
        t = threading.Thread(target=test, args=(dk, pd, runs[dk]))
        t.start()
        threads.append(t)
    for t in threads:
        t.join()
    el = time.time() - t0

    print(f"\n== 顺序读测速结果（每盘 2GB，16MB 块，8 盘并行，总用时 {el:.0f}s）==")
    tot = 0
    for dk in sorted(results):
        r = results[dk]
        if "error" in r:
            print(f"  盘{dk} (PD{DISK_DEV[dk]}): 错误 {r['error']}")
            continue
        tot += r["mbps"]
        flag = "  ⚠ 慢" if r["mbps"] < 80 else ""
        print(f"  盘{dk} (PD{DISK_DEV[dk]}): {r['mbps']} MB/s  用时 {r['elapsed']}s  "
              f"慢块 {r['slow']} {r.get('slow_detail', '')}{flag}")
    print(f"\n聚合吞吐: {tot:.0f} MB/s")
    est = {dk: round(465 * 1024 / results[dk]["mbps"] / 60, 1)
           for dk in results if "mbps" in results[dk]}
    print(f"按此速度全盘 465GB 预计分钟数: {est}")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BaseException:
        import traceback
        print(traceback.format_exc(), file=sys.stderr)
        sys.exit(2)
