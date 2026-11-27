"""M4b 定点恢复（管理员运行）：已知 LCN → 锚点定位 → XOR 相交 → 提取。

不需要全盘扫描。每组只需：
  - 锚点扫描：~3200 候选 × 8B = ~26KB
  - XOR 匹配：纯内存 dict（~5M 项，NumPy 向量化）
  - 数据提取：= 文件大小本身

用法:
  python tools/recover_targeted.py MFT85              # 单文件
  python tools/recover_targeted.py --mkv              # 全部 mkv
  python tools/recover_targeted.py --unmapped         # 全部未映射文件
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

    def write(self, s):
        self.f.write(s)
        self.stdout.write(s)

    def flush(self):
        self.f.flush()
        self.stdout.flush()


def xornp(a, b):
    return (np.frombuffer(a, dtype=np.uint64) ^ np.frombuffer(b, dtype=np.uint64)).tobytes()


def file_clusters(e):
    """文件的簇 → [(LCN, 组E, 组内行, 文件内簇序号)]。"""
    out = []
    idx = 0
    for run in e.runs:
        lcn, cl = run.lcn, run.clusters
        if lcn < 0:
            idx += cl
            continue
        for k in range(cl):
            L = lcn + k
            row = L - 1 if L >= 1 else None
            if row is not None:
                E = 11128 + 4 * (row // 1024)
                out.append((L, E, row % 1024, idx))
            else:
                out.append((L, None, None, idx))
            idx += 1
    return out


def magic_for(name):
    n = name.lower()
    if n.endswith(".mkv"):
        return b"\x1a\x45\xdf\xa3"
    if n.endswith(".mp4"):
        return b"\x00\x00\x00\x18"  # ftyp box size (common)
    if n.endswith(".jpg"):
        return b"\xff\xd8\xff\xe1"
    return None


def main() -> int:
    sys.stdout = Tee(str(ROOT / "tools" / "out" / "recover_targeted.log"))
    if not is_admin():
        print("!! 需要管理员")
        return 1
    t0 = time.time()

    dest_root = Path("D:\\Recovery_R\\targeted")
    dest_root.mkdir(parents=True, exist_ok=True)
    do_all = "--mkv" in sys.argv or "--unmapped" in sys.argv
    mft_want = None
    for a in sys.argv[1:]:
        if a.isdigit():
            mft_want = int(a)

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

    # 选目标文件
    targets = []
    for e in entries:
        if not e.deleted or e.is_dir or e.resident_data is not None:
            continue
        if not e.runs or e.runs[0].lcn < 0:
            continue
        cl = file_clusters(e)
        unmapped = [(L, E, r, i) for L, E, r, i in cl if E is not None and E not in mapped]
        if not unmapped:
            continue
        if mft_want is not None:
            if e.mft_ref == mft_want:
                targets.append((e, cl, unmapped))
                break
            continue
        if do_all:
            targets.append((e, cl, unmapped))
        elif e.name.lower().endswith(".mkv"):
            targets.append((e, cl, unmapped))
    if mft_want is not None and not targets:
        # 也试非 unmapped 的
        for e in entries:
            if e.mft_ref == mft_want and e.deleted:
                targets.append((e, file_clusters(e), file_clusters(e)))
    targets.sort(key=lambda x: x[0].size)
    print(f"目标文件: {len(targets)} 个")
    if not targets:
        print("!! 无目标")
        return 1

    # 打开设备句柄
    devs = {}
    for did, dp in DISK_DEV.items():
        try:
            devs[did] = RawDevice(f"\\\\.\\PhysicalDrive{dp}")
        except OSError:
            pass
    print(f"设备: {len(devs)} 个")

    results = []
    for fi, (e, cl, unmapped) in enumerate(targets):
        tf = time.time()
        print(f"\n[{fi+1}/{len(targets)}] MFT{e.mft_ref} {e.path!r} {fmt_s(e.size)} "
              f"簇 {len(cl)} 组 {sorted({E for _, E, _, _ in unmapped})}")
        groups = sorted({E for _, E, _, _ in unmapped})
        file_data = bytearray(e.size)
        covered = bytearray(e.size)  # 1=有数据
        all_ok = True

        for E in groups:
            # 该组内的簇
            cl_in_g = [(L, r, i) for L, GE, r, i in cl if GE == E]
            rows = sorted({r for _, r, _ in cl_in_g})
            r_first = rows[0]
            first_idx = next(i for L, _, i in cl_in_g if L == cl_in_g[0][0])

            # 文件头魔数
            magic = magic_for(e.name)
            fstart = Path(e.path).stem
            # 锚点行 = 文件首簇的行（如果首簇在此组内）
            head_row = None
            min_idx = min(i for _, _, i in cl_in_g)
            for L, r, i in cl_in_g:
                if i == min_idx:
                    head_row = r
            # 锚点：首行 data position 0（如果首簇在此组）
            head_dpos = 0 if head_row is not None and min_idx == 0 else None

            # 尾锚点：FFD9（仅 jpg/mkv 尾部有 EOI 的格式）
            tail_anchor = None
            if e.name.lower().endswith(".jpg"):
                ffd9_off = e.size - 2
                # 找包含此偏移的簇
                for L, r, i in cl_in_g:
                    c_start = i * ROWV
                    c_end = c_start + ROWV
                    if c_start <= ffd9_off < c_end:
                        in_c = ffd9_off - c_start
                        dpos_j = in_c // CH
                        off_in_ch = in_c % CH
                        dcs = layout.data_cols_of(vd, r)
                        if dpos_j < len(dcs):
                            tail_anchor = (r, dcs[dpos_j], off_in_ch, b"\xff\xd9")
                        break
            elif e.name.lower().endswith(".mkv"):
                # MKV 尾部通常有 Void 元素或 Cues，不可靠 → 用文件头
                pass

            # 头锚点：首簇 data position 0 的魔数
            head_anchor = None
            if magic and head_row is not None and head_dpos == 0:
                dcs = layout.data_cols_of(vd, head_row)
                head_anchor = (head_row, dcs[0], 0, magic)

            # 选择锚点方案
            anchor_spec = head_anchor or tail_anchor
            if anchor_spec is None:
                print(f"  组 {E}: 无可用锚点，跳过")
                missing_chunks = len(cl_in_g) * vd.ncols
                continue

            row_a, seq_a, off_a, pat = anchor_spec
            print(f"  组 {E}: 锚点 行{row_a} seq{seq_a} 偏移 {off_a:#x} 模式 {pat[:4].hex()}")

            # Phase 1: 读取所有候选 slab 的行 r_first 前 8 字节（用于 XOR 匹配）
            # 以及锚点行的锚点偏移处字节（用于锚点扫描）
            n_cand = sum(len(v) for v in freed.values())
            X_vals = {}    # (disk, phys) -> uint64 (first 8B of row r_first)
            anchor_hits = []
            for did, slabs in sorted(freed.items()):
                dev = devs.get(did)
                if dev is None:
                    continue
                pstart = pstart_map.get(did, PSTART)
                for phys in slabs:
                    base = pstart + (phys + 2) * BLOCK + r_first * CH
                    try:
                        head8 = dev.read(base, 8)
                    except OSError:
                        continue
                    key = (did, phys)
                    X_vals[key] = int.from_bytes(head8, "big")
                    # 锚点扫描（如果在锚点行）
                    if row_a == r_first:
                        b = dev.read(base + off_a, len(pat))
                        if b == pat:
                            anchor_hits.append(key)
                    # 其他行的锚点（如果锚点行 ≠ r_first）
                    elif row_a in [rr for _, rr, _ in cl_in_g]:
                        base_a = pstart + (phys + 2) * BLOCK + row_a * CH
                        try:
                            b = dev.read(base_a + off_a, len(pat))
                            if b == pat:
                                anchor_hits.append(key)
                        except OSError:
                            pass

            # 过滤锚点命中
            seq_hit = None
            valid_hits = [k for k in anchor_hits if k in X_vals]
            if len(valid_hits) == 1:
                seq_hit = valid_hits[0]
                print(f"  锚点列 seq{seq_a} = 盘{seq_hit[0]}@{seq_hit[1]}")
            elif len(valid_hits) > 1:
                print(f"  锚点多命中 {len(valid_hits)}，暂取第一个")
                seq_hit = valid_hits[0]

            # Phase 2: XOR 相交（如果锚点成功定位了一列）
            colmap = {}
            if seq_hit is not None:
                colmap[seq_a] = seq_hit
                X_anchor = X_vals[seq_hit]
                unknown = [s for s in range(vd.ncols) if s != seq_a]
            else:
                # 无锚点 → 5-way XOR（暴力，限制候选）— 暂不支持
                print(f"  组 {E}: 无锚点，跳过（需 5-way XOR 搜索）")
                continue

            # 构建首行 first-8B 数组
            X_list = []
            X_keys = []
            X_disks = []
            for key, val in X_vals.items():
                if key[0] == seq_hit[0]:
                    continue  # 排除锚盘
                X_list.append(val)
                X_keys.append(key)
                X_disks.append(key[0])
            X_np = np.array(X_list, dtype=np.uint64)
            X_disk_np = np.array(X_disks, dtype=np.int32)
            n = len(X_np)
            X_anchor_np = np.uint64(X_anchor)

            # 4 未知列分两半
            h1 = unknown[:2]
            h2 = unknown[2:]
            print(f"  XOR: Y {h1} / Z {h2}（候选 {n}）")

            # Y 侧 pair-XOR: X[col_y1] ^ X[col_y2]
            # Z 侧 pair-XOR: X[col_z1] ^ X[col_z2]
            # 条件: X_anchor ^ Y ^ Z = 0 → Y = Z ^ X_anchor
            # 即: X[col_y1] ^ X[col_y2] == X[col_z1] ^ X[col_z2] ^ X_anchor

            # 构建 Y 表（所有 valid pairs 的 XOR → key）
            # Y 的两列可在任何非锚盘上
            # 为了减少组合数，先构建 pair-XOR 矩阵
            # PM[i][j] = X[i] ^ X[j] (i≠j, disk_i ≠ disk_j)
            # Y lookup: X_y1 ^ X_y2 ^ X_anchor == X_z1 ^ X_z2
            # → Y_pair_xor == Z_pair_xor ^ X_anchor
            # → 对每个 Z pair: 查找 Y_pair_xor == Z_pair_xor ^ X_anchor

            # 构建 Z pair XOR 哈希表
            ztab = {}
            for i in range(n):
                di = X_disk_np[i]
                if di == seq_hit[0]:
                    continue
                for j in range(n):
                    if j == i or X_disk_np[j] == X_disk_np[i]:
                        continue
                    if X_disk_np[j] == seq_hit[0]:
                        continue
                    zval = int(X_np[i] ^ X_np[j])
                    ztab.setdefault(zval, []).append((X_keys[i], X_keys[j]))

            # Y 枚举 + 查 Z 表
            found_cols = None
            for yi in range(n):
                di = X_disk_np[yi]
                if di == seq_hit[0]:
                    continue
                for yj in range(n):
                    if yj == yi or X_disk_np[yj] == di or X_disk_np[yj] == seq_hit[0]:
                        continue
                    yval = int(X_np[yi] ^ X_np[yj] ^ X_anchor_np)
                    hit = ztab.get(yval)
                    if hit:
                        for entry in hit:
                            z_d1, z_p1 = entry[0]
                            z_d2, z_p2 = entry[1]
                            dk = {seq_hit[0], X_disk_np[yi], X_disk_np[yj], z_d1, z_d2}
                            if len(dk) == 5:
                                found_cols = {
                                    seq_a: seq_hit,
                                    h1[0]: X_keys[yi], h1[1]: X_keys[yj],
                                    h2[0]: (z_d1, z_p1), h2[1]: (z_d2, z_p2),
                                }
                                print(f"  ✓ XOR 相交: 盘集 {sorted(dk)}")
                                break
                    if found_cols:
                        break
                if found_cols:
                    break

            if not found_cols:
                print(f"  ✗ 组 {E} XOR 相交未命中")
                all_ok = False
                continue

            # Phase 3: 多行验证 + 数据提取
            # 读取 5 列在文件所有行上的数据
            row_data = {}   # row -> {seq: chunk}
            for seq, (d, p) in colmap.items():
                dev = devs.get(d)
                if dev is None:
                    continue
                pstart = pstart_map.get(d, PSTART)
                for L, r, i in cl_in_g:
                    off = pstart + (p + 2) * BLOCK + r * CH
                    try:
                        row_data.setdefault(r, {})[seq] = dev.read(off, CH)
                    except OSError:
                        pass

            # XOR-0 验证
            all_xor0 = True
            for r in rows:
                rc = row_data.get(r, {})
                if len(rc) < vd.ncols:
                    continue
                acc = np.zeros(CH // 8, dtype=np.uint64)
                for s in range(vd.ncols):
                    ch = rc.get(s)
                    if ch is None:
                        continue
                    acc ^= np.frombuffer(ch, dtype=np.uint64)
                if acc.any():
                    all_xor0 = False

            # 提取文件数据
            for L, r, i in cl_in_g:
                dcs = layout.data_cols_of(vd, r)
                rc = row_data.get(r, {})
                for j, s in enumerate(dcs):
                    ch = rc.get(s)
                    if ch is not None:
                        fstart_b = i * ROWV
                        fend_b = min(fstart_b + CH, e.size)
                        take_start = max(0, fstart_b - e.size + len(file_data))
                        # 计算文件内偏移
                        foff = i * ROWV + j * CH
                        if foff < e.size:
                            end = min(foff + CH, e.size)
                            take = end - foff
                            if take > 0 and len(ch) >= take:
                                file_data[foff:foff + take] = ch[:take]
                                covered[foff:foff + take] = b"\x01" * take

        # 导出
        cov_pct = 100 * sum(covered) / max(1, e.size)
        fname = e.path.replace("\\", "_")
        dest = dest_root / fname
        dest.write_bytes(bytes(file_data))
        print(f"  [导出] {dest} ({e.size}B, 覆盖 {cov_pct:.1f}%, "
              f"头={bytes(file_data[:4]).hex()})")
        results.append({"ref": e.mft_ref, "path": e.path, "size": e.size,
                        "coverage": cov_pct, "file": str(dest)})

    (ROOT / "tools" / "out" / "recover_targeted.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n[+] 完成 {len(results)} 个文件，用时 {time.time()-t0:.0f}s")
    for d in devs.values():
        d.close()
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
        (ROOT / "tools" / "out" / "recover_targeted_crash.txt").write_text(tb, encoding="utf-8")
        print(tb, file=sys.stderr)
        sys.exit(2)
