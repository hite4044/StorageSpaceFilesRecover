"""M4b 多进程加速版：内容锚点 + XOR-0 聚类 + 多进程。

每个已删除文件由一个独立工作进程处理：
  1. 用文件魔数在空闲 slab 对应行偏移处扫描 → 锚定数据列0
  2. 剩余 4 列：pair-XOR 相交（2+2 分半）
  3. 多行 XOR-0 验证
  4. 提取数据
"""
import itertools
import json
import multiprocessing as mp
import os
import sys
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ssrecover.rawdisk import RawDevice, is_admin  # noqa: E402
from ssrecover.engine import RecoveryEngine  # noqa: E402

CH = 0x40000
ROWV = 4 * CH
BLOCK = 0x10000000
PSTART = 0x8100000
DISK_DEV = {1: "2", 2: "6", 127: "7", 191: "4", 192: "9", 193: "5", 194: "3", 195: "8"}

_log_lock = threading.Lock()


class Tee:
    def __init__(self, path):
        self.f = open(path, "w", encoding="utf-8")
        self.stdout = sys.stdout

    def write(self, s):
        with _log_lock:
            self.f.write(s)
            self.stdout.write(s)

    def flush(self):
        self.f.flush()
        self.stdout.flush()


def log(msg):
    with _log_lock:
        print(msg, flush=True)
        sys.stdout.flush()


def xornp(a, b):
    return (np.frombuffer(a, dtype=np.uint64) ^ np.frombuffer(b, dtype=np.uint64)).tobytes()


def data_cols(row, ncols):
    pcol = (ncols - 1 - row) % ncols
    return [(pcol + j) % ncols for j in range(1, ncols)]


def process_file(args):
    """工作进程：处理单个文件。"""
    e, freed, pstart_map, dest_root, ncols = args
    ref = e.mft_ref
    e_path = e.path
    e_size = e.size
    e_name = e.name

    t0 = time.time()
    log(f"\n[PID{os.getpid()}] MFT{ref} {e_path!r} {e_size}B")

    groups = sorted({E for _, E, _, _ in e.runs if False} or set())
    # 重新计算 groups
    clusters = []
    for run in e.runs:
        lcn, cl = run.lcn, run.clusters
        if lcn < 0:
            idx_off = 0
            continue
        for k in range(cl):
            L = lcn + k
            row = L - 1
            E = 11128 + 4 * (row // 1024) if row >= 0 else None
            clusters.append((L, E, row % 1024 if row is not None else 0, idx))
            idx_off = idx
            idx += 1

    groups = sorted({E for _, E, _, _ in clusters if E is not None})
    file_data = bytearray(e_size)
    covered = bytearray(e_size)
    total_chunks = 0
    recovered_chunks = 0

    for E in groups:
        cl_g = [(L, r, i) for L, GE, r, i in clusters if GE == E]
        rows = sorted({r for _, r, _ in cl_g})
        r0 = rows[0]
        span = (rows[-1] - rows[0] + 1) * CH
        ncols = 5

        magic = None
        nl = e_name.lower()
        if nl.endswith(".mkv"):
            magic = b"\x1a\x45\xdf\xa3"
        elif nl.endswith(".jpg"):
            magic = b"\xff\xd8\xff\xe1\x45\x78\x69\x66"

        # 读候选行块
        slab_data = {}
        for did, slabs in freed.items():
            dp = DISK_DEV.get(did)
            if not dp:
                continue
            try:
                dev = RawDevice(f"\\\\.\\PhysicalDrive{dp}")
            except OSError:
                continue
            try:
                ps = PSTART
                for phys in slabs:
                    base = ps + (phys + 2) * BLOCK + r0 * CH
                    try:
                        raw = dev.read(base, span)
                    except OSError:
                        continue
                    d = {}
                    for r in rows:
                        o = (r - r0) * CH
                        d[r] = raw[o:o + CH]
                    slab_data[(did, phys)] = d
            finally:
                dev.close()

        log(f"  组 {E}: 读 {len(slab_data)} 候选 ({time.time()-t0:.0f}s)")

        # 锚点扫描
        anchors = []
        if magic:
            dcs0 = data_cols(r0, ncols)
            seq0 = dcs0[0]
            for (d, p), drows in slab_data.items():
                ch = drows.get(r0)
                if ch and ch[0:len(magic)] == magic:
                    anchors.append((d, p, seq0))
            log(f"  锚点: {[(f'盘{d}@{p}', f'seq{s}') for d, p, s in anchors]}")

        if not anchors:
            log(f"  ✗ 组 {E}: 无锚点")
            continue

        # XOR 相交
        best_colmap = None
        best_score = 0.0

        for anch_d, anch_p, anch_seq in anchors:
            anch_key = (anch_d, anch_p)
            anch_chunks = slab_data.get(anch_key, {})
            others = {k: v for k, v in slab_data.items() if k[0] != anch_d}
            other_keys = list(others.keys())
            unknown = [s for s in range(ncols) if s != anch_seq]
            if len(unknown) != 4:
                continue
            anch_d_chunks = {r: anch_chunks.get(r) for r in rows}

            # Y 哈希表
            ytab = {}
            for (d1, p1), (d2, p2) in itertools.product(other_keys, other_keys):
                if d1 == d2:
                    continue
                c1 = others.get((d1, p1), {})
                c2 = others.get((d2, p2), {})
                kp = []
                ok = True
                for r in rows:
                    a = anch_d_chunks.get(r)
                    b = c1.get(r)
                    c = c2.get(r)
                    if a is None or b is None or c is None:
                        ok = False
                        break
                    kp.append(xornp(a, xornp(b, c))[:16])
                if not ok:
                    continue
                ytab.setdefault(b"".join(kp), []).append((d1, p1, d2, p2))

            # Z 查找
            for (d3, p3), (d4, p4) in itertools.product(other_keys, other_keys):
                if d3 == d4 or d3 == anch_d or d4 == anch_d:
                    continue
                c3 = others.get((d3, p3), {})
                c4 = others.get((d4, p4), {})
                kp = []
                ok = True
                for r in rows:
                    a = c3.get(r)
                    b = c4.get(r)
                    if a is None or b is None:
                        ok = False
                        break
                    kp.append(xornp(a, b)[:16])
                if not ok:
                    continue
                zkey = b"".join(kp)
                hit = ytab.get(zkey)
                if hit:
                    for (da, pa, db, pb) in hit:
                        colmap = {
                            anch_seq: anch_key,
                            unknown[0]: (da, pa), unknown[1]: (db, pb),
                            unknown[2]: (d3, p3), unknown[3]: (d4, p4),
                        }
                        dset = set(v[0] for v in colmap.values())
                        if len(dset) != ncols:
                            continue
                        xor_pass = 0
                        for r in rows:
                            acc = np.zeros(CH // 8, dtype=np.uint64)
                            valid = True
                            for s in range(ncols):
                                d, p = colmap[s]
                                ch = slab_data.get((d, p), {}).get(r)
                                if ch is None:
                                    valid = False
                                    break
                                acc ^= np.frombuffer(ch, dtype=np.uint64)
                            if valid and not acc.any():
                                xor_pass += 1
                        score = xor_pass / max(1, len(rows))
                        if score > best_score:
                            best_score = score
                            best_colmap = colmap
                            log(f"  ✓ 盘集{sorted(dset)} score={score:.2f}")

        if not best_colmap or best_score < 0.5:
            log(f"  ✗ 组 {E}: 定位失败 (score={best_score:.2f})")
            continue

        # 提取
        for L, r, i in cl_g:
            dcs = data_cols(r, ncols)
            for j, seq in enumerate(dcs):
                d, p = best_colmap.get(seq, (None, None))
                if d is None:
                    continue
                dp = DISK_DEV.get(d)
                if not dp:
                    continue
                try:
                    dev = RawDevice(f"\\\\.\\PhysicalDrive{dp}")
                    off = PSTART + (p + 2) * BLOCK + r * CH
                    ch = dev.read(off, CH)
                    dev.close()
                except OSError:
                    continue
                foff = i * ROWV + j * CH
                end = min(foff + CH, e_size)
                take = end - foff
                if take > 0:
                    take = min(take, len(ch))
                    file_data[foff:foff + take] = ch[:take]
                    covered[foff:foff + take] = b"\x01" * take
                    recovered_chunks += 1
                total_chunks += 1

        cov_pct = 100 * sum(covered) / max(1, e_size)
        log(f"  [提取] 覆盖 {cov_pct:.1f}% ({recovered_chunks}/{total_chunks}) "
            f"({time.time()-tf:.0f}s)")

    cov_pct = 100 * sum(covered) / max(1, e_size)
    fname = e_path.replace("\\", "_")
    dest = Path(dest_root) / fname
    dest.write_bytes(bytes(file_data))
    head = bytes(file_data[:4])
    log(f"  [导出] {dest} ({e_size}B, 覆盖 {cov_pct:.1f}%, 头={head.hex()})")

    return {
        "ref": ref, "path": e_path, "size": e_size,
        "coverage": cov_pct,
        "head_ok": head[:3] == b"\xff\xd8\xff" or head[4:8] == b"\x1a\x45\xdf\xa3",
        "file": str(dest),
    }


def main():
    global _log_lock
    sys.stdout = Tee(str(ROOT / "tools" / "out" / "xor0_mp.log"))
    if not is_admin():
        print("!! 需要管理员")
        return 1
    t0 = time.time()

    dest_root = "D:\\Recovery_R\\recovered"
    do_all = "--all" in sys.argv
    limit = 10
    mft_want = None
    for a in sys.argv[1:]:
        if a.isdigit():
            mft_want = int(a)
        elif a.startswith("--limit="):
            limit = int(a.split("=")[1])
        elif a == "--all":
            do_all = True

    engine = RecoveryEngine(error_sink=lambda rec: None)
    log("== 扫描池 ==")
    pool = engine.scan_local_pool()
    vd = next(v for v in pool.virtual_disks if v.windows_vd_number is not None)
    target = next(p for p in engine.partitions if p.drive_letter == "R")
    vol = engine.open_volume(vd, target)
    entries, stats = engine.scan_filesystem()

    mapped = set()
    for E in (11128, 11132, 11324, 11328, 11520, 11916):
        for k in range(4):
            mapped.add(E + k)

    freed = {int(k): v for k, v in json.load(
        open(ROOT / "tools" / "out" / "freed_slabs.json", encoding="utf-8")).items()}
    pstart_map = {d.disk_id: d.partition_start for d in pool.disks}
    ncols = vd.ncols

    targets = []
    for e in entries:
        if not e.deleted or e.is_dir or e.resident_data is not None:
            continue
        if not e.runs or e.runs[0].lcn < 0:
            continue
        clusters = []
        has_unmapped = False
        idx = 0
        for run in e.runs:
            lcn, cl = run.lcn, run.clusters
            if lcn < 0:
                idx += cl
                continue
            for k in range(cl):
                L = lcn + k
                row = L - 1
                E = 11128 + 4 * (row // 1024) if row >= 0 else None
                clusters.append((L, E, row % 1024 if row is not None else 0, idx))
                if E is not None and E not in mapped:
                    has_unmapped = True
                idx += 1
        if not has_unmapped:
            continue
        if mft_want is not None:
            if e.mft_ref == mft_want:
                targets.append((e, clusters))
                break
            continue
        targets.append((e, clusters))
        if not do_all and len(targets) >= limit:
            break

    targets.sort(key=lambda x: -x[0].size)
    total_bytes = sum(e.size for e, _ in targets)
    log(f"目标文件: {len(targets)} 个, 总 {fmt_s(total_bytes)}")

    tasks = []
    for e, clusters in targets:
        tasks.append((
            {"ref": e.mft_ref, "path": e.path, "size": e.size, "name": e.name,
             "clusters": clusters},
            freed, pstart_map, dest_root, ncols,
        ))

    n_procs = min(mp.cpu_count(), 8)
    log(f"启动 {n_procs} 个工作进程…")
    results = []
    with mp.Pool(processes=n_procs) as pool_mp:
        async_results = [pool_mp.apply_async(process_file, (task,)) for task in tasks]
        for ar in async_results:
            try:
                r = ar.get(timeout=7200)
                results.append(r)
            except Exception as ex:
                log(f"工作进程异常: {ex}")

    log(f"\n[+] 完成 {len(results)} 文件，用时 {time.time()-t0:.0f}s")
    ok_count = sum(1 for r in results if r and r.get("coverage", 0) > 50)
    log(f"    覆盖率 >50%: {ok_count} 个")
    for r in results:
        if r:
            log(f"    {r['path']!r}: {r.get('coverage', 0):.1f}%")

    (ROOT / "tools" / "out" / "xor0_mp_results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return 0


def fmt_s(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f}{u}" if u == "B" else f"{n:.1f}{u}"
        n /= 1024
    return f"{n:.1f}TB"


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BaseException:
        import traceback
        tb = traceback.format_exc()
        (ROOT / "tools" / "out" / "xor0_mp_crash.txt").write_text(tb, encoding="utf-8")
        print(tb, file=sys.stderr)
        sys.exit(2)
