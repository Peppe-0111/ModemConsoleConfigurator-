"""Widget terminale seriale interattivo (stile PuTTY) con cronologia comandi e salvataggio log."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeyEvent, QTextCursor
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class CommandLineEdit(QLineEdit):
    """Input comando con cronologia tramite Frecce Su / Giù."""

    command_submitted = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._history: list[str] = []
        self._history_index: int = 0
        self.setPlaceholderText("Digita un comando console e premi Invio (Frecce Su/Giù per cronologia)...")

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            cmd = self.text()
            if cmd.strip():
                if not self._history or self._history[-1] != cmd:
                    self._history.append(cmd)
            self._history_index = len(self._history)
            self.clear()
            self.command_submitted.emit(cmd)
            return

        if key == Qt.Key.Key_Up:
            if self._history and self._history_index > 0:
                self._history_index -= 1
                self.setText(self._history[self._history_index])
            return

        if key == Qt.Key.Key_Down:
            if self._history and self._history_index < len(self._history) - 1:
                self._history_index += 1
                self.setText(self._history[self._history_index])
            else:
                self._history_index = len(self._history)
                self.clear()
            return

        super().keyPressEvent(event)


class TerminalWidget(QWidget):
    """Pannello console seriale sempre visibile sul lato destro della finestra."""

    send_command_requested = Signal(str)
    send_ctrl_c_requested = Signal()
    send_enter_requested = Signal()
    trigger_auto_login_requested = Signal()
    save_device_config_requested = Signal()
    reset_device_requested = Signal()
    force_continue_requested = Signal()
    cancel_script_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        header_top = QHBoxLayout()
        header_top.setSpacing(6)
        title = QLabel("Terminale Console Live")
        title.setStyleSheet("font-size: 13px; font-weight: 700; color: #7cc4fa;")
        header_top.addWidget(title)
        header_top.addStretch()

        self.btn_clear = QPushButton("Pulisci")
        self.btn_clear.clicked.connect(self.clear_output)
        header_top.addWidget(self.btn_clear)

        self.btn_export = QPushButton("Esporta Log")
        self.btn_export.clicked.connect(self._export_log)
        header_top.addWidget(self.btn_export)
        layout.addLayout(header_top)

        actions_row = QHBoxLayout()
        actions_row.setSpacing(4)

        self.btn_enter = QPushButton("Invio")
        self.btn_enter.setToolTip("Invia un ritorno a capo per risvegliare il prompt del router")
        self.btn_enter.clicked.connect(self.send_enter_requested.emit)
        actions_row.addWidget(self.btn_enter)

        self.btn_auto_login = QPushButton("Auto-Login")
        self.btn_auto_login.setObjectName("primaryButton")
        self.btn_auto_login.setToolTip(
            "Riavvia l'inserimento automatico di username, password e password enable dal file credenziali"
        )
        self.btn_auto_login.clicked.connect(self.trigger_auto_login_requested.emit)
        actions_row.addWidget(self.btn_auto_login)

        self.btn_ctrl_c = QPushButton("Ctrl+C")
        self.btn_ctrl_c.setObjectName("warningButton")
        self.btn_ctrl_c.setToolTip("Invia interruzione Ctrl+C alla console")
        self.btn_ctrl_c.clicked.connect(self.send_ctrl_c_requested.emit)
        actions_row.addWidget(self.btn_ctrl_c)

        self.btn_save_cfg = QPushButton("Salva")
        self.btn_save_cfg.setObjectName("successButton")
        self.btn_save_cfg.setToolTip("Invia il comando di salvataggio configurazione del profilo attivo")
        self.btn_save_cfg.clicked.connect(self.save_device_config_requested.emit)
        actions_row.addWidget(self.btn_save_cfg)

        self.btn_reset_modem = QPushButton("Reset")
        self.btn_reset_modem.setObjectName("dangerButton")
        self.btn_reset_modem.setToolTip("Reset di fabbrica (Factory Reset) o Riavvio del modem con conferma")
        self.btn_reset_modem.clicked.connect(self.reset_device_requested.emit)
        actions_row.addWidget(self.btn_reset_modem)
        actions_row.addStretch()

        layout.addLayout(actions_row)

        # Barra compatta di attesa completamento trasferimento / operazione sul modem
        self.wait_banner = QFrame()
        self.wait_banner.setStyleSheet(
            "QFrame { background-color: #2b2312; border: 1px solid #d97706; border-radius: 6px; }"
        )
        wb_layout = QHBoxLayout(self.wait_banner)
        wb_layout.setContentsMargins(8, 5, 8, 5)
        wb_layout.setSpacing(6)

        self.wait_label = QLabel("In attesa completamento operazione sul modem...")
        self.wait_label.setWordWrap(True)
        self.wait_label.setStyleSheet("color: #fbbf24; font-weight: 600; border: none;")
        wb_layout.addWidget(self.wait_label, 1)

        self.btn_wait_continue = QPushButton("Prosegui ora")
        self.btn_wait_continue.setObjectName("primaryButton")
        self.btn_wait_continue.setToolTip(
            "Forza l'invio dei comandi successivi se il modem ha già terminato ma il prompt non è stato riconosciuto"
        )
        self.btn_wait_continue.clicked.connect(self.force_continue_requested.emit)
        wb_layout.addWidget(self.btn_wait_continue)

        self.btn_wait_cancel = QPushButton("Stop")
        self.btn_wait_cancel.setObjectName("dangerButton")
        self.btn_wait_cancel.setToolTip("Interrompi l'attesa e annulla i comandi rimanenti")
        self.btn_wait_cancel.clicked.connect(self.cancel_script_requested.emit)
        wb_layout.addWidget(self.btn_wait_cancel)

        self.wait_banner.setVisible(False)
        layout.addWidget(self.wait_banner)

        self.output = QPlainTextEdit()
        self.output.setObjectName("terminalOutput")
        self.output.setReadOnly(True)
        self.output.setMaximumBlockCount(8000)
        layout.addWidget(self.output, 1)

        input_row = QHBoxLayout()
        self.cmd_input = CommandLineEdit()
        self.cmd_input.command_submitted.connect(self.send_command_requested.emit)
        input_row.addWidget(self.cmd_input, 1)

        self.btn_send = QPushButton("Invia")
        self.btn_send.setObjectName("primaryButton")
        self.btn_send.clicked.connect(self._submit_from_button)
        input_row.addWidget(self.btn_send)

        layout.addLayout(input_row)

    def _submit_from_button(self) -> None:
        cmd = self.cmd_input.text()
        self.cmd_input.clear()
        self.send_command_requested.emit(cmd)

    def append_output(self, text: str) -> None:
        cursor = self.output.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        # Normalizza CRLF per evitare doppie righe vuote in QPlainTextEdit
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        cursor.insertText(normalized)
        self.output.setTextCursor(cursor)
        self.output.ensureCursorVisible()

    def append_system_message(self, message: str) -> None:
        self.append_output(f"\n[APP] {message}\n")

    def set_wait_state(self, waiting: bool, message: str = "") -> None:
        if waiting:
            self.wait_label.setText(
                f"⏳ {message}" if message else "⏳ In attesa completamento operazione sul modem..."
            )
            self.wait_banner.setVisible(True)
        else:
            self.wait_banner.setVisible(False)

    def clear_output(self) -> None:
        self.output.clear()

    def get_text(self) -> str:
        return self.output.toPlainText()

    def _export_log(self) -> None:
        text = self.output.toPlainText()
        if not text.strip():
            QMessageBox.information(self, "Log vuoto", "Non c'è alcun output da esportare.")
            return
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Salva log sessione console",
            "sessione_console.log",
            "File di Log (*.log *.txt);;Tutti i file (*.*)",
        )
        if not file_path:
            return
        try:
            Path(file_path).write_text(text, encoding="utf-8")
            QMessageBox.information(self, "Log salvato", f"Log salvato correttamente in:\n{file_path}")
        except OSError as exc:
            QMessageBox.critical(self, "Errore salvataggio", f"Impossibile salvare il log:\n{exc}")
