"""freed 组绑定 + 提取（用内容索引）。

流程：
  1. 载入内容索引（每 slab 每块的魔数标志）
  2. 载入聚类干净组
  3. 对每个删除文件 F：
     a. runs → 头簇 (E_h, rin_h)；头块魔数 = 扩展名对应 magic
     b. 候选 slab = 索引中 rin_h 行带该魔数的 slab → 其所在组 = 候选组
     c. 绑定验证：读 rin_h..+4 五行 × 5 slab → parity 检测定列序
     d. 提取：F 的全部簇按标准布局读取；缺列用 parity 重建
  4. 输出 D:\Recovery_R\recovered_freed\ + freed_bind_report.json
"""
import hashlib
import json
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CHUNK = 1 << 18
MB = 1 << 20
GB = 1 << 30
NROWS, NCOLS, GVB = 1024, 5, 4
DEST = Path(r"D:\Recovery_R\recovered_freed")
INDEX = ROOT / "tools" / "out" / "content_index"

EXT_MAGIC = {"jpg": 0x1, "mkv": 0x2, "dng": 0x4, "tiff_le": 0x4,
             "par2": 0x10, "zip": 0x8, "mp4": 0x20}

read_registry = {}       # disk_id → (dev, t0)
reg_lock = threading.Lock()
READ_TIMEOUT = 30


def cancel_watchdog():
    """每 2s 巡检在途读取，超时 → CancelIoEx 中止（坏扇区区域不再无限卡死）。"""
    while True:
        time.sleep(2)
        now = time.time()
        with reg_lock:
            items = [(dk, dev, t0) for dk, (dev, t0) in read_registry.items()]
        for dk, dev, t0 in items:
            if now - t0 > READ_TIMEOUT:
                try:
                    dev.cancel_pending()
                except Exception:
                    pass
HEAD_BYTES = {"jpg": b"\xff\xd8\xff", "mkv": b"\x1a\x45\xdf\xa3",
              "dng": b"II*\x00", "par2": b"PAR2\x00PKT", "zip": b"PK\x03\x04"}


def data_cols(rin):
    pcol = (NCOLS - 1 - rin) % NCOLS
    return [(pcol + i) % NCOLS for i in range(1, NCOLS)]


def parity_col(rin):
    return (NCOLS - 1 - rin) % NCOLS


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    t0 = time.time()
    from ssrecover.engine import RecoveryEngine
    from ssrecover.rawdisk import RawDevice

    cw = threading.Thread(target=cancel_watchdog, daemon=True)
    cw.start()
    print("== 载入内容索引 ==")
    slab_mag = {}
    for f in sorted(INDEX.glob("disk_*.npz")):
        d = np.load(f)
        disk_id = int(f.stem.split("_")[1])
        for si, ph in enumerate(d["slabs"]):
            slab_mag[(disk_id, int(ph))] = d["mag"][si]
    print(f"索引 slab {len(slab_mag)}")

    print("== 载入聚类组 ==")
    gj = json.loads((ROOT / "tools" / "out" / "xor0_groups.json").read_text(encoding="utf-8"))
    slab2groups = defaultdict(list)
    for gi, g in enumerate(gj["groups"]):
        for s in g["slabs"]:
            slab2groups[(s["disk"], s["phys"])].append(gi)

    engine = RecoveryEngine(error_sink=lambda rec: None)
    print("== 扫描池 ==")
    pool = engine.scan_local_pool()
    vd = next(v for v in pool.virtual_disks if v.windows_vd_number is not None)
    target = next(p for p in engine.partitions if p.drive_letter == "R")
    vol_base = target.offset_vd
    vol = engine.open_volume(vd, target)
    entries, stats = engine.scan_filesystem()
    deleted = [e for e in entries
               if e.deleted and not e.is_dir and e.size and e.runs
               and all(r.lcn >= 0 for r in e.runs)]
    print(f"删除文件 {len(deleted)}（完整 runs）")

    pstart_map = {d.disk_id: d.partition_start for d in pool.disks}
    dev_cache = {}

    def get_dev(disk_id):
        if disk_id not in dev_cache:
            dev_path = next(d.device_path for d in pool.disks if d.disk_id == disk_id)
            dev_cache[disk_id] = RawDevice(dev_path)
        return dev_cache[disk_id]

    rc = {}

    def read_rows(disk_id, phys, r0, n):
        key = (disk_id, phys, r0)
        if key not in rc:
            dev = get_dev(disk_id)
            off = pstart_map[disk_id] + (phys + 2) * 0x10000000 + r0 * CHUNK
            nn = min(n, NROWS - r0)
            try:
                rc[key] = dev.read(off, nn * CHUNK)
            except OSError:
                rc[key] = b"\x00" * (nn * CHUNK)
        return rc[key]

    def chunk_of(slab, rin):
        dk, ph = slab
        r0 = (rin // 64) * 64
        if len(rc) > 120:
            rc.clear()
        buf = read_rows(dk, ph, r0, 64)
        o = (rin - r0) * CHUNK
        return buf[o:o + CHUNK]

    def pin_columns(gslabs, rin0):
        rows_data = {s: [chunk_of(s, r) for r in range(rin0, rin0 + 5)]
                     for s in gslabs}
        col_cand = {s: set(range(NCOLS)) for s in gslabs}
        for rin in range(rin0, rin0 + 5):
            pc = parity_col(rin)
            arrs = {s: np.frombuffer(rows_data[s][rin - rin0], dtype=np.uint64)
                    for s in gslabs}
            if any(len(a) < CHUNK // 8 for a in arrs.values()):
                return None
            pslabs = []
            for s in gslabs:
                others = [arrs[o] for o in gslabs if o != s]
                acc = others[0].copy()
                for o in others[1:]:
                    acc = acc ^ o
                if np.array_equal(acc, arrs[s]):
                    pslabs.append(s)
            if len(pslabs) != 1:
                return None
            for s in gslabs:
                if s == pslabs[0]:
                    col_cand[s] &= {pc}
                else:
                    col_cand[s] -= {pc}
        if any(len(c) != 1 for c in col_cand.values()):
            return None
        return {s: c.pop() for s, c in col_cand.items()}

    magic_index = defaultdict(list)
    for s, mag in slab_mag.items():
        for rin in np.nonzero(mag)[0]:
            magic_index[(int(rin), int(mag[rin]))].append(s)

    report = []
    DEST.mkdir(parents=True, exist_ok=True)
    bound = failed_head = bind_failed = 0
    for fi, e in enumerate(deleted):
        if fi % 25 == 0:
            print(f"[{fi}/{len(deleted)}] 绑定 {bound} ({time.time() - t0:.0f}s)", flush=True)
        ext = e.name.rsplit(".", 1)[-1].lower() if "." in e.name else ""
        flag = EXT_MAGIC.get(ext)
        if flag is None:
            report.append(dict(ref=e.mft_ref, name=e.name, status="no_magic"))
            continue
        voff_h = vol_base + e.runs[0].lcn * MB
        E_h = (voff_h // GB) * GVB
        rin_h = (voff_h % GB) // MB
        cands = magic_index.get((rin_h, flag), [])
        if not cands:
            failed_head += 1
            report.append(dict(ref=e.mft_ref, name=e.name, status="head_not_found",
                               E=E_h, rin=rin_h))
            continue
        gseen = []
        for s in cands:
            for gi in slab2groups.get(s, []):
                if gi not in gseen:
                    gseen.append(gi)
        done = False
        for gi in gseen:
            gslabs = [(s["disk"], s["phys"]) for s in gj["groups"][gi]["slabs"]]
            if len(gslabs) != NCOLS:
                continue
            colmap = pin_columns(gslabs, max(0, min(rin_h, NROWS - 5)))
            if colmap is None:
                continue
            col0 = data_cols(rin_h)[0]
            hs = next((s for s, c in colmap.items() if c == col0), None)
            if hs is None or not (slab_mag[hs][rin_h] & flag):
                continue
            # 绑定成功 → 提取
            bound += 1
            done = True
            col2slab = {c: s for s, c in colmap.items()}
            out = bytearray(e.size)
            covered = bytearray(e.size)
            run_acc = 0
            for r in e.runs:
                if r.lcn < 0:
                    run_acc += r.clusters
                    continue
                for c in range(r.clusters):
                    i = run_acc + c
                    voff = vol_base + (r.lcn + c) * MB
                    rin = (voff % GB) // MB
                    for jc in range(4):
                        foff = i * MB + jc * CHUNK
                        if foff >= e.size:
                            break
                        col = data_cols(rin)[jc]
                        nn = min(CHUNK, e.size - foff)
                        k = col2slab.get(col)
                        if k is None:
                            # 缺失列：parity 重建（在场列 XOR）
                            acc = None
                            for ci in range(NCOLS):
                                if ci == col:
                                    continue
                                kk = col2slab.get(ci)
                                if kk is None:
                                    acc = None
                                    break
                                ch = chunk_of(kk, rin)
                                if len(ch) < CHUNK or not any(ch):
                                    acc = None
                                    break
                                a = np.frombuffer(ch, dtype=np.uint64)
                                acc = a if acc is None else acc ^ a
                            if acc is None:
                                continue
                            data = acc.tobytes()[:nn]
                        else:
                            data = chunk_of(k, rin)[:nn]
                            if len(data) < nn or not any(data):
                                continue
                        out[foff:foff + nn] = data
                        covered[foff:foff + nn] = b"\x01" * nn
                run_acc += r.clusters
            cov = 100 * sum(covered) / max(1, e.size)
            rel = e.path.replace("\\", "_").replace(":", "")
            dest = DEST / f"{e.mft_ref}_{rel}"[:170]
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(bytes(out))
            report.append(dict(ref=e.mft_ref, name=e.name, size=e.size, status="bound",
                               group=gi, E=E_h, cov=cov,
                               colmap={f"{d_}_{p_}": c for (d_, p_), c in colmap.items()},
                               file=str(dest)))
            break
        if not done:
            bind_failed += 1
            report.append(dict(ref=e.mft_ref, name=e.name, status="bind_failed",
                               E=E_h, rin=rin_h, cands=len(gseen)))

    print(f"\n绑定 {bound}  头未找到 {failed_head}  绑定失败 {bind_failed}  "
          f"({time.time() - t0:.0f}s)")
    json.dump(report, open(ROOT / "tools" / "out" / "freed_bind_report.json", "w",
                           encoding="utf-8"), ensure_ascii=False, indent=1)
    print("[+] tools/out/freed_bind_report.json")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BaseException:
        import traceback
        print(traceback.format_exc(), file=sys.stderr)
        sys.exit(2)
