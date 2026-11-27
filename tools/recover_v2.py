"""M4b v2（管理员运行）：多锚点验证 + 定点恢复。

改进：对每个锚点命中都跑完整的 XOR-0 多行验证，选验证通过率最高的组合。
支持 MKV/JPG/MP4。输出到 D:\\Recovery_R\\recovered。

用法: python tools/recover_v2.py [--mkv] [--limit N] [MFT引用号]
"""
import itertools
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ssrecover.engine import RecoveryEngine  # noqa: E402
from ssrecover.rawdisk import RawDevice, is_admin  # noqa: E402
from ssrecover import layout, BLOCK  # noqa: E402

CH = 0x40000
ROWV = 4 * CH
PSTART = 0x8100000
DISK_DEV = {1: "2", 2: "6", 127: "7", 191: "4", 192: "9", 193: "5", 194: "3", 195: "8"}


class Tee:
    def __init__(self, path):
        self.f = open(path, "w", encoding="utf-8")
        self.stdout = sys.stdout
        import threading
        self.lock = threading.Lock()

    def write(self, s):
        with self.lock:
            self.f.write(s)
            self.stdout.write(s)

    def flush(self):
        self.f.flush()
        self.stdout.flush()


def xornp(a, b):
    return (np.frombuffer(a, dtype=np.uint64) ^ np.frombuffer(b, dtype=np.uint64)).tobytes()


def xor_rows(chunks_by_col, rows, ncols):
    """对多行逐行 XOR。返回 {row: xor_bytes}。"""
    out = {}
    for r in rows:
        acc = None
        for s in range(ncols):
            ch = chunks_by_col.get(s, {}).get(r)
            if ch is None:
                acc = None
                break
            acc = ch if acc is None else xornp(acc, ch)
        if acc is not None and not any(acc):
            out[r] = acc
    return out


def magic_for(name):
    n = name.lower()
    if n.endswith(".mkv"):
        return b"\x1a\x45\xdf\xa3", 0          # magic, 在文件头中的偏移
    if n.endswith(".mp4"):
        return None, 0                          # MP4 头可变
    if n.endswith(".jpg"):
        return b"\xff\xd8\xff\xe1\x45\x78\x69\x66", 0
    return None, 0


def main() -> int:
    sys.stdout = Tee(str(ROOT / "tools" / "out" / "recover_v2.log"))
    if not is_admin():
        print("!! 需要管理员")
        return 1
    t0 = time.time()

    dest_root = Path("D:\\Recovery_R\\recovered")
    dest_root.mkdir(parents=True, exist_ok=True)
    do_all = "--mkv" in sys.argv or "--all" in sys.argv
    limit = 5
    mft_want = None
    for a in sys.argv[1:]:
        if a.isdigit():
            mft_want = int(a)
        elif a.startswith("--limit="):
            limit = int(a.split("=")[1])

    engine = RecoveryEngine(error_sink=lambda rec: None)
    print("== 扫描池 ==")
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

    # 选目标文件：已删、JPG、2-20MB、有未映射簇
    targets = []
    for e in entries:
        if not e.deleted or e.is_dir or e.resident_data is not None:
            continue
        if not e.runs or e.runs[0].lcn < 0:
            continue
        if not e.name.lower().endswith(".jpg"):
            continue
        if not (2 * 1024 * 1024 <= e.size <= 20 * 1024 * 1024):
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
                E = 11128 + 4 * (row // 1024)
                if row < 0:
                    idx += 1
                    continue
                clusters.append((L, E, row % 1024, idx))
                if E not in mapped:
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
        if len(targets) >= limit and mft_want is None:
            break

    print(f"目标文件: {len(targets)} 个")
    if not targets:
        print("!! 无目标")
        return 1

    # 打开设备
    devs = {}
    for did, dp in DISK_DEV.items():
        try:
            devs[did] = RawDevice(f"\\\\.\\PhysicalDrive{dp}")
        except OSError:
            pass
    print(f"设备: {len(devs)}")

    results = []
    for fi, (e, clusters) in enumerate(targets):
        tf = time.time()
        print(f"\n[{fi+1}/{len(targets)}] MFT{e.mft_ref} {e.path!r} {e.size}B")
        groups = sorted({E for _, E, _, _ in clusters if E is not None and E not in mapped})
        if not groups:
            print("  跳过（全部已映射）")
            continue

        file_data = bytearray(e.size)
        covered = bytearray(e.size)
        total_chunks = 0
        recovered_chunks = 0

        for E in groups:
            cl_g = [(L, r, idx) for L, Eg, r, idx in clusters if Eg == E]
            rows = sorted({r for _, r, _ in cl_g})
            r0 = rows[0]
            ncols = vd.ncols

            # 文件头锚点：首簇 data position 0 的 Exif 头
            magic, magic_off = magic_for(e.name)
            # 找文件的首簇（idx 最小）在此组内的行
            first_idx = min(idx for _, _, idx in cl_g)
            head_row = None
            for L, r, idx in cl_g:
                if idx == first_idx:
                    head_row = r
                    break
            head_dpos = None
            if head_row is not None and magic:
                # 文件首簇 → data position 0
                head_dpos = 0

            # 尾锚点：FFD9 在最后簇内
            last_idx = max(idx for _, _, idx in cl_g)
            tail_row = None
            tail_dpos = None
            tail_off = None
            for L, r, idx in cl_g:
                if idx == last_idx:
                    tail_row = r
                    break
            if tail_row is not None:
                # 文件尾在最后簇内的偏移
                last_c_start = last_idx * ROWV
                ffd9_off = e.size - 2
                in_c = ffd9_off - last_c_start
                if 0 <= in_c < ROWV:
                    j = in_c // CH
                    dcs = layout.data_cols_of(vd, tail_row)
                    if j < len(dcs):
                        tail_dpos = j
                        tail_off = in_c % CH
                        tail_row = tail_row

            print(f"  组 {E}: 行 {rows}..{rows[-1]} ({len(rows)} 行), "
                  f"头锚=行{head_row} 尾锚=行{tail_row} dpos{tail_dpos}")

            # Phase 1: 读所有候选 slab 的所有行块（仅需要行）
            # 按 (盘, 物理块) → {行: chunk}
            slab_data = {}
            read_bytes = 0
            for did, slabs in sorted(freed.items()):
                dev = devs.get(did)
                if dev is None:
                    continue
                pstart = pstart_map.get(did, PSTART)
                for phys in slabs:
                    base = pstart + (phys + 2) * BLOCK + rows[0] * CH
                    span = (rows[-1] - rows[0] + 1) * CH
                    try:
                        raw = dev.read(base, span)
                    except OSError:
                        continue
                    read_bytes += span
                    d = {}
                    for r in rows:
                        o = (r - rows[0]) * CH
                        d[r] = raw[o:o + CH]
                    slab_data[(did, phys)] = d
            print(f"  读取 {len(slab_data)} 候选 × {read_bytes // (1024*1024)}MB")

            # Phase 2: 锚点扫描
            # 尾锚点：在 tail_row 的 data position tail_dpos，offset tail_off 找 FFD9
            tail_anchors = []
            if tail_dpos is not None:
                dcs = layout.data_cols_of(vd, tail_row)
                seq_t = dcs[tail_dpos]
                for key, d in slab_data.items():
                    ch = d.get(tail_row, b"")
                    if ch[tail_off:tail_off + 2] == b"\xff\xd9":
                        tail_anchors.append((key, seq_t))
            print(f"  尾锚点命中: {[(f'盘{k[0]}@{k[1]}', f'seq{s}') for k, s in tail_anchors]}")

            # 头锚点：在 head_row 的 data position 0 找 magic
            head_anchors = []
            if head_dpos == 0 and magic:
                dcs = layout.data_cols_of(vd, head_row)
                seq_h = dcs[0]
                for key, d in slab_data.items():
                    ch = d.get(head_row, b"")
                    if ch[magic_off:magic_off + len(magic)] == magic:
                        head_anchors.append((key, seq_h))
            print(f"  头锚点命中: {[(f'盘{k[0]}@{k[1]}', f'seq{s}') for k, s in head_anchors]}")

            # Phase 3: XOR-0 多行验证（对每个锚点组合）
            # 对每个尾锚点 (disk, phys, seq) 作为一列：
            #   其余 4 列用 XOR-0 meet-in-middle 搜索
            #   验证：XOR-0 必须对全部行成立

            best_colmap = None
            best_score = 0

            for anch_key, anch_seq in tail_anchors + head_anchors:
                anch_disk = anch_key[0]
                anch_row = tail_row if (anch_key, anch_seq) in tail_anchors else head_row
                if anch_row is None:
                    continue

                # 锚列的块
                anch_chunks = slab_data.get(anch_key, {})
                if not anch_chunks:
                    continue

                # 其他候选（排除锚盘）
                others = {k: v for k, v in slab_data.items() if k[0] != anch_disk}
                if not others:
                    continue

                # 未知列 = 除锚列外的 4 列
                unknown = [s for s in range(ncols) if s != anch_seq]
                if len(unknown) != 4:
                    continue

                # 2+2 分半
                h1, h2 = unknown[:2], unknown[2:]

                # 构建锚列 XOR 基准
                # X_anchored = anchor 行的 XOR 贡献
                # XOR-0: chunk_anch ^ chunk_u1 ^ chunk_u2 ^ chunk_u3 ^ chunk_u4 = 0
                # → chunk_u1 ^ chunk_u2 = chunk_anch ^ chunk_u3 ^ chunk_u4

                # Y 侧 (h1): 对每个 (dA,pA,dB,pB): Y[r] = chunk_anch[r] ^ chunk_uA[r] ^ chunk_uB[r]
                # Z 侧 (h2): 对每个 (dC,pC,dD,pD): Z[r] = chunk_uC[r] ^ chunk_uD[r]
                # 条件: Y[r] == Z[r] for all r

                # 构建 Y 哈希表
                ytab = {}
                cand_others = list(others.keys())
                for (dA, pA), (dB, pB) in itertools.product(cand_others, cand_others):
                    if dA == dB:
                        continue
                    da = others[(dA, pA)]
                    db = others[(dB, pB)]
                    key_parts = []
                    ok = True
                    for r in rows:
                        aa = da.get(r)
                        ab = db.get(r)
                        an = anch_chunks.get(r)
                        if aa is None or ab is None or an is None:
                            ok = False
                            break
                        v = xornp(an, xornp(aa, ab))
                        key_parts.append(v[:16])
                    if not ok:
                        continue
                    ykey = b"".join(key_parts)
                    ytab.setdefault(ykey, []).append((dA, pA, dB, pB))

                # Z 侧查找
                for (dC, pC), (dD, pD) in itertools.product(cand_others, cand_others):
                    if dC == dD or dC == anch_disk or dD == anch_disk:
                        continue
                    if dC in (dA for dA, _, _, _ in ytab.get(b"", []) if False):
                        pass
                    dc = others.get((dC, pC))
                    dd = others.get((dD, pD))
                    if dc is None or dd is None:
                        continue
                    key_parts = []
                    ok = True
                    for r in rows:
                        cc = dc.get(r)
                        cd = dd.get(r)
                        if cc is None or cd is None:
                            ok = False
                            break
                        v = xornp(cc, cd)
                        key_parts.append(v[:16])
                    if not ok:
                        continue
                    zkey = b"".join(key_parts)
                    hit = ytab.get(zkey)
                    if hit:
                        # 验证：完整 XOR-0（全 256KB，不只前 16B）
                        for (dA, pA, dB, pB) in hit:
                            da = others.get((dA, pA))
                            db = others.get((dB, pB))
                            if da is None or db is None:
                                continue
                            # 构建列映射
                            colmap = {anch_seq: anch_key}
                            colmap[h1[0]] = (dA, pA)
                            colmap[h1[1]] = (dB, pB)
                            colmap[h2[0]] = (dC, pC)
                            colmap[h2[1]] = (dD, pD)
                            # 检查 5 盘互异
                            dset = set(k[0] for k in colmap.values())
                            if len(dset) != 5:
                                continue
                            # 多行 XOR-0 完整验证
                            xor_pass = 0
                            for r in rows:
                                acc = np.zeros(CH // 8, dtype=np.uint64)
                                valid = True
                                for s in range(ncols):
                                    dk, dp = colmap[s]
                                    sd = slab_data.get((dk, dp), {})
                                    ch = sd.get(r)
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
                                print(f"  ✓ 5元组 盘集{sorted(dset)} "
                                      f"XOR-0 {xor_pass}/{len(rows)} 行 (score={score:.2f})")
                if best_colmap:
                    break
                # 清理 Y 表释放内存
                del ytab

            if best_colmap is None or best_score < 0.5:
                print(f"  ✗ 组 {E}: 未找到可靠的 5 列映射 (best_score={best_score:.2f})")
                continue

            # Phase 4: 数据提取
            print(f"  == 提取 (score={best_score:.2f}) ==")
            for L, r, idx in cl_g:
                dcs = layout.data_cols_of(vd, r)
                for j, seq in enumerate(dcs):
                    dk, dp = best_colmap.get(seq, (None, None))
                    if dk is None:
                        continue
                    sd = slab_data.get((dk, dp), {})
                    ch = sd.get(r)
                    if ch is None:
                        continue
                    foff = idx * ROWV + j * CH
                    end = min(foff + CH, e.size)
                    take = end - foff
                    if take > 0:
                        take = min(take, len(ch))
                        file_data[foff:foff + take] = ch[:take]
                        covered[foff:foff + take] = b"\x01" * take
                        total_chunks += 1
                        recovered_chunks += 1
                    total_chunks += 0

        cov_pct = 100 * sum(covered) / max(1, e.size)
        fname = e.path.replace("\\", "_")
        dest = dest_root / fname
        dest.write_bytes(bytes(file_data))
        head_ok = bytes(file_data[:4]) == b"\x00\x00\x00\x18" or bytes(file_data[:3]) == b"\xff\xd8\xff"
        print(f"  [导出] {dest} ({e.size}B, 覆盖 {cov_pct:.1f}%, "
              f"chunk {recovered_chunks}/{total_chunks}, 头 {'✓' if head_ok else '✗'})")
        results.append({"ref": e.mft_ref, "path": e.path, "size": e.size,
                        "coverage": cov_pct, "head_ok": head_ok, "file": str(dest)})

    (ROOT / "tools" / "out" / "recover_v2.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n[+] 完成 {len(results)} 个文件，用时 {time.time()-t0:.0f}s")
    for d in devs.values():
        d.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BaseException:
        import traceback
        tb = traceback.format_exc()
        (ROOT / "tools" / "out" / "recover_v2_crash.txt").write_text(tb, encoding="utf-8")
        print(tb, file=sys.stderr)
        sys.exit(2)
