"""M4b Phase 2: XOR-0 聚类（本地运行，不需要管理员）。

从缓存 (xor0_cache.npz) 读取列头，执行 XOR-0 5-tuple 搜索。

方法：
 1. 过滤：移除全零值（从未写入的 slab）
 2. 计算所有跨盘 pair-XOR → 排序表
 3. 对每个候选作为"第 5 列"：向量化搜索 XOR-0 匹配
 4. 盘互异验证 → 输出组映射

用法: python tools/xor0_cluster.py [--row N]
"""
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CACHE = ROOT / "tools" / "out" / "xor0_cache.npz"
OUTPUT = ROOT / "tools" / "out" / "xor0_groups.json"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    cache = np.load(CACHE, allow_pickle=True)
    vals = cache["vals"]          # (n,) uint64
    keys = cache["keys"]          # (n, 2) int32 → [disk_id, phys]
    row = int(cache["row"]) if "row" in cache else 0
    n = len(vals)
    disks = keys[:, 0]
    phys = keys[:, 1]

    print(f"缓存: {n} 候选, 行 {row}, 盘 {sorted(set(disks.tolist()))}")

    # ===== 过滤 =====
    # 1. 移除全零值（从未写入的 slab）
    nz_mask = vals != 0
    # 2. 统计
    print(f"非零候选: {nz_mask.sum()}/{n}")

    # 3. 移除已映射的 slab（type4 中存在的）
    # 从 type4 解析结果加载
    t4_file = ROOT / "tools" / "out" / "type4_mapped.json"
    mapped_keys = set()
    if t4_file.exists():
        t4 = json.load(open(t4_file, encoding="utf-8"))
        for item in t4:
            mapped_keys.add((item["disk"], item["phys"]))
        print(f"已映射 slab: {len(mapped_keys)}")

    # 构建最终候选集
    candidates = []   # [(idx_in_cache, disk, phys, val)]
    for i in range(n):
        if not nz_mask[i]:
            continue
        d, p = int(disks[i]), int(phys[i])
        if (d, p) in mapped_keys:
            continue
        candidates.append((i, d, p, int(vals[i])))

    nc = len(candidates)
    print(f"最终候选: {nc} 个（非零且未映射）")

    # 按盘分组统计
    from collections import Counter
    dc = Counter(c[1] for c in candidates)
    print(f"按盘分布: {dict(sorted(dc.items()))}")

    if nc < 10:
        print("!! 候选太少")
        return

    # ===== 构建 NumPy 数组 =====
    X = np.array([c[3] for c in candidates], dtype=np.uint64)
    D = np.array([c[1] for c in candidates], dtype=np.int32)
    P = np.array([c[2] for c in candidates], dtype=np.int64)
    C_IDX = np.array([c[0] for c in candidates], dtype=np.int32)

    # ===== 计算 pair-XOR =====
    t0 = time.time()
    # PM[i][j] = X[i] ^ X[j] (uint64)
    # 使用分块计算以控制内存
    PM = X[:, None] ^ X[None, :]
    print(f"pair-XOR 矩阵: {nc}×{nc} = {PM.nbytes // (1024*1024)}MB ({time.time()-t0:.1f}s)")

    # 过滤：不同盘 且 i < j
    disk_diff = D[:, None] != D[None, :]
    upper = np.triu(np.ones((nc, nc), dtype=bool), k=1)
    pair_mask = disk_diff & upper

    pi, pj = np.where(pair_mask)
    pv = PM[pi, pj].copy()
    del PM

    print(f"跨盘 pair: {len(pv)} ({time.time()-t0:.1f}s)")

    # 排序
    sort_idx = np.argsort(pv)
    sorted_pv = pv[sort_idx]
    sorted_pi = pi[sort_idx]
    sorted_pj = pj[sort_idx]
    del pv
    print(f"排序完成 ({time.time()-t0:.1f}s)")

    # ===== XOR-0 搜索 =====
    # 对每个候选 s 作为第 5 列：
    #   targets = sorted_pv ^ X[s]
    #   在 sorted_pv 中 searchsorted 查找 targets
    #   匹配 → 5-tuple {pair(a,b), pair(c,d), single(s)}
    #   验证盘互异

    print("搜索 XOR-0 5-tuple…")
    found = []   # [(s_idx, a_idx, b_idx, c_idx, d_idx)]
    found_tuples = set()
    t_search = time.time()

    X_u64 = X.astype(np.uint64)
    X_anchor_broadcast = X_u64[:, None]  # (nc, 1)

    # 向量化：对每个 s
    # targets[i] = sorted_pv[i] ^ X[s]
    # 在 sorted_pv 中查找 targets
    # 使用 searchsorted

    for s in range(nc):
        ds = D[s]
        # 锚值
        x_s = X_u64[s]

        # 目标 = sorted_pv ^ x_s
        targets = sorted_pv ^ x_s

        # 在 sorted_pv 中查找 targets
        idx_arr = np.searchsorted(sorted_pv, targets)
        idx_arr = np.clip(idx_arr, 0, len(sorted_pv) - 1)
        match_mask = sorted_pv[idx_arr] == targets

        if not match_mask.any():
            continue

        match_z = np.where(match_mask)[0]

        # 对每个匹配：重构 5-tuple
        for mz in match_z:
            # sorted_pv[mz] = targets[mz] = sorted_pv[mz] ^ x_s
            # → sorted_pv[mz] ^ x_s = sorted_pv[mz] → 不对
            # 条件: pair1_xor ^ pair2_xor ^ X[s] = 0
            # → pair1_xor ^ pair2_xor = X[s]
            # → sorted_pv[mz] 是 pair2_xor
            # → pair1_xor = X[s] ^ pair2_xor = X[s] ^ sorted_pv[mz]

            # pair2 = (sorted_pi[mz], sorted_pj[mz])
            # pair1 = X[s] ^ sorted_pv[mz] 的原始 pair

            # 查找 pair1: 需要在 pv (未排序) 中找 X[s] ^ sorted_pv[mz]
            p1_target = x_s ^ sorted_pv[mz]
            p1_idx = np.searchsorted(sorted_pv, p1_target)
            p1_idx = np.clip(p1_idx, 0, len(sorted_pv) - 1)
            if sorted_pv[p1_idx] != p1_target:
                continue

            # 获取原始索引
            ia = sorted_pi[p1_idx]
            ib = sorted_pj[p1_idx]
            ic = sorted_pi[mz]
            idd = sorted_pj[mz]

            # 5 列 = {s, ia, ib, ic, idd}
            all_disks = {int(D[s]), int(D[ia]), int(D[ib]), int(D[ic]), int(D[idd])}
            if len(all_disks) != 5:
                continue

            tuple_key = tuple(sorted([
                (int(D[s]), int(P[s])),
                (int(D[ia]), int(P[ia])),
                (int(D[ib]), int(P[ib])),
                (int(D[ic]), int(P[ic])),
                (int(D[idd]), int(P[idd])),
            ]))
            if tuple_key in found_tuples:
                continue
            found_tuples.add(tuple_key)

            found.append({
                "single": int(s),
                "pair1": [int(ia), int(ib)],
                "pair2": [int(ic), int(idd)],
                "disks": sorted(all_disks),
                "s_disks": [int(D[s]), int(D[ia]), int(D[ib]), int(D[ic]), int(D[idd])],
                "s_phys": [int(P[s]), int(P[ia]), int(P[ib]), int(P[ic]), int(P[idd])],
            })

            if len(found) % 200 == 0:
                el = time.time() - t_search
                print(f"    已找到 {len(found)} 组… ({el:.0f}s)", flush=True)

    print(f"\nXOR-0 聚类完成: {len(found)} 个组 ({time.time()-t_search:.0f}s)")

    # 输出结果
    output = []
    for f in found:
        entry = {
            "disks": f["s_disks"],
            "slabs": [
                {"disk": f["s_disks"][0], "phys": f["s_phys"][0]},
                {"disk": f["s_disks"][1], "phys": f["s_phys"][1]},
                {"disk": f["s_disks"][2], "phys": f["s_phys"][2]},
                {"disk": f["s_disks"][3], "phys": f["s_phys"][3]},
                {"disk": f["s_disks"][4], "phys": f["s_phys"][4]},
            ],
            "indices": {"single": f["single"], "pair1": f["pair1"], "pair2": f["pair2"]},
        }
        output.append(entry)

    OUTPUT.write_text(json.dumps({
        "row": row,
        "count": len(found),
        "candidates": nc,
        "groups": output,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[+] {OUTPUT}")


if __name__ == "__main__":
    main()
