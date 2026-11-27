"""hevcextract GUI 入口。

运行（项目根目录）：
  .venv\\Scripts\\python.exe hevcextract\\main.py
文件级工具，不需要管理员权限。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtWidgets import QApplication  # type: ignore

from gui.main_window import MainWindow


def main():
    # Win 控制台编码兜底（pythonw 下 stdout 为 None）
    for stream in (sys.stdout, sys.stderr):
        if stream and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    app = QApplication(sys.argv)
    app.setApplicationName("hevcextract")
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
