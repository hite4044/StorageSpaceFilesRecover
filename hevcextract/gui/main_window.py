"""hevcextract 主窗口：批量文件列表 → 参数 → 进度 → 结果表 → 日志。"""
from __future__ import annotations

import time

from PySide6.QtCore import QUrl, Qt  # type: ignore
from PySide6.QtGui import QColor  # type: ignore
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QFileDialog,  # type: ignore
                               QFormLayout, QGroupBox, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QListWidget,
                               QMainWindow, QMessageBox, QPlainTextEdit,
                               QProgressBar, QPushButton, QSpinBox,
                               QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from core.extractor import ExtractOptions
from gui.workers import ExtractWorker


def fmt_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}PB"


STATUS_TEXT = {"ok": "完成", "degenerate": "退化", "no_data": "无数据",
               "cancelled": "已取消", "error": "错误", "": "运行中…"}
STATUS_COLOR = {"ok": "#1e8e3e", "degenerate": "#e37400", "no_data": "#7f8c8d",
                "cancelled": "#7f8c8d", "error": "#c0392b", "": "#2467d6"}


class BatchProgressWidget(QWidget):
    """外层进度=批量文件，内层进度=当前文件字节（仿 gui/widgets.py 的
    DualProgressWidget 双层结构）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.lbl_overall = QLabel("总体：--")
        self.bar_overall = QProgressBar()
        self.bar_overall.setRange(0, 1000)
        self.lbl_current = QLabel("当前：--")
        self.bar_current = QProgressBar()
        self.bar_current.setRange(0, 1000)
        lay.addWidget(self.lbl_overall)
        lay.addWidget(self.bar_overall)
        lay.addSpacing(6)
        lay.addWidget(self.lbl_current)
        lay.addWidget(self.bar_current)

    def begin_file(self, i, n, name):
        self.lbl_overall.setText(f"总体：文件 {i + 1}/{n}  {name}")
        self.bar_overall.setValue(int(i / max(1, n) * 1000))
        self.update_current({"done": 0, "total": 0, "speed": 0})

    def update_current(self, p):
        done, total = p.get("done", 0), p.get("total", 0)
        pct = done / total if total else 0.0
        self.lbl_current.setText(
            f"当前：{fmt_size(done)}/{fmt_size(total)}  "
            f"{fmt_size(p.get('speed', 0))}/s  "
            f"NAL {p.get('nals', 0)}  帧 {p.get('frames', 0)}  "
            f"resync {p.get('resyncs', 0)}  gap {p.get('gaps', 0)}")
        self.bar_current.setValue(int(pct * 1000))

    def finish(self, n_ok, n_total):
        self.lbl_overall.setText(f"总体：完成（{n_ok}/{n_total} 成功）")
        self.bar_overall.setValue(1000)
        self.lbl_current.setText("当前：--")
        self.bar_current.setValue(0)


class FileList(QListWidget):
    """接受外部文件/文件夹拖入的文件列表。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)

    def _paths_from_event(self, ev):
        out = []
        for url in ev.mimeData().urls():
            p = url.toLocalFile()
            if p:
                out.append(p)
        return out

    def dragEnterEvent(self, ev):
        if self._paths_from_event(ev):
            ev.acceptProposedAction()

    def dragMoveEvent(self, ev):
        ev.acceptProposedAction()

    def dropEvent(self, ev):
        wnd = self.window()
        paths = []
        for p in self._paths_from_event(ev):
            if p.endswith((".mp4", ".mov", ".m4v")) or wnd is None:
                paths.append(p)
            elif p.endswith((".h265", ".h264", ".265", ".hevc")):
                continue                      # 输出裸流误拖入，忽略
            else:
                paths.append(p)               # 目录/其它扩展名交给用户判断
        if paths and isinstance(wnd, MainWindow):
            wnd._add_paths(paths)
        ev.acceptProposedAction()


class MainWindow(QMainWindow):
    COLS = ("文件", "状态", "大小", "帧数", "IDR", "au分", "POC分",
            "resync", "gap", "输出文件")

    def __init__(self):
        super().__init__()
        self.setWindowTitle("hevcextract —— 尾部 moov 损坏 MP4 的 HEVC 码流提取")
        self.resize(1120, 760)
        self.worker = None
        self._rows = {}

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        # ---- 文件列表
        gb_files = QGroupBox("输入文件（支持拖入）")
        lay_files = QHBoxLayout(gb_files)
        self.list_files = FileList()
        lay_files.addWidget(self.list_files, 1)
        col = QVBoxLayout()
        btn_add = QPushButton("添加文件…")
        btn_rm = QPushButton("移除选中")
        btn_clr = QPushButton("清空")
        for b in (btn_add, btn_rm, btn_clr):
            col.addWidget(b)
        col.addStretch(1)
        lay_files.addLayout(col)
        root.addWidget(gb_files)

        # ---- 参数
        gb_opt = QGroupBox("参数")
        form = QFormLayout(gb_opt)
        self.ed_out = QLineEdit()
        self.ed_out.setPlaceholderText("留空 = 与源文件同目录")
        btn_out = QPushButton("浏览…")
        row_out = QHBoxLayout()
        row_out.addWidget(self.ed_out, 1)
        row_out.addWidget(btn_out)
        form.addRow("输出目录", row_out)
        self.sp_resync = QSpinBox()
        self.sp_resync.setRange(4, 4096)
        self.sp_resync.setValue(64)
        self.sp_resync.setSuffix(" KB")
        form.addRow("resync 搜索半径", self.sp_resync)
        self.sp_gap = QSpinBox()
        self.sp_gap.setRange(1, 256)
        self.sp_gap.setValue(1)
        self.sp_gap.setSuffix(" MB")
        form.addRow("gap 重锚定上限", self.sp_gap)
        self.chk_ffprobe = QCheckBox("提取后用 ffprobe 校验输出")
        self.chk_ffprobe.setChecked(True)
        form.addRow(self.chk_ffprobe)
        self.chk_borrow = QCheckBox(
            "流内无 SPS 时，从同目录完好 MP4 借参数集（推荐）")
        self.chk_borrow.setChecked(True)
        form.addRow(self.chk_borrow)
        root.addWidget(gb_opt)

        # ---- 操作 + 进度
        row_btn = QHBoxLayout()
        self.btn_start = QPushButton("开始提取")
        self.btn_start.setMinimumHeight(32)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setEnabled(False)
        row_btn.addWidget(self.btn_start)
        row_btn.addWidget(self.btn_cancel)
        row_btn.addStretch(1)
        root.addLayout(row_btn)
        self.progress = BatchProgressWidget()
        root.addWidget(self.progress)

        # ---- 结果表
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(9, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.table, 1)

        # ---- 日志
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(5000)
        self.log.setStyleSheet("font-family: Consolas; font-size: 12px;")
        self.log.setPlaceholderText("运行日志…")
        root.addWidget(self.log, 1)

        # ---- 信号
        btn_add.clicked.connect(self._add_files)
        btn_rm.clicked.connect(self._remove_selected)
        btn_clr.clicked.connect(self.list_files.clear)
        btn_out.clicked.connect(self._browse_out)
        self.btn_start.clicked.connect(self._start)
        self.btn_cancel.clicked.connect(self._cancel)

    # ---------------------------------------------------------------- 交互
    def _log(self, m):
        self.log.appendPlainText(f"[{time.strftime('%H:%M:%S')}] {m}")

    def _add_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择 MP4 文件", "", "MP4 视频 (*.mp4 *.mov *.m4v);;所有文件 (*)")
        self._add_paths(files)

    def _add_paths(self, paths):
        for p in paths or []:
            if p:
                self.list_files.addItem(str(p))

    def _remove_selected(self):
        for item in self.list_files.selectedItems():
            self.list_files.takeItem(self.list_files.row(item))

    def _browse_out(self):
        d = QFileDialog.getExistingDirectory(self, "选择输出目录")
        if d:
            self.ed_out.setText(d)

    def _collect_files(self):
        return [self.list_files.item(i).text()
                for i in range(self.list_files.count())]

    # ---------------------------------------------------------------- 任务
    def _start(self):
        files = self._collect_files()
        if not files:
            QMessageBox.information(self, "提示", "请先添加要提取的 MP4 文件")
            return
        if self.worker is not None:
            return
        opts = ExtractOptions(
            out_dir=self.ed_out.text().strip() or None,
            resync_radius=self.sp_resync.value() * 1024,
            gap_radius=self.sp_gap.value() * (1 << 20),
            ffprobe=self.chk_ffprobe.isChecked(),
            borrow_params=self.chk_borrow.isChecked())
        self.table.setRowCount(0)
        self._rows = {}
        self.btn_start.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self._log(f"开始批量提取：{len(files)} 个文件")
        self.worker = ExtractWorker(files, opts)
        self.worker.signals.file_start.connect(self._on_file_start)
        self.worker.signals.progress.connect(self.progress.update_current)
        self.worker.signals.message.connect(self._log)
        self.worker.signals.file_done.connect(self._on_file_done)
        self.worker.signals.finished.connect(self._on_finished)
        self.worker.signals.failed.connect(self._on_failed)
        self.worker.start()

    def _cancel(self):
        if self.worker is not None:
            self._log("请求取消（当前文件完成后停止）…")
            self.worker.cancel()
            self.btn_cancel.setEnabled(False)

    def _on_file_start(self, i, path):
        self.progress.begin_file(i, self.worker and len(self.worker.files) or 0,
                                 path)
        row = self.table.rowCount()
        self.table.insertRow(row)
        name = path.replace("\\", "/").rsplit("/", 1)[-1]
        vals = [name, "运行中…", "", "", "", "", "", "", "", ""]
        for c, v in enumerate(vals):
            self.table.setItem(row, c, QTableWidgetItem(v))
        self._rows[path] = row

    def _on_file_done(self, r):
        row = self._rows.get(r.input)
        if row is None:
            row = self.table.rowCount()
            self.table.insertRow(row)
            self._rows[r.input] = row
        st = STATUS_TEXT.get(r.status, r.status)
        sps = r.sps[0] if r.sps else {}
        self.table.item(row, 1).setText(st)
        self.table.item(row, 1).setForeground(
            QColor(STATUS_COLOR.get(r.status, "#333")))
        self.table.item(row, 2).setText(fmt_size(r.filesize))
        self.table.item(row, 3).setText(str(r.frames) if r.status == "ok" else "-")
        self.table.item(row, 4).setText(str(r.idr) if r.status == "ok" else "-")
        self.table.item(row, 5).setText(
            f"{r.au.get('score')}（{r.au.get('samples')}样本）" if r.au else "-")
        self.table.item(row, 6).setText(
            f"{r.poc.get('score')}（{r.poc.get('sampled')}帧）" if r.poc else "-")
        self.table.item(row, 7).setText(str(r.resyncs))
        self.table.item(row, 8).setText(str(r.gaps))
        self.table.item(row, 9).setText(r.output or r.error or "-")
        self._log(f"完成：{r.input} → {st}"
                  + (f"（{r.error}）" if r.error else ""))

    def _on_finished(self, results):
        ok = sum(1 for r in results if r.status in ("ok", "degenerate"))
        self.progress.finish(ok, len(results))
        self._log(f"批量结束：成功 {ok}/{len(results)}")
        self.btn_start.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        self.worker = None

    def _on_failed(self, tb):
        self._log("工作线程异常：\n" + tb)
        QMessageBox.critical(self, "错误", "工作线程异常，详见日志")
        self.btn_start.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        self.worker = None

    def closeEvent(self, ev):
        if self.worker is not None:
            self.worker.cancel()
            self.worker.wait(3000)
        super().closeEvent(ev)
