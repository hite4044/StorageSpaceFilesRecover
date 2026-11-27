"""Dump SDBB 槽位全量信息：每槽 rec_no/entry_no + 已分配 type4 记录解析。

验证 M4b-2a 前置事实：
  1. type4 记录按 rec_no 排序后 E 是否单调（分配时序 = E 顺序）
  2. D=143（当前空间）与历史空间的 rec_no 范围是否分离
  3. 相邻已分配组之间的空槽数 ≈ (ΔE/4 - 1) × 5（每组 5 条记录、E 步长 4）
  4. E 是否全部为 4 的倍数（map_voff 的 base = 4g 模型）
  5. 空槽总数/5 vs E 补集（已分配 E 之外）组数是否一致

需要管理员权限。输出 tools/out/slots_dump.json。
"""
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ssrecover.spaceport import (META_WINDOW, SPACEDB_SIG, SDBC_SIG,
                                 be_uint, parse_gpt, parse_type4)
from ssrecover.rawdisk import RawDevice, is_admin
from ssrecover.engine import RecoveryEngine

OUT = ROOT / "tools" / "out" / "slots_dump.json"


def dump_disk(dev_path):
    """读取一塊盘的 store 槽位。返回 (pstart, n_slots, [(rec_no, entry_no, payload)]) 或 None。"""
    with RawDevice(dev_path) as dev:
        pstart = None
        for e in parse_gpt(dev):
            try:
                if dev.read(e.offset, 8) == SPACEDB_SIG:
                    pstart = e.offset
                    break
            except OSError:
                continue
        if pstart is None:
            return None
        w = dev.read(pstart, META_WINDOW)
        if w[0x1000:0x1008] != SDBC_SIG:
            return None
        n = be_uint(w[0x1028:0x102C])
        slots = []
        for i in range(n):
            off = 0x1200 + i * 0x40
            slot = w[off:off + 0x40]
            if slot[0:4] != b"SDBB":
                break
            rec_no = be_uint(slot[4:8])
            entry_no = be_uint(slot[8:12])
            payload = slot[16:0x40] if entry_no else b""
            slots.append((rec_no, entry_no, payload))
        return pstart, n, slots


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not is_admin():
        print("!! 需要管理员权限")
        return 1
    t0 = time.time()
    engine = RecoveryEngine(error_sink=lambda rec: None)
    print("== 扫描池 ==")
    pool = engine.scan_local_pool()

    best = None
    for d in pool.disks:
        if not d.device_path:
            continue
        try:
            r = dump_disk(d.device_path)
        except OSError as e:
            print(f"  盘{d.disk_id} {d.device_path}: {e}")
            continue
        if r is None:
            print(f"  盘{d.disk_id} {d.device_path}: 无 store")
            continue
        pstart, n, slots = r
        nonempty = sum(1 for _, en, _ in slots if en)
        print(f"  盘{d.disk_id} {d.device_path}: 槽 {n}, 非空 {nonempty}, 空 {n - nonempty} ({time.time() - t0:.0f}s)")
        if best is None or nonempty > best[1][1]:
            best = (d.disk_id, (pstart, n, slots))
    if best is None:
        print("!! 没有找到 store 副本")
        return 1

    disk_id, (pstart, n, slots) = best
    print(f"== 采用盘{disk_id} 的 store（槽 {n}）==")

    # 组装记录（entry_no 分桶、rec_no 排序拼接）
    buckets = defaultdict(list)
    empty_rec = []
    for rec_no, entry_no, payload in slots:
        if entry_no == 0:
            empty_rec.append(rec_no)
        else:
            buckets[entry_no].append((rec_no, payload))
    t4 = []
    other = Counter()
    for entry_no, frags in buckets.items():
        frags.sort(key=lambda x: x[0])
        payload = b"".join(f for _, f in frags)
        d = parse_type4(payload)
        if d:
            t4.append([frags[0][0], d["D"], d["E"], d["seq"], d["disk"], d["phys"]])
        else:
            other[payload[0] if payload else -1] += 1
    t4.sort(key=lambda x: x[0])
    print(f"type4 记录 {len(t4)}, 其他类型 {dict(other)}, 空槽 {len(empty_rec)}")

    # 分析
    ds = Counter(x[1] for x in t4)
    print(f"D 分布: {dict(ds.most_common())}")
    dom_d = ds.most_common(1)[0][0]
    recs = [x for x in t4 if x[1] == dom_d]
    print(f"主 D={dom_d}: 记录 {len(recs)}, rec_no 范围 {recs[0][0]}..{recs[-1][0]}")

    # E 单调性
    Es = [x[2] for x in recs]
    mono = all(a <= b for a, b in zip(Es, Es[1:]))
    print(f"E 随 rec_no 单调: {mono}")

    # E 是否 4 的倍数
    bad4 = [e for e in set(Es) if e % 4]
    print(f"非 4 倍数的 E: {len(bad4)} {bad4[:5]}")

    # 组结构：相同 E 的记录 → 组；组间空槽 vs ΔE
    groups = defaultdict(list)
    for x in recs:
        groups[x[2]].append(x)
    gstarts = sorted(groups)
    print(f"已分配组 {len(gstarts)} (E {gstarts[0]}..{gstarts[-1]}), 每组记录数分布: "
          f"{dict(Counter(len(groups[e]) for e in gstarts))}")

    empty_set = set(empty_rec)
    ok_span = bad_span = 0
    bad_examples = []
    for e1, e2 in zip(gstarts, gstarts[1:]):
        span_lo = max(x[0] for x in groups[e1])   # 上一组最后记录的 rec_no
        span_hi = min(x[0] for x in groups[e2])   # 下一组最先记录的 rec_no
        n_empty = sum(1 for r in empty_rec if span_lo < r < span_hi)
        expect = (e2 - e1) // 4 - 1               # 中间的组数
        # 每组≈5 记录，但多片段记录会多占槽 → 只做宽校验
        if abs(n_empty - expect * 5) <= expect * 5 * 0.5 + 10:
            ok_span += 1
        else:
            bad_span += 1
            if len(bad_examples) < 5:
                bad_examples.append((e1, e2, n_empty, expect * 5))
    print(f"组间空槽校验: 一致 {ok_span}, 偏差大 {bad_span}")
    for b in bad_examples:
        print(f"  E {b[0]}→{b[1]}: 空槽 {b[2]}, 期望≈{b[3]}")

    # E 补集（当前空间范围内未分配的 E）
    e_lo, e_hi = gstarts[0], gstarts[-1]
    all_e = set(range(e_lo, e_hi + 1, 4))
    freed_e = sorted(all_e - set(gstarts))
    print(f"E 范围 {e_lo}..{e_hi} step4: 共 {len(all_e)}, 已分配 {len(gstarts)}, "
          f"未分配( Freed候选E) {len(freed_e)}")

    # 空 rec_no 是否都在主 D 的 rec_no 范围内
    lo_r, hi_r = recs[0][0], recs[-1][0]
    inside = sum(1 for r in empty_rec if lo_r <= r <= hi_r)
    print(f"空槽在主D rec_no 范围内: {inside}/{len(empty_rec)}")

    # 其他 D 的 rec_no 范围
    for d in ds:
        rs = [x[0] for x in t4 if x[1] == d]
        print(f"  D={d}: {len(rs)} 记录, rec_no {min(rs)}..{max(rs)}")

    OUT.write_text(json.dumps({
        "disk_id": disk_id, "pstart": pstart, "n_slots": n,
        "dominant_D": dom_d,
        "empty_rec_nos": empty_rec,
        "t4": t4,
    }, ensure_ascii=False), encoding="utf-8")
    print(f"[+] {OUT} ({time.time() - t0:.0f}s)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BaseException:
        import traceback
        print(traceback.format_exc(), file=sys.stderr)
        sys.exit(2)
