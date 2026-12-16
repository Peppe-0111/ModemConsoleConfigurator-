"""Parser stream VT100/ANSI e codificatore tasti stile Tera Term.

Modulo pure-Python (senza dipendenze Qt) per gestire in modo deterministico e testabile:
- Sequenze di controllo seriali/Telnet/SSH (CR, LF, BS, TAB, BEL)
- Sequenze ANSI/VT100 CSI (movimento cursore, cancellazione riga/schermo, colori SGR)
- Sequenze spezzate su più pacchetti di lettura seriale
- Mappatura tasti tastiera (inclusi AltGr italiano, Tab, Frecce, Ctrl+A..Z, Ctrl+Shift+6 Cisco)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


# Tavolozza colori ANSI leggibile su sfondo scuro stile Tera Term
ANSI_FG_COLORS: dict[int, str] = {
    30: "#475569",  # nero (grigio leggibile)
    31: "#f87171",  # rosso
    32: "#4ade80",  # verde
    33: "#fbbf24",  # giallo
    34: "#60a5fa",  # blu
    35: "#c084fc",  # magenta
    36: "#22d3ee",  # ciano
    37: "#e2e8f0",  # bianco
    90: "#64748b",  # grigio chiaro
    91: "#fca5a5",  # rosso brillante
    92: "#86efac",  # verde brillante
    93: "#fde047",  # giallo brillante
    94: "#93c5fd",  # blu brillante
    95: "#d8b4fe",  # magenta brillante
    96: "#67e8f9",  # ciano brillante
    97: "#ffffff",  # bianco brillante
}

ANSI_BG_COLORS: dict[int, str] = {
    40: "#0f172a",
    41: "#7f1d1d",
    42: "#14532d",
    43: "#78350f",
    44: "#1e3a8a",
    45: "#581c87",
    46: "#164e63",
    47: "#334155",
    100: "#334155",
    101: "#991b1b",
    102: "#166534",
    103: "#92400e",
    104: "#1d4ed8",
    105: "#6b21a8",
    106: "#155e75",
    107: "#475569",
}


@dataclass
class SgrState:
    """Stato corrente di formattazione ANSI SGR (colori e grassetto)."""

    fg: str | None = None
    bg: str | None = None
    bold: bool = False
    reverse: bool = False

    def reset(self) -> None:
        self.fg = None
        self.bg = None
        self.bold = False
        self.reverse = False

    def apply(self, params: list[int]) -> None:
        if not params:
            self.reset()
            return
        i = 0
        n = len(params)
        while i < n:
            code = params[i]
            if code == 0:
                self.reset()
            elif code == 1:
                self.bold = True
            elif code in (21, 22):
                self.bold = False
            elif code == 7:
                self.reverse = True
            elif code == 27:
                self.reverse = False
            elif code == 39:
                self.fg = None
            elif code == 49:
                self.bg = None
            elif code in ANSI_FG_COLORS:
                self.fg = ANSI_FG_COLORS[code]
            elif code in ANSI_BG_COLORS:
                self.bg = ANSI_BG_COLORS[code]
            elif code in (38, 48) and i + 1 < n:
                # 256-color / truecolor: salta i parametri estesi in modo pulito
                mode = params[i + 1]
                if mode == 5 and i + 2 < n:
                    i += 2
                elif mode == 2 and i + 4 < n:
                    r, g, b = params[i + 2], params[i + 3], params[i + 4]
                    hex_col = f"#{r & 0xFF:02x}{g & 0xFF:02x}{b & 0xFF:02x}"
                    if code == 38:
                        self.fg = hex_col
                    else:
                        self.bg = hex_col
                    i += 4
            i += 1


class Vt100Parser:
    """Parser stateful per stream VT100/ANSI.

    Gestisce sequenze spezzate tra più chunk seriali ed emette una lista di tuple
    `(operazione, valore)`:
      - ("text", str)
      - ("cr", None)
      - ("lf", None)
      - ("bs", None)
      - ("tab", None)
      - ("bel", None)
      - ("cuu", int)  # cursore su
      - ("cud", int)  # cursore giù
      - ("cuf", int)  # cursore destra
      - ("cub", int)  # cursore sinistra
      - ("cha", int)  # colonna assoluta (1-based)
      - ("cup", (row, col))  # posizione assoluta (1-based)
      - ("el", int)   # cancella in riga (0=fino a fine, 1=da inizio, 2=tutta)
      - ("ed", int)   # cancella schermo (0=fino a fine, 1=da inizio, 2/3=tutto)
      - ("dch", int)  # elimina N caratteri
      - ("ich", int)  # inserisci N spazi
      - ("ech", int)  # sovrascrivi N caratteri con spazi
      - ("sgr", list[int])
    """

    _STATE_NORMAL = 0
    _STATE_ESC = 1
    _STATE_CSI = 2
    _STATE_OSC = 3
    _STATE_OSC_ESC = 4
    _STATE_CHARSET = 5

    def __init__(self) -> None:
        self._state: int = self._STATE_NORMAL
        self._csi_buf: str = ""
        self._osc_len: int = 0

    def reset(self) -> None:
        self._state = self._STATE_NORMAL
        self._csi_buf = ""
        self._osc_len = 0

    def feed(self, data: str) -> list[tuple[str, Any]]:
        events: list[tuple[str, Any]] = []
        text_buf: list[str] = []

        def flush_text() -> None:
            if text_buf:
                events.append(("text", "".join(text_buf)))
                text_buf.clear()

        for ch in data:
            st = self._state

            if st == self._STATE_NORMAL:
                code = ord(ch)
                if ch == "\x1b":
                    flush_text()
                    self._state = self._STATE_ESC
                elif ch == "\r":
                    flush_text()
                    events.append(("cr", None))
                elif ch == "\n":
                    flush_text()
                    events.append(("lf", None))
                elif ch == "\x08":
                    flush_text()
                    events.append(("bs", None))
                elif ch == "\t":
                    flush_text()
                    events.append(("tab", None))
                elif ch == "\x07":
                    flush_text()
                    events.append(("bel", None))
                elif ch in ("\x0b", "\x0c"):
                    # VT / FF trattati come avanzamento riga
                    flush_text()
                    events.append(("lf", None))
                elif code < 32 or code == 127:
                    # Ignora NUL, DEL e altri caratteri di controllo non stampabili
                    continue
                else:
                    text_buf.append(ch)
                continue

            if st == self._STATE_ESC:
                if ch == "[":
                    self._csi_buf = ""
                    self._state = self._STATE_CSI
                elif ch == "]":
                    self._osc_len = 0
                    self._state = self._STATE_OSC
                elif ch in ("(", ")", "*", "+"):
                    self._state = self._STATE_CHARSET
                elif ch == "M":
                    events.append(("cuu", 1))
                    self._state = self._STATE_NORMAL
                elif ch == "D":
                    events.append(("lf", None))
                    self._state = self._STATE_NORMAL
                elif ch == "E":
                    events.append(("cr", None))
                    events.append(("lf", None))
                    self._state = self._STATE_NORMAL
                elif ch == "c":
                    events.append(("sgr", [0]))
                    events.append(("ed", 2))
                    events.append(("cup", (1, 1)))
                    self._state = self._STATE_NORMAL
                else:
                    self._state = self._STATE_NORMAL
                continue

            if st == self._STATE_CHARSET:
                self._state = self._STATE_NORMAL
                continue

            if st == self._STATE_OSC:
                if ch == "\x07":
                    self._state = self._STATE_NORMAL
                elif ch == "\x1b":
                    self._state = self._STATE_OSC_ESC
                else:
                    self._osc_len += 1
                    if self._osc_len > 512:
                        self._state = self._STATE_NORMAL
                continue

            if st == self._STATE_OSC_ESC:
                if ch == "\\":
                    self._state = self._STATE_NORMAL
                elif ch == "[":
                    self._csi_buf = ""
                    self._state = self._STATE_CSI
                else:
                    self._state = self._STATE_NORMAL
                continue

            if st == self._STATE_CSI:
                code = ord(ch)
                if 0x20 <= code <= 0x3F:
                    if len(self._csi_buf) < 64:
                        self._csi_buf += ch
                    else:
                        self._state = self._STATE_NORMAL
                        self._csi_buf = ""
                elif 0x40 <= code <= 0x7E:
                    self._emit_csi(ch, self._csi_buf, events)
                    self._csi_buf = ""
                    self._state = self._STATE_NORMAL
                elif ch == "\x1b":
                    self._csi_buf = ""
                    self._state = self._STATE_ESC
                elif ch == "\r":
                    events.append(("cr", None))
                elif ch == "\n":
                    events.append(("lf", None))
                elif ch == "\x08":
                    events.append(("bs", None))
                else:
                    self._csi_buf = ""
                    self._state = self._STATE_NORMAL

        flush_text()
        return events

    @staticmethod
    def _parse_params(raw: str) -> list[int]:
        if not raw:
            return []
        out: list[int] = []
        for part in raw.split(";"):
            part = part.strip()
            if not part:
                out.append(0)
            elif part.isdigit():
                out.append(int(part))
            else:
                out.append(0)
        return out

    def _emit_csi(self, final: str, raw_params: str, events: list[tuple[str, Any]]) -> None:
        # Ignora sequenze private (?25h, ?25l, >c, ecc.) senza sporcare il terminale
        if raw_params and raw_params[0] in ("?", ">", "<", "="):
            return

        # Rimuove eventuali byte intermedi non numerici (es. spazio prima di 'q')
        clean_params = "".join(c for c in raw_params if c.isdigit() or c == ";")
        params = self._parse_params(clean_params)

        def p_default(idx: int, default: int) -> int:
            if idx < len(params) and params[idx] > 0:
                return params[idx]
            return default

        if final == "A":
            events.append(("cuu", p_default(0, 1)))
        elif final == "B":
            events.append(("cud", p_default(0, 1)))
        elif final == "C":
            events.append(("cuf", p_default(0, 1)))
        elif final == "D":
            events.append(("cub", p_default(0, 1)))
        elif final in ("G", "`"):
            events.append(("cha", p_default(0, 1)))
        elif final in ("H", "f"):
            events.append(("cup", (p_default(0, 1), p_default(1, 1))))
        elif final == "K":
            mode = params[0] if params else 0
            events.append(("el", mode))
        elif final == "J":
            mode = params[0] if params else 0
            events.append(("ed", mode))
        elif final == "P":
            events.append(("dch", p_default(0, 1)))
        elif final == "@":
            events.append(("ich", p_default(0, 1)))
        elif final == "X":
            events.append(("ech", p_default(0, 1)))
        elif final == "m":
            events.append(("sgr", params if params else [0]))


class Vt100TextBuffer:
    """Buffer testuale VT100 leggero (usato per test e verifica del rendering cursore)."""

    def __init__(self, max_lines: int = 8000) -> None:
        self.max_lines = max_lines
        self.lines: list[str] = [""]
        self.row: int = 0
        self.col: int = 0
        self.parser = Vt100Parser()
        self.sgr = SgrState()

    def clear(self) -> None:
        self.lines = [""]
        self.row = 0
        self.col = 0
        self.sgr.reset()
        self.parser.reset()

    def feed(self, data: str) -> None:
        for op, val in self.parser.feed(data):
            self.apply_event(op, val)

    def apply_event(self, op: str, val: Any) -> None:
        if op == "text":
            s = str(val)
            line = self.lines[self.row]
            if self.col > len(line):
                line = line + (" " * (self.col - len(line)))
            end = self.col + len(s)
            self.lines[self.row] = line[: self.col] + s + line[end:]
            self.col = end
        elif op == "cr":
            self.col = 0
        elif op == "lf":
            self.row += 1
            self.col = 0
            if self.row >= len(self.lines):
                self.lines.append("")
                if len(self.lines) > self.max_lines:
                    overflow = len(self.lines) - self.max_lines
                    del self.lines[:overflow]
                    self.row = max(0, self.row - overflow)
        elif op == "bs":
            self.col = max(0, self.col - 1)
        elif op == "tab":
            next_stop = ((self.col // 8) + 1) * 8
            spaces = next_stop - self.col
            self.apply_event("text", " " * spaces)
        elif op == "cuu":
            self.row = max(0, self.row - int(val))
        elif op == "cud":
            target = self.row + int(val)
            while len(self.lines) <= target:
                self.lines.append("")
            self.row = target
        elif op == "cuf":
            self.col += int(val)
        elif op == "cub":
            self.col = max(0, self.col - int(val))
        elif op == "cha":
            self.col = max(0, int(val) - 1)
        elif op == "cup":
            r, c = val
            target_r = max(0, int(r) - 1)
            while len(self.lines) <= target_r:
                self.lines.append("")
            self.row = target_r
            self.col = max(0, int(c) - 1)
        elif op == "el":
            line = self.lines[self.row]
            mode = int(val)
            if mode == 0:
                self.lines[self.row] = line[: self.col]
            elif mode == 1:
                prefix_len = min(self.col + 1, len(line))
                self.lines[self.row] = (" " * prefix_len) + line[prefix_len:]
            elif mode == 2:
                self.lines[self.row] = ""
        elif op == "ed":
            mode = int(val)
            if mode in (2, 3):
                self.lines = [""]
                self.row = 0
                self.col = 0
            elif mode == 0:
                self.lines[self.row] = self.lines[self.row][: self.col]
                del self.lines[self.row + 1 :]
        elif op == "dch":
            n = int(val)
            line = self.lines[self.row]
            if self.col < len(line):
                self.lines[self.row] = line[: self.col] + line[self.col + n :]
        elif op == "ich":
            n = int(val)
            line = self.lines[self.row]
            if self.col > len(line):
                line = line + (" " * (self.col - len(line)))
            self.lines[self.row] = line[: self.col] + (" " * n) + line[self.col :]
        elif op == "ech":
            n = int(val)
            line = self.lines[self.row]
            if self.col < len(line):
                end = min(len(line), self.col + n)
                self.lines[self.row] = line[: self.col] + (" " * (end - self.col)) + line[end:]
        elif op == "sgr":
            self.sgr.apply(list(val))

    def get_text(self) -> str:
        return "\n".join(self.lines)


_SPECIAL_KEY_SEQUENCES: dict[str, bytes] = {
    "tab": b"\t",
    "backtab": b"\x1b[Z",
    "escape": b"\x1b",
    "up": b"\x1b[A",
    "down": b"\x1b[B",
    "right": b"\x1b[C",
    "left": b"\x1b[D",
    "home": b"\x1b[H",
    "end": b"\x1b[F",
    "insert": b"\x1b[2~",
    "delete": b"\x1b[3~",
    "page_up": b"\x1b[5~",
    "page_down": b"\x1b[6~",
    "f1": b"\x1bOP",
    "f2": b"\x1bOQ",
    "f3": b"\x1bOR",
    "f4": b"\x1bOS",
    "f5": b"\x1b[15~",
    "f6": b"\x1b[17~",
    "f7": b"\x1b[18~",
    "f8": b"\x1b[19~",
    "f9": b"\x1b[20~",
    "f10": b"\x1b[21~",
    "f11": b"\x1b[23~",
    "f12": b"\x1b[24~",
}


def encode_key_sequence(
    key_name: str,
    text: str = "",
    *,
    ctrl: bool = False,
    alt: bool = False,
    shift: bool = False,
    transmit_newline: str = "\r",
    backspace_bytes: bytes = b"\x08",
) -> bytes | None:
    """Codifica un tasto premuto nel terminale live nella sequenza di byte VT100/Tera Term.

    Gestisce correttamente AltGr su tastiere italiane Windows (dove Qt segnala Ctrl+Alt
    insieme a un carattere stampabile come @, #, [, ], {, }).
    """
    k = key_name.lower()

    # AltGr (Ctrl+Alt su Windows): se produce testo stampabile, invialo direttamente!
    if ctrl and alt:
        if text and len(text) >= 1 and ord(text[0]) >= 32:
            return text.encode("utf-8")
        return None

    if k in ("return", "enter"):
        nl = transmit_newline if transmit_newline in ("\r", "\n", "\r\n") else "\r"
        return nl.encode("ascii")

    if k == "backspace":
        return backspace_bytes

    if k in _SPECIAL_KEY_SEQUENCES:
        return _SPECIAL_KEY_SEQUENCES[k]

    # Combinazioni Ctrl+<tasto> (senza Alt)
    if ctrl and not alt:
        if len(k) == 1 and "a" <= k <= "z" and not shift:
            return bytes([ord(k.upper()) - 64])
        if k in ("space", "@") or (k == "2" and shift):
            return b"\x00"
        if k == "[":
            return b"\x1b"
        if k == "\\":
            return b"\x1c"
        if k == "]":
            return b"\x1d"
        if k in ("^", "6"):
            # Ctrl+Shift+6: sequenza escape standard Cisco IOS!
            return b"\x1e"
        if k in ("_", "-"):
            return b"\x1f"
        # Fallback su eventuale carattere di controllo già prodotto da Qt (0x01..0x1F)
        if text and len(text) == 1 and 1 <= ord(text) <= 31:
            return bytes([ord(text)])
        return None

    # Alt+<carattere> (Meta VT100)
    if alt and not ctrl:
        if text and len(text) >= 1 and ord(text[0]) >= 32:
            return b"\x1b" + text.encode("utf-8")
        return None

    # Testo stampabile normale (lettere, numeri, '?', '/', '-', ecc.)
    if text:
        return text.encode("utf-8")

    return None
