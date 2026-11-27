# -*- coding: utf-8 -*-
"""stream_bind_v2 — 流式逐列试探绑定（无头中途组）。

从头 E 已绑定的大文件出发，沿 LCN 字节流走到未绑 E；对该 E 的候选簇
（未绑 5-slab 组，按分配器局部性排序），逐个尝试每列的 slab：
用 au 零坏差 / mkv 联合 TC 判断"加入该块后内容是否继续连贯"，
连贯则绑定该列并前进，否则回退尝试下一 slab / 下一簇。

输出 group_maps_stream.json。源数据全程只读。
"""
import json, os, sys, time
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "out")
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
LF = open(os.path.join(OUT, "stream_bind_v2.log"), "w", encoding="utf-8", buffering=1)
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); LF.write(s + "\n")
import traceback
def _hook(t, v, tb):
    s = "".join(traceback.format_exception(t, v, tb)); P("!! CRASH", s)
sys.excepthook = _hook

from solve_bind import data_cols
from stream_bind import (hevc_au_scan_blind, au_score,
                         mkv_tc_scan, mkv_tc_joint_score,
                         find_mdat_start, probe_length_size, mkv_segment_start)
CHUNK, MB, GB, GVB, VB, SLAB, NCOLS = 1 << 18, 1 << 20, 1 << 30, 4, 0x2B77FF00000, 1 << 28, 5

t0 = time.time()
P("== stream_bind_v2 启动 ==")

# ---------------- 数据加载 ----------------
gj = json.load(open(os.path.join(OUT, "xor0_groups.json"), encoding="utf-8"))
groups = gj["groups"]
scan = json.load(open(os.path.join(OUT, "r_scan.json"), encoding="utf-8"))

# 所有绑定源 → bindings[E]=colmap, solved_gis
bindings = {}
solved_gis = set()
for fn in ("solved", "tail", "pocfix", "chain", "recheck", "e11376", "rebuild", "rebuild_b"):
    p = os.path.join(OUT, "group_maps_%s.json" % fn)
    if not os.path.exists(p): continue
    d = json.load(open(p, encoding="utf-8"))
    for sec in ("full", "solved"):
        for k, r in d.get(sec, {}).items():
            cm = r.get("colmap")
            if not cm or len(cm) != NCOLS or r.get("E") is None: continue
            bindings[r["E"]] = {int(c): tuple(s) for c, s in cm.items()}
            solved_gis.add(int(k))
P(f"已绑 E {len(bindings)}  已解簇 {len(solved_gis)}")

# 候选簇：未被任何 E 绑定的簇（按 slab 集排除，不依赖 key 是 gi 还是 E）
bound_slabs = {frozenset(tuple(s) for s in cm.values()) for cm in bindings.values()}
cand_gis = [gi for gi in range(len(groups))
            if frozenset((s["disk"], s["phys"]) for s in groups[gi]["slabs"])
            not in bound_slabs]
gi_slabs = {gi: {(s["disk"], s["phys"]) for s in groups[gi]["slabs"]} for gi in cand_gis}
P(f"候选未绑簇 {len(cand_gis)}（按slab集排除 {len(bound_slabs)} 个已绑）")

# 物理盘读取
from ssrecover.engine import RecoveryEngine
from ssrecover.rawdisk import RawDevice
eng = RecoveryEngine(error_sink=lambda r: None); pool = eng.scan_local_pool()
pm = {d.disk_id: d.device_path for d in pool.disks}
ps = {d.disk_id: d.partition_start for d in pool.disks}
dev, cache = {}, {}
def chunk(s, rin):
    k = (tuple(s), rin)
    if k in cache: return cache[k]
    dk, ph = s; off = ps[dk] + (ph + 2) * SLAB + rin * CHUNK
    if dk not in dev: dev[dk] = RawDevice(pm[dk])
    b = dev[dk].read(off, CHUNK)
    b = b if len(b) == CHUNK else b + b"\x00" * (CHUNK - len(b))
    if len(cache) > 4096: cache.clear()
    cache[k] = b
    return b

# ---------------- 内容判据 ----------------
def _au_list(buf):
    return hevc_au_scan_blind(buf)

def _tc_on(buf):
    cl, tr = mkv_tc_scan(buf, 0)
    s, mode, det = mkv_tc_joint_score(cl, tr)
    return s, mode, cl, det

def _au_plus1_ratio(buf):
    """返回 (au样本数, +1差分占比, 差分众数符号)。
    正确 DJI 流：au 解码序为主，+1 占比约 0.5（B 帧显示序抖动产生 ±1/±2）；
    错列/显示序数据：+1 占比显著低（实测错簇 0.13）。"""
    aus, _ = hevc_au_scan_blind(buf)
    if len(aus) < 4:
        return len(aus), 0.0, 0
    ds = [b - a for a, b in zip(aus, aus[1:])]
    plus1 = sum(1 for d in ds if d == 1)
    ratio = plus1 / len(ds)
    return len(aus), ratio, ratio

# 同尺度窗口：before/after 都用 tail 长度的字节窗，避免计数差假象
JUDGE_WIN = 2 * MB
MIN_PLUS1_RATIO = 0.38      # 正确流 +1 占比实测 ~0.5；错簇 ~0.13
MIN_AU_N = 8

def judge_continue(new_chunk, stream_tail, codec):
    """同尺度累积 +1 占比判据：
    before = stream_tail 末 JUDGE_WIN 字节；after = (before + new_chunk) 末 JUDGE_WIN 字节。
    正确新块 = 解码序延续 → after 的 +1 占比 >= 门槛且样本充足；
    错列/显示序/随机块 → +1 占比被稀释到门槛以下。
    因为两窗口等长，比较的是"占比"而非"计数"，消除了窗口尺寸假象。"""
    if codec in ("h265", "h264"):
        before = stream_tail[-JUDGE_WIN:]
        after = (before + new_chunk)[-JUDGE_WIN:]
        nb, rb, _ = _au_plus1_ratio(before)
        na, ra, _ = _au_plus1_ratio(after)
        if na < MIN_AU_N:
            return False, f"au样本不足 {na}"
        if ra < MIN_PLUS1_RATIO:
            return False, f"+1占比={ra:.2f} <{MIN_PLUS1_RATIO} (n={na})"
        # 新块不能破坏 before 已建立的解码序：after 占比不应显著低于 before
        if rb >= MIN_PLUS1_RATIO and ra < rb - 0.10:
            return False, f"+1占比下降 {rb:.2f}->{ra:.2f}"
        return True, f"+1占比 {rb:.2f}->{ra:.2f} n={na}"
    # mkv: 新块加入后 block_tc 仍完美连续（同尺度）
    s, mode, cl, det = _tc_on((stream_tail[-JUDGE_WIN:] + new_chunk)[-JUDGE_WIN:])
    if mode != "insufficient" and s == 1.0:
        return True, f"tc s={s:.3f} mode={mode}"
    return False, f"tc s={s:.3f} mode={mode}"

# ---------------- block 表 ----------------
def build_blocks(e):
    blocks = []
    acc = 0
    sz = e["size"]
    for r in e["lcn_runs"]:
        for c in range(r[1]):
            if acc * MB >= sz: break
            voff = VB + (r[0] + c) * MB
            E = (voff // GB) * GVB
            rin = (voff % GB) // MB
            pcol = (4 - rin) % 5
            for j in range(4):
                foff = acc * MB + j * CHUNK
                if foff >= sz: break
                blocks.append((foff, E, rin, (pcol + 1 + j) % 5))
            acc += 1
    return blocks

# ---------------- 候选簇排序（分配器局部性）----------------
def rank_gis(E, prev_slabs):
    """按与前一已绑 E 的 slab 物理邻近度排序候选簇。"""
    if not prev_slabs:
        return cand_gis[:20]
    scored = []
    for gi in cand_gis:
        ss = gi_slabs[gi]
        near = sum(1 for (d, p) in ss for (pd, pp) in prev_slabs
                   if d == pd and abs(p - pp) <= 32)
        if near >= 2:
            scored.append((near, gi))
    scored.sort(key=lambda t: -t[0])
    return [gi for _, gi in scored[:24]] or cand_gis[:40]

# ---------------- 逐文件追踪 ----------------
def file_Es(e):
    s = []
    for r in e.get("lcn_runs", []):
        if r[0] < 0: continue
        for c in range(r[1]):
            E = ((VB + (r[0] + c) * MB) // GB) * GVB
            if not s or s[-1] != E: s.append(E)
    return s

deleted = [e for e in scan["entries"] if e.get("deleted") and e.get("size")
           and e.get("lcn_runs") and all(r[0] >= 0 for r in e["lcn_runs"])]
targets = []
for e in deleted:
    if not e["name"].lower().endswith((".mkv", ".mp4")): continue
    seq = file_Es(e)
    if len(seq) < 2: continue
    if seq[0] not in bindings: continue           # 头 E 必须已绑
    if not any(E not in bindings for E in seq): continue  # 必须跨入未绑 E
    targets.append(e)
targets.sort(key=lambda e: -e["size"])
P(f"目标大文件 {len(targets)}（头E已绑、跨未绑E）")

all_new = {}          # E -> {col: slab}
E_gi = {}             # E -> 已承诺的簇 gi
stats = {"files": 0, "cols": 0, "groups": 0, "fail": 0}

for ti, e in enumerate(targets):
    stats["files"] += 1
    blocks = build_blocks(e)
    if not blocks: continue
    # 头块：确定 codec/ls 与流起点
    b0 = blocks[0]
    s0 = bindings.get(b0[1], {}).get(b0[3])
    if s0 is None: continue
    hb = chunk(s0, b0[2])
    ext = e["name"].rsplit(".", 1)[-1].lower()
    if ext == "mkv":
        seg = mkv_segment_start(hb)
        if seg is None: continue
        start_off = seg; codec = "mkv"
    else:
        m = find_mdat_start(hb)
        if m is None: continue
        pr = probe_length_size(hb, m[0], len(hb))
        if pr is None: continue
        _, ls, codec, _, moff = pr
        start_off = m[0] + moff

    # stream = 从流起点开始的字节（滚动窗口，避免无限增长）
    stream = hb[start_off:]
    prev_slabs = set(bindings.get(b0[1], {}).values())
    P(f"\n[{ti+1}/{len(targets)}] {e['name'][:44]} size={e['size']>>20}MB codec={codec} "
      f"seq={file_Es(e)[:6]}")

    local_cols = 0
    for bi in range(1, len(blocks)):
        _, E, rin, col = blocks[bi]
        s = bindings.get(E, {}).get(col) or all_new.get(E, {}).get(col)
        if s is not None:
            stream = (stream + chunk(s, rin))[-6 * MB:]
            continue
        # 未绑定列 → 逐 slab 试探
        gi_list = [E_gi[E]] if E in E_gi else rank_gis(E, prev_slabs)
        best = None
        for gi in gi_list:
            used = set((bindings.get(E, {}).values())) | set(all_new.get(E, {}).values())
            cands = [s for s in gi_slabs[gi] if s not in used]
            for s in cands:
                new_chunk = chunk(s, rin)
                ok, det = judge_continue(new_chunk, stream[-2 * MB:], codec)
                if ok:
                    best = (gi, s, det); break
            if best: break
        if best is None:
            P(f"  ✗ 块{bi}(E{E} rin{rin} col{col}) 试探失败 → 停止该文件")
            stats["fail"] += 1
            break
        gi, s, det = best
        all_new.setdefault(E, {})[col] = s
        E_gi[E] = gi
        stream = (stream + chunk(s, rin))[-6 * MB:]
        local_cols += 1
        stats["cols"] += 1
        P(f"  ✓ E{E} col{col} ← slab{s} gi{gi}  [{det}]")
        prev_slabs = set(bindings.get(E, {}).values()) | set(all_new.get(E, {}).values())

# ---------------- 输出 ----------------
out = dict(solved={}, partial_bind={})
for E, cm in sorted(all_new.items()):
    sset = {tuple(s) for s in cm.values()}
    gi = E_gi.get(E)
    rec = dict(colmap={str(c): list(s) for c, s in cm.items()}, E=E, src="stream")
    if len(cm) == NCOLS and gi is not None and sset == gi_slabs.get(gi, set()):
        out["solved"][str(gi)] = dict(rec, score=9)
    else:
        out["partial_bind"][str(gi) if gi is not None else E] = rec
json.dump(out, open(os.path.join(OUT, "group_maps_stream.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
P(f"\n== 完成：文件{stats['files']} 绑列{stats['cols']} 完整组{len(out['solved'])} "
  f"部分{len(out['partial_bind'])} 失败文件{stats['fail']} 用时{time.time()-t0:.0f}s ==")
P("[+] tools/out/group_maps_stream.json")
