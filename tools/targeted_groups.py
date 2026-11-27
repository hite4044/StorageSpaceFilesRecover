# -*- coding: utf-8 -*-
"""定向补组搜索（targeted_groups.py）：不重跑全量聚类，只找 v1 缺失的组。

三类目标（全部基于 fp_v2 的全块 XOR 指纹，GF(2) 线性）：
  T1  零首行组：一个成员行 0 全零（fp=0 被排除）→ 其余 4 成员行 0 XOR=0
      → 4 元组搜索（pair-xor 碰撞法）。全块 XOR 无前缀结构噪声，
      随机假阳性期望 C(14.6k,4)×2^-64 ≈ 0.002 → 命中即真组
  T2  双零首行组：两个成员行 0 全零 → 剩余 3 成员 XOR=0
      → 3 元组搜索（pair-xor 直接查指纹集）
  T3  重分配成员：成员 slab 已挂到 type4（拓展集）但内容未写 → 正常
      5 元组 → 对拓展集每个 slab 以其指纹为 single 在 freed 表上 probe

输入 tools/out/fp_v2.npz（行 0 全块 XOR），输出 tools/out/groups_extra.json。
"""
import json
import os
import sys
import time
from collections import defaultdict

import numpy as np

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")


def log(m):
    print(m, flush=True)


def main():
    d = np.load(os.path.join(OUT, "fp_v2.npz"))
    keys, fpx = d["keys"], d["fpx"]
    r0 = fpx[:, 0].astype(np.int64)          # 行 0 全块 XOR（int64 位型）
    disks = keys[:, 0].astype(np.int64)
    src = keys[:, 2]

    # 候选：content_index 全集 + 拓展（type4-only）
    content = set()
    from pathlib import Path
    for f in sorted(Path(OUT, "content_index").glob("disk_*.npz")):
        dd = np.load(f)
        disk_id = int(f.stem.split("_")[1])
        for ph in dd["slabs"]:
            content.add((disk_id, int(ph)))
    is_content = np.array([(int(a), int(b)) in content
                           for a, b, s in keys.tolist()])
    ext_only = np.nonzero(~is_content)[0]    # type4 拓展 slab
    log(f"指纹 {len(keys)}：content {int(is_content.sum())} / 拓展 {len(ext_only)}")

    # 自由候选 = 非零行 0 指纹
    m = r0 != 0
    idx = np.nonzero(m)[0]
    X = r0[idx]
    Dk = disks[idx]
    n = len(X)
    log(f"非零行 0 指纹 {n}")

    found = set()                            # {tuple(sorted slabs (disk,phys))}
    slab_of = {k: (int(keys[k, 0]), int(keys[k, 1])) for k in idx}

    # ---- T1: 4 元组（pair-xor 碰撞）----
    t0 = time.time()
    log("\n== T1: 4 元组搜索 ==")
    CH = 2000
    px = []
    pi = []
    pj = []
    for lo in range(0, n, CH):
        hi = min(lo + CH, n)
        V = X[lo:hi, None] ^ X[None, :]
        mask = (Dk[lo:hi, None] != Dk[None, :]) & \
               (np.arange(n)[None, :] > np.arange(lo, hi)[:, None]) & (V != 0)
        ii, jj = np.nonzero(mask)
        px.append(V[mask])
        pi.append(ii + lo)
        pj.append(jj)
        del V, mask
    px = np.concatenate(px)
    pi = np.concatenate(pi)
    pj = np.concatenate(pj)
    log(f"  pair {len(px)/1e6:.0f}M  ({time.time()-t0:.0f}s)")

    order = np.argsort(px)
    sx = px[order]
    si = pi[order]
    sj = pj[order]
    eq = np.nonzero((sx[1:] == sx[:-1]) & (sx[1:] != 0))[0]
    log(f"  pair-xor 碰撞 {len(eq)} 处")

    n4 = 0
    k = 0
    M = len(sx)
    while k < M:
        # 同值段 [k..e)
        e = k + 1
        while e < M and sx[e] == sx[k]:
            e += 1
        seg = e - k
        if seg >= 2 and seg <= 64:           # 大段=噪声值，跳过
            iset = si[k:e]
            jset = sj[k:e]
            for a in range(seg):
                for b in range(a + 1, seg):
                    s4 = {int(iset[a]), int(jset[a]), int(iset[b]), int(jset[b])}
                    if len(s4) != 4:
                        continue
                    ds = {int(Dk[x]) for x in s4}
                    if len(ds) != 4:
                        continue
                    slabs = tuple(sorted(slab_of[x] for x in s4))
                    found.add(slabs)
                    n4 += 1
        k = e
    log(f"  4 元组候选 {n4}（计入总集 {len(found)}）  ({time.time()-t0:.0f}s)")

    # ---- T2: 3 元组（pair-xor 命中指纹值）----
    log("\n== T2: 3 元组搜索 ==")
    t0 = time.time()
    sset = X.copy()
    sset.sort()
    n3 = 0
    for k in range(len(px)):
        # v_i ^ v_j = v_k → 三元组
        pass
    # 向量化：对每个 pair-xor 查指纹集
    pos = np.searchsorted(sset, px)
    pos_c = np.clip(pos, 0, len(sset) - 1)
    hit = (sset[pos_c] == px)
    for hh, ia, ja in zip(np.nonzero(hit)[0], pi[np.nonzero(hit)[0]],
                          pj[np.nonzero(hit)[0]]):
        # pair (ia, ja) 的 XOR 是某指纹 vk：三元组 {ia, ja, vk}
        vk = np.searchsorted(X, px[hh])
        # 找所有等值指纹（重复值可能多个，仅取第一个）
        while vk < n and X[vk] == px[hh]:
            if vk not in (ia, ja) and Dk[vk] != Dk[ia] and Dk[vk] != Dk[ja] \
                    and Dk[ia] != Dk[ja]:
                slabs = tuple(sorted(slab_of[x] for x in (ia, ja, vk)))
                # 3 元组本身不构成组——需要补 2 个零指纹成员才有意义；
                # 记录为"双零候选"，供后续与 258 个零指纹 slab 配对验证
                found.add(("T3",) + slabs)
                n3 += 1
            vk += 1
            if n3 > 5000:
                break
        if n3 > 5000:
            break
    log(f"  3 元组候选 {n3}  ({time.time()-t0:.0f}s)")

    # ---- T3: 拓展 slab 定向 probe ----
    log("\n== T3: 拓展 slab probe ==")
    t0 = time.time()
    try:
        import torch
        from xor0_cuda_cluster import (build_pairs, build_value_index,
                                       probe_single, DEV)
        if DEV.type != "cuda":
            raise RuntimeError("no cuda")
        Xg = torch.from_numpy(np.ascontiguousarray(X)).to(DEV)
        Dg = torch.from_numpy(np.ascontiguousarray(Dk)).to(DEV)
        v, ij = build_pairs(Xg, Dg)
        tv, U, ij_sorted, starts, cnts, Tmask, shift, C = build_value_index(v, ij)
        del v, ij
        n5 = 0
        for k in ext_only:
            fp = int(r0[k])
            if fp == 0:
                continue
            x_s = int(np.uint64(fp).view(np.int64))
            hi, hs_ = probe_single(torch.tensor(x_s, dtype=torch.int64,
                                                device=DEV), U, tv, Tmask,
                                   shift, C)
            if hi is None:
                continue
            V1 = tv[hs_]
            iu1 = torch.searchsorted(U, V1)
            meta = torch.stack([starts[iu1], cnts[iu1], starts[hi], cnts[hi]],
                               dim=1).to(torch.int64).cpu().numpy()
            ds = int(disks[k])
            ps = int(keys[k, 1])
            for st1, cn1, st2, cn2 in meta:
                d = int(cn1) * int(cn2)
                if d > 10000:
                    continue
                a = torch.arange(int(st1), int(st1 + cn1), device=DEV)
                b = torch.arange(int(st2), int(st2 + cn2), device=DEV)
                prod = torch.cartesian_prod(a, b)
                pk = ij_sorted[prod].cpu().numpy()
                for p1, p2 in pk:
                    i1, j1 = divmod(int(p1), n)
                    k1, k2 = divmod(int(p2), n)
                    dset = (ds, int(Dk[i1]), int(Dk[j1]), int(Dk[k1]),
                            int(Dk[k2]))
                    if len(set(dset)) != 5:
                        continue
                    slabs = tuple(sorted(
                        [(ds, ps), slab_of[i1], slab_of[j1], slab_of[k1],
                         slab_of[k2]]))
                    found.add(slabs)
                    n5 += 1
        log(f"  拓展成员组 {n5}  ({time.time()-t0:.0f}s)")
    except Exception as ex:
        log(f"  !! T3 跳过: {ex}")

    # ---- 输出 ----
    t1 = [list(t) for t in found if t[0] != "T3"]
    t3 = [list(t[1:]) for t in found if t[0] == "T3"]
    out = dict(t4_quads=t1, t3_triples=t3,
               count_quads=len(t1), count_triples=len(t3))
    json.dump(out, open(os.path.join(OUT, "groups_extra.json"), "w"),
              ensure_ascii=False, indent=1)
    log(f"\n== 完成：4 元组 {len(t1)}  3 元组 {len(t3)} ==")
    log("[+] tools/out/groups_extra.json")


if __name__ == "__main__":
    main()
