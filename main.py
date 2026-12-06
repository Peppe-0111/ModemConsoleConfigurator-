"""Entry point di Modem Console Configurator."""

from __future__ import annotations

import sys


def main() -> int:
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print(
            "ERRORE: PySide6 non è installato.\n"
            "Installa le dipendenze con:\n"
            "    pip install -r requirements.txt",
            file=sys.stderr,
        )
        return 1

    # Evita il raddoppio forzato (2x) su display Windows con scala 125% / 150%
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    from app.ui.main_window import MainWindow
    from app.ui.theme import DARK_STYLESHEET

    app = QApplication(sys.argv)
    app.setApplicationName("Modem Console Configurator")
    app.setStyleSheet(DARK_STYLESHEET)

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
