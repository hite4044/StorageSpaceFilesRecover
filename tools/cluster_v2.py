# -*- coding: utf-8 -*-
"""XOR-0 聚类 v2（cluster_v2.py）：多行全块 XOR 指纹 + 已分配 slab 拓展。

相对 v1（xor0_cuda_cluster.py）的改进：
  1. 指纹升级：头 8 字节前缀 → 整块 256KB 的 uint64 词 XOR（GF(2) 线性，
     全块熵，无前导零结构性碰撞）
  2. 多行联合：采样行 {0, 512}。真组在**每一行**都满足 XOR=0——
     行 512 搜索可发现"行 0 全零"的组（v1 不可见），行 0 保留可比性
  3. 候选拓展：freed + allocated（重分配但未写的成员藏于已分配集合；
     选用规律：66% 相邻组共享 ≥4 盘，盘带固定）
  4. v1 组复核：新指纹下逐组验证，仍满足 → 确认保留；不满足 → 丢回
     重聚类池（剔除前缀碰撞假组）
  5. 进度回调 API：ClusterV2(progress_cb).run() → 结果 dict（GUI 预备）

搜索安排（显存约束：pair 表 ~0.35 负载，n=26k 时 L=29 表 4.3GB）：
  A1: freed × 行 0   （GPU，与 v1 可比）
  A2: freed × 行 512 （GPU，零首行组）
  B1/B2: freed+allocated 半盘 × 行 512（GPU 两遍，规避显存上限）
  已分配成员的组只做单行验证（行 0 可能已被新主人覆写，属预期）
"""
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tools" / "out"
ROWS = (0, 512)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def log(m):
    print(m, flush=True)


class ClusterV2:
    """聚类 v2：可编程调用接口。

    用法（GUI / 脚本）:
        from cluster_v2 import ClusterV2
        job = ClusterV2()
        result = job.run(progress_cb=lambda p: print(p["msg"]))
    progress_cb 收到 dict(stage, done, total, eta_s, msg)。
    """

    def __init__(self, index_path=None, v1_path=None, out_dir=None):
        self.index_path = Path(index_path or OUT / "fp_v2.npz")
        self.v1_path = Path(v1_path or OUT / "xor0_groups.json")
        self.out_dir = Path(out_dir or OUT)
        self._report = {}

    # -------------------------------------------------- v1 组复核
    def verify_v1(self, idx, progress_cb=None):
        """v1 的 3085 组在新指纹（行 0 + 行 512 全块 XOR）下逐组复核。
        两行都 XOR=0 → 确认；任一行失败 → 丢回（假组/内容变更）。"""
        gj = json.loads(self.v1_path.read_text(encoding="utf-8"))
        key2i = {(int(d), int(p)): i for i, (d, p, s) in
                 enumerate(idx["keys"].tolist())}
        fpx = idx["fpx"]
        confirmed, suspect, missing = [], [], 0
        n = len(gj["groups"])
        t0 = time.time()
        for gi, g in enumerate(gj["groups"]):
            idxs = [key2i.get((int(s["disk"]), int(s["phys"])))
                    for s in g["slabs"]]
            if any(x is None for x in idxs):
                missing += 1
                suspect.append(gi)
                continue
            ok = True
            for ri in range(fpx.shape[1]):
                acc = np.uint64(0)
                for x in idxs:
                    acc ^= fpx[x, ri]
                if acc != 0:
                    ok = False
                    break
            (confirmed if ok else suspect).append(gi)
            if progress_cb and (gi % 200 == 0 or gi + 1 == n):
                progress_cb(dict(stage="verify", done=gi + 1, total=n,
                                 eta_s=(time.time() - t0) / (gi + 1) * (n - gi - 1),
                                 msg=f"v1 复核 {gi + 1}/{n}"))
        log(f"[verify] v1 组 {n}: 确认 {len(confirmed)}  丢回 {len(suspect)}"
            f"（含索引缺失 {missing}）")
        return confirmed, suspect

    # -------------------------------------------------- GPU 搜索
    def gpu_search(self, vals, keys, label, progress_cb=None):
        """单行 5 元组搜索（复用 v1 的 pair/哈希表/探测管线，加进度回调）。"""
        import torch
        from xor0_cuda_cluster import (build_pairs, build_value_index, DEV)

        if DEV.type != "cuda":
            log("  !! CUDA 不可用，跳过 GPU 搜索")
            return []
        n = len(vals)
        X = torch.from_numpy(np.ascontiguousarray(vals.view(np.int64))).to(DEV)
        D = torch.from_numpy(np.ascontiguousarray(keys[:, 0].astype(np.int64))).to(DEV)
        t0 = time.time()
        v, ij = build_pairs(X, D)
        log(f"  [{label}] 跨盘 pair {v.shape[0]:,} ({time.time()-t0:.1f}s)  "
            f"显存 {torch.cuda.memory_allocated()/2**30:.2f}GB")
        tv, U, ij_sorted, starts, cnts, Tmask, shift, C = build_value_index(v, ij)
        del v, ij
        torch.cuda.empty_cache()
        log(f"  [{label}] 唯一值 {U.numel():,}  表 {tv.numel():,} slots")

        # 搜索（与 v1 search 等价，进度回调化）
        from xor0_cuda_cluster import probe_single, CROSS_CAP
        disk_cpu = keys[:, 0]
        phys_cpu = keys[:, 1]
        seen = set()
        groups = []
        t0 = time.time()
        for s in range(n):
            hi, hs_ = probe_single(X[s], U, tv, Tmask, shift, C)
            if hi is not None:
                V1 = tv[hs_]
                iu1 = torch.searchsorted(U, V1)
                meta = torch.stack([starts[iu1], cnts[iu1], starts[hi], cnts[hi]],
                                   dim=1).to(torch.int64).cpu().numpy()
                for st1, cn1, st2, cn2 in meta:
                    d = int(cn1) * int(cn2)
                    if d > CROSS_CAP:
                        continue
                    a = torch.arange(int(st1), int(st1 + cn1), device=DEV)
                    b = torch.arange(int(st2), int(st2 + cn2), device=DEV)
                    prod = torch.cartesian_prod(a, b)
                    pk = ij_sorted[prod].cpu().numpy()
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
                            (ds, int(disk_cpu[i1]), int(disk_cpu[j1]),
                             int(disk_cpu[k1]), int(disk_cpu[k2])),
                            (ps, int(phys_cpu[i1]), int(phys_cpu[j1]),
                             int(phys_cpu[k1]), int(phys_cpu[k2])))))
                        if slabs in seen:
                            continue
                        seen.add(slabs)
                        groups.append(slabs)
            if progress_cb and (s % 500 == 0 or s + 1 == n):
                el = time.time() - t0
                progress_cb(dict(stage=f"search:{label}", done=s + 1, total=n,
                                 eta_s=el / max(1, s + 1) * (n - s - 1),
                                 msg=f"[{label}] single {s+1}/{n} 组 {len(groups)}"))
        log(f"  [{label}] 组 {len(groups):,}  用时 {time.time()-t0:.0f}s")
        del X, D, tv, U, ij_sorted, starts, cnts
        torch.cuda.empty_cache()
        return groups

    # -------------------------------------------------- 主流程
    def run(self, progress_cb=None):
        rep = {}
        d = np.load(self.index_path)
        keys = d["keys"]                     # (n,3) disk, phys, src
        fpx = d["fpx"]                       # (n,2)
        rows = d["rows"].tolist()
        n = len(keys)
        log(f"== 聚类 v2：{n} slab × 行 {rows} ==")

        # 1. v1 复核
        confirmed, suspect = self.verify_v1(dict(keys=keys, fpx=fpx),
                                            progress_cb)
        rep["v1_confirmed"] = confirmed
        rep["v1_suspect"] = suspect

        def emit(stage, done, total, msg=""):
            if progress_cb:
                progress_cb(dict(stage=stage, done=done, total=total,
                                 eta_s=0, msg=msg))

        # 掩码：content_index 在册 slab（旧“freed”全集，14,630）参与 A 轮；
        # 全体在册 slab（26,280，含 type4 拓展）参与 B 轮。
        # 注：slots_dump 的 type4 快照与 content_index 快照间发生过整幅轮转，
        # npz 里的 src 标签不可靠，这里直接从 content_index 重建。
        import numpy as _np
        content = set()
        for f in sorted(Path(OUT, "content_index").glob("disk_*.npz")):
            dd = _np.load(f)
            disk_id = int(f.stem.split("_")[1])
            for ph in dd["slabs"]:
                content.add((disk_id, int(ph)))
        content_m = np.array([(int(d), int(p)) in content
                              for d, p, s in keys.tolist()], dtype=bool)
        log(f"掩码: content_index {int(content_m.sum())} / 全体 {n}")
        all_m = np.ones(n, dtype=bool)
        tuples = {}

        # 2. GPU 搜索：content_index 全集 × 两行
        for ri, row in enumerate(ROWS):
            m = content_m & (fpx[:, ri] != 0)
            vals = fpx[m, ri]
            ks = keys[m]
            emit(f"A{ri+1}", 0, len(vals), f"content×行{row} 搜索开始")
            g = self.gpu_search(vals, ks, f"content-r{row}", progress_cb)
            tuples[f"content-r{row}"] = g
            rep[f"groups_content_r{row}"] = len(g)

        # 3. GPU 搜索：全体（含 type4 拓展）对半分两遍避显存上限 × 行 512
        r512 = ROWS.index(512) if 512 in ROWS else 1
        rest_i = np.nonzero(~content_m)[0]
        half = len(rest_i) // 2
        for pi, part in enumerate((rest_i[:half], rest_i[half:])):
            m = np.zeros(n, dtype=bool)
            m[content_m] = True
            m[part] = True
            m &= fpx[:, r512] != 0
            vals = fpx[m, r512]
            ks = keys[m]
            emit(f"B{pi+1}", 0, len(vals), f"+拓展 第{pi+1}遍 搜索开始")
            g = self.gpu_search(vals, ks, f"all-p{pi}", progress_cb)
            tuples[f"all-p{pi}"] = g
            rep[f"groups_all_p{pi}"] = len(g)

        # 4. 合并去重 + 多行验证
        all_tuples = set()
        for g in tuples.values():
            for t in g:
                all_tuples.add(t)
        log(f"== 合并去重: {len(all_tuples):,} 组 ==")

        key2i = {(int(dk), int(pk)): i for i, (dk, pk, sk) in
                 enumerate(keys.tolist())}
        final = []
        n_multi_ok = 0
        for t in all_tuples:
            idxs = [key2i[(dd, pp)] for (dd, pp) in t]
            in_content = [bool(content_m[i]) for i in idxs]
            # 行联合验证：全 content 组两行都过；含拓展成员的组只验行 512
            rows_ok = []
            for ri in range(fpx.shape[1]):
                acc = np.uint64(0)
                for i in idxs:
                    acc ^= fpx[i, ri]
                rows_ok.append(acc == 0)
            if all(in_content):
                if not all(rows_ok):
                    continue
                n_multi_ok += 1
            else:
                if not rows_ok[r512]:
                    continue
            final.append(dict(
                slabs=[dict(disk=int(dd), phys=int(pp),
                            src=0 if in_content[i] else 1)
                       for (dd, pp), i in zip(t, idxs)],
                disks=sorted({int(dd) for dd, _ in t}),
                has_allocated=not all(in_content),
                rows_verified=(ROWS if all(in_content) else [512])))
        rep["groups_final"] = len(final)
        rep["groups_freed_2row_ok"] = n_multi_ok
        rep["groups_has_allocated"] = sum(1 for g in final if g["has_allocated"])

        # 5. 与 v1 对比
        v1_sets = {tuple(sorted((int(s["disk"]), int(s["phys"]))
                                for s in g["slabs"]))
                   for g in json.loads(self.v1_path.read_text(encoding="utf-8"))["groups"]}
        v2_sets = {tuple(sorted((s["disk"], s["phys"]) for s in g["slabs"]))
                   for g in final}
        gj = json.loads(self.v1_path.read_text(encoding="utf-8"))
        confirmed_set = {tuple(sorted((int(s["disk"]), int(s["phys"]))
                                      for s in gj["groups"][gi]["slabs"]))
                         for gi in confirmed}
        rep["new_vs_v1"] = len(v2_sets - v1_sets)
        rep["v1_lost"] = len(v1_sets - v2_sets)
        rep["v1_confirmed_refound"] = len(confirmed_set & v2_sets)
        log(f"== v2 组 {len(final):,}  新增(vs v1) {rep['new_vs_v1']}  "
            f"v1 消失 {rep['v1_lost']}  v1 确认组重现 {rep['v1_confirmed_refound']} ==")

        out = dict(count=len(final),
                   rows=ROWS,
                   groups=final,
                   report={k: v for k, v in rep.items()
                           if k not in ("v1_confirmed", "v1_suspect")})
        (self.out_dir / "xor0_groups_v2.json").write_text(
            json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        (self.out_dir / "cluster_v2_report.json").write_text(
            json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        log(f"[+] {self.out_dir / 'xor0_groups_v2.json'}")
        self._report = rep
        return rep

    def report(self):
        return self._report


def main():
    job = ClusterV2()
    t0 = time.time()
    rep = job.run(progress_cb=lambda p: log(f"  [{p['stage']}] {p['msg']}"))
    log(f"== 总用时 {time.time() - t0:.0f}s ==")
    return 0


if __name__ == "__main__":
    sys.exit(main())
