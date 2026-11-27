"""GUI 冒烟测试：
1) offscreen 平台实例化 MainWindow，验证 UI 可构建、控件齐全；
2) ExtractWorker 在 QThread 里批量跑 tests/out 的损坏样本，
   验证信号流（file_start/progress/message/file_done/finished）与取消。

用法（项目根目录）：
  .venv\\Scripts\\python.exe hevcextract\\tests\\gui_smoke.py
前置：selftest.py 已生成 tests/out/*.mp4（没有则自动跳过 worker 部分）。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))          # hevcextract/

from PySide6.QtCore import QTimer             # noqa: E402
from PySide6.QtWidgets import QApplication    # noqa: E402

from core.extractor import ExtractOptions     # noqa: E402
from gui.workers import ExtractWorker         # noqa: E402

OUT = HERE / "out"


def main():
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    app = QApplication([])
    fails = []

    def check(cond, label):
        print(("PASS  " if cond else "FAIL  ") + label, flush=True)
        if not cond:
            fails.append(label)

    # ---- 1. UI 构建
    from gui.main_window import MainWindow
    mw = MainWindow()
    mw.show()
    check(mw.table.columnCount() == 10, "结果表 10 列")
    check(mw.list_files is not None and mw.log is not None,
          "文件列表/日志控件存在")
    mw._add_paths(["tests/out/trunc.mp4", "tests/out/zeroed.mp4"])
    check(mw.list_files.count() == 2, "添加文件后列表计数=2")
    mw.close()

    # ---- 2. ExtractWorker 批量 + 信号流
    samples = sorted(p for p in OUT.glob("*.mp4") if p.name != "intact.mp4")
    if not samples:
        print("（tests/out 无损坏样本，跳过 worker 部分；先跑 selftest.py）")
        return 0 if not fails else 1
    got = {"start": [], "done": [], "msgs": 0, "prog": 0, "finished": False,
           "failed": None}

    w = ExtractWorker(samples, ExtractOptions(out_dir=str(OUT / "extracted_smoke"),
                                              ffprobe=False))
    w.signals.file_start.connect(lambda i, p: got["start"].append(p))
    w.signals.progress.connect(lambda p: got.__setitem__("prog", got["prog"] + 1))
    w.signals.message.connect(lambda m: got.__setitem__("msgs", got["msgs"] + 1))
    w.signals.file_done.connect(lambda r: got["done"].append(r))
    w.signals.finished.connect(lambda rs: (got.__setitem__("finished", True),
                                           app.quit()))
    w.signals.failed.connect(lambda tb: (got.__setitem__("failed", tb),
                                         app.quit()))
    QTimer.singleShot(600_000, app.quit)          # 超时保护
    w.start()
    app.exec()

    check(got["failed"] is None, "工作线程无异常")
    check(got["finished"], "finished 信号到达")
    check(len(got["start"]) == len(samples) and len(got["done"]) == len(samples),
          f"每文件 start/done 各 {len(samples)} 次")
    check(got["prog"] > 0 and got["msgs"] > 0, "progress/message 信号非零")
    check(all(r.status == "ok" for r in got["done"]),
          f"全部样本 ok（{[r.status for r in got['done']]}）")
    check(all(r.frames > 0 for r in got["done"]), "全部样本帧数>0")

    # ---- 3. 取消路径（不校验结果，只确认信号与退出）
    got2 = {"done": 0, "finished": False}
    w2 = ExtractWorker(samples, ExtractOptions(out_dir=str(OUT / "extracted_smoke"),
                                               ffprobe=False))
    w2.signals.file_done.connect(lambda r: got2.__setitem__("done", got2["done"] + 1))
    w2.signals.finished.connect(lambda rs: (got2.__setitem__("finished", True),
                                            app.quit()))
    w2.start()
    # 启动后立即请求取消
    QTimer.singleShot(200, w2.cancel)
    QTimer.singleShot(600_000, app.quit)
    app.exec()
    check(got2["finished"], "取消后 finished 信号到达")
    check(got2["done"] < len(samples), f"取消提前终止（完成 {got2['done']}/{len(samples)}）")

    print(f"\n结果：{'全部通过' if not fails else f'{len(fails)} 项失败'}", flush=True)
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
