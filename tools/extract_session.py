"""交互式绑定提取器（会话版，最终架构）。

用法（管理员，控制台窗口可见）:
  python -I tools/extract_session.py

架构（基于诊断结论）:
  Phase 1  头交叉引用: 每个删除文件的头块所在 slab（由魔数索引定位）归属某个聚类组，
           其列号 = dcols(rin_h)[0] = (5-rin_h)%5（由文件自身位置决定，无需 parity 检测）。
           多文件交叉引用拼出组的完整列映射，并锁定组的 E 值。
  Phase 2  E→组 映射
  Phase 3  流式提取: 按组列映射读块写文件（不持有整文件缓冲，16MB 定期刷盘），
           缺失列用在场 4 列 XOR 重建（XOR-0 对称性）。

会话: tools/out/extract_session.json 记录已提取文件，重跑自动跳过。
控制（点击本窗口后按键）: p=暂停/继续  q=保存退出  s=状态。
全程只读源盘。需要管理员。
"""
import hashlib
import json
import msvcrt
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CHUNK = 1 << 18
MB = 1 << 20
GB = 1 << 30
NROWS, NCOLS, GVB = 1024, 5, 4
DEST = Path(r"D:\Recovery_R\recovered_freed")
INDEX = ROOT / "tools" / "out" / "content_index"
SESSION = ROOT / "tools" / "out" / "extract_session.json"
LOG = ROOT / "tools" / "out" / "extract_session.log"
FLUSH_EVERY = 16 * MB

EXT_MAGIC = {"jpg": 0x1, "mkv": 0x2, "dng": 0x4, "tiff_le": 0x4,
             "par2": 0x10, "zip": 0x8, "mp4": 0x20}
HEAD_OK = {
    "jpg": lambda d: d[:3] == b"\xff\xd8\xff",
    "mkv": lambda d: d[:4] == b"\x1a\x45\xdf\xa3",
    "dng": lambda d: d[:4] == b"II*\x00",
    "tiff_le": lambda d: d[:4] == b"II*\x00",
    "par2": lambda d: d[:8] == b"PAR2\x00PKT",
    "zip": lambda d: d[:4] == b"PK\x03\x04",
    "mp4": lambda d: d[4:8] == b"ftyp",
}

read_registry = {}
reg_lock = threading.Lock()
READ_TIMEOUT = 30


class Tee:
    def __init__(self, *streams):
        self.streams = streams

    def write(self, s):
        for st in self.streams:
            try:
                st.write(s)
            except Exception:
                pass

    def flush(self):
        for st in self.streams:
            try:
                st.flush()
            except Exception:
                pass


def data_cols(rin):
    pcol = (NCOLS - 1 - rin) % NCOLS
    return [(pcol + i) % NCOLS for i in range(1, NCOLS)]


def parity_col(rin):
    return (NCOLS - 1 - rin) % NCOLS


def cancel_watchdog():
    """每 2s 巡检在途读取，超 30s → CancelIoEx 中止（坏扇区不无限卡死）。"""
    while True:
        time.sleep(2)
        now = time.time()
        with reg_lock:
            items = [(dk, dev, t0) for dk, (dev, t0) in read_registry.items()]
        for dk, dev, t0 in items:
            if now - t0 > READ_TIMEOUT:
                try:
                    dev.cancel_pending()
                    log(f"[取消] 盘{dk} 读取超 {READ_TIMEOUT}s，已中止在途 IO")
                except Exception:
                    pass


def tail_slack_check(e, col2slab, chunk_of, vol_base):
    """尾块 slack-zero 验证。返回 'pass' / 'fail' / 'none'(无法验证)。

    文件大小不齐 1MB 簇时，簇内文件尾之后的 slack 未被 NTFS 写入；
    R: 文件写入 fresh vblock（瘦供给首次触写），未写区域读回全零。
    候选组尾块同样全零 = 绑定正确；零串长度 = 1MB - (size%1MB)，平均 ~512KB。
    """
    if not e.runs or e.runs[0].lcn < 0:
        return "none"
    total_clusters = sum(r.clusters for r in e.runs if r.lcn >= 0)
    if total_clusters == 0:
        return "none"
    end_in_row = e.size % MB
    if end_in_row == 0:
        return "none"                    # 文件恰对齐簇，无 slack 可验
    last_run = [r for r in e.runs if r.lcn >= 0][-1]
    lcn_last = last_run.lcn + last_run.clusters - 1
    voff_last = vol_base + lcn_last * MB
    rin_last = (voff_last % GB) // MB
    j_last = (end_in_row - 1) // CHUNK   # 文件尾所在块（行内块序）
    col = data_cols(rin_last)[j_last]
    k = col2slab.get(col)
    if k is None:
        return "none"                    # 该列未绑定 → 无法验证
    ch = chunk_of(k, rin_last)
    if len(ch) < CHUNK:
        return "none"
    tail = ch[end_in_row:]               # 文件尾之后的 slack
    if len(tail) < 4096:
        return "none"                    # slack 太短判别力不足
    return "pass" if not any(tail) else "fail"


def head_ok(ext, data):
    if ext == "jpg":
        return data[:3] == b"\xff\xd8\xff"
    if ext == "mkv":
        return data[:4] == b"\x1a\x45\xdf\xa3"
    if ext == "dng":
        return data[:4] == b"II*\x00"
    if ext == "par2":
        return data[:8] == b"PAR2\x00PKT"
    if ext == "zip":
        return data[:4] == b"PK"
    if ext == "mp4":
        return data[4:8] == b"ftyp"
    return True


def keyboard_cmds():
    cmds = []
    try:
        while msvcrt.kbhit():
            ch = msvcrt.getwch()
            low = ch.lower()
            if low in ("p", "q", "s"):
                cmds.append(low)
    except Exception:
        pass
    return cmds


class Session:
    def __init__(self, path, dest_dir=None):
        self.path = path
        self.data = {"done": {}, "started": time.strftime("%Y-%m-%d %H:%M:%S")}
        if path.exists():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
                print(f"[会话] 续用: 已提取 {len(self.data.get('done', {}))} 个文件")
            except Exception as ex:
                print(f"[会话] 载入失败新建: {ex}")
        # 从磁盘上已恢复的文件重建会话（防会话丢失导致重复提取）
        # tools/out/FORCE_FULL.flag 存在时跳过重建 → 全部文件重提覆盖
        _force = (ROOT / "tools" / "out" / "FORCE_FULL.flag").exists()
        if not _force and dest_dir is not None and dest_dir.exists():
            recovered = 0
            for f in dest_dir.iterdir():
                stem = f.name.split("_", 1)[0]
                if stem.isdigit() and stem not in self.data.get("done", {}):
                    self.data.setdefault("done", {})[stem] = dict(file=str(f))
                    recovered += 1
            if recovered:
                print(f"[会话] 从磁盘重建 {recovered} 个已恢复文件的会话记录")
                self.save()

    def save(self):
        payload = json.dumps(self.data, ensure_ascii=False, indent=1)
        for attempt in range(5):
            try:
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(payload, encoding="utf-8")
                tmp.replace(self.path)
                return
            except PermissionError:
                time.sleep(0.6)
        # 兜底：直接写目标文件（不用 replace）
        self.path.write_text(payload, encoding="utf-8")

    def is_done(self, ref):
        r = str(ref)
        if r in self.data.get("bad", {}):
            return True          # 数据源损坏确认，跳过不再重提
        return r in self.data.get("done", {})

    def mark_done(self, ref, info):
        self.data.setdefault("done", {})[str(ref)] = info
        self.save()

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        tmp.replace(self.path)


class Control:
    def __init__(self):
        self.pause = False
        self.quit = False
        self.status_req = False

    def apply(self, cmds, ctx):
        for c in cmds:
            if c == "p":
                self.pause = not self.pause
                print(f"  [{'暂停' if self.pause else '继续'}] {ctx}")
            elif c == "q":
                self.quit = True
                print(f"  [退出请求] {ctx}——当前块后保存进度退出")
            elif c == "s":
                self.status_req = True


def log(m):
    print(m, flush=True)


def main():
    global DEST
    import os as _os
    _all = _os.environ.get("RECOVER_ALL", "").strip()
    if _all:
        DEST = Path(_all)               # 全量重提到独立目录，保留原文件供比对
        DEST.mkdir(parents=True, exist_ok=True)
    log_f = open(LOG, "w", encoding="utf-8", buffering=1)
    sys.stdout = Tee(sys.stdout, log_f)
    from ssrecover.engine import RecoveryEngine
    from ssrecover.rawdisk import RawDevice, kernel32

    print("== 载入内容索引 ==")
    slab_mag = {}
    for f in sorted(INDEX.glob("disk_*.npz")):
        d = np.load(f)
        disk_id = int(f.stem.split("_")[1])
        mag_all = d["mag"]                 # 整数组只解压一次；循环内切片复制
        for si, ph in enumerate(d["slabs"]):
            slab_mag[(disk_id, int(ph))] = mag_all[si].copy()
    nz_total = sum(int((m != 0).sum()) for m in slab_mag.values())
    print(f"索引 slab {len(slab_mag)}  非零魔数块 {nz_total}")

    print("== 载入聚类组 ==")
    gj = json.loads((ROOT / "tools" / "out" / "xor0_groups.json").read_text(encoding="utf-8"))
    slab2groups = defaultdict(list)
    for gi, g in enumerate(gj["groups"]):
        for s in g["slabs"]:
            slab2groups[(s["disk"], s["phys"])].append(gi)
    print(f"组 {gj['count']}")

    cw = threading.Thread(target=cancel_watchdog, daemon=True)
    cw.start()

    print("== 扫描池 ==")
    engine = RecoveryEngine(error_sink=lambda rec: None)
    pool = engine.scan_local_pool()
    vd = next(v for v in pool.virtual_disks if v.windows_vd_number is not None)
    target = next(p for p in engine.partitions if p.drive_letter == "R")
    vol_base = target.offset_vd
    vol = engine.open_volume(vd, target)
    entries, stats = engine.scan_filesystem()
    deleted = [e for e in entries
               if e.deleted and not e.is_dir and e.size and e.runs
               and all(r.lcn >= 0 for r in e.runs)]
    # 可选：只提取指定扩展名（逗号分隔），如 RECOVER_EXT=dng 只跑 DNG
    import os as _os
    _only = _os.environ.get("RECOVER_EXT", "").strip().lower()
    if _only:
        _exts = {x.strip().lstrip(".") for x in _only.split(",") if x.strip()}
        deleted = [e for e in deleted
                   if e.name.rsplit(".", 1)[-1].lower() in _exts]
    # 可选：只提取文件名含指定子串的文件（测试用，tools/out/RECOVER_NAME.txt）
    _nf = ROOT / "tools" / "out" / "RECOVER_NAME.txt"
    if _nf.exists():
        _kw = _nf.read_text(encoding="utf-8").strip()
        if _kw:
            deleted = [e for e in deleted if _kw in e.name]
            print(f"[名称过滤] 仅提取含 '{_kw}' 的文件: {len(deleted)}")
    print(f"删除文件 {len(deleted)}（完整 runs）")

    pstart_map = {d.disk_id: d.partition_start for d in pool.disks}
    dev_cache = {}

    def get_dev(disk_id):
        if disk_id not in dev_cache:
            dev_path = next(d.device_path for d in pool.disks if d.disk_id == disk_id)
            dev_cache[disk_id] = RawDevice(dev_path)
        return dev_cache[disk_id]

    rc = {}

    def read_rows(disk_id, phys, r0, n):
        key = (disk_id, phys, r0)
        if key not in rc:
            if len(rc) > 120:
                rc.clear()
            dev = get_dev(disk_id)
            off = pstart_map[disk_id] + (phys + 2) * 0x10000000 + r0 * CHUNK
            nn = min(n, NROWS - r0)
            read_registry[disk_id] = (dev, time.time())
            try:
                rc[key] = dev.read(off, nn * CHUNK)
            except OSError:
                rc[key] = b"\x00" * (nn * CHUNK)
            finally:
                with reg_lock:
                    read_registry.pop(disk_id, None)
        return rc[key]

    def chunk_of(slab, rin):
        dk, ph = slab
        r0 = (rin // 64) * 64
        if len(rc) > 120:
            rc.clear()
        buf = read_rows(dk, ph, r0, 64)
        o = (rin - r0) * CHUNK
        return buf[o:o + CHUNK]

    from magic_compat import normalize_flag          # 混版索引位定义兼容
    magic_index = defaultdict(list)
    for s, mag in slab_mag.items():
        dk = s[0]
        for rin in np.nonzero(mag)[0]:
            fl = normalize_flag(int(mag[rin]), dk)
            if fl:
                magic_index[(int(rin), fl)].append(s)

    if _all:
        # 全量重提：用空会话内存对象，不读写真实会话文件，所有文件都处理
        session = Session(ROOT / "tools" / "out" / "_reextract_session.json")
        session.data = {"done": {}, "started": ""}
    else:
        session = Session(SESSION, dest_dir=DEST)
    control = Control()
    total = len(deleted)
    t0 = time.time()

    DEST.mkdir(parents=True, exist_ok=True)
    print(f"\n== Phase 1: 头交叉引用（{total} 个文件）==")
    print("   头块所在 slab 的列 = dcols(rin_h)[0] = (5-rin_h)%5（文件自身位置决定）")

    group_col = defaultdict(dict)
    group_E = {}
    no_magic = no_head = xref = 0
    for fi, e in enumerate(deleted):
        if fi % 50 == 0:
            print(f"  [头xref {fi}/{total}] 有头引用组 {len(group_col)}", flush=True)
        ext = e.name.rsplit(".", 1)[-1].lower() if "." in e.name else ""
        flag = EXT_MAGIC.get(ext)
        if flag is None:
            no_magic += 1
            continue
        voff_h = vol_base + e.runs[0].lcn * MB
        E_h = (voff_h // GB) * GVB
        rin_h = (voff_h % GB) // MB
        col_h = data_cols(rin_h)[0]
        cands = magic_index.get((rin_h, flag), [])
        if not cands:
            no_head += 1
            continue
        for s in cands:
            for gi in slab2groups.get(s, []):
                prev = group_col[gi].get(col_h)
                if prev is None:
                    group_col[gi][col_h] = s
                    group_E.setdefault(gi, E_h)
                    xref += 1
                elif prev == s:
                    xref += 1

    # 并入 solve_bind 的排列消歧结果。判据 = 跨块证据（结构延伸过锚定头块），
    # score>=1 可信：垃圾排列下跨块结构自洽概率≈0。
    sb_path = ROOT / "tools" / "out" / "group_maps_solved.json"
    if sb_path.exists():
        sb = json.loads(sb_path.read_text(encoding="utf-8"))
        n_in = 0
        for k, rec in list(sb.get("full", {}).items()) + list(sb.get("solved", {}).items()):
            if rec.get("score", 99) < 1 and k not in sb.get("full", {}):
                continue
            gi = int(k)
            for c, s in rec["colmap"].items():
                group_col[gi][int(c)] = tuple(s)
            group_E[gi] = rec["E"]
            n_in += 1
        print(f"   并入 solve_bind 可信组: {n_in}")

    # 并入 moov 尾读结果（跨组 mp4 的尾组列映射，box 链完整走通 = 强验证）
    tail_path = ROOT / "tools" / "out" / "group_maps_tail.json"
    if tail_path.exists():
        tb = json.loads(tail_path.read_text(encoding="utf-8"))
        n_tail = 0
        for k, rec in tb.get("solved", {}).items():
            gi = int(k)
            for c, s in rec["colmap"].items():
                group_col[gi][int(c)] = tuple(s)
            group_E[gi] = rec["E"]
            _trust_tail = rec.get("score", 0)
            n_tail += 1
        print(f"   并入 moov 尾读组: {n_tail}")

    # 并入 POC 重裁决的错绑修复（POC 判别器重新求解的列映射）
    pfx_path = ROOT / "tools" / "out" / "group_maps_pocfix.json"
    if pfx_path.exists():
        pf = json.loads(pfx_path.read_text(encoding="utf-8"))
        n_fix = 0
        for k, rec in pf.get("solved", {}).items():
            gi = int(k)
            for c, s in rec["colmap"].items():
                group_col[gi][int(c)] = tuple(s)
            if rec.get("E"):
                group_E[gi] = rec["E"]
            n_fix += 1
        print(f"   并入 POC 错绑修复组: {n_fix}")

    # 并入链式锚定结果（跨组边界流连续性求解的中途组）
    chain_path = ROOT / "tools" / "out" / "group_maps_chain.json"
    if chain_path.exists():
        cb = json.loads(chain_path.read_text(encoding="utf-8"))
        n_ch = 0
        for k, rec in cb.get("solved", {}).items():
            gi = int(k)
            for c, s in rec["colmap"].items():
                group_col[gi][int(c)] = tuple(s)
            if rec.get("E"):
                group_E[gi] = rec["E"]
            n_ch += 1
        print(f"   并入链式锚定组: {n_ch}")

    # 并入 score=1 复核结果（跨块 POC / moov-tail COMMENT 强判据确认的组）
    recheck_path = ROOT / "tools" / "out" / "group_maps_recheck.json"
    if recheck_path.exists():
        rc = json.loads(recheck_path.read_text(encoding="utf-8"))
        n_rc = 0
        for k, rec in rc.get("solved", {}).items():
            gi = int(k)
            for c, s in rec["colmap"].items():
                group_col[gi][int(c)] = tuple(s)
            if rec.get("E"):
                group_E[gi] = rec["E"]
            n_rc += 1
        print(f"   并入 score=1 强判据复核组: {n_rc}")

    # 并入 E11376 一致性投票求解的 DNG 组（原绑定重复 slab 导致17个DNG被跳过）
    e76_path = ROOT / "tools" / "out" / "group_maps_e11376.json"
    if e76_path.exists():
        e76 = json.loads(e76_path.read_text(encoding="utf-8"))
        n_e76 = 0
        for k, rec in e76.get("solved", {}).items():
            gi = int(k)
            for c, s in rec["colmap"].items():
                group_col[gi][int(c)] = tuple(s)
            if rec.get("E"):
                group_E[gi] = rec["E"]
            n_e76 += 1
        print(f"   并入 E11376 DNG 投票组: {n_e76}")

    # 并入未绑定组列映射重建（GPU 新组合裁决 + 43 组列序消歧）
    for _rb_fn, _rb_label in [("group_maps_rebuild.json", "新组合重建组"),
                              ("group_maps_rebuild_b.json", "43组列序消歧组"),
                              ("group_maps_stream.json", "流式逐列试探组"),
                              ("group_maps_type4.json", "type4权威映射组")]:
        _rb_path = ROOT / "tools" / "out" / _rb_fn
        if _rb_path.exists():
            _rb = json.loads(_rb_path.read_text(encoding="utf-8"))
            _n = 0
            for k, rec in _rb.get("solved", {}).items():
                gi = int(k)
                for c, s in rec["colmap"].items():
                    group_col[gi][int(c)] = tuple(s)
                if rec.get("E"):
                    group_E[gi] = rec["E"]
                _n += 1
            print(f"   并入{_rb_label}: {_n}")

    full_groups = {gi: m for gi, m in group_col.items() if len(m) == NCOLS}
    # 同 E 多组时按可信度取用：solve_bind 验证组 > 无验证 magic 组。
    # 无任何验证的组降级到队尾且仅在前列组缺席该 E 时兜底。
    _trust = {}
    if sb_path.exists():
        for k, rec in list(sb.get("full", {}).items()) + list(sb.get("solved", {}).items()):
            _trust[int(k)] = 99 if k in sb.get("full", {}) else rec.get("score", 0)
    if tail_path.exists():
        for k, rec in tb.get("solved", {}).items():
            _trust[int(k)] = 90
    if pfx_path.exists():
        for k in pf.get("solved", {}):
            _trust[int(k)] = 85
    if chain_path.exists():
        for k in cb.get("solved", {}):
            _trust[int(k)] = 92
    if recheck_path.exists():
        # recheck 的 au/block_tc 零坏差是强于 score 的判据：
        #   判死组（rejected）信任度清零——即使它 score=7，错列已被实证；
        #   通过组小幅加成但不越过 full(99)。
        for k in rc.get("rejected", {}):
            _trust[int(k)] = 0
        for k in rc.get("solved", {}):
            gi = int(k)
            base = _trust.get(gi, 0)
            _trust[gi] = max(base, 96) if base < 96 else base
    # 列映射重建组：au 零坏差裁决，信任度等同 recheck 强判据
    for _rb_fn, _rb_trust in [("group_maps_rebuild.json", 97),
                             ("group_maps_rebuild_b.json", 96),
                             ("group_maps_stream.json", 94),
                             ("group_maps_type4.json", 99)]:
        _rb_path = ROOT / "tools" / "out" / _rb_fn
        if _rb_path.exists():
            for k in json.loads(_rb_path.read_text(encoding="utf-8")).get("solved", {}):
                base = _trust.get(int(k), 0)
                _trust[int(k)] = max(base, _rb_trust)
    full_groups = dict(sorted(full_groups.items(),
                              key=lambda kv: -_trust.get(kv[0], 0)))
    _n_untrust = sum(1 for gi in full_groups if _trust.get(gi, 0) == 0)
    print(f"完整列映射组 {len(full_groups)}（无验证兜底组 {_n_untrust}）")
    print(f"\n头引用 {xref}  有头组 {len(group_col)}  完整列映射组 {len(full_groups)}  "
          f"无魔数 {no_magic}  头未找到 {no_head}")
    E_of_full = {gi: group_E[gi] for gi in full_groups}
    print(f"完整组 E 分布: {sorted(set(E_of_full.values()))}")

    e2group = {}
    for gi, E in E_of_full.items():
        e2group.setdefault(E, gi)
    print(f"E→组: {len(e2group)} 个 E")

    print(f"\n== Phase 3: 提取（共 {total} 个；会话已有 {len(session.data.get('done', {}))}）==")
    print("== 控制：点击本窗口后 p=暂停/继续  q=保存退出  s=状态 ==\n")

    extracted = skipped = failed = no_magic = 0
    processed = 0

    for fi, e in enumerate(deleted):
        processed += 1
        control.apply(keyboard_cmds(), "文件间隙")
        if control.quit:
            print("[退出] 保存会话…")
            break
        while control.pause and not control.quit:
            control.apply(keyboard_cmds(), "暂停中")
            time.sleep(0.2)
        if control.quit:
            print("[退出] 保存会话…")
            break
        if control.status_req:
            control.status_req = False
            print(f"  [状态] 进度 {processed}/{total}  已提取 {extracted}  "
                  f"无魔数 {no_magic}  无绑定组 {failed}  用时 {time.time() - t0:.0f}s")
        ext = e.name.rsplit(".", 1)[-1].lower() if "." in e.name else ""
        if EXT_MAGIC.get(ext) is None:
            no_magic += 1
            continue
        if session.is_done(e.mft_ref):
            skipped += 1
            continue
        # 文件的 E 集合与可用的完整组
        e_eset = set()
        run_acc = 0
        for r in e.runs:
            if r.lcn < 0:
                run_acc += r.clusters
                continue
            for c in range(r.clusters):
                voff = vol_base + (r.lcn + c) * MB
                e_eset.add((voff // GB) * GVB)
            run_acc += r.clusters
        # 候选组预检排序（头魔数 + 尾 slack-zero）
        e_grids = defaultdict(list)
        lcn0 = e.runs[0].lcn
        rin_h = ((vol_base + lcn0 * MB) % GB) // MB
        # 每个 E 段在文件内的起始 rin（跨组大文件的中途组从 rin=0 开始，
        # 不是文件头的 rin_h）——预检必须按各自的起始 rin 取头块，
        # 否则中途组的头魔数校验必失败 → 整组被跳过（覆盖率暴跌）。
        e_start_rin = {}
        e_eset_order0 = ((vol_base + e.runs[0].lcn * MB) // GB) * GVB  # 文件头所在 E
        _acc = 0
        for r in e.runs:
            if r.lcn < 0:
                _acc += r.clusters
                continue
            for c in range(r.clusters):
                voff = vol_base + (r.lcn + c) * MB
                E_seg = (voff // GB) * GVB
                if E_seg not in e_start_rin:
                    e_start_rin[E_seg] = (voff % GB) // MB
                _acc += 1
        for gi, m in group_col.items():
            if len(m) < 2:
                continue                  # 1 列无判别力
            E = group_E.get(gi)
            if E not in e_eset:
                continue
            col2slab = {int(k): s for k, s in m.items()}
            rin_seg = e_start_rin.get(E, rin_h)   # 该 E 段的起始行
            is_file_head = (E == e_eset_order0)   # 只有文件真正的头组才需头魔数校验
            col_here = data_cols(rin_seg)[0]
            hs = col2slab.get(col_here)
            if hs is None:
                # 该段起始行所在列未绑定，尝试该簇已绑的任一列做结构预检
                hs = next(iter(col2slab.values()), None)
            if hs is None:
                continue                  # 头列未绑定
            ch = chunk_of(hs, rin_seg)
            if len(ch) < CHUNK:
                continue
            if is_file_head and not head_ok(ext, ch[:16]):
                continue                  # 仅文件头组校验头魔数；中途组无文件头
            tail = tail_slack_check(e, col2slab, chunk_of, vol_base)
            score = 2 + (1 if tail == "pass" else (-1 if tail == "fail" else 0))
            e_grids[E].append((score, gi, col2slab, tail))
        gmap = {}
        for E, cands in e_grids.items():
            cands.sort(key=lambda t: -t[0])
            gmap[E] = cands[0]
        if not gmap:
            failed += 1
            continue
        # 流式提取
        rel = e.path.replace("\\", "_").replace(":", "")
        dest = DEST / f"{e.mft_ref}_{rel}"[:170]
        dest.parent.mkdir(parents=True, exist_ok=True)
        written = 0
        last_flush = 0
        run_acc = 0
        aborted = False
        head_bad = False
        try:
            with open(dest, "wb") as fh:
                fh.truncate(e.size)
                for r in e.runs:
                    if r.lcn < 0:
                        run_acc += r.clusters
                        continue
                    for c in range(r.clusters):
                        i = run_acc + c
                        voff = vol_base + (r.lcn + c) * MB
                        g = (voff // GB) * GVB
                        gi = gmap.get(g)
                        if gi is None:
                            run_acc += r.clusters - c
                            aborted = True
                            break
                        col2slab = gmap[g][2]
                        rin = (voff % GB) // MB
                        for jc in range(4):
                            control.apply(keyboard_cmds(), f"提取 {e.name[:30]}")
                            while control.pause and not control.quit:
                                control.apply(keyboard_cmds(), "暂停中")
                                time.sleep(0.2)
                            if control.quit:
                                aborted = True
                                break
                            foff = i * MB + jc * CHUNK
                            if foff >= e.size:
                                break
                            col = data_cols(rin)[jc]
                            nn = min(CHUNK, e.size - foff)
                            k = col2slab.get(col)
                            if k is None:
                                acc = None
                                npresent = 0
                                for ci in range(NCOLS):
                                    kk = col2slab.get(ci)
                                    if kk is None:
                                        continue
                                    ch = chunk_of(kk, rin)
                                    if len(ch) < CHUNK:
                                        acc = None
                                        break
                                    a = np.frombuffer(ch, dtype=np.uint64)
                                    acc = a if acc is None else acc ^ a
                                    npresent += 1
                                if acc is None or npresent < 4:
                                    continue
                                data = acc.tobytes()[:nn]
                            else:
                                data = chunk_of(k, rin)[:nn]
                                if len(data) < nn:
                                    continue
                                if foff == 0 and not HEAD_OK.get(ext, lambda d: True)(data[:16]):
                                    head_bad = True
                                    aborted = True
                                    break
                            fh.seek(foff)
                            fh.write(data)
                            written += nn
                            if written - last_flush >= FLUSH_EVERY:
                                try:
                                    kernel32.FlushFileBuffers(
                                        msvcrt.get_osfhandle(fh.fileno()))
                                except Exception:
                                    pass
                                last_flush = written
                            if control.quit:
                                aborted = True
                                break
                        if aborted:
                            break
                    if aborted:
                        break
                    run_acc += r.clusters
        except OSError as ex:
            print(f"  !! 写失败 {e.name[:30]}: {ex}")
        cov = 100 * written / max(1, e.size)
        if head_bad:
            failed += 1
            dest.unlink(missing_ok=True)
            print(f"  [{processed}/{total}] ✗ {e.name[:40]} 头魔数不匹配（绑定错误）")
        elif written > 0:
            extracted += 1
            session.mark_done(e.mft_ref, dict(name=e.name, size=e.size,
                                              cov=round(cov, 2),
                                              groups=sorted(gmap.values()),
                                              file=str(dest)))
            print(f"  [{processed}/{total}] ✓ {e.name[:40]} 覆盖 {cov:.1f}%  "
                  f"({time.time() - t0:.0f}s)")
        else:
            failed += 1

    session.save()
    print(f"\n== 结束: 提取 {extracted}  跳过(会话) {skipped}  无魔数 {no_magic}  "
          f"失败 {failed}  用时 {time.time() - t0:.0f}s ==")
    print(f"[会话] {SESSION}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException:
        import traceback
        tb = traceback.format_exc()
        print(tb, file=sys.stderr)
        (ROOT / "tools" / "out" / "extract_session_crash.txt").write_text(
            tb, encoding="utf-8")
        sys.exit(2)
