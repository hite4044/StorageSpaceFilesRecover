"""QThread 工作线程：把 extractor 的回调桥接为 Qt 信号。

线程约定仿项目根 gui/workers.py（WorkerSignals + QThread 子类 +
cancel 布尔标志）。
"""
from __future__ import annotations

import traceback
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal  # type: ignore

from core.extractor import extract_file


class WorkerSignals(QObject):
    file_start = Signal(int, str)      # 批内序号, 文件路径
    progress = Signal(object)          # dict：done/total/speed/nals/frames...
    message = Signal(str)
    file_done = Signal(object)         # ExtractResult
    finished = Signal(object)          # [ExtractResult]
    failed = Signal(str)               # traceback


class ExtractWorker(QThread):
    def __init__(self, files, opts, parent=None):
        super().__init__(parent)
        self.signals = WorkerSignals()
        self.files = [Path(f) for f in files]
        self.opts = opts
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        results = []
        try:
            for i, fp in enumerate(self.files):
                if self._cancel:
                    break
                self.signals.file_start.emit(i, str(fp))
                r = extract_file(
                    fp, self.opts,
                    progress_cb=lambda p: self.signals.progress.emit(p),
                    cancel_cb=lambda: self._cancel,
                    message_cb=lambda m: self.signals.message.emit(m))
                results.append(r)
                self.signals.file_done.emit(r)
            self.signals.finished.emit(results)
        except Exception:
            self.signals.failed.emit(traceback.format_exc())
