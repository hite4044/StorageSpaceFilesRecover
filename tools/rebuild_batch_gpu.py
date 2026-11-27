# -*- coding: utf-8 -*-
"""rebuild_batch_gpu.py v2 — 3 盘锚邻域 XOR 全枚举 + pair 表反查（全 GPU）。

对每行：
  1. 构建该行全部盘对 XOR 表（build_pairs + build_value_index，U 有序）
  2. 3 盘锚邻域（±64）组合 XOR（56 盘三元组，分块）→ t 张量
  3. t 逐一 searchsorted(U) → 命中 (v1,v2,v3,pair(剩余2盘)) → 5-slab 组
  4. 盘互异过滤 + 排除已知簇 → 新组合 → 目标 E 关联

复杂度：~5.6×10¹⁰ 元素/行（GPU 分钟级）；命中即真组（假阳性 2⁻⁶⁴）。
"""
import json, os, sys, time
from collections import defaultdict
from itertools import combinations
import numpy as np

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

LF = open(os.path.join(OUT, "rebuild_batch.log"), "w", encoding="utf-8", buffering=1)
import traceback
def _hook(t, v, tb):
    msg = "!! CRASH: " + "".join(traceback.format_exception(t, v, tb))
    LF.write(msg + "\n")
    LF.flush()
sys.excepthook = _hook
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); LF.write(s + "\n")

ROWS_NEW = (100, 300, 600, 800, 1000)
TARGET_E = [11128, 11132, 11136, 11140, 11164, 11168, 11172, 11448, 11452]
NB = 64
T_BUDGET_BYTES = 1 << 30  # 每块显存预算 1GB

import torch
from xor0_cuda_cluster import DEV, build_pairs, build_value_index

# ---- 缓存指纹 ----
cached = np.load(os.path.join(OUT, "new_rows_fps.npz"))
ckeys, cvals = cached["keys"], cached["vals"]
fps = {(int(a), int(b), int(r)): int(v) for (a, b, r), v in zip(ckeys.tolist(), cvals.tolist())}
P(f"[缓存] 新行指纹 {len(fps)} 条")

d = np.load(os.path.join(OUT, "fp_v2.npz"))
keys0 = d["keys"]
slabs = sorted(set((int(a), int(b)) for a, b, s in keys0.tolist()))
xor_known = set(tuple(sorted((int(s['disk']), int(s['phys'])) for s in g['slabs']))
                for g in json.load(open(os.path.join(OUT, "xor0_groups.json"),
                                        encoding="utf-8"))['groups'])

# ---- 绑定组与预测锚 ----
bind_slabs = {}
for fn, sec in [("group_maps_solved.json", "solved"), ("group_maps_solved.json", "full"),
                ("group_maps_recheck.json", "solved"), ("group_maps_e11376.json", "solved")]:
    p = os.path.join(OUT, fn)
    if not os.path.exists(p):
        continue
    d2 = json.load(open(p, encoding="utf-8"))
    for k, r in d2.get(sec, {}).items():
        if r.get("E") is None:
            continue
        bind_slabs.setdefault(r["E"], set()).update(tuple(s) for s in r["colmap"].values())
pred = set()
for E in TARGET_E:
    lo = max((e for e in bind_slabs if e < E), default=None)
    hi = min((e for e in bind_slabs if e > E), default=None)
    if lo is not None:
        pred.update((dk, ph + (E - lo) // 4) for dk, ph in bind_slabs[lo])
    if hi is not None:
        pred.update((dk, ph - (hi - E) // 4) for dk, ph in bind_slabs[hi])
nb_phys = defaultdict(list)
for dk, ph in pred:
    for q in range(ph - NB, ph + NB + 1):
        if (dk, q, ROWS_NEW[0]) in fps:
            nb_phys[dk].append(q)
nb_phys = {dk: sorted(set(v)) for dk, v in nb_phys.items()}
P("每盘邻域候选:", {dk: len(v) for dk, v in sorted(nb_phys.items())})
DISKS = sorted(nb_phys)

t_all = time.time()
new_combos = set()
known_hits = 0

for row in ROWS_NEW:
    t1 = time.time()
    vals = [fps[(dk, ph, row)] for dk, ph in slabs]
    disks_ = np.array([dk for dk, _ in slabs], dtype=np.int64)
    phys_ = np.array([ph for _, ph in slabs], dtype=np.int64)
    n = len(vals)
    X = torch.from_numpy(np.ascontiguousarray(
        np.array(vals, dtype=np.uint64).view(np.int64))).to(DEV)
    D = torch.from_numpy(disks_).to(DEV)
    P(f"行{row}: 构建 pair 表…")
    v, ij = build_pairs(X, D)
    tv, U, ij_sorted, starts, cnts, Tmask, shift, C_h = build_value_index(v, ij)
    del v, ij
    torch.cuda.empty_cache()
    n_U = U.numel()
    P(f"行{row}: pair 值 {n_U:,}  构建 {time.time()-t1:.0f}s")

    nb_t = {dk: torch.from_numpy(np.ascontiguousarray(
        np.array([fps[(dk, ph, row)] for ph in nb_phys[dk]],
                 dtype=np.uint64).view(np.int64))).to(DEV) for dk in DISKS}

    # ---- 3 盘邻域 XOR（分块流式 + 命中即时收集）----
    t2 = time.time()
    row_new = set(); row_known = 0; n_T = 0
    row_new = set()
    row_known = 0
    n_T = 0
    # 命中收集（GPU 累积，分块处理）
    for tri in combinations(DISKS, 3):
      try:
        d1, d2, d3 = tri
        na, nb_, nc = len(nb_t[d1]), len(nb_t[d2]), len(nb_t[d3])
        CH_A = max(1, T_BUDGET_BYTES // (nb_ * nc * 8))
        for a_lo in range(0, na, CH_A):
            a_hi = min(a_lo + CH_A, na)
            T = nb_t[d1][a_lo:a_hi, None, None] ^ \
                nb_t[d2][None, :, None] ^ \
                nb_t[d3][None, None, :]
            Tf = T.reshape(-1)
            n_T += Tf.numel()
            pos = torch.searchsorted(U, Tf)
            pos_c = pos.clamp(max=n_U - 1)
            hitm = (U[pos_c] == Tf)
            if not hitm.any().item():
                del T, Tf, pos, pos_c, hitm
                continue
            hidx = hitm.nonzero(as_tuple=False).squeeze(1).cpu().numpy()
            # 回溯块内索引 → (p1, p2, p3)（CPU numpy）
            a_off = hidx // (nb_ * nc)
            rem = hidx % (nb_ * nc)
            b_off = rem // nc
            c_off = rem % nc
            # 批量 GPU→CPU：rq / cnts / starts / ij 各一次传输（无逐命中同步）
            rq_h = pos_c[hidx].cpu().numpy()
            rq_t = torch.from_numpy(rq_h).to(DEV)
            cn2_h = cnts[rq_t].cpu().numpy()
            st2_h = starts[rq_t].cpu().numpy()
            total_pk = int(cn2_h.sum())
            if total_pk:
                idx_flat = np.concatenate(
                    [np.arange(st2, st2 + c) for st2, c in zip(st2_h, cn2_h)])
                pk_all = ij_sorted[torch.from_numpy(idx_flat).to(DEV)].cpu().numpy()
            else:
                pk_all = np.array([], dtype=np.int64)
            # CPU 端展开 5-slab 组
            k = 0
            off0 = 0
            for ai, bi, ci in zip(a_off.tolist(), b_off.tolist(), c_off.tolist()):
                p1 = nb_phys[d1][a_lo + ai]
                p2 = nb_phys[d2][bi]
                p3 = nb_phys[d3][ci]
                sl3 = {(d1, p1), (d2, p2), (d3, p3)}
                dset = {x[0] for x in sl3}
                cn = int(cn2_h[k])
                for pkk in range(cn):
                    pk = int(pk_all[off0 + pkk])
                    i1, j1 = divmod(pk, n)
                    s4 = (int(disks_[i1]), int(phys_[i1]))
                    s5 = (int(disks_[j1]), int(phys_[j1]))
                    if s4[0] in dset or s5[0] in dset or s4[0] == s5[0]:
                        continue
                    sl = tuple(sorted(list(sl3) + [s4, s5]))
                    if sl in xor_known:
                        row_known += 1
                        continue
                    row_new.add(sl)
                off0 += cn
                k += 1
      except Exception:
        import traceback as _tb
        P("!! 三元组 " + str(tri) + " 异常: " + _tb.format_exc())
      continue
    # （三元组循环内的 continue 已由 except 后 continue 取代——保持遍历）
    P(f"行{row}: 3盘枚举 {n_T:,}  已知 {row_known:,}  新 {len(row_new):,}  "
      f"({time.time()-t2:.0f}s)")
    new_combos |= row_new
    known_hits += row_known
    del X, D, tv, U, ij_sorted, starts, cnts
    torch.cuda.empty_cache()

P(f"\n== 全部完成 {time.time()-t_all:.0f}s  已知 {known_hits:,}  新组合 {len(new_combos)} ==")
if new_combos:
    nsl = set((dk, q) for dk, ph in pred for q in range(ph - NB, ph + NB + 1))
    rel = [g for g in sorted(new_combos) if any(s in nsl for s in g)]
    P(f"与目标 E 预测邻域相关: {len(rel)}")
    for g in rel[:25]:
        P(f"  {g}")
json.dump(dict(rows=list(ROWS_NEW),
               combos=[list(map(list, g)) for g in sorted(new_combos)],
               related=[list(map(list, g)) for g in rel],
               target_E=TARGET_E, known_hits=known_hits),
          open(os.path.join(OUT, "new_rows_combos.json"), "w",
               encoding="utf-8"), ensure_ascii=False, indent=1)
P(f"[+] tools/out/new_rows_combos.json  总耗时 {time.time()-t_all:.0f}s")
