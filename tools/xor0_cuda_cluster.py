"""XOR-0 聚类（CUDA 版）：从缓存的列头指纹找出所有已解分配组的 5 列成员。

算法与 tools/xor0_mp_cluster.py 等价，改为全 GPU 向量化（纯 PyTorch，无自定义内核）：
  1. 加载 xor0_cache.npz（每个空闲 slab 行首 256KB 块的头 8 字节指纹），过滤零值
  2. 跨盘 pair-XOR：分块广播 → (值 v, 打包索引 i*n+j)，要求 i<j、盘互异、v≠0
  3. pair 值按唯一值去重（真实数据头 8 字节重复率高，如 0x5555…×98，重复值
     会在哈希表形成超长链导致探测不终止）→ sealed 线性探测表 + 值→pair 区间
  4. 对每个候选 s：在唯一值域上探测 q = U ^ x_s（方向掩码 q > U 恰保留一个方向）
     → 命中 (V1,V2) → 两值各自 pair 区间的笛卡尔积 = 候选 5 元组
  5. 5 盘互异验证 + 去重 → xor0_groups.json

关键性质：
  - 指纹是 256KB 块头 8 字节，属 GF(2) 线性泛函：真组 5 块异或为 0 ⟹ 指纹异或为 0
  - 64 位随机指纹下偶然 5 元组 ≈ 0；命中基本是真实组（每组恰 15 次命中，去重合并）
  - 哈希用纯乘法（斐波那契）：pair 值是 XOR 结构的，GF(2) 线性混合器（如 splitmix）
    会保持仿射结构导致灾难性聚簇，实测乘法哈希最大游程仅 35
  - 空 slot 用 0 标记（pair 值已保证非零）；q=0 的探测直接跳过

用法:
  python tools/xor0_cuda_cluster.py              # 全量聚类
  python tools/xor0_cuda_cluster.py --selftest   # 合成数据自检（含植入重复值）
"""
import json
import sys
import time
import traceback
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "tools" / "out" / "xor0_cache.npz"
MAPPED = ROOT / "tools" / "out" / "type4_mapped.json"
OUTPUT = ROOT / "tools" / "out" / "xor0_groups.json"

DEV = torch.device("cuda" if torch.cuda.is_available() else "cpu")
HASH_C = 0x9E3779B97F4A7C15 - (1 << 64)   # 斐波那契乘数（按 int64 位型）
MAX_PROBE = 48                             # 线性探测最大步数（唯一值表实测最大游程 35）
CROSS_CAP = 1_000_000                      # 单次命中的笛卡尔积上限（实测最大 98×98=9604）


def log(m):
    print(m, flush=True)


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def load_candidates():
    cache = np.load(CACHE)
    vals = cache["vals"]                    # (n,) uint64
    keys = cache["keys"]                    # (n,2) int32 → [disk_id, phys]
    row = int(cache["row"]) if "row" in cache.files else 0
    nz = vals != 0
    vals, keys = vals[nz], keys[nz]
    if MAPPED.exists():
        mapped = {(int(it["disk"]), int(it["phys"]))
                  for it in json.loads(MAPPED.read_text(encoding="utf-8"))}
        keep = np.array([(int(d), int(p)) not in mapped for d, p in keys], dtype=bool)
        log(f"已映射过滤: -{int((~keep).sum())}")
        vals, keys = vals[keep], keys[keep]
    return np.ascontiguousarray(vals.view(np.int64)), keys.astype(np.int64), row


def build_pairs(X, D):
    """跨盘 pair-XOR。返回 (v int64, ij int32=i*n+j)，条件 i<j、盘互异、v≠0。"""
    n = X.shape[0]
    assert n < 46341, f"候选过多 ({n})，int32 打包索引会溢出"
    vs, js = [], []
    CH = 4096
    col = torch.arange(n, device=DEV)
    for lo in range(0, n, CH):
        hi = min(lo + CH, n)
        V = X[lo:hi, None] ^ X[None, :]
        m = (D[lo:hi, None] != D[None, :]) \
            & (col[None, :] > torch.arange(lo, hi, device=DEV)[:, None]) \
            & (V != 0)
        idx = m.nonzero(as_tuple=False)
        vs.append(V[m])
        js.append(((idx[:, 0] + lo) * n + idx[:, 1]).to(torch.int32))
        del V, m, idx
    return torch.cat(vs), torch.cat(js)


def build_value_index(v, ij, L_add=0):
    """唯一值 sealed 哈希表 + 值→pair 区间索引。

    返回 (tv int64[T], U int64[唯一值], ij_sorted int32[按值排序的打包索引],
          starts int32, cnts int32, Tmask, shift, C)。空 slot = 0。
    """
    U, inv = torch.unique(v, return_inverse=True)
    order = torch.argsort(inv, stable=True)
    ij_sorted = ij[order]
    cnts = torch.bincount(inv, minlength=U.numel()).to(torch.int32)
    starts = torch.zeros(U.numel(), dtype=torch.int32, device=DEV)
    starts[1:] = torch.cumsum(cnts, 0)[:-1].to(torch.int32)
    del inv, order
    M = U.numel()
    # 目标负载 ≈0.35：实测唯一值表最大游程 35，MAX_PROBE=48 足够覆盖。
    # 表再大（L=30，8.6GB）会超出显存触发 WDDM 系统内存回退，探测走 PCIe 慢 20 倍
    L = max(20, int(np.ceil(np.log2(max(M, 1) / 0.35)))) + L_add
    T = 1 << L
    shift = 64 - L
    C = torch.tensor(HASH_C, dtype=torch.int64, device=DEV)
    h = ((U * C) >> shift) & (T - 1)
    o = torch.argsort(h)
    hs = h[o]
    ar = torch.arange(M, device=DEV)
    slot = ar + torch.cummax(hs - ar, dim=0).values
    del h, hs, ar
    if int(slot.max().item()) >= T:          # 尾链溢出（概率极低）→ 加大一档重试
        del slot, o
        torch.cuda.empty_cache()
        return build_value_index(v, ij, L_add + 1)
    tv = torch.zeros(T, dtype=torch.int64, device=DEV)
    tv[slot] = U[o]                          # slot 按哈希序，值必须同步重排
    del slot, o
    return tv, U, ij_sorted, starts, cnts, T - 1, shift, C


def probe_single(x_s, U, tv, Tmask, shift, C):
    """对单个 single 在唯一值域上探测 q = U ^ x_s。

    返回 (U 索引 int64, 命中 slot int64) 或 (None, None)。
    """
    q0 = U ^ x_s
    # 方向掩码：值对 {V1,V2} 只探 V1 > V2 的一个方向，命中数精确 = 15×组数
    keep = (q0 != 0) & (q0 > U)
    idx = keep.nonzero(as_tuple=False).squeeze(1)
    del q0, keep
    if idx.numel() == 0:
        return None, None
    q = U[idx] ^ x_s
    hq = ((q * C) >> shift) & Tmask
    hits_i, hits_s = [], []
    for step in range(MAX_PROBE):
        if idx.numel() == 0:
            break
        sl = (hq + step) & Tmask
        tvsl = tv[sl]
        m = tvsl == q
        mi = m.nonzero(as_tuple=False).squeeze(1)
        if mi.numel():
            hits_i.append(idx[mi])
            hits_s.append(sl[mi])
        alive = ~(m | (tvsl == 0))          # 空槽 → 该键不存在，停止探测
        idx = idx[alive]
        q = q[alive]
        hq = hq[alive]
    if idx.numel():
        log(f"  !! {idx.numel()} 个探测在 {MAX_PROBE} 步内未终止（应为 0）")
    if hits_i:
        return torch.cat(hits_i), torch.cat(hits_s)
    return None, None


def search(X, U, tv, ij_sorted, starts, cnts, Tmask, shift, C, keys, n, quiet=False):
    """主搜索循环。返回 (去重后的组列表, 探测命中数, 笛卡尔积组合数)。"""
    disk_cpu = keys[:, 0]
    phys_cpu = keys[:, 1]
    seen = set()
    groups = []
    raw = 0
    combos_total = 0
    t0 = time.time()
    for s in range(n):
        hi, hs_ = probe_single(X[s], U, tv, Tmask, shift, C)
        if hi is not None:
            raw += int(hi.numel())
            V1 = tv[hs_]                    # 命中的 pair 值
            iu1 = torch.searchsorted(U, V1)
            iu2 = hi                        # 源 pair 值的 U 索引
            meta = torch.stack([starts[iu1], cnts[iu1], starts[iu2], cnts[iu2]],
                               dim=1).to(torch.int64).cpu().numpy()
            for st1, cn1, st2, cn2 in meta:
                d = int(cn1) * int(cn2)
                if d > CROSS_CAP:
                    log(f"  !! 笛卡尔积 {d} 超上限，跳过 (s={s})")
                    continue
                combos_total += d
                a = torch.arange(int(st1), int(st1 + cn1), device=DEV)
                b = torch.arange(int(st2), int(st2 + cn2), device=DEV)
                prod = torch.cartesian_prod(a, b)          # (d,2) 唯一值内 pair 序号
                pk = ij_sorted[prod].cpu().numpy()          # (d,2) 每行 [p1打包, p2打包]
                ds = int(disk_cpu[s])
                ps = int(phys_cpu[s])
                for p1, p2 in pk:
                    i1, j1 = divmod(int(p1), n)
                    k1, k2 = divmod(int(p2), n)
                    disks = (ds, int(disk_cpu[i1]), int(disk_cpu[j1]),
                             int(disk_cpu[k1]), int(disk_cpu[k2]))
                    if len(set(disks)) != 5:
                        continue
                    slabs = tuple(sorted(zip(
                        disks,
                        (ps, int(phys_cpu[i1]), int(phys_cpu[j1]),
                         int(phys_cpu[k1]), int(phys_cpu[k2])))))
                    if slabs in seen:
                        continue
                    seen.add(slabs)
                    groups.append(slabs)
        if not quiet and ((s + 1) % 200 == 0 or s + 1 == n):
            el = time.time() - t0
            rate = (s + 1) / el
            log(f"  single {s+1}/{n}  命中 {raw}  组合 {combos_total}  组 {len(groups)}  "
                f"{el:.0f}s  ({rate:.1f}/s, 剩余 {(n - s - 1) / rate / 60:.1f}min)")
    return groups, raw, combos_total


def run_pipeline(X, D, keys, n):
    """pair 构建 → 值索引建表 → 搜索。返回 (groups, raw, combos, 计时 dict)。"""
    tm = {}
    t1 = time.time()
    v, ij = build_pairs(X, D)
    tm["pairs"] = time.time() - t1
    log(f"跨盘 pair {v.shape[0]:,} ({tm['pairs']:.1f}s)  "
        f"显存 {torch.cuda.memory_allocated() / 2**30:.2f}GB")

    t1 = time.time()
    tv, U, ij_sorted, starts, cnts, Tmask, shift, C = build_value_index(v, ij)
    del v, ij
    torch.cuda.empty_cache()
    tm["table"] = time.time() - t1
    log(f"唯一值 {U.numel():,}  哈希表 {tv.numel():,} slots ({tm['table']:.1f}s)  "
        f"显存 {torch.cuda.memory_allocated() / 2**30:.2f}GB")

    t1 = time.time()
    groups, raw, combos = search(X, U, tv, ij_sorted, starts, cnts,
                                 Tmask, shift, C, keys, n)
    tm["search"] = time.time() - t1
    log(f"搜索: 探测命中 {raw:,} → 组合 {combos:,} → 去重组 {len(groups):,} "
        f"({tm['search']:.0f}s)")
    return groups, raw, combos, tm


def selftest():
    """合成数据自检：植入已知组 + 植入重复值，验证组全找齐。"""
    rng = np.random.default_rng(7)
    n, ndisk, G = 4000, 8, 25
    Xn = rng.integers(-(1 << 63), 1 << 63, size=n, dtype=np.int64)
    Xn[Xn == 0] = 1
    Dn = rng.integers(0, ndisk, size=n)
    planted = set()
    used = set()
    members = []
    while len(planted) < G:
        picks = rng.choice(n, size=5, replace=False)
        if any(int(i) in used for i in picks):
            continue
        if len({int(Dn[i]) for i in picks}) != 5:
            continue
        v4 = (int(Xn[picks[0]]) ^ int(Xn[picks[1]])
              ^ int(Xn[picks[2]]) ^ int(Xn[picks[3]]))
        if v4 == 0:
            continue
        Xn[picks[4]] = v4
        used.update(int(i) for i in picks)
        planted.add(tuple(sorted((int(Dn[i]), int(i)) for i in picks)))
        members.append(list(picks))

    # 植入重复值：3 个组的某成员值复制到 2 个新候选（同值不同 slab）
    dup_extra = 0
    for picks in members[:3]:
        src = int(picks[0])
        fresh = [int(c) for c in rng.choice(n, size=6, replace=False) if int(c) not in used][:2]
        for c in fresh:
            Xn[c] = Xn[src]
            used.add(c)
            dup_extra += 1
    log(f"selftest: 植入 {G} 组 + {dup_extra} 个重复值候选")

    X = torch.from_numpy(Xn).to(DEV)
    D = torch.from_numpy(np.ascontiguousarray(Dn.astype(np.int64))).to(DEV)
    keys = np.stack([Dn.astype(np.int64), np.arange(n, dtype=np.int64)], axis=1)
    t0 = time.time()
    groups, raw, combos, _ = run_pipeline(X, D, keys, n)
    got = {tuple(g) for g in groups}
    missing = planted - got
    log(f"selftest: 探测命中 {raw}  组合 {combos}  组 {len(got)}  "
        f"缺失 {len(missing)}  ({time.time() - t0:.1f}s)")
    assert not missing, f"缺失: {sorted(missing)[:5]}"
    log(f"selftest 通过 ✓（重复值额外候选组 {len(got - planted)} 个，属预期）")


def main():
    t0 = time.time()
    if DEV.type != "cuda":
        log("!! CUDA 不可用（torch.cuda.is_available()=False）")
        return 3
    log(f"GPU: {torch.cuda.get_device_name(0)}  torch {torch.__version__}")

    vals, keys, row = load_candidates()
    n = len(vals)
    log(f"候选 {n:,}（行 {row}，已滤零值" + ("与已映射" if MAPPED.exists() else "") + "）")
    X = torch.from_numpy(vals).to(DEV)
    D = torch.from_numpy(np.ascontiguousarray(keys[:, 0])).to(DEV)

    groups, raw, combos, tm = run_pipeline(X, D, keys, n)

    out = {
        "row": row,
        "candidates": n,
        "count": len(groups),
        "probe_hits": raw,
        "combos": combos,
        "groups": [{"disks": sorted({d for d, _ in g}),
                    "slabs": [{"disk": d, "phys": p} for d, p in g]}
                   for g in groups],
    }
    OUTPUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"[+] {OUTPUT}  总用时 {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(selftest() if "--selftest" in sys.argv else main())
    except SystemExit:
        raise
    except BaseException:
        tb = traceback.format_exc()
        (ROOT / "tools" / "out" / "xor0_cuda_crash.txt").write_text(tb, encoding="utf-8")
        print(tb, file=sys.stderr)
        sys.exit(2)
