"""Test per parser VT100/ANSI, codificatore tasti Tera Term, simulatore live e TerminalWidget."""

from __future__ import annotations

import os
import time
import unittest

from app.models import ConnectionSettings
from app.serial_engine import SerialConsoleEngine, VIRTUAL_PORT_ID
from app.vt100_stream import Vt100Parser, Vt100TextBuffer, encode_key_sequence


class TestVt100StreamAndKeys(unittest.TestCase):
    def test_backspace_and_erase_in_line(self) -> None:
        buf = Vt100TextBuffer()
        buf.feed("Router# shw")
        # Backspace classico router: \x08 \x08 + correzione
        buf.feed("\x08 \x08ow ip")
        self.assertEqual(buf.get_text(), "Router# show ip")

        # Backspace + CSI K (cancella fino a fine riga)
        buf.feed("\x08\x08\x1b[Kver")
        self.assertEqual(buf.get_text(), "Router# show ver")

    def test_carriage_return_overwrites_line_without_extra_newlines(self) -> None:
        buf = Vt100TextBuffer()
        buf.feed("Copy: 10%")
        buf.feed("\rCopy: 50%")
        buf.feed("\rCopy: 100% [OK]\r\n<Huawei>")
        self.assertEqual(buf.get_text(), "Copy: 100% [OK]\n<Huawei>")

    def test_more_prompt_erasure_and_history_recall(self) -> None:
        buf = Vt100TextBuffer()
        buf.feed("interface Vlan1\r\n --More-- ")
        buf.feed("\r          \r ip address 192.168.1.1 255.255.255.0\r\n")
        buf.feed("Router# show running-config")
        buf.feed("\rRouter# enable\x1b[K")
        self.assertEqual(
            buf.get_text(),
            "interface Vlan1\n ip address 192.168.1.1 255.255.255.0\nRouter# enable",
        )

    def test_split_escape_sequences_byte_by_byte(self) -> None:
        buf = Vt100TextBuffer()
        stream = "\x1b]0;Router SSH\x07\x1b[?25h\x1b[1;32m<Huawei>\x1b[0m sys\x08\x08\x08\x1b[Kdisplay ver"
        for ch in stream:
            buf.feed(ch)
        self.assertEqual(buf.get_text(), "<Huawei> display ver")
        self.assertIsNone(buf.sgr.fg)
        self.assertFalse(buf.sgr.bold)

    def test_clear_screen_and_inline_edit_csi(self) -> None:
        buf = Vt100TextBuffer()
        buf.feed("vecchia riga 1\r\nvecchia riga 2")
        buf.feed("\x1b[2J\x1b[HRouter# abcde")
        # Torna indietro di 3, cancella 1 char ('c'), inserisci 1 spazio e scrivi 'X'
        buf.feed("\x1b[3D\x1b[1P\x1b[1@X")
        self.assertEqual(buf.get_text(), "Router# abXde")

    def test_key_encoding_teraterm_and_italian_altgr(self) -> None:
        # Invio e Backspace stile Tera Term
        self.assertEqual(encode_key_sequence("return", "\r"), b"\r")
        self.assertEqual(encode_key_sequence("return", "\r", transmit_newline="\r\n"), b"\r\n")
        self.assertEqual(encode_key_sequence("backspace"), b"\x08")
        self.assertEqual(encode_key_sequence("backspace", backspace_bytes=b"\x7f"), b"\x7f")

        # Tab, ?, Frecce, Escape
        self.assertEqual(encode_key_sequence("tab", "\t"), b"\t")
        self.assertEqual(encode_key_sequence("", "?"), b"?")
        self.assertEqual(encode_key_sequence("up"), b"\x1b[A")
        self.assertEqual(encode_key_sequence("down"), b"\x1b[B")
        self.assertEqual(encode_key_sequence("right"), b"\x1b[C")
        self.assertEqual(encode_key_sequence("left"), b"\x1b[D")
        self.assertEqual(encode_key_sequence("escape"), b"\x1b")

        # Ctrl+C, Ctrl+Z, Ctrl+U, Ctrl+Shift+6 (Cisco escape)
        self.assertEqual(encode_key_sequence("c", ctrl=True), b"\x03")
        self.assertEqual(encode_key_sequence("z", ctrl=True), b"\x1a")
        self.assertEqual(encode_key_sequence("u", ctrl=True), b"\x15")
        self.assertEqual(encode_key_sequence("6", ctrl=True, shift=True), b"\x1e")

        # AltGr italiano su Windows (Qt segnala Ctrl+Alt insieme al carattere)
        for ch in ("@", "#", "[", "]", "{", "}"):
            self.assertEqual(encode_key_sequence("", ch, ctrl=True, alt=True), ch.encode("utf-8"))


class TestLiveSimulatorAndRawCallback(unittest.TestCase):
    def test_live_char_by_char_typing_tab_help_history_and_break(self) -> None:
        clean_chunks: list[str] = []
        raw_chunks: list[str] = []
        engine = SerialConsoleEngine(on_data=clean_chunks.append, on_raw_data=raw_chunks.append)
        try:
            engine.connect(ConnectionSettings(port=VIRTUAL_PORT_ID, auto_login=False))
            time.sleep(0.15)

            # Digitazione live carattere per carattere + backspace + Tab completamento
            engine.send_raw(b"enx\x08\t\r")
            time.sleep(0.15)
            # Entra in config e poi esci con Ctrl+Z
            engine.send_raw(b"conf t\r")
            time.sleep(0.15)
            engine.send_raw(b"\x1a")
            time.sleep(0.15)
            # Help inline '?'
            engine.send_raw(b"?")
            time.sleep(0.15)
            # Freccia Su per richiamare cronologia (emette sequenza ANSI \x1b[K sul raw stream!)
            engine.send_raw(b"\x1b[A")
            time.sleep(0.15)
            # Segnale Break
            engine.send_break()
            time.sleep(0.15)

            raw_all = "".join(raw_chunks)
            clean_all = "".join(clean_chunks)
            self.assertIn("\x1b[K", raw_all)
            self.assertNotIn("\x1b[K", clean_all)
            self.assertIn("Comandi simulatore disponibili", clean_all)
            self.assertIn("^Z", clean_all)
            self.assertIn("[BREAK]", clean_all)
            self.assertIn("Router-Lab#", clean_all)
        finally:
            engine.disconnect()


class TestTerminalWidgetHeadless(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def test_live_terminal_widget_vt100_and_keypresses(self) -> None:
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from app.ui.terminal_widget import TerminalWidget

        widget = TerminalWidget()
        widget.set_connected(True)

        # Tab non deve spostare il focus fuori dalla console
        self.assertFalse(widget.output.focusNextPrevChild(True))

        # Rendering VT100 reale (colori, backspace, \r + \x1b[K)
        widget.append_raw_output("\x1b[32mRouter#\x1b[0m shw\x08 \x08ow ip\r\n")
        widget.append_raw_output("10%\r100% OK\r\nRouter# old\rRouter# new\x1b[K")
        text = widget.get_text()
        self.assertEqual(text, "Router# show ip\n100% OK\nRouter# new")

        sent_raw: list[bytes] = []
        breaks: list[bool] = []
        widget.send_raw_requested.connect(sent_raw.append)
        widget.send_break_requested.connect(lambda: breaks.append(True))

        def press(key: Qt.Key, mods: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier, ch: str = "") -> None:
            ev = QKeyEvent(QEvent.Type.KeyPress, key, mods, ch)
            widget.output.keyPressEvent(ev)

        press(Qt.Key.Key_Question, Qt.KeyboardModifier.ShiftModifier, "?")
        press(Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier, "\t")
        press(Qt.Key.Key_Backspace)
        press(Qt.Key.Key_Up)
        press(Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        press(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        press(Qt.Key.Key_At, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier, "@")
        press(Qt.Key.Key_B, Qt.KeyboardModifier.AltModifier, "b")

        self.assertEqual(
            sent_raw,
            [b"?", b"\t", b"\x08", b"\x1b[A", b"\x03", b"\x1a", b"@"],
        )
        self.assertEqual(breaks, [True])


if __name__ == "__main__":
    unittest.main()
