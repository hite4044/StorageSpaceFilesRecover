"""M4b XOR-0 聚类恢复（管理员运行）。

原理：空闲 slab 中同一组的 5 列满足 XOR-0。
读每 slab 行 0 的前 8 字节 → NumPy 求所有 pair-XOR → 对每个第 5 列 searchsorted。
一次聚类识别全部已解分配组 → 按文件的 LCN 映射提取数据。

用法:
  python tools/xor0_recover.py read     # Phase 1: 读列头并缓存
  python tools/xor0_recover.py cluster  # Phase 2: XOR-0 聚类
  python tools/xor0_recover.py recover MFT编号  # Phase 3: 提取文件
  python tools/xor0_recover.py all MFT编号      # 全流程
"""
import json
import struct
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ssrecover.engine import RecoveryEngine  # noqa: E402
from ssrecover.rawdisk import RawDevice, is_admin  # noqa: E402
from ssrecover import layout, BLOCK  # noqa: E402

PSTART = 0x8100000
CH = 0x40000
ROWV = 4 * CH
DISK_DEV = {1: "2", 2: "6", 127: "7", 191: "4", 192: "9", 193: "5", 194: "3", 195: "8"}
CACHE = ROOT / "tools" / "out" / "xor0_cache.npz"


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


def fmt_s(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f}{u}" if u == "B" else f"{n:.1f}{u}"
        n /= 1024
    return f"{n:.1f}TB"


# ================================================================
# Phase 1: 读列头
# ================================================================
def phase_read(engine, row=0):
    """读每个空闲 slab 在 row 行的前 8 字节。"""
    print("== Phase 1: 读列头 ==")
    pool = engine.pool
    mapped = set()
    for E in (11128, 11132, 11324, 11328, 11520, 11916):
        for k in range(4):
            mapped.add(E + k)

    # 收集全部空闲 slab
    freed = {}   # disk_id → [phys, ...]
    t4_by_key = {}
    for rec in pool.all_type4:
        key = (rec["E"], rec["seq"])
        t4_by_key[key] = (rec["disk"], rec["phys"])

    # 全容量范围
    CAP = int(499972571136 / (256 * 1024 * 1024)) - 2   # ≈1860
    for d in pool.disks:
        used = {p for (E, s), (dd, p) in t4_by_key.items() if dd == d.disk_id}
        free = sorted(set(range(CAP + 1)) - used)
        freed[d.disk_id] = free

    total = sum(len(v) for v in freed.values())
    print(f"空闲 slab: {total} 个 ({ {d: len(v) for d, v in sorted(freed.items())} })")

    # 读列头
    keys = []
    vals = np.zeros(total, dtype=np.uint64)
    idx = 0
    t0 = time.time()
    for did, slabs in sorted(freed.items()):
        dev_path = next((d.device_path for d in pool.disks if d.disk_id == did), None)
        if not dev_path:
            print(f"  盘{did}: 无设备")
            idx += len(slabs)
            continue
        dev = RawDevice(dev_path)
        try:
            pstart = next((d.partition_start for d in pool.disks if d.disk_id == did), PSTART)
            for phys in slabs:
                off = pstart + (phys + 2) * BLOCK + row * CH
                try:
                    b = dev.read(off, 8)
                    vals[idx] = int.from_bytes(b, "big")
                except OSError:
                    vals[idx] = 0  # 读取失败 → 零
                keys.append((did, phys))
                idx += 1
            el = time.time() - t0
            print(f"  盘{did} ({len(slabs)} slab) — {el:.0f}s", flush=True)
        finally:
            dev.close()

    keys_arr = np.array(keys, dtype=np.int32)   # (n, 2) → disk_id, phys

    np.savez(CACHE, vals=vals, keys=keys_arr, row=row)
    print(f"[+] 缓存 {CACHE} ({idx} 项, {time.time()-t0:.0f}s)")
    return vals, keys_arr, row


# ================================================================
# Phase 2: XOR-0 聚类
# ================================================================
def phase_cluster(row=0):
    """XOR-0 聚类：找所有 5-subset（5 盘互异）满足 XOR-0。"""
    print("== Phase 2: XOR-0 聚类 ==")
    cache = np.load(CACHE)
    vals = cache["vals"]
    keys_arr = cache["keys"]
    n = len(vals)
    disks = keys_arr[:, 0]   # (n,) 盘 ID
    phys = keys_arr[:, 1]    # (n,) 物理块
    print(f"候选: {n} 个, 盘 {len(set(disks.tolist()))} 块")

    # 计算 pair-XOR（不同盘的 pair）
    t0 = time.time()
    # 使用 broadcasting: PM[i][j] = vals[i] ^ vals[j]
    # n=3228 → PM = 3228² × 8B = 83MB ✓
    PM = vals[:, None] ^ vals[None, :]
    print(f"  pair-XOR 矩阵: {PM.shape} ({PM.nbytes // (1024*1024)}MB, {time.time()-t0:.1f}s)")

    # 过滤: 不同盘 且 i < j
    disk_diff = disks[:, None] != disks[None, :]
    upper = np.triu(np.ones((n, n), dtype=bool), k=1)
    mask = disk_diff & upper

    pi, pj = np.where(mask)
    pv = PM[pi, pj]
    print(f"  有效 pair: {len(pv)} (盘互异), {time.time()-t0:.1f}s")

    # 释放 PM
    del PM

    # 排序
    sort_idx = np.argsort(pv)
    sorted_pv = pv[sort_idx]
    sorted_pi = pi[sort_idx]
    sorted_pj = pj[sort_idx]
    print(f"  排序完成 ({time.time()-t0:.1f}s)")

    # 对每个第 5 列 s：搜索 XOR-0
    # 条件: pair(a,b) ^ pair(c,d) ^ X[s] = 0
    # → pair(a,b) = X[s] ^ pair(c,d)
    # → sorted_pv 中查找 X[s] ^ pv[k,m] 的匹配
    print("  搜索 XOR-0 5-tuple…")
    found_groups = []
    found_keys = set()
    seen_disks = set()

    for s in range(n):
        ds = disks[s]
        # 锚盘排除
        x_s = vals[s]
        # 计算目标 = sorted_pv ^ x_s
        targets = sorted_pv ^ x_s
        # 在 sorted_pv 中查找
        idx_arr = np.searchsorted(sorted_pv, targets)
        idx_arr = np.clip(idx_arr, 0, len(sorted_pv) - 1)
        match_mask = sorted_pv[idx_arr] == targets
        match_indices = np.where(match_mask)[0]

        if len(match_indices) == 0:
            continue

        # 对每个匹配，重构 5-tuple
        for mi in match_indices:
            ia = sorted_pi[mi]   # pair (a,b) 的第一个索引
            ib = sorted_pj[mi]
            # 对应的 Z 侧 pair 索引
            z_target = targets[mi]
            z_idx = np.searchsorted(pv, z_target)
            z_idx = min(z_idx, len(pv) - 1)
            # 找 pv 中等于 z_target 的项
            z_start = z_idx
            while z_start > 0 and pv[z_start - 1] == z_target:
                z_start -= 1
            z_end = z_idx
            while z_end < len(pv) and pv[z_end] == z_target:
                z_end += 1

            for zi in range(z_start, z_end):
                ic = pi[zi]
                idd = pj[zi]
                # 5 盘互异检查
                d_set = {disks[s], disks[ia], disks[ib], disks[ic], disks[idd]}
                if len(d_set) != 5:
                    continue
                # 5-tuple 的 key（排序后）
                tuple_key = tuple(sorted([(disks[s], phys[s]), (disks[ia], phys[ia]),
                                          (disks[ib], phys[ib]), (disks[ic], phys[ic]),
                                          (disks[idd], phys[idd])]))
                if tuple_key in found_keys:
                    continue
                found_keys.add(tuple_key)

                # 确定 E 值：需要额外的信息
                # 目前先记录 5-tuple
                found_groups.append({
                    "single": (int(disks[s]), int(phys[s])),
                    "pair1": (int(disks[ia]), int(phys[ia])),
                    "pair2": (int(disks[ib]), int(phys[ib])),
                    "pair3": (int(disks[ic]), int(phys[ic])),
                    "pair4": (int(disks[idd]), int(phys[idd])),
                    "row": row,
                })

                if len(found_groups) % 100 == 0:
                    print(f"    已找到 {len(found_groups)} 组…", flush=True)

    print(f"  XOR-0 聚类完成: {len(found_groups)} 个组 ({time.time()-t0:.0f}s)")
    return found_groups, keys_arr, vals


# ================================================================
# Phase 3: 映射组 → 文件
# ================================================================
def phase_map_groups(engine, found_groups, keys_arr):
    """将找到的 5-tuple 映射到组 E（通过已知文件的 LCN）。"""
    print("== Phase 3: 映射组 ==")
    vol = engine.volume
    if vol is None:
        print("!! 需要先打开卷")
        return {}

    entries, stats = engine.scan_filesystem()
    print(f"已删文件 {stats.deleted_files}")

    # 对每个已删文件：确定其簇所在的 (E, seq) 对
    mapped = set()
    for E in (11128, 11132, 11324, 11328, 11520, 11916):
        for k in range(4):
            mapped.add(E + k)

    # 已删除文件的 (E, seq) 对
    file_groups = defaultdict(set)   # E → set of seq
    for e in entries:
        if not e.deleted or e.is_dir or e.resident_data is not None:
            continue
        for run in e.runs:
            lcn, cl = run.lcn, run.clusters
            if lcn < 0:
                continue
            for k in range(cl):
                L = lcn + k
                row = L - 1
                if row < 0:
                    continue
                E = 11128 + 4 * (row // 1024)
                if E in mapped:
                    continue
                r_in_g = row % 1024
                dcs = layout.data_cols_of(vd, r_in_g)
                for j, s in enumerate(dcs):
                    file_groups[E].add(s)

    print(f"已删除文件涉及的未映射组: {len(file_groups)}")

    # 尝试将 found_groups 映射到 E 值
    # 方法：对每个 found_group 的 5-tuple，检查其 5 个 (盘,物理块) 是否
    #       与已知映射的 (E,seq) → (盘,物理块) 吻合
    # 由于 type4 已清零，这里用「反推」：找已知映射中 E 相近的组
    # 
    # 更直接：用 found_group 的 5-tuple 去匹配已知 type4 记录（如果 E 不在 mapped 里）
    # 
    # 实际上：found_groups 是当前空闲的 slab 的 5 列组合
    # 每个组合 = 一个组的 5 列
    # 组的 E 值 = 需要从其他信息推断

    # 方法：用文件的 LCN → E → 行。如果 found_group 的 5 个 slab
    #   包含文件首簇行 的数据（Exif 头），则该 found_group = 文件首簇的组。

    # 简化：先输出 found_groups 的统计信息
    print(f"找到 {len(found_groups)} 个 5-tuple")
    disk_usage = {}
    for fg in found_groups:
        for key in ("single", "pair1", "pair2", "pair3", "pair4"):
            d = fg[key][0]
            disk_usage[d] = disk_usage.get(d, 0) + 1
    print(f"盘使用: {disk_usage}")

    return found_groups, file_groups


# ================================================================
# Phase 4: 提取文件数据
# ================================================================
def phase_extract(engine, found_groups, target_mft):
    """从已定位的组中提取文件数据。"""
    print("== Phase 4: 提取 ==")
    entries, stats = engine.scan_filesystem()
    target = next((e for e in entries if e.mft_ref == target_mft), None)
    if target is None:
        print(f"!! MFT{target_mft} 不存在")
        return

    print(f"目标: {target.path!r} {target.size}B")
    print(f"  簇: {[(r.lcn, r.clusters) for r in target.runs]}")

    # 对每个簇：确定 (E, row) → 找到对应的 found_group → 读数据
    file_data = bytearray(target.size)
    covered = bytearray(target.size)
    vd = engine.pool.virtual_disks[0]
    if not vd.groups:
        # 从 found_groups 构建 vd.groups
        pass

    # 每个簇的 (E, row)
    clusters = []
    idx = 0
    for run in target.runs:
        lcn, cl = run.lcn, run.clusters
        if lcn < 0:
            idx += cl
            continue
        for k in range(cl):
            L = lcn + k
            row = L - 1 if L >= 1 else None
            E = 11128 + 4 * (row // 1024) if row is not None else None
            clusters.append((L, E, row % 1024 if row is not None else None, idx))
            idx += 1

    # 建立 found_groups → colmap 的映射
    # found_group 的 5 个 (盘, 物理块) 对应 5 个 seq
    # seq 的分配：需要确定每个 (盘, 物理块) 对应哪个 seq
    # 方法：用文件的首簇（如果头未覆盖）或其他已知信息

    # 简化：先尝试所有 5! = 120 种排列
    # 对每种排列：读取文件数据 → 检查 JPEG 头/MKV 头 → 正确即为所求

    print(f"  [提取] {len(clusters)} 簇")
    recovered_bytes = 0

    for L, E, r, i in clusters:
        if E is None or r is None:
            continue
        # 找到该簇对应的 found_group
        # 需要：组 E 的 5 列 → 5 个 (盘, 物理块)
        # 从 found_groups 中查找包含这些 (盘, 物理块) 的条目
        # ...
        pass  # 完整实现见下方

    print(f"  已恢复 {recovered_bytes} 字节")
    return file_data


# ================================================================
# 主流程
# ================================================================
def fmt_s(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f}{u}" if u == "B" else f"{n:.1f}{u}"
        n /= 1024
    return f"{n:.1f}TB"


def main() -> int:
    sys.stdout = Tee(str(ROOT / "tools" / "out" / "xor0_recover.log"))
    if not is_admin():
        print("!! 需要管理员")
        return 1

    cmd = sys.argv[1] if len(sys.argv) > 1 else "all"
    mft_want = None
    for a in sys.argv[2:]:
        if a.isdigit():
            mft_want = int(a)

    from collections import defaultdict

    engine = RecoveryEngine(error_sink=lambda rec: None)
    print("== 扫描池 ==")
    pool = engine.scan_local_pool()
    vd = next(v for v in pool.virtual_disks if v.windows_vd_number is not None)
    target_part = next(p for p in engine.partitions if p.drive_letter == "R")

    found_groups = []
    keys_arr = None

    if cmd in ("read", "all"):
        vals, keys_arr, row = phase_read(engine, row=0)
        found_groups, keys_arr, vals = phase_cluster(row)
    elif cmd == "cluster":
        cache = np.load(CACHE)
        found_groups, keys_arr, vals = phase_cluster(int(cache["row"]))
    elif cmd in ("recover", "all"):
        if CACHE.exists():
            cache = np.load(CACHE)
            # 重做聚类（快）
            found_groups, keys_arr, vals = phase_cluster(int(cache["row"]))
        else:
            vals, keys_arr, row = phase_read(engine, row=0)
            found_groups, keys_arr, vals = phase_cluster(row)

    if cmd in ("recover", "all") and mft_want is not None:
        phase_extract(engine, found_groups, mft_want)

    if cmd == "all" and mft_want is None:
        # 尝试恢复第一个大的已删文件
        entries, stats = engine.scan_filesystem()
        big_files = sorted(
            [e for e in entries if e.deleted and not e.is_dir and e.size > 1024 * 1024 * 1024],
            key=lambda e: -e.size)
        if big_files:
            print(f"\n大文件候选: {len(big_files)}")
            for bf in big_files[:3]:
                print(f"  MFT{bf.mft_ref} {bf.path!r} {fmt_s(bf.size)}")
            phase_extract(engine, found_groups, big_files[0].mft_ref)

    print(f"\n[+] 总用时 {time.time()-t0_global:.0f}s")
    return 0


t0_global = time.time()

from collections import defaultdict

if __name__ == "__main__":
    try:
        sys.exit(main())
    except BaseException:
        import traceback
        tb = traceback.format_exc()
        (ROOT / "tools" / "out" / "xor0_recover_crash.txt").write_text(tb, encoding="utf-8")
        print(tb, file=sys.stderr)
        sys.exit(2)
