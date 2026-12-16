"""Foglio di stile moderno (tema scuro ad alto contrasto) per PySide6 su Windows."""

DARK_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #141820;
    color: #e6edf3;
    font-family: "Segoe UI", "Inter", Arial, sans-serif;
    font-size: 12px;
}

QWidget {
    color: #e6edf3;
    font-size: 12px;
}

QScrollArea {
    background-color: transparent;
    border: none;
}

QScrollArea > QWidget > QWidget {
    background-color: transparent;
}

QScrollBar:vertical {
    background: #12161e;
    width: 10px;
    margin: 0px;
}

QScrollBar::handle:vertical {
    background: #334155;
    min-height: 24px;
    border-radius: 5px;
}

QScrollBar::handle:vertical:hover {
    background: #475569;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}

QScrollBar:horizontal {
    background: #12161e;
    height: 10px;
    margin: 0px;
}

QScrollBar::handle:horizontal {
    background: #334155;
    min-width: 24px;
    border-radius: 5px;
}

QScrollBar::handle:horizontal:hover {
    background: #475569;
}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px;
}

QGroupBox {
    background-color: #1b212c;
    border: 1px solid #2d3646;
    border-radius: 7px;
    margin-top: 10px;
    padding: 8px 8px 6px 8px;
    font-weight: 600;
}

QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 5px;
    color: #7cc4fa;
}

QTabWidget::pane {
    border: 1px solid #2d3646;
    border-radius: 7px;
    background-color: #161b24;
    top: -1px;
}

QTabBar::tab {
    background-color: #1d2431;
    color: #9aa7b8;
    border: 1px solid #2d3646;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 5px 10px;
    margin-right: 2px;
    font-weight: 600;
}

QTabBar::tab:selected {
    background-color: #2563eb;
    color: #ffffff;
    border-color: #2563eb;
}

QTabBar::tab:hover:!selected {
    background-color: #273142;
    color: #e6edf3;
}

QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QTextEdit {
    background-color: #0f131a;
    color: #e6edf3;
    border: 1px solid #303a4b;
    border-radius: 5px;
    padding: 4px 6px;
    selection-background-color: #2563eb;
}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus {
    border: 1px solid #3b82f6;
}

QComboBox::drop-down {
    border: none;
    width: 22px;
}

QPushButton {
    background-color: #263042;
    color: #e6edf3;
    border: 1px solid #38465e;
    border-radius: 5px;
    padding: 5px 10px;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #324059;
    border-color: #4c6185;
}

QPushButton:pressed {
    background-color: #1e2636;
}

QPushButton:checked {
    background-color: #2563eb;
    border-color: #60a5fa;
    color: #ffffff;
}

QPushButton::menu-indicator {
    subcontrol-origin: padding;
    subcontrol-position: right center;
    right: 4px;
}

QMenu {
    background-color: #18202c;
    color: #e6edf3;
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 4px;
}

QMenu::item {
    padding: 5px 18px 5px 10px;
    border-radius: 4px;
}

QMenu::item:selected {
    background-color: #2563eb;
    color: #ffffff;
}

QMenu::separator {
    height: 1px;
    background-color: #2d3646;
    margin: 4px 6px;
}

QPushButton:disabled {
    background-color: #1a202b;
    color: #627084;
    border-color: #262f3d;
}

QPushButton#primaryButton {
    background-color: #2563eb;
    border-color: #3b82f6;
    color: #ffffff;
}

QPushButton#primaryButton:hover {
    background-color: #1d4ed8;
}

QPushButton#successButton {
    background-color: #15803d;
    border-color: #22c55e;
    color: #ffffff;
}

QPushButton#successButton:hover {
    background-color: #166534;
}

QPushButton#dangerButton {
    background-color: #b91c1c;
    border-color: #ef4444;
    color: #ffffff;
}

QPushButton#dangerButton:hover {
    background-color: #991b1b;
}

QPushButton#warningButton {
    background-color: #b45309;
    border-color: #f59e0b;
    color: #ffffff;
}

QTableWidget, QListWidget {
    background-color: #0f131a;
    border: 1px solid #2d3646;
    border-radius: 6px;
    gridline-color: #232b38;
    alternate-background-color: #141a24;
}

QHeaderView::section {
    background-color: #1f2735;
    color: #cbd5e1;
    border: none;
    border-right: 1px solid #2d3646;
    border-bottom: 1px solid #2d3646;
    padding: 6px;
    font-weight: 600;
}

QProgressBar {
    background-color: #0f131a;
    border: 1px solid #2d3646;
    border-radius: 6px;
    text-align: center;
    color: #ffffff;
    min-height: 20px;
}

QProgressBar::chunk {
    background-color: #2563eb;
    border-radius: 5px;
}

QPlainTextEdit#terminalOutput {
    background-color: #090d12;
    color: #5eead4;
    font-family: "Cascadia Mono", "Consolas", "Courier New", monospace;
    font-size: 11.5px;
    border: 1px solid #283548;
}

QPlainTextEdit#terminalOutput:focus {
    border: 1px solid #38bdf8;
}

QLabel#liveBadgeOnline {
    background-color: #14532d;
    color: #4ade80;
    border: 1px solid #22c55e;
    border-radius: 9px;
    padding: 1px 7px;
    font-size: 11px;
    font-weight: 700;
}

QLabel#liveBadgeOffline {
    background-color: #1e293b;
    color: #94a3b8;
    border: 1px solid #334155;
    border-radius: 9px;
    padding: 1px 7px;
    font-size: 11px;
    font-weight: 600;
}

QPlainTextEdit#codeEditor {
    background-color: #0c1017;
    color: #e2e8f0;
    font-family: "Cascadia Mono", "Consolas", "Courier New", monospace;
    font-size: 11.5px;
}

QLabel#statusConnected {
    color: #4ade80;
    font-weight: 700;
}

QLabel#statusDisconnected {
    color: #f87171;
    font-weight: 700;
}

QLabel#hintLabel {
    color: #94a3b8;
    font-size: 11px;
}

QStatusBar {
    background-color: #10141c;
    color: #94a3b8;
    border-top: 1px solid #252e3d;
}
"""
