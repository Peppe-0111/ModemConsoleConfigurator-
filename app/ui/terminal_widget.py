"""Widget terminale seriale interattivo live stile Tera Term (VT100/ANSI).

Permette di digitare direttamente nella finestra console carattere per carattere
(Tab, ?, Frecce Su/Giù/Sx/Dx, Backspace, Ctrl+C, Ctrl+Z, Alt+B Break, AltGr),
selezionare per copiare, incollare con tasto destro (con conferma multi-riga),
espandere la console a tutta finestra e salvare i log.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QContextMenuEvent,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QInputMethodEvent,
    QKeyEvent,
    QMouseEvent,
    QTextCharFormat,
    QTextCursor,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.vt100_stream import SgrState, Vt100Parser, encode_key_sequence


_DEFAULT_FG = "#5eead4"
_DEFAULT_BG = "#090d12"
_SYSTEM_INFO_FG = "#7dd3fc"
_SYSTEM_ERR_FG = "#fca5a5"
_DEFAULT_FONT_PT = 10.5

_QT_KEY_NAME_MAP: dict[int, str] = {
    int(Qt.Key.Key_Return): "return",
    int(Qt.Key.Key_Enter): "enter",
    int(Qt.Key.Key_Backspace): "backspace",
    int(Qt.Key.Key_Tab): "tab",
    int(Qt.Key.Key_Backtab): "backtab",
    int(Qt.Key.Key_Escape): "escape",
    int(Qt.Key.Key_Up): "up",
    int(Qt.Key.Key_Down): "down",
    int(Qt.Key.Key_Right): "right",
    int(Qt.Key.Key_Left): "left",
    int(Qt.Key.Key_Home): "home",
    int(Qt.Key.Key_End): "end",
    int(Qt.Key.Key_Insert): "insert",
    int(Qt.Key.Key_Delete): "delete",
    int(Qt.Key.Key_PageUp): "page_up",
    int(Qt.Key.Key_PageDown): "page_down",
    int(Qt.Key.Key_Space): "space",
    int(Qt.Key.Key_F1): "f1",
    int(Qt.Key.Key_F2): "f2",
    int(Qt.Key.Key_F3): "f3",
    int(Qt.Key.Key_F4): "f4",
    int(Qt.Key.Key_F5): "f5",
    int(Qt.Key.Key_F6): "f6",
    int(Qt.Key.Key_F7): "f7",
    int(Qt.Key.Key_F8): "f8",
    int(Qt.Key.Key_F9): "f9",
    int(Qt.Key.Key_F10): "f10",
    int(Qt.Key.Key_F11): "f11",
    int(Qt.Key.Key_F12): "f12",
    int(Qt.Key.Key_BracketLeft): "[",
    int(Qt.Key.Key_Backslash): "\\",
    int(Qt.Key.Key_BracketRight): "]",
    int(Qt.Key.Key_AsciiCircum): "^",
    int(Qt.Key.Key_Underscore): "_",
    int(Qt.Key.Key_At): "@",
    int(Qt.Key.Key_Minus): "-",
    int(Qt.Key.Key_2): "2",
    int(Qt.Key.Key_6): "6",
}

_MODIFIER_ONLY_KEYS = {
    int(Qt.Key.Key_Shift),
    int(Qt.Key.Key_Control),
    int(Qt.Key.Key_Alt),
    int(Qt.Key.Key_AltGr),
    int(Qt.Key.Key_Meta),
    int(Qt.Key.Key_CapsLock),
    int(Qt.Key.Key_NumLock),
    int(Qt.Key.Key_ScrollLock),
}


def _qt_key_to_name(key: int) -> str:
    if key in _QT_KEY_NAME_MAP:
        return _QT_KEY_NAME_MAP[key]
    if int(Qt.Key.Key_A) <= key <= int(Qt.Key.Key_Z):
        return chr(ord("a") + (key - int(Qt.Key.Key_A)))
    return ""


class PasteConfirmDialog(QDialog):
    """Finestra di conferma incolla multi-riga stile Tera Term (modificabile prima dell'invio)."""

    def __init__(
        self,
        text: str,
        default_delay_ms: int = 80,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Incolla nella Console Live (Tera Term)")
        self.setMinimumSize(500, 320)

        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        lines = normalized.splitlines()

        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        info = QLabel(
            f"Stai per incollare {len(lines)} righe nella console live del modem.\n"
            "Puoi rivedere o modificare il testo prima di confermare:"
        )
        info.setWordWrap(True)
        info.setStyleSheet("color: #fbbf24; font-weight: 600;")
        layout.addWidget(info)

        self.editor = QPlainTextEdit()
        self.editor.setObjectName("codeEditor")
        self.editor.setPlainText(normalized)
        layout.addWidget(self.editor, 1)

        opts_row = QHBoxLayout()
        opts_row.addWidget(QLabel("Ritardo tra righe (ms):"))
        self.delay_spin = QSpinBox()
        self.delay_spin.setRange(0, 3000)
        self.delay_spin.setSingleStep(20)
        self.delay_spin.setValue(max(0, int(default_delay_ms)))
        self.delay_spin.setToolTip(
            "Ritardo tra una riga e l'altra per evitare perdita caratteri su cavo console 9600 baud "
            "(0 ms = invio immediato)"
        )
        opts_row.addWidget(self.delay_spin)
        opts_row.addStretch()
        layout.addLayout(opts_row)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_paste = QPushButton("Incolla nella Console")
        btn_paste.setObjectName("primaryButton")
        btn_paste.clicked.connect(self.accept)
        btn_row.addWidget(btn_paste)

        btn_cancel = QPushButton("Annulla")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)
        layout.addLayout(btn_row)

    def get_lines(self) -> list[str]:
        return self.editor.toPlainText().replace("\r\n", "\n").replace("\r", "\n").splitlines()

    def get_delay_ms(self) -> int:
        return int(self.delay_spin.value())


class LiveTerminalEdit(QPlainTextEdit):
    """Area console live stile Tera Term con emulazione VT100/ANSI e input diretto da tastiera."""

    raw_input_requested = Signal(bytes)
    paste_requested = Signal()
    break_requested = Signal()
    status_hint = Signal(str)
    ctrl_c_shortcut_requested = Signal()
    ctrl_z_shortcut_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("terminalOutput")
        self.setReadOnly(False)
        self.setUndoRedoEnabled(False)
        self.setMaximumBlockCount(8000)
        self.setCursorWidth(8)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.setAcceptDrops(False)

        self._font_pt: float = _DEFAULT_FONT_PT
        self._apply_font_size(self._font_pt)

        self.is_connected: bool = False
        self.local_echo: bool = False
        self.right_click_paste: bool = True
        self.auto_copy_selection: bool = True
        self.transmit_newline: str = "\r"
        self.backspace_bytes: bytes = b"\x08"

        self._parser = Vt100Parser()
        self._sgr = SgrState()
        self._term_block: int = 0
        self._term_col: int = 0
        self._suppress_next_context_menu: bool = False

    def _apply_font_size(self, pt: float) -> None:
        self._font_pt = max(7.5, min(22.0, pt))
        font = QFont("Cascadia Mono")
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setFamilies(["Cascadia Mono", "Consolas", "DejaVu Sans Mono", "Courier New"])
        font.setPointSizeF(self._font_pt)
        self.setFont(font)

    def zoom_font(self, delta_pt: float) -> None:
        self._apply_font_size(self._font_pt + delta_pt)

    def reset_font_size(self) -> None:
        self._apply_font_size(_DEFAULT_FONT_PT)

    def set_connected(self, connected: bool) -> None:
        self.is_connected = bool(connected)
        self.setCursorWidth(8 if self.is_connected else 2)

    def clear_terminal(self) -> None:
        self.clear()
        self._parser.reset()
        self._sgr.reset()
        self._term_block = 0
        self._term_col = 0

    def _current_char_format(self) -> QTextCharFormat:
        fmt = QTextCharFormat()
        fg = self._sgr.fg or _DEFAULT_FG
        bg = self._sgr.bg
        if self._sgr.reverse:
            fg, bg = (bg or _DEFAULT_BG), fg
        fmt.setForeground(QColor(fg))
        if bg:
            fmt.setBackground(QColor(bg))
        if self._sgr.bold:
            fmt.setFontWeight(QFont.Weight.Bold)
        return fmt

    def _is_scrolled_near_bottom(self) -> bool:
        sb = self.verticalScrollBar()
        if sb is None:
            return True
        return (sb.maximum() - sb.value()) <= 3

    def _clamp_term_block(self) -> None:
        count = max(1, self.document().blockCount())
        if self._term_block < 0:
            self._term_block = 0
        elif self._term_block >= count:
            self._term_block = count - 1

    def _snap_visible_cursor_to_terminal(self, ensure_visible: bool = True) -> None:
        self._clamp_term_block()
        doc = self.document()
        block = doc.findBlockByNumber(self._term_block)
        if not block.isValid():
            block = doc.lastBlock()
            self._term_block = block.blockNumber()
        col = min(self._term_col, len(block.text()))
        cur = self.textCursor()
        cur.setPosition(block.position() + col)
        self.setTextCursor(cur)
        if ensure_visible:
            self.ensureCursorVisible()

    def _ensure_block_exists(self, cursor: QTextCursor, target_block: int) -> None:
        doc = self.document()
        while doc.blockCount() <= target_block:
            cursor.movePosition(QTextCursor.MoveOperation.End)
            cursor.insertText("\n", QTextCharFormat())
            # Se maximumBlockCount ha troncato in cima, esci per evitare loop infiniti
            if doc.blockCount() >= self.maximumBlockCount() and target_block >= doc.blockCount():
                target_block = doc.blockCount() - 1
                break
        self._term_block = min(target_block, doc.blockCount() - 1)

    def _write_text_at_cursor(self, cursor: QTextCursor, text: str, fmt: QTextCharFormat) -> None:
        if not text:
            return
        self._clamp_term_block()
        doc = self.document()
        block = doc.findBlockByNumber(self._term_block)
        if not block.isValid():
            block = doc.lastBlock()
            self._term_block = block.blockNumber()
        line_len = len(block.text())

        if self._term_col > line_len:
            cursor.setPosition(block.position() + line_len)
            pad_fmt = QTextCharFormat()
            pad_fmt.setForeground(QColor(_DEFAULT_FG))
            cursor.insertText(" " * (self._term_col - line_len), pad_fmt)
            line_len = self._term_col

        cursor.setPosition(block.position() + self._term_col)
        overwrite_len = min(len(text), max(0, line_len - self._term_col))
        if overwrite_len > 0:
            cursor.setPosition(block.position() + self._term_col + overwrite_len, QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(text, fmt)
        self._term_col += len(text)

    def feed_raw(self, data: str) -> None:
        """Elabora dati grezzi VT100/ANSI in ingresso dalla porta COM / Telnet / SSH."""
        if not data:
            return
        events = self._parser.feed(data)
        if not events:
            return

        was_at_bottom = self._is_scrolled_near_bottom()
        has_selection = self.textCursor().hasSelection()

        doc = self.document()
        cur = QTextCursor(doc)
        cur.beginEditBlock()
        try:
            for op, val in events:
                if op == "text":
                    self._write_text_at_cursor(cur, str(val), self._current_char_format())
                elif op == "cr":
                    self._term_col = 0
                elif op == "lf":
                    self._term_col = 0
                    self._ensure_block_exists(cur, self._term_block + 1)
                elif op == "bs":
                    self._term_col = max(0, self._term_col - 1)
                elif op == "tab":
                    next_stop = ((self._term_col // 8) + 1) * 8
                    spaces = next_stop - self._term_col
                    self._write_text_at_cursor(cur, " " * spaces, self._current_char_format())
                elif op == "cuu":
                    self._term_block = max(0, self._term_block - int(val))
                elif op == "cud":
                    self._ensure_block_exists(cur, self._term_block + int(val))
                elif op == "cuf":
                    self._term_col += int(val)
                elif op == "cub":
                    self._term_col = max(0, self._term_col - int(val))
                elif op == "cha":
                    self._term_col = max(0, int(val) - 1)
                elif op == "cup":
                    row_1, col_1 = val
                    # Posizionamento relativo alle ultime 24 righe visibili (o inizio se documento corto)
                    base_row = max(0, doc.blockCount() - 24)
                    target_row = base_row + max(0, int(row_1) - 1)
                    self._ensure_block_exists(cur, target_row)
                    self._term_col = max(0, int(col_1) - 1)
                elif op == "el":
                    self._clamp_term_block()
                    block = doc.findBlockByNumber(self._term_block)
                    if block.isValid():
                        line_len = len(block.text())
                        mode = int(val)
                        if mode == 0 and self._term_col < line_len:
                            cur.setPosition(block.position() + self._term_col)
                            cur.setPosition(block.position() + line_len, QTextCursor.MoveMode.KeepAnchor)
                            cur.removeSelectedText()
                        elif mode == 1:
                            end_col = min(self._term_col + 1, line_len)
                            if end_col > 0:
                                cur.setPosition(block.position())
                                cur.setPosition(block.position() + end_col, QTextCursor.MoveMode.KeepAnchor)
                                cur.insertText(" " * end_col, QTextCharFormat())
                        elif mode == 2 and line_len > 0:
                            cur.setPosition(block.position())
                            cur.setPosition(block.position() + line_len, QTextCursor.MoveMode.KeepAnchor)
                            cur.removeSelectedText()
                elif op == "ed":
                    mode = int(val)
                    if mode in (2, 3):
                        cur.endEditBlock()
                        self.clear()
                        self._term_block = 0
                        self._term_col = 0
                        cur = QTextCursor(self.document())
                        cur.beginEditBlock()
                    elif mode == 0:
                        self._clamp_term_block()
                        block = doc.findBlockByNumber(self._term_block)
                        if block.isValid():
                            pos = block.position() + min(self._term_col, len(block.text()))
                            cur.setPosition(pos)
                            cur.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
                            cur.removeSelectedText()
                elif op == "dch":
                    self._clamp_term_block()
                    block = doc.findBlockByNumber(self._term_block)
                    if block.isValid():
                        line_len = len(block.text())
                        if self._term_col < line_len:
                            del_len = min(int(val), line_len - self._term_col)
                            cur.setPosition(block.position() + self._term_col)
                            cur.setPosition(block.position() + self._term_col + del_len, QTextCursor.MoveMode.KeepAnchor)
                            cur.removeSelectedText()
                elif op == "ich":
                    self._clamp_term_block()
                    block = doc.findBlockByNumber(self._term_block)
                    if block.isValid():
                        line_len = len(block.text())
                        n = int(val)
                        if self._term_col > line_len:
                            cur.setPosition(block.position() + line_len)
                            cur.insertText(" " * (self._term_col - line_len), QTextCharFormat())
                        cur.setPosition(block.position() + self._term_col)
                        cur.insertText(" " * n, self._current_char_format())
                elif op == "ech":
                    self._clamp_term_block()
                    block = doc.findBlockByNumber(self._term_block)
                    if block.isValid():
                        line_len = len(block.text())
                        if self._term_col < line_len:
                            er_len = min(int(val), line_len - self._term_col)
                            cur.setPosition(block.position() + self._term_col)
                            cur.setPosition(block.position() + self._term_col + er_len, QTextCursor.MoveMode.KeepAnchor)
                            cur.insertText(" " * er_len, QTextCharFormat())
                elif op == "sgr":
                    self._sgr.apply(list(val))
        finally:
            cur.endEditBlock()

        if not has_selection and was_at_bottom:
            self._snap_visible_cursor_to_terminal(ensure_visible=True)

    def append_system_message(self, message: str) -> None:
        """Inserisce un messaggio di stato [APP] senza alterare lo stato VT100 del modem."""
        was_at_bottom = self._is_scrolled_near_bottom()
        has_selection = self.textCursor().hasSelection()

        doc = self.document()
        cur = QTextCursor(doc)
        cur.beginEditBlock()
        try:
            self._clamp_term_block()
            block = doc.findBlockByNumber(self._term_block)
            if block.isValid() and (self._term_col > 0 or len(block.text()) > 0):
                self._term_col = 0
                self._ensure_block_exists(cur, self._term_block + 1)

            fmt = QTextCharFormat()
            is_err = "errore" in message.lower() or "fallit" in message.lower()
            fmt.setForeground(QColor(_SYSTEM_ERR_FG if is_err else _SYSTEM_INFO_FG))
            self._write_text_at_cursor(cur, f"[APP] {message}", fmt)
            self._term_col = 0
            self._ensure_block_exists(cur, self._term_block + 1)
        finally:
            cur.endEditBlock()

        if not has_selection and was_at_bottom:
            self._snap_visible_cursor_to_terminal(ensure_visible=True)

    # ---- Intercettazione Tastiera, Mouse, Focus e Clipboard (Stile Tera Term) ----

    def focusNextPrevChild(self, next_child: bool) -> bool:  # type: ignore[override]
        # Mantiene Tab e Shift+Tab dentro la console per l'autocompletamento CLI del router!
        return False

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = int(event.key())
        mods = event.modifiers()
        text = event.text()

        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)

        if key in _MODIFIER_ONLY_KEYS:
            event.accept()
            return

        # Zoom carattere: Ctrl++ / Ctrl+- / Ctrl+0
        if ctrl and not alt:
            if key in (int(Qt.Key.Key_Plus), int(Qt.Key.Key_Equal)):
                self.zoom_font(1.0)
                event.accept()
                return
            if key == int(Qt.Key.Key_Minus) and not shift:
                self.zoom_font(-1.0)
                event.accept()
                return
            if key == int(Qt.Key.Key_0):
                self.reset_font_size()
                event.accept()
                return

        # Copia: Ctrl+Shift+C oppure Ctrl+Insert
        if (ctrl and shift and not alt and key == int(Qt.Key.Key_C)) or (
            ctrl and not alt and not shift and key == int(Qt.Key.Key_Insert)
        ):
            self.copy_selection()
            event.accept()
            return

        # Incolla: Ctrl+Shift+V oppure Shift+Insert
        if (ctrl and shift and not alt and key == int(Qt.Key.Key_V)) or (
            shift and not ctrl and not alt and key == int(Qt.Key.Key_Insert)
        ):
            self.paste_requested.emit()
            event.accept()
            return

        # Scorrimento cronologia schermo: Shift+PageUp / Shift+PageDown
        if shift and not ctrl and not alt and key in (int(Qt.Key.Key_PageUp), int(Qt.Key.Key_PageDown)):
            sb = self.verticalScrollBar()
            if sb is not None:
                step = max(1, sb.pageStep())
                sb.setValue(sb.value() - step if key == int(Qt.Key.Key_PageUp) else sb.value() + step)
            event.accept()
            return

        # Scorciatoia Tera Term: Alt+B -> Invia Break RS-232 / Telnet BRK
        if alt and not ctrl and key == int(Qt.Key.Key_B):
            self.break_requested.emit()
            event.accept()
            return

        # Se disconnesso e l'utente preme Ctrl+C con testo selezionato, copia negli appunti
        if ctrl and not alt and not shift and key == int(Qt.Key.Key_C) and not self.is_connected:
            if self.textCursor().hasSelection():
                self.copy_selection()
                event.accept()
                return

        key_name = _qt_key_to_name(key)
        encoded = encode_key_sequence(
            key_name=key_name,
            text=text,
            ctrl=ctrl,
            alt=alt,
            shift=shift,
            transmit_newline=self.transmit_newline,
            backspace_bytes=self.backspace_bytes,
        )
        if encoded is None:
            event.accept()
            return

        if not self.is_connected:
            self.status_hint.emit("Dispositivo non connesso: premi 'Connetti' per digitare nella console live.")
            event.accept()
            return

        # Quando l'utente digita, riporta la vista al cursore attivo
        self._snap_visible_cursor_to_terminal(ensure_visible=True)

        if self.local_echo:
            self._echo_locally(encoded)

        self.raw_input_requested.emit(encoded)
        event.accept()

    def _echo_locally(self, data: bytes) -> None:
        if data in (b"\r", b"\r\n", b"\n"):
            self.feed_raw("\r\n")
        elif data in (b"\x08", b"\x7f"):
            self.feed_raw("\x08 \x08")
        elif data == b"\x03":
            self.feed_raw("^C\r\n")
        elif data == b"\x1a":
            self.feed_raw("^Z\r\n")
        else:
            decoded = data.decode("utf-8", errors="ignore")
            printable = "".join(ch for ch in decoded if ord(ch) >= 32 or ch == "\t")
            if printable:
                self.feed_raw(printable)

    def inputMethodEvent(self, event: QInputMethodEvent) -> None:
        # Intercetta caratteri composti / accenti IME senza modificare localmente il QPlainTextEdit
        commit = event.commitString()
        if commit:
            if self.is_connected:
                encoded = commit.encode("utf-8")
                self._snap_visible_cursor_to_terminal(ensure_visible=True)
                if self.local_echo:
                    self._echo_locally(encoded)
                self.raw_input_requested.emit(encoded)
            else:
                self.status_hint.emit("Dispositivo non connesso: premi 'Connetti' per digitare nella console live.")
        event.accept()

    def insertFromMimeData(self, source) -> None:  # type: ignore[override]
        self.paste_requested.emit()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        event.ignore()

    def wheelEvent(self, event: QWheelEvent) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta > 0:
                self.zoom_font(1.0)
            elif delta < 0:
                self.zoom_font(-1.0)
            event.accept()
            return
        super().wheelEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            if self.right_click_paste and not shift:
                self._suppress_next_context_menu = True
                self.setFocus()
                self.paste_requested.emit()
                event.accept()
                return
        self._suppress_next_context_menu = False
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton and self._suppress_next_context_menu:
            event.accept()
            return
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            if self.textCursor().hasSelection():
                if self.auto_copy_selection:
                    self.copy_selection(silent_if_empty=True)
            else:
                # Clic semplice per focalizzare la console: riporta il cursore sul prompt live
                self._snap_visible_cursor_to_terminal(ensure_visible=False)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        if self._suppress_next_context_menu:
            self._suppress_next_context_menu = False
            event.accept()
            return

        menu = QMenu(self)
        act_copy = menu.addAction("Copia selezione (Ctrl+Shift+C)")
        act_copy.setEnabled(self.textCursor().hasSelection())
        act_copy.triggered.connect(self.copy_selection)

        act_paste = menu.addAction("Incolla nella console (Ctrl+Shift+V)")
        act_paste.triggered.connect(self.paste_requested.emit)

        act_sel_all = menu.addAction("Seleziona tutto")
        act_sel_all.triggered.connect(self.selectAll)

        menu.addSeparator()
        act_ctrl_c = menu.addAction("Invia Ctrl+C (Interrompi)")
        act_ctrl_c.triggered.connect(self.ctrl_c_shortcut_requested.emit)

        act_ctrl_z = menu.addAction("Invia Ctrl+Z (Esci da config)")
        act_ctrl_z.triggered.connect(self.ctrl_z_shortcut_requested.emit)

        act_brk = menu.addAction("Invia Break (Alt+B)")
        act_brk.triggered.connect(self.break_requested.emit)

        menu.addSeparator()
        act_clear = menu.addAction("Pulisci schermata")
        act_clear.triggered.connect(self.clear_terminal)

        menu.exec(event.globalPos())

    def copy_selection(self, silent_if_empty: bool = False) -> None:
        selected = self.textCursor().selectedText()
        if not selected:
            if not silent_if_empty:
                self.status_hint.emit("Nessun testo selezionato da copiare.")
            return
        # Qt usa U+2029 (Paragraph Separator) dentro selectedText()
        clean = selected.replace("\u2029", "\n")
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(clean)
            self.status_hint.emit("Selezione copiata negli appunti.")


class CommandLineEdit(QLineEdit):
    """Input comando opzionale (riga singola) con cronologia tramite Frecce Su / Giù."""

    command_submitted = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._history: list[str] = []
        self._history_index: int = 0
        self.setPlaceholderText("Comando singolo opzionale + Invio (Frecce Su/Giù cronologia)...")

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
    """Pannello console live stile Tera Term sempre visibile (ed espandibile a tutta finestra)."""

    send_command_requested = Signal(str)
    send_raw_requested = Signal(bytes)
    paste_lines_requested = Signal(list, int)  # lines, delay_ms
    send_ctrl_c_requested = Signal()
    send_enter_requested = Signal()
    send_break_requested = Signal()
    trigger_auto_login_requested = Signal()
    save_device_config_requested = Signal()
    reset_device_requested = Signal()
    force_continue_requested = Signal()
    cancel_script_requested = Signal()
    auto_pager_toggled = Signal(bool)
    expand_toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._default_paste_delay_ms: int = 80
        self._hint_timer = QTimer(self)
        self._hint_timer.setSingleShot(True)
        self._hint_timer.timeout.connect(self._restore_default_hint)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(5)

        # ---- Riga 1: Titolo, stato LIVE, Espandi, Opzioni Tera Term, Pulisci, Esporta ----
        header_top = QHBoxLayout()
        header_top.setSpacing(5)

        title = QLabel("Console Live")
        title.setStyleSheet("font-size: 13px; font-weight: 700; color: #7cc4fa;")
        header_top.addWidget(title)

        self.live_badge = QLabel("○ Offline")
        self.live_badge.setObjectName("liveBadgeOffline")
        self.live_badge.setToolTip("Stato della console interattiva live (stile Tera Term)")
        header_top.addWidget(self.live_badge)

        header_top.addStretch()

        self.btn_expand = QPushButton("Espandi")
        self.btn_expand.setCheckable(True)
        self.btn_expand.setToolTip(
            "Espande la console live a tutta finestra (stile Tera Term) per modifiche manuali comode"
        )
        self.btn_expand.toggled.connect(self._on_expand_toggled)
        header_top.addWidget(self.btn_expand)

        self.btn_options = QPushButton("Opzioni")
        self.btn_options.setToolTip("Impostazioni terminale stile Tera Term (Eco locale, Invio, Backspace, Break, Font)")
        self._options_menu = self._build_options_menu()
        self.btn_options.setMenu(self._options_menu)
        header_top.addWidget(self.btn_options)

        self.btn_clear = QPushButton("Pulisci")
        self.btn_clear.clicked.connect(self.clear_output)
        header_top.addWidget(self.btn_clear)

        self.btn_export = QPushButton("Esporta")
        self.btn_export.setToolTip("Esporta il log della sessione console su file")
        self.btn_export.clicked.connect(self._export_log)
        header_top.addWidget(self.btn_export)
        layout.addLayout(header_top)

        # ---- Riga 2: Azioni rapide console ----
        actions_row = QHBoxLayout()
        actions_row.setSpacing(4)

        self.btn_enter = QPushButton("Invio")
        self.btn_enter.setToolTip("Invia un ritorno a capo per risvegliare il prompt del router")
        self.btn_enter.clicked.connect(self._emit_enter_and_focus)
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
        self.btn_ctrl_c.clicked.connect(self._emit_ctrl_c_and_focus)
        actions_row.addWidget(self.btn_ctrl_c)

        self.btn_ctrl_z = QPushButton("Ctrl+Z")
        self.btn_ctrl_z.setToolTip("Invia Ctrl+Z (esce subito dalla modalità configurazione Cisco/Huawei/Aethra)")
        self.btn_ctrl_z.clicked.connect(self._emit_ctrl_z_and_focus)
        actions_row.addWidget(self.btn_ctrl_z)

        self.btn_paste = QPushButton("Incolla")
        self.btn_paste.setToolTip(
            "Incolla gli appunti nella console live (con conferma per blocchi multi-riga, come Tera Term)"
        )
        self.btn_paste.clicked.connect(self._handle_paste_request)
        actions_row.addWidget(self.btn_paste)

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

        # ---- Barra attesa trasferimento / operazione sul modem ----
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

        # ---- Schermata Terminale Live (Tera Term) ----
        self.output = LiveTerminalEdit()
        self.output.raw_input_requested.connect(self.send_raw_requested.emit)
        self.output.paste_requested.connect(self._handle_paste_request)
        self.output.break_requested.connect(self.send_break_requested.emit)
        self.output.status_hint.connect(self._show_temporary_hint)
        self.output.ctrl_c_shortcut_requested.connect(self._emit_ctrl_c_and_focus)
        self.output.ctrl_z_shortcut_requested.connect(self._emit_ctrl_z_and_focus)
        layout.addWidget(self.output, 1)

        # ---- Barra suggerimenti live compatta ----
        self.live_hint_label = QLabel()
        self.live_hint_label.setObjectName("hintLabel")
        self.live_hint_label.setWordWrap(False)
        layout.addWidget(self.live_hint_label)
        self._restore_default_hint()

        # ---- Barra comando singolo opzionale (nascosta di default, attivabile da Opzioni) ----
        self.cmd_bar_widget = QWidget()
        input_row = QHBoxLayout(self.cmd_bar_widget)
        input_row.setContentsMargins(0, 0, 0, 0)
        input_row.setSpacing(5)
        self.cmd_input = CommandLineEdit()
        self.cmd_input.command_submitted.connect(self.send_command_requested.emit)
        input_row.addWidget(self.cmd_input, 1)

        self.btn_send = QPushButton("Invia")
        self.btn_send.setObjectName("primaryButton")
        self.btn_send.clicked.connect(self._submit_from_button)
        input_row.addWidget(self.btn_send)
        self.cmd_bar_widget.setVisible(False)
        layout.addWidget(self.cmd_bar_widget)

    def _build_options_menu(self) -> QMenu:
        menu = QMenu(self)

        self.act_local_echo = QAction("Eco locale (Local Echo)", self)
        self.act_local_echo.setCheckable(True)
        self.act_local_echo.setChecked(False)
        self.act_local_echo.toggled.connect(self._on_local_echo_toggled)
        menu.addAction(self.act_local_echo)

        self.act_auto_pager = QAction("Auto-avanzamento --More--", self)
        self.act_auto_pager.setCheckable(True)
        self.act_auto_pager.setChecked(True)
        self.act_auto_pager.toggled.connect(self.auto_pager_toggled.emit)
        menu.addAction(self.act_auto_pager)

        self.act_right_paste = QAction("Tasto destro = Incolla (Tera Term)", self)
        self.act_right_paste.setCheckable(True)
        self.act_right_paste.setChecked(True)
        self.act_right_paste.toggled.connect(self._on_right_paste_toggled)
        menu.addAction(self.act_right_paste)

        self.act_auto_copy = QAction("Copia automatica alla selezione", self)
        self.act_auto_copy.setCheckable(True)
        self.act_auto_copy.setChecked(True)
        self.act_auto_copy.toggled.connect(self._on_auto_copy_toggled)
        menu.addAction(self.act_auto_copy)

        menu.addSeparator()

        nl_group = QActionGroup(self)
        nl_group.setExclusive(True)
        self.act_nl_cr = QAction("Invio (Enter): CR (\\r) [Tera Term]", self)
        self.act_nl_cr.setCheckable(True)
        self.act_nl_cr.setChecked(True)
        self.act_nl_cr.triggered.connect(lambda: self._set_transmit_newline("\r"))
        nl_group.addAction(self.act_nl_cr)
        menu.addAction(self.act_nl_cr)

        self.act_nl_crlf = QAction("Invio (Enter): CR+LF (\\r\\n)", self)
        self.act_nl_crlf.setCheckable(True)
        self.act_nl_crlf.triggered.connect(lambda: self._set_transmit_newline("\r\n"))
        nl_group.addAction(self.act_nl_crlf)
        menu.addAction(self.act_nl_crlf)

        menu.addSeparator()

        bs_group = QActionGroup(self)
        bs_group.setExclusive(True)
        self.act_bs_08 = QAction("Backspace: BS (0x08) [Tera Term]", self)
        self.act_bs_08.setCheckable(True)
        self.act_bs_08.setChecked(True)
        self.act_bs_08.triggered.connect(lambda: self._set_backspace_bytes(b"\x08"))
        bs_group.addAction(self.act_bs_08)
        menu.addAction(self.act_bs_08)

        self.act_bs_7f = QAction("Backspace: DEL (0x7F)", self)
        self.act_bs_7f.setCheckable(True)
        self.act_bs_7f.triggered.connect(lambda: self._set_backspace_bytes(b"\x7f"))
        bs_group.addAction(self.act_bs_7f)
        menu.addAction(self.act_bs_7f)

        menu.addSeparator()

        act_break = QAction("Invia Break RS-232 / Telnet (Alt+B)", self)
        act_break.triggered.connect(self.send_break_requested.emit)
        menu.addAction(act_break)

        act_ctrl_z = QAction("Invia Ctrl+Z (Esci da config)", self)
        act_ctrl_z.triggered.connect(self._emit_ctrl_z_and_focus)
        menu.addAction(act_ctrl_z)

        menu.addSeparator()

        self.act_show_cmd_bar = QAction("Mostra barra comando singolo", self)
        self.act_show_cmd_bar.setCheckable(True)
        self.act_show_cmd_bar.setChecked(False)
        self.act_show_cmd_bar.toggled.connect(self._on_show_cmd_bar_toggled)
        menu.addAction(self.act_show_cmd_bar)

        menu.addSeparator()

        act_zoom_in = QAction("Carattere più grande (Ctrl++)", self)
        act_zoom_in.triggered.connect(lambda: self.output.zoom_font(1.0))
        menu.addAction(act_zoom_in)

        act_zoom_out = QAction("Carattere più piccolo (Ctrl+-)", self)
        act_zoom_out.triggered.connect(lambda: self.output.zoom_font(-1.0))
        menu.addAction(act_zoom_out)

        act_zoom_reset = QAction("Ripristina dimensione carattere (Ctrl+0)", self)
        act_zoom_reset.triggered.connect(lambda: self.output.reset_font_size())
        menu.addAction(act_zoom_reset)

        return menu

    # ---- Azioni / Opzioni ----

    def _on_expand_toggled(self, expanded: bool) -> None:
        self.btn_expand.setText("Riduci" if expanded else "Espandi")
        self.expand_toggled.emit(expanded)
        self.focus_terminal()

    def _on_local_echo_toggled(self, checked: bool) -> None:
        self.output.local_echo = checked
        self._show_temporary_hint(f"Eco locale {'attivato' if checked else 'disattivato'}.")

    def _on_right_paste_toggled(self, checked: bool) -> None:
        self.output.right_click_paste = checked
        self._restore_default_hint()

    def _on_auto_copy_toggled(self, checked: bool) -> None:
        self.output.auto_copy_selection = checked
        self._restore_default_hint()

    def _set_transmit_newline(self, nl: str) -> None:
        self.output.transmit_newline = nl
        label = "CR+LF" if nl == "\r\n" else "CR"
        self._show_temporary_hint(f"Invio (Enter) impostato su {label}.")

    def _set_backspace_bytes(self, seq: bytes) -> None:
        self.output.backspace_bytes = seq
        label = "DEL (0x7F)" if seq == b"\x7f" else "BS (0x08)"
        self._show_temporary_hint(f"Backspace impostato su {label}.")

    def _on_show_cmd_bar_toggled(self, visible: bool) -> None:
        self.cmd_bar_widget.setVisible(visible)
        if visible:
            self.cmd_input.setFocus()
        else:
            self.focus_terminal()

    def _emit_enter_and_focus(self) -> None:
        self.send_enter_requested.emit()
        self.focus_terminal()

    def _emit_ctrl_c_and_focus(self) -> None:
        self.send_ctrl_c_requested.emit()
        self.focus_terminal()

    def _emit_ctrl_z_and_focus(self) -> None:
        if not self.output.is_connected:
            self._show_temporary_hint("Dispositivo non connesso: premi 'Connetti' prima di inviare Ctrl+Z.")
            return
        self.send_raw_requested.emit(b"\x1a")
        self.focus_terminal()

    def _handle_paste_request(self) -> None:
        cb = QApplication.clipboard()
        if cb is None:
            return
        text = cb.text()
        if not text:
            self._show_temporary_hint("Appunti vuoti: nessun testo da incollare.")
            return

        if not self.output.is_connected:
            self._show_temporary_hint("Dispositivo non connesso: premi 'Connetti' prima di incollare.")
            return

        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        has_newlines = "\n" in normalized

        if not has_newlines:
            # Singola riga senza ritorno a capo: incolla live immediato come in Tera Term
            payload = normalized.encode("utf-8")
            if self.output.local_echo:
                self.output.feed_raw(normalized)
            self.send_raw_requested.emit(payload)
            self.focus_terminal()
            return

        # Blocco multi-riga (o con Invio finale): finestra di conferma stile Tera Term
        dlg = PasteConfirmDialog(
            text=normalized,
            default_delay_ms=self._default_paste_delay_ms,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            self.focus_terminal()
            return

        lines = dlg.get_lines()
        if not lines:
            self.focus_terminal()
            return
        delay_ms = dlg.get_delay_ms()
        self._default_paste_delay_ms = delay_ms
        self.paste_lines_requested.emit(lines, delay_ms)
        self.focus_terminal()

    def _submit_from_button(self) -> None:
        cmd = self.cmd_input.text()
        self.cmd_input.clear()
        self.send_command_requested.emit(cmd)

    def _show_temporary_hint(self, text: str) -> None:
        self.live_hint_label.setText(text)
        self._hint_timer.start(3200)

    def _restore_default_hint(self) -> None:
        if self.output.is_connected:
            paste_hint = "Tasto dx=Incolla" if self.output.right_click_paste else "Ctrl+Shift+V=Incolla"
            self.live_hint_label.setText(
                f"LIVE (Tera Term): digita direttamente (Tab, ?, Frecce, Ctrl+C/Z, Alt+B) • {paste_hint}"
            )
        else:
            self.live_hint_label.setText(
                "Console Live pronta: connetti il modem per digitare direttamente come su Tera Term."
            )

    # ---- API pubblica usata da MainWindow ----

    def set_connected(self, connected: bool) -> None:
        self.output.set_connected(connected)
        if connected:
            self.live_badge.setText("● LIVE")
            self.live_badge.setObjectName("liveBadgeOnline")
        else:
            self.live_badge.setText("○ Offline")
            self.live_badge.setObjectName("liveBadgeOffline")
        self.live_badge.style().unpolish(self.live_badge)
        self.live_badge.style().polish(self.live_badge)
        self._restore_default_hint()

    def set_default_paste_delay_ms(self, delay_ms: int) -> None:
        self._default_paste_delay_ms = max(0, int(delay_ms))

    def is_auto_pager_enabled(self) -> bool:
        return self.act_auto_pager.isChecked()

    def focus_terminal(self) -> None:
        self.output.setFocus(Qt.FocusReason.OtherFocusReason)

    def append_raw_output(self, raw_text: str) -> None:
        self.output.feed_raw(raw_text)

    def append_output(self, text: str) -> None:
        self.output.feed_raw(text)

    def append_system_message(self, message: str) -> None:
        self.output.append_system_message(message)

    def set_wait_state(self, waiting: bool, message: str = "") -> None:
        if waiting:
            self.wait_label.setText(
                f"⏳ {message}" if message else "⏳ In attesa completamento operazione sul modem..."
            )
            self.wait_banner.setVisible(True)
        else:
            self.wait_banner.setVisible(False)

    def clear_output(self) -> None:
        self.output.clear_terminal()
        self.focus_terminal()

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
