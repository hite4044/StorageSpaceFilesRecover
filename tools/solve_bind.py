# -*- coding: utf-8 -*-
"""组绑定求解器：排列枚举 + 内容结构验证。

背景：头交叉引用（magic 锚点）因魔数索引歧义 + parity 检测数学不可行
（XOR-0 下 5 块全部满足校验式），只锚定 1-4 列；未满 5 列的组无法提取。
140 有头组中 107 个仅 1 列。

方法：
  Phase A  本地锚点构建：
           - magic 锚点（同 extract_session Phase 1，有歧义）
           - harvest 对齐段零误报锚：off%256KB==0 的段起点 = 文件头块
             (slab, rin)，与删除文件 rin_h 匹配 → 列锚 + E 锁定
  Phase B  E 冲突组多数派重锚；4 列组自动补全（组内剩余 slab = 第 5 列）
  Phase C  排列枚举 + 读盘内容结构验证（--read 模式，需管理员）：
           候选排列拼装文件前 K 簇字节流 → mp4 box 链 / jpg 段遍历 /
           DNG IFD / mkv EBML / par2 CRC 校验 → 通过的排列 = 组映射
输出：tools/out/group_maps_solved.json（含锚点来源与得分，供提取器并入）
"""
import hashlib
import json
import sys
import time
from collections import Counter, defaultdict
from itertools import permutations
from pathlib import Path

import numpy as np

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tools" / "out"
CHUNK, MB, GB = 1 << 18, 1 << 20, 1 << 30
NROWS, NCOLS, GVB = 1024, 5, 4
VOL_BASE = 0x2B77FF00000
SLAB = 1 << 28
PSTART = 0x8100000
KCLUST = 16                     # 验证时拼装的前 K 簇（16MB，moov/尾结构可能进入窗口）
EXT_MAGIC = {"jpg": 0x1, "mkv": 0x2, "dng": 0x4, "tiff_le": 0x4,
             "par2": 0x10, "zip": 0x8, "mp4": 0x20}


def data_cols(rin):
    pcol = (NCOLS - 1 - rin) % NCOLS
    return [(pcol + i) % NCOLS for i in range(1, NCOLS)]


# ---------------------------------------------------------------- 载入
def load_all():
    slab_mag, slab_fps = {}, {}
    for f in sorted((OUT / "content_index").glob("disk_*.npz")):
        d = np.load(f)
        disk_id = int(f.stem.split("_")[1])
        mag_all, fps_all = d["mag"], d["fps"]
        for si, ph in enumerate(d["slabs"]):
            slab_mag[(disk_id, int(ph))] = mag_all[si].copy()
            slab_fps[(disk_id, int(ph))] = fps_all[si].copy()
    gj = json.loads((OUT / "xor0_groups.json").read_text(encoding="utf-8"))
    scan = json.loads((OUT / "r_scan.json").read_text(encoding="utf-8"))
    har = json.loads((OUT / "harvest.json").read_text(encoding="utf-8"))["results"]
    return slab_mag, slab_fps, gj["groups"], scan["entries"], har


def deleted_entries(entries):
    out = []
    for e in entries:
        if not (e.get("deleted") and not e.get("is_dir") and e.get("size") and e.get("lcn_runs")):
            continue
        if any(r[0] < 0 for r in e["lcn_runs"]):
            continue
        out.append(e)
    return out


# ---------------------------------------------------------------- Phase A
def build_anchors(slab_mag, groups, deleted):
    slab2groups = defaultdict(list)
    for gi, g in enumerate(groups):
        for s in g["slabs"]:
            slab2groups[(s["disk"], s["phys"])].append(gi)

    from magic_compat import normalize_flag          # 混版索引位定义兼容
    magic_index = defaultdict(list)
    for s, mag in slab_mag.items():
        dk = s[0]
        for rin in np.nonzero(mag)[0]:
            fl = normalize_flag(int(mag[rin]), dk)
            if fl:
                magic_index[(int(rin), fl)].append(s)

    # magic 锚点
    group_col, group_E, group_files = defaultdict(dict), {}, defaultdict(list)
    for e in deleted:
        ext = e["name"].rsplit(".", 1)[-1].lower()
        flag = EXT_MAGIC.get(ext)
        if flag is None:
            continue
        lcn0 = e["lcn_runs"][0][0]
        voff = VOL_BASE + lcn0 * MB
        E_h, rin_h = (voff // GB) * GVB, (voff % GB) // MB
        col_h = data_cols(rin_h)[0]
        for s in magic_index.get((rin_h, flag), []):
            for gi in slab2groups.get(s, []):
                group_col[gi].setdefault(col_h, s)
                group_E.setdefault(gi, E_h)
                group_files[gi].append(e)
    n_magic = len(group_col)

    # harvest 对齐段零误报锚
    rin_map = defaultdict(list)
    for e in deleted:
        lcn0 = e["lcn_runs"][0][0]
        voff = VOL_BASE + lcn0 * MB
        rin_h = (voff % GB) // MB
        rin_map[rin_h].append(e)

    n_harv = 0
    for m in har_all:
        if m["off"] % CHUNK or m["size"] < CHUNK:
            continue
        rin = (m["off"] % SLAB) // CHUNK
        s = (m["disk"], m["phys"])
        for e in rin_map.get(rin, []):
            if e["size"] < m["size"]:
                continue
            ext = e["name"].rsplit(".", 1)[-1].lower()
            if ext not in ("jpg", "dng", "tiff_le"):
                continue            # 对齐 FFD8 起点只可能是 jpg/dng 头
            col_h = data_cols(rin)[0]
            for gi in slab2groups.get(s, []):
                prev = group_col[gi].get(col_h)
                group_col[gi][col_h] = s          # 零误报锚覆盖 magic 锚
                if gi not in group_E or not any(
                        isinstance(k, int) and k == col_h and prev is None
                        for k in group_col[gi]):
                    pass
                group_E.setdefault(gi, (VOL_BASE + e["lcn_runs"][0][0] * MB) // GB * GVB)
                if e not in group_files[gi]:
                    group_files[gi].append(e)
                n_harv += 1
    print(f"[A] magic 锚定组 {n_magic}  harvest 对齐锚应用 {n_harv} 次")
    return group_col, group_E, group_files, slab2groups


har_all = None


# ---------------------------------------------------------------- Phase B
def phase_b(group_col, group_E, group_files):
    # E 冲突多数派重锚
    conflicts = {}
    for gi in group_col:
        Es = Counter()
        for e in group_files[gi]:
            lcn0 = e["lcn_runs"][0][0]
            Es[(VOL_BASE + lcn0 * MB) // GB * GVB] += 1
        if len(Es) > 1:
            conflicts[gi] = Es
            group_E[gi] = Es.most_common(1)[0][0]
    print(f"[B] E 冲突组 {len(conflicts)} → 多数派重锚")

    # 4 列组自动补全：组内 5 互异 slab，剩余一个 = 第 5 列
    completed = 0
    for gi, m in list(group_col.items()):
        intcols = {k for k in m if isinstance(k, int)}
        if len(intcols) == NCOLS - 1:
            gslabs = [(s["disk"], s["phys"]) for s in groups_all[gi]["slabs"]]
            used = {tuple(v) for v in m.values() if isinstance(v, (list, tuple))}
            rest = [x for x in gslabs if tuple(x) not in used]
            if len(rest) == 1:
                miss = (set(range(NCOLS)) - intcols).pop()
                m[miss] = list(rest[0])
                completed += 1
    print(f"[B] 4 列组自动补全 {completed} 个")
    return conflicts


groups_all = None


def full_map(gi, group_col):
    m = group_col[gi]
    return all(isinstance(k, int) for k in m) and len(m) == NCOLS


# ---------------------------------------------------------------- Phase C（读盘）
class RowReader:
    """组内 5 slab 行块读取（带缓存）。"""

    def __init__(self, pool):
        from ssrecover.rawdisk import RawDevice
        self.RawDevice = RawDevice
        self.path_map = {d.disk_id: d.device_path for d in pool.disks}
        self.pstart_map = {d.disk_id: d.partition_start for d in pool.disks}
        self.dev = {}
        self.cache = {}

    def _dev(self, disk):
        if disk not in self.dev:
            self.dev[disk] = self.RawDevice(self.path_map[disk])
        return self.dev[disk]

    def chunk(self, slab, rin):
        key = (slab, rin)
        if key in self.cache:
            return self.cache[key]
        dk, ph = slab
        off = self.pstart_map[dk] + (ph + 2) * SLAB + rin * CHUNK
        try:
            buf = self._dev(dk).read(off, CHUNK)
            if len(buf) < CHUNK:
                buf = buf + b"\x00" * (CHUNK - len(buf))
            self.n_ok = getattr(self, "n_ok", 0) + 1
        except OSError as ex:
            self.n_err = getattr(self, "n_err", 0) + 1
            if self.n_err <= 5:
                print(f"    !! 读失败 盘{dk}/p{ph} 行{rin} off={off:#x}: {ex}")
            buf = b"\x00" * CHUNK
        if len(self.cache) > 8192:
            self.cache.clear()
        self.cache[key] = buf
        return buf


# ---------------------------------------------------------------- 验证器
# 关键原则：只认可"跨块证据"。头块（锚定列）内容对任何排列都相同，
# 结构若在头块内闭合（ftyp/SOS/IFD0 全在块首 256KB 内）则对排列无判别力
# ——score=1 的假阳性（8 组共享同一 E）即源于此。验证必须延伸到
# 非锚定块（pos > CHUNK）才计分。


def verify_mp4(buf):
    """box 链遍历，要求链延伸过锚定头块。返回 1=跨块结构自洽。"""
    pos, n = 0, len(buf)
    crossed = False
    for _ in range(64):
        if pos + 8 > n:
            return 1 if crossed else 0
        size = int.from_bytes(buf[pos:pos + 4], "big")
        typ = buf[pos + 4:pos + 8]
        if size == 1:
            if pos + 16 > n:
                return 0
            size = int.from_bytes(buf[pos + 8:pos + 16], "big")
            hdr = 16
        else:
            hdr = 8
        if size == 0:
            return 1 if crossed else 0
        if size < hdr or pos + size > n:
            return 0
        if not typ.isascii() or not typ.isalnum():
            return 0
        pos += size
        if pos > CHUNK:
            crossed = True
    return 1 if crossed else 0


def verify_jpg(buf):
    pos = 2
    n = len(buf)
    if buf[0:3] != b"\xff\xd8\xff":
        return 0
    crossed = False
    for _ in range(256):
        if pos + 4 > n:
            return 1 if crossed else 0
        if buf[pos] != 0xFF:
            return 0
        mk = buf[pos + 1]
        if mk in (0xD8, 0x01) or 0xD0 <= mk <= 0xD7:
            pos += 2
            continue
        if mk == 0xD9:
            return 1 if crossed else 0
        seglen = int.from_bytes(buf[pos + 2:pos + 4], "big")
        if seglen < 2 or pos + 2 + seglen > n:
            return 0
        if mk == 0xDA:
            # SOS：熵数据无结构，只有段头已跨块才算跨块证据
            return 1 if crossed else 0
        pos += 2 + seglen
        if pos > CHUNK:
            crossed = True
    return 1 if crossed else 0


def verify_dng(buf):
    if buf[:4] != b"II*\x00":
        return 0
    ifd = int.from_bytes(buf[4:8], "little")
    n = len(buf)
    crossed = False
    for _ in range(8):
        if ifd + 2 > n:
            return 0
        cnt = int.from_bytes(buf[ifd:ifd + 2], "little")
        if not (1 <= cnt <= 512) or ifd + 2 + cnt * 12 + 4 > n:
            return 0
        if ifd > CHUNK:
            crossed = True
        nxt = int.from_bytes(buf[ifd + 2 + cnt * 12:ifd + 6 + cnt * 12], "little")
        if nxt == 0:
            return 1 if crossed else 0
        if nxt >= n:
            return 0
        ifd = nxt
    return 1 if crossed else 0


def verify_mkv(buf):
    """Cluster 头密度：正确排列下 Cluster 周期性出现且跨块；垃圾无此模式。"""
    if buf[:4] != b"\x1a\x45\xdf\xa3":
        return 0
    n = len(buf)
    if buf.find(b"\x1f\x43\xb6\x75") < 0:
        return 0
    hits = buf.count(b"\x1f\x43\xb6\x75", 0, n)
    beyond = buf.count(b"\x1f\x43\xb6\x75", CHUNK, n)
    return 1 if hits >= 3 and beyond >= 1 else 0


def _vint(buf, pos):
    b0 = buf[pos]
    if b0 == 0:
        return None
    length, mask = 1, 0x80
    while length <= 8 and not (b0 & mask):
        mask >>= 1
        length += 1
    if pos + length > len(buf):
        return None
    v = b0 & (0xFF >> length)
    for k in range(1, length):
        v = (v << 8) | buf[pos + k]
    return v, length


def verify_mkv(buf):
    if buf[:4] != b"\x1a\x45\xdf\xa3":
        return 0
    pos, n = 0, len(buf)
    depth = 0
    for _ in range(32):
        r = _vint(buf, pos)
        if r is None:
            return 0
        _, ilen = r
        r2 = _vint(buf, pos + ilen)
        if r2 is None:
            return 0
        size, slen = r2
        pos += ilen + slen
        if size == 0 or pos + size > n:
            return 1 if depth >= 1 else 0
        pos += size
        depth += 1
    return 1


def crc32(data):
    import zlib
    return zlib.crc32(data) & 0xFFFFFFFF


def verify_par2(buf):
    pos = 0
    n = len(buf)
    ok = 0
    while pos + 24 <= n:
        if buf[pos:pos + 8] != b"PAR2\x00PKT":
            return 1 if ok else 0
        plen = int.from_bytes(buf[pos + 8:pos + 16], "big")
        if plen < 24 or pos + plen > n:
            return 0
        crc = int.from_bytes(buf[pos + 20:pos + 24], "big")
        if crc32(buf[pos + 24:pos + plen]) != crc:
            return 0
        ok += 1
        pos += plen
    return 1


# mp4 的验证器升级为 NAL 链 + POC 连贯性（POC 判别器可破"同文件移位流"
# —— solve_bind 旧验证器的 slack/跨块证据对移位流盲，B 指标暴露的
# B✗ 组集中于此）。h264 的 POC 在 slice header frame_num，v1 先管 h265。
def verify_mp4_poc(buf):
    try:
        from stream_bind import find_mdat_start, probe_length_size, hevc_poc_score
    except ImportError:
        import sys as _sys
        _sys.path.insert(0, str(ROOT))
        from stream_bind import find_mdat_start, probe_length_size, hevc_poc_score
    m = find_mdat_start(buf)
    if m is None:
        return 0
    pr = probe_length_size(buf, m[0], len(buf))
    if pr is None or pr[2] != "h265":
        return verify_mp4(buf)            # 非 h265 回退 box walk
    ls, moff = pr[1], pr[4]
    steps, frames, pscore, _ = hevc_poc_score(buf[m[0] + moff:], ls)
    if frames >= 20 and pscore >= 0.8:
        return 1                          # POC 连贯 = 排列正确
    return 0


def verify_mkv_poc(buf):
    """mkv 编码层 POC 判别：SimpleBlock 帧数据 → NAL → slice header POC。
    真流 16MB 采样 400+ 帧 POC 连贯；错位流假链撞 Timecode/POC 即断。"""
    try:
        from stream_bind import mkv_poc_score
    except ImportError:
        import sys as _sys
        _sys.path.insert(0, str(ROOT))
        from stream_bind import mkv_poc_score
    bs, frames, pscore, _, _ = mkv_poc_score(buf)
    if frames >= 20 and pscore >= 0.8:
        return 1
    return 0


VERIFY = {"mp4": verify_mp4_poc, "jpg": verify_jpg, "dng": verify_dng,
          "mkv": verify_mkv_poc, "par2": verify_par2}


def tail_ok(reader, colmap, e):
    """文件尾 slack 验证：NTFS 不写簇尾，尾块 slack 区必须全零，且尾块
    数据区非零（全零块也满足 slack=0，须排除）。无 slack 信息返回 0。
    对所有扩展名成立，是 jpg 等无跨块结构文件的排列证据来源。"""
    size = e["size"]
    tail_in_row = size % MB
    if tail_in_row == 0:
        return 0                        # 文件尾恰在簇边界，无 slack
    acc, tail_lcn = 0, None
    for r in e["lcn_runs"]:
        if r[0] < 0:
            acc += r[1]
            continue
        if acc + r[1] > size // MB:
            tail_lcn = r[0] + (size // MB - acc)
            break
        acc += r[1]
    if tail_lcn is None:
        return 0
    voff = VOL_BASE + tail_lcn * MB
    rin = (voff % GB) // MB
    j_last = tail_in_row // CHUNK
    slack_off = tail_in_row % CHUNK
    if slack_off == 0:
        return 0                        # 尾恰在块边界，无 slack
    s = colmap.get(data_cols(rin)[j_last])
    if s is None:
        return 0
    ch = reader.chunk(tuple(s), rin)
    if len(ch) < CHUNK:
        return 0
    if not any(ch[:slack_off:64]):
        return 0                        # 尾块数据区全零 → 不是文件数据
    return 1 if not any(ch[slack_off:]) else 0


def assemble(reader, colmap, e, kclust=KCLUST):
    """按列映射拼装文件前 kclust 簇字节流。colmap: 列 → slab。"""
    parts = []
    run_acc = 0
    for r in e["lcn_runs"]:
        for c in range(r[1]):
            if len(parts) >= kclust:
                return b"".join(parts)
            voff = VOL_BASE + (r[0] + c) * MB
            rin = (voff % GB) // MB
            dcols = data_cols(rin)
            for jc in range(NCOLS - 1):
                if len(parts) >= kclust:
                    return b"".join(parts)
                s = colmap.get(dcols[jc])
                if s is None:
                    return None
                parts.append(reader.chunk(tuple(s), rin))
            run_acc += 1
    return b"".join(parts)


def phase_c(group_col, group_E, group_files, slab2groups, groups):
    sys.path.insert(0, str(ROOT))
    from ssrecover.engine import RecoveryEngine
    engine = RecoveryEngine(error_sink=lambda rec: None)
    pool = engine.scan_local_pool()
    reader = RowReader(pool)

    solved, failed = {}, 0
    t0 = time.time()
    todo = [gi for gi in group_col if not full_map(gi, group_col)]
    print(f"[C] 待求解组 {len(todo)}（读盘验证）")
    for idx, gi in enumerate(todo):
        if idx % 10 == 0:
            print(f"  [C {idx}/{len(todo)}] 已解 {len(solved)}  用时 {time.time()-t0:.0f}s",
                  flush=True)
        m = group_col[gi]
        gslabs = [tuple(s) for s in
                  [(s["disk"], s["phys"]) for s in groups[gi]["slabs"]]]
        anchored = {c: tuple(v) for c, v in m.items() if isinstance(v, (list, tuple))}
        freecols = [c for c in range(NCOLS) if c not in anchored]
        usedslabs = set(anchored.values())
        rest = [x for x in gslabs if x not in usedslabs]
        if len(rest) != len(freecols):
            failed += 1
            continue
        best, best_score = None, -1
        for perm in permutations(rest):
            cand = dict(anchored)
            for c, s in zip(freecols, perm):
                cand[c] = s
            score = 0
            for e in group_files[gi]:
                ext = e["name"].rsplit(".", 1)[-1].lower()
                vf = VERIFY.get(ext)
                if vf is None:
                    continue
                lcn0 = e["lcn_runs"][0][0]
                E_h = (VOL_BASE + lcn0 * MB) // GB * GVB
                if E_h != group_E[gi]:
                    continue
                buf = assemble(reader, cand, e)
                if buf:
                    score += vf(buf)
                score += tail_ok(reader, cand, e)
            if score > best_score:
                best, best_score = cand, score
        if best_score > 0:
            solved[gi] = dict(colmap={str(c): list(s) for c, s in best.items()},
                              score=best_score, E=group_E[gi])
        else:
            failed += 1
    print(f"[C] 求解 {len(solved)}  失败 {failed}  用时 {time.time()-t0:.0f}s")
    return solved


def main():
    global har_all, groups_all
    read_mode = "--read" in sys.argv
    log_f = open(OUT / "solve_bind.log", "w", encoding="utf-8", buffering=1)

    class _Tee:
        def __init__(self, a, b):
            self.a, self.b = a, b

        def write(self, s):
            self.a.write(s)
            self.b.write(s)

        def flush(self):
            self.a.flush()
            self.b.flush()

    sys.stdout = _Tee(sys.stdout, log_f)
    sys.stderr = _Tee(sys.stderr, log_f)
    slab_mag, slab_fps, groups_all, entries, har_all = load_all()
    deleted = deleted_entries(entries)
    print(f"索引 slab {len(slab_mag)}  组 {len(groups_all)}  删除文件 {len(deleted)}  "
          f"harvest {len(har_all)}")

    group_col, group_E, group_files, slab2groups = build_anchors(
        slab_mag, groups_all, deleted)
    phase_b(group_col, group_E, group_files)

    full = [gi for gi in group_col if full_map(gi, group_col)]
    print(f"[B] 完整组 {len(full)}  E: {sorted({group_E[g] for g in full})}")

    solved = {}
    if read_mode:
        solved = phase_c(group_col, group_E, group_files, slab2groups, groups_all)

    out = dict(
        full={str(gi): dict(colmap={str(c): list(s) for c, s in group_col[gi].items()},
                            E=group_E[gi]) for gi in full},
        solved=solved,
        partial={str(gi): dict(cols=sorted(c for c in group_col[gi] if isinstance(c, int)),
                               E=group_E[gi]) for gi in group_col
                 if not full_map(gi, group_col) and gi not in solved})
    (OUT / "group_maps_solved.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("[+] tools/out/group_maps_solved.json")

    # 覆盖统计
    Eset = {v["E"] for v in out["full"].values()} | {v["E"] for v in solved.values()}
    covered = 0
    for e in deleted:
        es = set()
        acc = 0
        for r in e["lcn_runs"]:
            for c in range(r[1]):
                es.add((VOL_BASE + (r[0] + c) * MB) // GB * GVB)
        if es & Eset:
            covered += 1
    print(f"覆盖文件: {covered}/{len(deleted)}")


if __name__ == "__main__":
    main()
