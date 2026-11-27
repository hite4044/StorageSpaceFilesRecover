# -*- coding: utf-8 -*-
"""日志守望器（watch_log.py）：

跟随日志文件的新增行，识别到任一完成关键词立即退出（0）；
检测到崩溃转储退出（3）；超时退出（2）。用于替代盲等。

用法:
  python tools/watch_log.py <log> <timeout_s> <kw1> [kw2...] [--crash <file>]

每 3 秒轮询：新增长度就打印新行（实时进度）；全量内容包含关键词 → 完成。
"""
import os
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def main():
    argv = sys.argv[1:]
    log = argv[0]
    timeout = float(argv[1])
    kws = []
    crash = None
    i = 2
    while i < len(argv):
        if argv[i] == "--crash":
            crash = argv[i + 1]
            i += 2
        else:
            kws.append(argv[i])
            i += 1

    pos = 0
    t0 = time.time()
    last_size = -1
    while True:
        try:
            sz = os.path.getsize(log)
            if sz > pos:
                with open(log, "rb") as f:
                    f.seek(pos)
                    new = f.read(sz - pos)
                pos = sz
                try:
                    sys.stdout.write(new.decode("utf-8", errors="replace"))
                except Exception:
                    pass
                sys.stdout.flush()
            full = ""
            with open(log, "rb") as f:
                full = f.read().decode("utf-8", errors="replace")
            for kw in kws:
                if kw in full:
                    print(f"\n[watch] 关键词命中: {kw}", flush=True)
                    return 0
            if crash and os.path.exists(crash) and \
                    os.path.getsize(crash) > 0:
                print(f"\n[watch] 崩溃转储出现: {crash}", flush=True)
                return 3
            if sz == last_size and sz > 0:
                # 日志无增长——检查是否所有 python 进程已退出
                r = os.popen('tasklist | grep -ci "python.exe"').read().strip()
                try:
                    np = int(r)
                except ValueError:
                    np = 1
                if np == 0:
                    print("\n[watch] 进程已退出且无关键词（异常结束）",
                          flush=True)
                    return 3
            last_size = sz
        except FileNotFoundError:
            pass
        if time.time() - t0 > timeout:
            print(f"\n[watch] 超时 {timeout:.0f}s", flush=True)
            return 2
        time.sleep(3)


if __name__ == "__main__":
    sys.exit(main())
