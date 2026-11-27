"""编排器：等待旧扫描器退出 → 启动 v3 续扫（盘1/盘2）→ 提取门限。

旧扫描器（PID 10716）正在扫盘127/192/195（无保护但功能正常）。
它退出后（自然完成或被 SMART 事件终止）：
  - 启动 scan_content_index2.py（自动跳过已完整盘，续扫盘1/盘2）
  - 有停止事件 → HALT 等候决策；无 → 自动提取
"""
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / "tools" / "out"
OLD_PID = 10716
PY = sys.executable


def alive(pid):
    try:
        out = subprocess.check_output(["tasklist", "/FI", f"PID eq {pid}"],
                                      text=True, timeout=30)
        return str(pid) in out
    except Exception:
        return True


def main():
    print(f"== 等待旧扫描器 (PID {OLD_PID}) 退出 ==", flush=True)
    while alive(OLD_PID):
        time.sleep(30)
    print("== 旧扫描器已退出 ==", flush=True)
    time.sleep(5)
    print("== 启动 v3 续扫（盘1/盘2）==", flush=True)
    r = subprocess.run([PY, "-I", str(ROOT / "tools" / "scan_content_index2.py")],
                       stdout=open(OUT / "scan2.log", "w", encoding="utf-8"),
                       stderr=subprocess.STDOUT)
    print(f"== v3 扫描退出码 {r.returncode} ==", flush=True)
    if (OUT / "HALT").exists():
        print("== HALT：有停止事件，不运行提取，等候决策 ==", flush=True)
        return 1
    print("== 无停止事件 → 提取已由扫描器自动运行 ==", flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BaseException:
        import traceback
        print(traceback.format_exc(), file=sys.stderr)
        sys.exit(2)
