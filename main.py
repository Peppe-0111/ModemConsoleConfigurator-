"""Entry point di Modem Console Configurator."""

from __future__ import annotations

import platform
import sys


def _install_qt_message_handler() -> None:
    from PySide6.QtCore import QtMsgType, qInstallMessageHandler

    from app.app_logger import get_app_logger

    logger = get_app_logger()

    def _qt_handler(mode: QtMsgType, context, message: str) -> None:  # type: ignore[no-untyped-def]
        text = (message or "").strip()
        if not text:
            return
        if mode == QtMsgType.QtFatalMsg:
            logger.critical("QT", text)
        elif mode == QtMsgType.QtCriticalMsg:
            logger.error("QT", text)
        elif mode == QtMsgType.QtWarningMsg:
            logger.warning("QT", text)

    qInstallMessageHandler(_qt_handler)


def main() -> int:
    from app import __app_name__, __version__
    from app.app_logger import get_app_logger, install_global_exception_hooks
    from app.settings_manager import get_default_logs_dir

    app_logger = get_app_logger()
    app_logger.set_log_directory(get_default_logs_dir())
    install_global_exception_hooks(app_logger)
    app_logger.info(
        "APP",
        f"Avvio {__app_name__} v{__version__}",
        f"OS: {platform.platform()} | Python: {sys.version.split()[0]} | frozen={getattr(sys, 'frozen', False)}",
    )

    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtWidgets import QApplication
    except ImportError as exc:
        app_logger.exception("APP", "PySide6 non è installato.", exc)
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
    _install_qt_message_handler()

    window = MainWindow()
    window.show()
    exit_code = app.exec()
    app_logger.info("APP", f"Chiusura applicazione (exit_code={exit_code}).")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
