"""内容索引扫描 v3（最终版）：断点续扫 + 64MB 窗口流式读 + SMART 增量门限。

保护（用户规则：任一 C5/C6 类计数 ≥16 即停该盘并落盘，提取全局暂停）：
  - 每 60s 轮询 Get-StorageReliabilityCounter：
    ReadErrorsUncorrected 作业期增量 ≥16 → 停该盘 + 全局 HALT
    ReadErrorsCorrected  作业期增量 ≥16 → 同上
  - 外部 stop_events.json（看门狗写入）中的盘跳过
- 合并连续 freed slab 为顺序段，64MB 窗口流式读取（不持有大缓冲）
- 单窗口读失败：重试 2 次 → 降级 8MB → 失败区域标记跳过
- 每 ~5 分钟 / 每盘完成 / 停止事件时落盘检查点（可断点续扫）
- 全程只读。需要管理员。
"""
import hashlib
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CHUNK = 1 << 18
MB = 1 << 20
GB = 1 << 30
NROWS = 1024
GVB = 4
SUB = 64 * MB
OUT = ROOT / "tools" / "out" / "content_index"
CACHE = ROOT / "tools" / "out" / "xor0_cache.npz"
STOP_EVENTS = ROOT / "tools" / "out" / "stop_events.json"
HALT = ROOT / "tools" / "out" / "HALT"
DISK_BY_PD = {2: 1, 6: 2, 7: 127, 4: 191, 9: 192, 5: 193, 3: 194, 8: 195}
THRESH = 16

_log_lock = threading.Lock()
halted = threading.Event()
read_registry = {}       # disk_id → (dev, t0) 当前在途读取
reg_lock = threading.Lock()
READ_TIMEOUT = 30


def cancel_watchdog():
    """每 2s 巡检在途读取，超过 30s 未完成的盘 → CancelIoEx 中止。"""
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
disk_stop = {}       # disk_id → Event（内部触发）
result_lock = threading.Lock()


def log(m):
    with _log_lock:
        print(m, flush=True)


def external_stopped():
    """外部事件文件中的盘（仅读文件，不含内部未触发 Event）。"""
    if not STOP_EVENTS.exists():
        return set()
    try:
        ev = json.loads(STOP_EVENTS.read_text(encoding="utf-8"))
        return {int(e["disk_id"]) for e in ev}
    except Exception:
        return set()


def append_event(rec):
    ev = []
    if STOP_EVENTS.exists():
        try:
            ev = json.loads(STOP_EVENTS.read_text(encoding="utf-8"))
        except Exception:
            ev = []
    ev.append(rec)
    STOP_EVENTS.write_text(json.dumps(ev, ensure_ascii=False, indent=1),
                           encoding="utf-8")
    halted.set()


def trigger_stop(disk_id, reason, detail):
    disk_stop[disk_id].set()
    halted.set()
    append_event(dict(time=time.strftime("%Y-%m-%d %H:%M:%S"), disk_id=disk_id,
                      reason=reason, detail=detail))
    log(f"!! 停止事件: 盘{disk_id} {reason} {detail}")


def smart_poller(scanned_disks):
    base = {}
    log(f"[SMART] 监控线程启动，保护盘 {sorted(scanned_disks)}")
    while not halted.is_set():
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", str(ROOT / "tools" / "poll_rc.ps1")],
                capture_output=True, text=True, timeout=120)
            rows = json.loads(r.stdout.strip() or "[]")
            if isinstance(rows, dict):
                rows = [rows]
            for row in rows:
                pd = int(row["pd"])
                dk = DISK_BY_PD.get(pd)
                if dk is None or dk not in scanned_disks:
                    continue
                unc, cor = int(row["unc"]), int(row["cor"])
                with _log_lock:
                    if dk not in base:
                        base[dk] = dict(unc=unc, cor=cor)
                        log(f"[SMART] 盘{dk} (PD{pd}) 基线: unc={unc} cor={cor}")
                        continue
                d_unc = unc - base[dk]["unc"]
                d_cor = cor - base[dk]["cor"]
                if d_unc >= THRESH:
                    trigger_stop(dk, f"Uncorrected增量≥{THRESH}",
                                 f"Δunc={d_unc} (基线 {base[dk]['unc']})")
                elif d_cor >= THRESH:
                    trigger_stop(dk, f"Corrected增量≥{THRESH}",
                                 f"Δcor={d_cor} (基线 {base[dk]['cor']})")
        except Exception as ex:
            log(f"[SMART] 轮询失败: {ex}")
        halted.wait(60)


def head_check(head):
    f = 0
    if head[:3] == b"\xff\xd8\xff":
        f |= 1
    if head[:4] == b"\x1a\x45\xdf\xa3":
        f |= 2
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        f |= 4
    if head[:8] == b"PAR2\x00PKT":
        f |= 16
    if head[:4] == b"PK\x03\x04":
        f |= 8
    if head[4:8] == b"ftyp":
        f |= 32
    return f


def scan_disk(disk_id, dev_path, slabs, pstart):
    stop = disk_stop[disk_id]
    from ssrecover.rawdisk import RawDevice
    dev = RawDevice(dev_path)
    fps = np.zeros((len(slabs), 1024), dtype=np.uint64)
    mag = np.zeros((len(slabs), 1024), dtype=np.uint8)
    failed = []
    failed_regions = 0
    t0 = time.time()
    last_save = time.time()

    def save(full_slabs):
        if full_slabs <= 0:
            return
        with result_lock:
            np.savez_compressed(
                OUT / f"disk_{disk_id}.npz", fps=fps, mag=mag,
                slabs=np.array(slabs[:full_slabs], dtype=np.int64),
                failed=np.array(failed, dtype=np.int64).reshape(-1, 2)
                if failed else np.zeros((0, 2), dtype=np.int64))

    def _read_reg(base, n):
        read_registry[disk_id] = (dev, time.time())
        try:
            return dev.read(base, n)
        finally:
            with reg_lock:
                read_registry.pop(disk_id, None)

    def read_span(base, length):
        """读 length 字节。返回 (data|None, bad, 失败1MB区域数)。
        err=995（读超时被取消）→ 降级 1MB 重读；每个失败 1MB 区域计 1 个失败区。"""
        for attempt in range(2):
            try:
                return _read_reg(base, length), [], 0
            except OSError as e:
                if "err=995" in str(e):
                    break
                time.sleep(0.5)
        out = bytearray(length)
        bad = []
        step = 1 * MB
        for o in range(0, length, step):
            n = min(step, length - o)
            got = None
            for a in range(2):
                try:
                    got = _read_reg(base + o, n)
                    break
                except OSError as e:
                    if "err=995" in str(e):
                        break
                    time.sleep(0.3)
            if got is None:
                bad.append((o, n))
            else:
                out[o:o + n] = got
        return bytes(out), bad, len(bad)

    try:
        si = 0
        while si < len(slabs):
            if stop.is_set() or disk_id in external_stopped():
                log(f"[盘{disk_id}] 停止事件触发，协作式停止")
                break
            phys = slabs[si]
            run = [phys]
            j = si + 1
            while j < len(slabs) and slabs[j] == run[-1] + 1 and len(run) < 4096:
                run.append(slabs[j])
                j += 1
            base = pstart + (run[0] + 2) * 0x10000000
            run_bytes = len(run) * (1 << 28)   # slab = 256MB！合并段 = slab数×256MB
            win = 0
            while win < run_bytes:
                if stop.is_set() or disk_id in external_stopped():
                    break
                n = min(SUB, run_bytes - win)
                try:
                    data, bad, nfail = read_span(base + win, n)
                except OSError as ex:
                    log(f"[盘{disk_id}] 窗口读彻底失败 @{base + win:#x}: {ex}")
                    break
                failed_regions += nfail
                if failed_regions >= 16 and not disk_stop[disk_id].is_set():
                    trigger_stop(disk_id, "不可读区域≥16",
                                 f"{failed_regions} 个 1MB 区域不可读（坏扇区）")
                nc = n // CHUNK
                if data is None:
                    for cc in range(nc):
                        cidx = (win // CHUNK) + cc
                        failed.append((si + cidx // 1024, cidx % 1024))
                    win += n
                    continue
                for cc in range(nc):
                    cidx = (win // CHUNK) + cc
                    sidx, row = cidx // 1024, cidx % 1024
                    cstart = cc * CHUNK
                    ch = data[cstart:cstart + CHUNK]
                    if len(ch) < CHUNK:
                        continue
                    if any(b[0] <= cstart < b[0] + b[1] for b in bad):
                        failed.append((si + sidx, row))
                        continue
                    fps[si + sidx, row] = int.from_bytes(
                        hashlib.blake2b(ch[:64], digest_size=8).digest(), "big")
                    mag[si + sidx, row] = head_check(ch[:16])
                win += n
                if time.time() - last_save > 300:
                    full_slabs = si + win // (1 << 28)   # 已完成的 slab 数（非块数！）
                    save(full_slabs)
                    last_save = time.time()
                    log(f"[盘{disk_id}] {full_slabs}/{len(slabs)} slab "
                        f"({time.time() - t0:.0f}s, 失败区 {failed_regions})")
            si += len(run)
        save(min(len(slabs), si))
        log(f"[盘{disk_id}] 线程结束（{time.time() - t0:.0f}s, "
            f"失败区 {failed_regions}, 失败块 {len(failed)}）")
    finally:
        dev.close()


def main():
    sys.stdout = open(ROOT / "tools" / "out" / "scan2.log", "w", encoding="utf-8")
    sys.stderr = sys.stdout
    from ssrecover.engine import RecoveryEngine

    OUT.mkdir(parents=True, exist_ok=True)
    cache = np.load(CACHE)
    vals, keys = cache["vals"], cache["keys"]
    per_disk = {}
    for i in range(len(vals)):
        if vals[i] == 0:
            continue
        per_disk.setdefault(int(keys[i, 0]), []).append(int(keys[i, 1]))

    engine = RecoveryEngine(error_sink=lambda rec: None)
    print("== 扫描池 ==", flush=True)
    pool = engine.scan_local_pool()
    pstart_map = {d.disk_id: d.partition_start for d in pool.disks}
    dev_map = {d.disk_id: d.device_path for d in pool.disks}

    stopped = external_stopped()
    if stopped:
        print(f"!! 停止事件记录的盘（跳过）: {sorted(stopped)}", flush=True)

    todo = []
    for dk, slabs_all in sorted(per_disk.items()):
        if dk in stopped:
            print(f"  盘{dk}: 停止事件 → 跳过", flush=True)
            continue
        f = OUT / f"disk_{dk}.npz"
        if f.exists():
            d = np.load(f)
            done = set(int(x) for x in d["slabs"])
            nz = int((d["fps"] != 0).sum())
            if len(done) == 0 or nz < len(done) * 512:
                print(f"  盘{dk}: 索引为空壳（非零指纹 {nz}）→ 重扫", flush=True)
                todo.append((dk, dev_map[dk], sorted(slabs_all), pstart_map[dk]))
                continue
            slabs_left = [p for p in sorted(slabs_all) if p not in done]
            if not slabs_left:
                print(f"  盘{dk}: 索引已完整，跳过", flush=True)
                continue
            print(f"  盘{dk}: 已有 {len(done)} slab，续扫 {len(slabs_left)}", flush=True)
            todo.append((dk, dev_map[dk], slabs_left, pstart_map[dk]))
        else:
            print(f"  盘{dk}: 全新扫描 {len(slabs_all)}", flush=True)
            todo.append((dk, dev_map[dk], sorted(slabs_all), pstart_map[dk]))

    if not todo:
        print("[+] 无待扫盘", flush=True)
    else:
        scanned = {dk for dk, *_ in todo}
        for dk in scanned:
            disk_stop[dk] = threading.Event()
        cw = threading.Thread(target=cancel_watchdog, daemon=True)
        cw.start()
        threads = []
        for dk, dev_path, slabs, pstart in todo:
            t = threading.Thread(target=scan_disk,
                                 args=(dk, dev_path, slabs, pstart))
            t.start()
            threads.append(t)
            time.sleep(0.5)
        for t in threads:
            t.join()

    if halted.is_set() or external_stopped():
        HALT.write_text("halted\n", encoding="utf-8")
        print("\n!! 发生停止事件 → 不进行文件提取，等候决策", flush=True)
        return 1
    missing = [dk for dk in sorted(per_disk) if not (OUT / f"disk_{dk}.npz").exists()]
    if missing:
        print(f"\n!! 索引不完整（缺盘 {missing}）→ 不运行提取", flush=True)
        return 1
    print("\n[+] 全部扫描完成，无停止事件 → 自动运行绑定提取", flush=True)
    r = subprocess.run([sys.executable, "-I", str(ROOT / "tools" / "extract_freed.py")],
                       stdout=open(OUT.parent / "extract_freed.log", "w",
                                   encoding="utf-8"), stderr=subprocess.STDOUT)
    print(f"[+] 提取退出码 {r.returncode}", flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BaseException:
        import traceback
        print(traceback.format_exc(), file=sys.stderr)
        sys.exit(2)
