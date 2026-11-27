"""XOR-0 聚类（多进程加速）：从缓存的列头数据找出所有已解分配组。

用法: python tools/xor0_mp_cluster.py [进程数=cpu_count]
"""
import json
import multiprocessing as mp
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "tools" / "out" / "xor0_groups.json"
CACHE = ROOT / "tools" / "out" / "xor0_cache.npz"


def load_cache():
    cache = np.load(CACHE)
    vals = cache["vals"]           # (n,) uint64
    keys = cache["keys"]           # (n, 2) [disk_id, phys]
    row = int(cache["row"]) if "row" in cache.files else 0
    return vals, keys, row


def build_pairs_chunk(args):
    """计算一个候选子集与全部候选的跨盘 pair-XOR。"""
    start, end, X, D = args
    n = len(X)
    chunk_i, chunk_j, chunk_v = [], [], []
    for gi in range(start, min(end, n)):
        mask = (D != D[gi])           # 跨盘
        mask[gi] = False              # 排除自身
        xors = X[gi] ^ X              # 向量化 XOR
        idx = np.where(mask & (xors != 0))[0]   # 非零且跨盘
        for jj in idx:
            if jj > gi:  # i < j 去重
                chunk_i.append(gi)
                chunk_j.append(int(jj))
                chunk_v.append(int(xors[jj]))
    return chunk_i, chunk_j, chunk_v


def search_worker(args):
    """对一个候选作为第 5 列的搜索。"""
    s, X, D, sorted_pv, sorted_pi, sorted_pj = args
    found = []
    x_s = int(X[s])
    ds = int(D[s])

    # targets = sorted_pv ^ X[s]（向量化 XOR）
    targets = sorted_pv ^ np.uint64(x_s)

    # 在 sorted_pv 中 searchsorted
    idx_arr = np.searchsorted(sorted_pv, targets)
    idx_arr = np.clip(idx_arr, 0, len(sorted_pv) - 1)
    match_mask = sorted_pv[idx_arr] == targets
    match_pos = np.where(match_mask)[0]

    for mz in match_pos:
        # sorted_pv[mz] = X[s] ^ sorted_pv[mz] 不可能（X[s]≠0）
        # 实际上：pair(a,b) ^ pair(c,d) = X[s]
        # sorted_pv[mz] 是某个 pair 的 XOR 值
        # 它匹配 targets[mz] = sorted_pv[mz] ^ X[s]
        # 不对 —— 条件是 pair1 ^ pair2 ^ X[s] = 0
        # → pair1 ^ pair2 = X[s]
        # → sorted_pv[mz] == targets[mz] 意味着 pair1 ^ pair2 == X[s]
        # → 但 target[mz] = sorted_pv[mz] ^ X[s]，如果 sorted_pv[mz] == targets[mz]
        #   则 sorted_pv[mz] == sorted_pv[mz] ^ X[s] → X[s] == 0 ✗
        #
        # 重新推导：
        # pair1_xor ^ pair2_xor ^ X[s] = 0
        # → pair1_xor ^ pair2_xor = X[s]
        # → sorted_pv 中找到两个值 p1_val, p2_val 使 p1_val ^ p2_val = X[s]
        # → p1_val = X[s] ^ p2_val
        # → 对每个 p2_val: 查找 X[s] ^ p2_val 在 sorted_pv 中是否存在
        # 
        # targets = sorted_pv ^ X[s] 是对所有 sorted_pv 值做 XOR X[s]
        # 我们要找 sorted_pv 中两个值 a, b 使得 a ^ b = X[s]
        # → a = X[s] ^ b
        # → 对每个 b 在 sorted_pv 中：计算 a = X[s] ^ b，查找 a 是否也在 sorted_pv 中
        # 这就是 targets 的含义！

        # targets[mz] = sorted_pv[mz] ^ X[s] = 某个 b 的配对值 a
        # 如果 targets[mz] 在 sorted_pv 中存在 → 找到了 XOR-0 pair 对
        # 但 searchsorted 已经检查了这一点

        # 实际上 match_mask 找到的是：sorted_pv 中存在值等于 sorted_pv[mz] ^ X[s]
        # 这意味着 sorted_pv[mz] ^ sorted_pv[idx] = X[s]
        # 即两个 pair XOR 值的异或 = X[s]
        # 加上 X[s] 本身 → 5 值 XOR = 0 ✓

        # 所以 mz 和 idx[mz] 分别对应两个 pair
        pair_c = (int(sorted_pi[mz]), int(sorted_pj[mz]))  # 第一个 pair
        pair_d_idx = idx_arr[mz]
        pair_d = (int(sorted_pi[pair_d_idx]), int(sorted_pj[pair_d_idx]))  # 第二个 pair

        # 5 盘互异检查（4 个来自两个 pair + 1 个来自 single）
        # single s 是第 5 列
        # pair_c 和 pair_d 各用 2 个不同的盘
        d1 = int(D[pair_c[0]])
        d2 = int(D[pair_c[1]])
        d3 = int(D[pair_d[0]])
        d4 = int(D[pair_d[1]])
        d5 = ds
        all_disks = {d1, d2, d3, d4, d5}
        if len(all_disks) != 5:
            continue

        # 避免重复（同一组的不同 pair 分解）
        gkey = tuple(sorted([(d1, int(phys[pair_c[0]])),
                             (d2, int(phys[pair_c[1]])),
                             (d3, int(phys[pair_d[0]])),
                             (d4, int(phys[pair_d[1]])),
                             (d5, int(phys[s]))]))
        found.append({
            "disks": sorted(all_disks),
            "slabs": sorted([(d1, int(phys[pair_c[0]])),
                             (d2, int(phys[pair_c[1]])),
                             (d3, int(phys[pair_d[0]])),
                             (d4, int(phys[pair_d[1]])),
                             (d5, int(phys[s]))]),
            "single_rec": int(s),
        })

    return found


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    t0 = time.time()

    print("== 加载缓存 ==")
    vals, keys, row = load_cache()
    n = len(vals)
    disks = keys[:, 0]
    print(f"候选 {n} 个, 行 {row}, 盘 {sorted(set(disks.tolist()))}")

    # 过滤零值
    nz = vals != 0
    vals_nz = vals[nz]
    keys_nz = keys[nz]
    disks_nz = disks[nz]
    n_nz = len(vals_nz)
    print(f"非零候选: {n_nz}/{n}")

    # 计算 pair-XOR（多进程分块）
    n_cpus = mp.cpu_count()
    chunk_size = max(1, n_nz // n_cpus + 1)
    chunks = [(i, min(i + chunk_size, n_nz), vals_nz, disks_nz)
              for i in range(0, n_nz, chunk_size)]
    print(f"计算 pair-XOR: {n_cpus} 进程 × {chunk_size} 行/块")

    t1 = time.time()
    with mp.Pool(n_cpus) as pool:
        results = pool.map(build_pairs_chunk, chunks)

    # 合并
    all_i, all_j, all_v = [], [], []
    for ci, cj, cv in results:
        all_i.extend(ci)
        all_j.extend(cj)
        all_v.extend(cv)
    pi = np.array(all_i, dtype=np.int32)
    pj = np.array(all_j, dtype=np.int32)
    pv = np.array(all_v, dtype=np.uint64)
    print(f"跨盘 pair: {len(pv)} 个 ({time.time()-t1:.0f}s)")

    # 排序
    t2 = time.time()
    sort_idx = np.argsort(pv)
    sorted_pv = pv[sort_idx]
    sorted_pi = pi[sort_idx]
    sorted_pj = pj[sort_idx]
    del pv, sort_idx
    print(f"排序完成 ({time.time()-t2:.0f}s)")

    # 对每个候选作为第 5 列搜索（多进程）
    print("XOR-0 5-tuple 搜索（多进程）…")
    t3 = time.time()
    singles = list(range(n_nz))
    single_chunks = [singles[i:i + max(1, n_nz // n_cpus + 1)]
                     for i in range(0, n_nz, max(1, n_nz // n_cpus + 1))]

    search_args = []
    for sc in single_chunks:
        search_args.append((sc, vals_nz, disks_nz, sorted_pv, sorted_pi, sorted_pj))

    all_found = []
    with mp.Pool(n_cpus) as pool:
        search_results = pool.map(search_worker, search_args)

    for sr in search_results:
        all_found.extend(sr)

    print(f"搜索完成: {len(all_found)} 个 5-tuple ({time.time()-t3:.0f}s)")
    print(f"总用时: {time.time()-t0:.0f}s")

    # 去重（同一组可能被多行/多分解找到）
    unique_groups = {}
    for f in all_found:
        gkey = tuple(f["slabs"])
        if gkey not in unique_groups:
            unique_groups[gkey] = f

    print(f"去重后组数: {len(unique_groups)}")

    # 输出
    output = []
    for gkey, g in sorted(unique_groups.items()):
        output.append({
            "disks": g["disks"],
            "slabs": [{"disk": s[0], "phys": s[1]} for s in g["slabs"]],
        })

    OUTPUT.write_text(json.dumps({
        "row": row,
        "candidates": n_nz,
        "count": len(output),
        "groups": output,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[+] {OUTPUT}")


if __name__ == "__main__":
    main()
