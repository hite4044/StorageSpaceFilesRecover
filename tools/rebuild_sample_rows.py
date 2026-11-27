# -*- coding: utf-8 -*-
"""rebuild_sample_rows.py — 对 9 个覆盖 E：用非采样行（100/300/600/800/1000）
的新指纹做全盘 GPU XOR=0 搜索，重建配对。

阶段 A：8 盘并行读新行 → 指纹 → gpu_search（复用 cluster_v2 管线）
输出：tools/out/new_rows_combos.json（不在 xor0_groups 的新组合）
须用 .venv/Scripts/python.exe（CUDA torch）+ 管理员。
"""
import json, os, sys, time
from collections import defaultdict
import numpy as np

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
CHUNK, SLAB = 1 << 18, 1 << 28
ROWS_NEW = (100, 300, 600, 800, 1000)
TARGET_E = [11128, 11132, 11136, 11140, 11164, 11168, 11172, 11448, 11452]

LF = open(os.path.join(OUT, "rebuild_sample_rows.log"), "w",
          encoding="utf-8", buffering=1)
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); LF.write(s + "\n")

# ---- slab 集合（fp_v2 keys 与当年一致）----
d = np.load(os.path.join(OUT, "fp_v2.npz"))
keys = d["keys"]
slabs = sorted(set((int(a), int(b)) for a, b, s in keys.tolist()))
P(f"slab 集合: {len(slabs)}")
xor_known = set(tuple(sorted((int(s['disk']), int(s['phys'])) for s in g['slabs']))
                for g in json.load(open(os.path.join(OUT, "xor0_groups.json"),
                                        encoding="utf-8"))['groups'])
P(f"已知簇: {len(xor_known)}")

# ---- 8 线程并行读新采样行 ----
from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
from concurrent.futures import ThreadPoolExecutor

eng = RecoveryEngine(error_sink=lambda r: None)
pool = eng.scan_local_pool()
path_map = {dd.disk_id: dd.device_path for dd in pool.disks}
pstart = {dd.disk_id: dd.partition_start for dd in pool.disks}
by_disk = defaultdict(list)
for dk, ph in slabs:
    by_disk[dk].append(ph)
P("盘:", {dk: len(v) for dk, v in by_disk.items()})

# 指纹容器：{(dk,phys,row): uint64}
fps = {}
lock = __import__("threading").Lock()
t0 = time.time()

def read_disk(dk):
    try:
        dev = RawDevice(path_map[dk])
    except Exception as ex:
        P(f"  !! 盘{dk} 打开失败: {ex}")
        return
    ps = pstart[dk]
    local = {}
    for ph in by_disk[dk]:
        base = ps + (ph + 2) * SLAB
        for row in ROWS_NEW:
            off = base + row * CHUNK
            try:
                b = dev.read(off, CHUNK)
                if len(b) < CHUNK:
                    b = b + b"\x00" * (CHUNK - len(b))
                words = np.frombuffer(b, dtype="<u8")
                local[(dk, ph, row)] = int(np.bitwise_xor.reduce(words))
            except OSError:
                local[(dk, ph, row)] = 0
    with lock:
        fps.update(local)
        done = len(fps) // len(ROWS_NEW)
        P(f"  盘{dk} 完成 {len(by_disk[dk])} slabs  累计 {done}/{len(slabs)}  "
          f"{time.time()-t0:.0f}s")

try:
    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(read_disk, sorted(by_disk)))
except Exception as ex:
    import traceback
    P("!! 读取阶段异常: " + traceback.format_exc())
P(f"== 新采样行读取完成 {time.time()-t0:.0f}s ==")
# 缓存指纹（GPU 阶段失败重跑可跳过读取）
kk=np.array(sorted(fps.keys()),dtype=np.int64)
vv=np.array([fps[(int(k[0]),int(k[1]),int(k[2]))] for k in kk],dtype=np.uint64)
np.savez_compressed(os.path.join(OUT,'new_rows_fps.npz'),keys=kk,vals=vv)
P('[+] 缓存 new_rows_fps.npz')

# ---- GPU 每行全盘搜索（复用 cluster_v2 管线）----
import torch
from xor0_cuda_cluster import build_pairs, build_value_index, probe_single, CROSS_CAP
def gpu_search_row(row, vals, disks_, phys_, log=print):
    """cluster_v2.gpu_search 的独立版（单行）。"""
    import torch
    n = len(vals)
    X = torch.from_numpy(np.ascontiguousarray(
        np.array(vals, dtype=np.uint64).view(np.int64))).to(DEV)
    D = torch.from_numpy(np.ascontiguousarray(
        np.array(disks_, dtype=np.int64))).to(DEV)
    v, ij = build_pairs(X, D)
    tv, U, ij_sorted, starts, cnts, Tmask, shift, C = build_value_index(v, ij)
    del v, ij
    torch.cuda.empty_cache()
    seen = set()
    groups = []
    for s in range(n):
        hi, hs_ = probe_single(X[s], U, tv, Tmask, shift, C)
        if hi is None:
            continue
        V1 = tv[hs_]
        iu1 = torch.searchsorted(U, V1)
        meta = torch.stack([starts[iu1], cnts[iu1], starts[hi], cnts[hi]],
                           dim=1).to(torch.int64).cpu().numpy()
        for st1, cn1, st2, cn2 in meta:
            dd = int(cn1) * int(cn2)
            if dd > CROSS_CAP:
                continue
            a = torch.arange(int(st1), int(st1 + cn1), device=DEV)
            b = torch.arange(int(st2), int(st2 + cn2), device=DEV)
            prod = torch.cartesian_prod(a, b)
            pk = ij_sorted[prod].cpu().numpy()
            ds = int(disks_[s]); ps = int(phys_[s])
            for p1, p2 in pk:
                i1, j1 = divmod(int(p1), n)
                k1, k2 = divmod(int(p2), n)
                disks = (ds, int(disks_[i1]), int(disks_[j1]),
                         int(disks_[k1]), int(disks_[k2]))
                if len(set(disks)) != 5:
                    continue
                sl = tuple(sorted(zip(disks,
                    (ps, int(phys_[i1]), int(phys_[j1]),
                     int(phys_[k1]), int(phys_[k2])))))
                if sl in seen:
                    continue
                seen.add(sl)
                groups.append(sl)
    del X, D, tv, U, ij_sorted, starts, cnts
    torch.cuda.empty_cache()
    return groups

# 从 cluster_v2 导入 DEV（同模块定义）
from xor0_cuda_cluster import DEV

new_all = {}
try:
    cached=np.load(os.path.join(OUT,'new_rows_fps.npz'))
    ckeys=cached['keys'];cvals=cached['vals']
    fps={ (int(a),int(b),int(r)):int(v) for (a,b,r),v in zip(ckeys.tolist(),cvals.tolist())}
    P('[缓存] 跳过读取阶段')
except Exception:
    pass
# single 收缩：目标 E 的真实组至少一盘在预测 ±64 内（实测最大偏移 ~16）
# → 只对邻域 slab 做 single probe，14 倍加速；pair 表仍含全部盘对
GB_, MB_, GVB_, VB_ = 1 << 30, 1 << 20, 4, 0x2B77FF00000
pred_slabs = set()
target_exp = {}
for E in TARGET_E:
    # 分配器线性预测（cluster_status4 同款）
    dsk_lists = defaultdict(list)
    for g in json.load(open(os.path.join(OUT, "group_maps_recheck.json"), encoding="utf-8"))["solved"].values():
        pass
    # 用已绑定组合并口径（简化：从 group_maps_solved + recheck solved 的 E→slabs）
    pass
# 预测：对每个目标 E 取前后最近已绑定 E（从 xor0 已知簇中带 E 标签的）
bind_slabs = {}   # E -> set(slab)
for fn, sec in [("group_maps_solved.json", "solved"), ("group_maps_solved.json", "full"),
                ("group_maps_recheck.json", "solved"), ("group_maps_e11376.json", "solved")]:
    d2 = json.load(open(os.path.join(OUT, fn), encoding="utf-8"))
    for k, r in d2.get(sec, {}).items():
        if r.get("E") is None: continue
        bind_slabs.setdefault(r["E"], set()).update(
            tuple(s) for s in r["colmap"].values())
for E in TARGET_E:
    lo = max((e for e in bind_slabs if e < E), default=None)
    hi = min((e for e in bind_slabs if e > E), default=None)
    if lo is not None:
        dsl = (E - lo) // 4
        for dk, ph in bind_slabs[lo]: pred_slabs.add((dk, ph + dsl))
    if hi is not None:
        dsl = (hi - E) // 4
        for dk, ph in bind_slabs[hi]: pred_slabs.add((dk, ph - dsl))
# 邻域 ±64
nsl = set()
for dk, ph in pred_slabs:
    for q in range(ph - 64, ph + 65):
        nsl.add((dk, q))
items_all = sorted(slabs)
items = [it for it in items_all if it in nsl]
P(f"single 邻域: {len(items)} / {len(items_all)}（目标 E {len(TARGET_E)} 个，预测锚 {len(pred_slabs)}）")
try:
  for row in ROWS_NEW:
    vals = [fps[(dk, ph, row)] for dk, ph in items]
    disks_ = [dk for dk, _ in items]
    phys_ = [ph for _, ph in items]
    t1 = time.time()
    groups = gpu_search_row(row, vals, disks_, phys_)
    fresh = [g for g in groups if g not in xor_known]
    new_all[row] = fresh
    P(f"行{row}: 组 {len(groups)}  新 {len(fresh)}  ({time.time()-t1:.0f}s)")
except Exception:
    import traceback
    P("!! GPU 阶段异常: " + traceback.format_exc())

fresh_all = sorted(set(g for row in ROWS_NEW for g in new_all[row]))
P(f"\n== 新组合（跨行去重）: {len(fresh_all)} ==")
json.dump(dict(rows=list(ROWS_NEW), combos=[list(map(list, g)) for g in fresh_all],
               target_E=TARGET_E),
          open(os.path.join(OUT, "new_rows_combos.json"), "w",
               encoding="utf-8"), ensure_ascii=False, indent=1)
P("[+] tools/out/new_rows_combos.json")
