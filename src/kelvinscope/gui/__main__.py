"""Windows 双击入口及 python -m kelvinscope.gui。"""

import sys

from PySide6.QtWidgets import QApplication

from .style import theme
from .window import Window


def main():
    app = QApplication(sys.argv)
    theme(app)
    win = Window()
    win.showMaximized()
    if len(sys.argv) > 1:
        win.open_path(sys.argv[1])
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
