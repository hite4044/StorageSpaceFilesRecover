"""内容索引扫描：全量扫过所有 freed slab，构建块级指纹索引。

对每个 freed slab 的每个 256KB 对齐块记录：
  - 8 字节指纹（blake2b，前 64 字节）
  - 魔数标志（jpg/mp4/mkv/dng/tiff/par2/zip，块对齐头）
输出 tools/out/content_index/ 磁盘检查点（numpy），支持断点续扫。
全部只读。需要管理员。预计 ~1 小时（8 盘并行，3.7TB）。
"""
import hashlib
import json
import sys
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CHUNK = 1 << 18
READ = 16 * MB if (MB := 1 << 20) else 0
OUT = ROOT / "tools" / "out" / "content_index"
CACHE = ROOT / "tools" / "out" / "xor0_cache.npz"

MAGICS = [
    (b"\xff\xd8\xff", "jpg"),
    (b"\x1a\x45\xdf\xa3", "mkv"),
    (b"II*\x00", "tiff_le"),
    (b"MM\x00*", "tiff_be"),
    (b"PAR2\x00PKT", "par2"),
    (b"PK\x03\x04", "zip"),
]

_log_lock = threading.Lock()


def log(m):
    with _log_lock:
        print(m, flush=True)


def magic_flag(head: bytes) -> int:
    f = 0
    for i, (mg, _) in enumerate(MAGICS):
        if head[:len(mg)] == mg:
            f |= 1 << i
    # mp4: ftyp 在偏移 4
    if head[4:8] == b"ftyp":
        f |= 1 << len(MAGICS)
    return f


def scan_disk(disk_id, dev_path, slabs, pstart, out_dir):
    from ssrecover.rawdisk import RawDevice
    out_file = out_dir / f"disk_{disk_id}.npz"
    if out_file.exists():
        log(f"[盘{disk_id}] 已有索引，跳过")
        return
    dev = RawDevice(dev_path)
    try:
        fps = np.zeros((len(slabs), 1024), dtype=np.uint64)
        mag = np.zeros((len(slabs), 1024), dtype=np.uint8)
        t0 = time.time()
        for si, phys in enumerate(slabs):
            base = pstart + (phys + 2) * 0x10000000
            buf = dev.read(base, CHUNK * 1024)
            for ci in range(1024):
                ch = buf[ci * CHUNK:(ci + 1) * CHUNK]
                fps[si, ci] = int.from_bytes(
                    hashlib.blake2b(ch[:64], digest_size=8).digest(), "big")
                mag[si, ci] = magic_flag(ch[:16])
            if si % 50 == 0:
                el = time.time() - t0
                log(f"[盘{disk_id}] {si}/{len(slabs)} slab ({el:.0f}s, "
                    f"{el / max(1, si + 1) * (len(slabs) - si) / 60:.0f}min 剩余)")
        np.savez_compressed(out_file, fps=fps, mag=mag,
                            slabs=np.array(slabs, dtype=np.int64))
        log(f"[盘{disk_id}] 完成 → {out_file.name} ({time.time() - t0:.0f}s)")
    finally:
        dev.close()


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    from ssrecover.engine import RecoveryEngine

    OUT.mkdir(parents=True, exist_ok=True)
    cache = np.load(CACHE)
    vals = cache["vals"]
    keys = cache["keys"]
    # 跳过零指纹（从未写入）slab
    per_disk = {}
    for i in range(len(vals)):
        if vals[i] == 0:
            continue
        per_disk.setdefault(int(keys[i, 0]), []).append(int(keys[i, 1]))
    for d in per_disk:
        per_disk[d] = sorted(per_disk[d])
    total = sum(len(v) for v in per_disk.values())
    print(f"待扫 slab {total} 个（8 盘并行）", flush=True)

    engine = RecoveryEngine(error_sink=lambda rec: None)
    pool = engine.scan_local_pool()
    pstart_map = {d.disk_id: d.partition_start for d in pool.disks}
    dev_map = {d.disk_id: d.device_path for d in pool.disks}

    threads = []
    for dk, slabs in sorted(per_disk.items()):
        t = threading.Thread(target=scan_disk,
                             args=(dk, dev_map[dk], slabs, pstart_map[dk], OUT))
        t.start()
        threads.append(t)
        time.sleep(0.5)
    for t in threads:
        t.join()
    print(f"[+] 全部完成 → {OUT}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BaseException:
        import traceback
        print(traceback.format_exc(), file=sys.stderr)
        sys.exit(2)
