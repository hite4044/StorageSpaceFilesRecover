"""绑定失败诊断：追踪几个失败文件的完整绑定过程，打印每步细节。

输出：候选 slab、候选组、组内 5 行实际内容（零块/数据块统计）、
parity 检测每行结果、列候选收敛过程、头魔数复核结果。
需要管理员。
"""
import hashlib
import json
import sys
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
INDEX = ROOT / "tools" / "out" / "content_index"

EXT_MAGIC = {"jpg": 0x1, "mkv": 0x2, "dng": 0x4, "tiff_le": 0x4,
             "par2": 0x10, "zip": 0x8, "mp4": 0x20}
HEAD_BYTES = {"jpg": b"\xff\xd8\xff", "mkv": b"\x1a\x45\xdf\xa3",
              "dng": b"II*\x00", "par2": b"PAR2\x00PKT", "zip": b"PK\x03\x04"}


def data_cols(rin):
    pcol = (NCOLS - 1 - rin) % NCOLS
    return [(pcol + i) % NCOLS for i in range(1, NCOLS)]


def parity_col(rin):
    return (NCOLS - 1 - rin) % NCOLS


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    from ssrecover.engine import RecoveryEngine
    from ssrecover.rawdisk import RawDevice

    print("== 载入内容索引 ==")
    slab_mag = {}
    for f in sorted(INDEX.glob("disk_*.npz")):
        d = np.load(f)
        disk_id = int(f.stem.split("_")[1])
        for si, ph in enumerate(d["slabs"]):
            slab_mag[(disk_id, int(ph))] = d["mag"][si].copy()
    print(f"索引 slab {len(slab_mag)}")
    nz_total = sum(int((m != 0).sum()) for m in slab_mag.values())
    print(f"索引中非零魔数块总数: {nz_total}")

    print("== 载入聚类组 ==")
    gj = json.loads((ROOT / "tools" / "out" / "xor0_groups.json").read_text(encoding="utf-8"))
    slab2groups = defaultdict(list)
    for gi, g in enumerate(gj["groups"]):
        for s in g["slabs"]:
            slab2groups[(s["disk"], s["phys"])].append(gi)
    print(f"组 {gj['count']}")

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
    print(f"删除文件 {len(deleted)}")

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
            if len(rc) > 60:
                rc.clear()
            dev = get_dev(disk_id)
            off = pstart_map[disk_id] + (phys + 2) * 0x10000000 + r0 * CHUNK
            nn = min(n, NROWS - r0)
            try:
                rc[key] = dev.read(off, nn * CHUNK)
            except OSError as ex:
                print(f"    !! 读失败 盘{disk_id}/p{phys} 行{r0}: {ex}")
                rc[key] = b"\x00" * (nn * CHUNK)
        return rc[key]

    def chunk_of(slab, rin):
        dk, ph = slab
        r0 = (rin // 32) * 32
        if len(rc) > 60:
            rc.clear()
        buf = read_rows(dk, ph, r0, 32)
        o = (rin - r0) * CHUNK
        return buf[o:o + CHUNK]

    def head_of(e):
        lcn0 = e.runs[0].lcn
        voff = vol_base + lcn0 * MB
        return (voff // GB) * GVB, (voff % GB) // MB

    # 找 3 个有代表性的失败文件：jpg / mp4 / dng 各一
    picks = []
    seen_ext = set()
    for e in deleted:
        ext = e.name.rsplit(".", 1)[-1].lower() if "." in e.name else ""
        if ext in ("jpg", "mp4", "dng") and ext not in seen_ext:
            picks.append(e)
            seen_ext.add(ext)
        if len(picks) == 3:
            break

    for e in picks:
        ext = e.name.rsplit(".", 1)[-1].lower()
        flag = EXT_MAGIC[ext]
        hb = HEAD_BYTES.get(ext, b"")
        E_h, rin_h = head_of(e)
        print(f"\n===== {e.name[:50]} ({ext}, {e.size / 1e6:.1f}MB) =====")
        print(f"  头簇: E={E_h} rin={rin_h}  期望魔数: {hb.hex()}")
        cands = magic_idx_lookup(slab_mag, rin_h, flag)
        print(f"  魔数@行{rin_h} 候选 slab: {len(cands)}")
        for s in cands[:6]:
            fp = slab_fps_of(slab_mag, s)
            ch = chunk_of(s, rin_h)
            nz = sum(1 for b in ch if b)
            head_match = ch[:len(hb)] == hb if hb else None
            print(f"    slab 盘{s[0]}/p{s[1]}: 块前64B指纹={fp:016x} "
                  f"非零字节={nz}/4096  头16B={ch[:16].hex()}  魔数匹配={head_match}")
        gseen = []
        for s in cands:
            for gi in slab2groups.get(s, []):
                if gi not in gseen:
                    gseen.append(gi)
        print(f"  候选组: {gseen[:6]}")
        for gi in gseen[:3]:
            gslabs = [(s["disk"], s["phys"]) for s in gj["groups"][gi]["slabs"]]
            print(f"  组#{gi} slabs: {gslabs}")
            # 5 行 × 5 slab 的 parity 追踪
            rows_data = {s: [chunk_of(s, r) for r in range(rin_h, rin_h + 5)]
                         for s in gslabs}
            for rin in range(rin_h, rin_h + 5):
                arrs = {s: np.frombuffer(rows_data[s][rin - rin_h], dtype=np.uint64)
                        for s in gslabs}
                zc = {s: int((arrs[s] == 0).sum()) for s in gslabs}
                allzero = all(z == arrs[s].size for s, z in zc.items())
                pslabs = []
                for s in gslabs:
                    others = [arrs[o] for o in gslabs if o != s]
                    acc = others[0].copy()
                    for o in others[1:]:
                        acc = acc ^ o
                    if np.array_equal(acc, arrs[s]):
                        pslabs.append(s)
                pcol = parity_col(rin)
                dc = data_cols(rin)
                print(f"    组行{rin}: pcol={pcol} dcols={dc} 全零={allzero} "
                      f"零块数={list(zc.values())} parity匹配slab数={len(pslabs)}")
        # 头魔数复核：候选组的行 rin_h 各 slab 的头 16B
        print("  行rin_h 各slab 头16B:")
        for s in cands[:6]:
            ch = chunk_of(s, rin_h)
            print(f"    盘{s[0]}/p{s[1]}: {ch[:16].hex()}")

    print("\n[+] 诊断完成")
    return 0


def magic_idx_lookup(slab_mag, rin, flag):
    out = []
    for s, mag in slab_mag.items():
        if rin < mag.size and (mag[rin] & flag):
            out.append(s)
    return out


def slab_fps_of(slab_mag, s):
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BaseException:
        import traceback
        print(traceback.format_exc(), file=sys.stderr)
        sys.exit(2)
