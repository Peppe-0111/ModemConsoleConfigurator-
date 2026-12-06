"""Trasferimento file binario XMODEM / XMODEM-1K (CRC-16 e Checksum) su sola porta console seriale."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable

SOH = 0x01  # Blocco 128 byte
STX = 0x02  # Blocco 1024 byte (XMODEM-1K)
EOT = 0x04  # Fine trasmissione
ACK = 0x06  # Conferma blocco
NAK = 0x15  # Richiesta ritrasmissione / handshake Checksum
CAN = 0x18  # Annullamento
CRC_REQ = ord("C")  # Handshake CRC-16
PAD_BYTE = 0x1A  # Padding standard XMODEM (Ctrl-Z)


class XmodemTransferError(RuntimeError):
    """Errore durante il trasferimento XMODEM su console seriale."""


def crc16_xmodem(data: bytes) -> int:
    """Calcola il CRC-16/XMODEM (polinomio 0x1021, init 0x0000)."""
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def estimate_serial_transfer_seconds(file_size_bytes: int, baudrate: int) -> float:
    """Stima realistica in secondi del trasferimento XMODEM (10 bit/byte + ~12% overhead protocollo)."""
    if file_size_bytes <= 0 or baudrate <= 0:
        return 0.0
    effective_bps = (baudrate / 10.0) * 0.88
    return file_size_bytes / max(effective_bps, 1.0)


def format_duration_it(seconds: float) -> str:
    sec = max(1, int(round(seconds)))
    if sec < 60:
        return f"~{sec} sec"
    mins, rem_s = divmod(sec, 60)
    if mins < 60:
        return f"~{mins} min {rem_s}s"
    hours, rem_m = divmod(mins, 60)
    return f"~{hours} ore {rem_m} min"


def _read_byte_timeout(read_fn: Callable[[int], bytes], timeout_s: float, cancel_event: threading.Event | None) -> int | None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if cancel_event and cancel_event.is_set():
            return None
        chunk = read_fn(1)
        if chunk:
            return chunk[0]
        time.sleep(0.01)
    return None


def send_file_xmodem(
    file_path: Path,
    read_fn: Callable[[int], bytes],
    write_fn: Callable[[bytes], int],
    use_1k: bool = True,
    handshake_timeout_s: float = 45.0,
    packet_timeout_s: float = 10.0,
    max_retries: int = 12,
    cancel_event: threading.Event | None = None,
    on_log: Callable[[str], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> int:
    """Invia un file binario tramite XMODEM (128B) o XMODEM-1K (1024B) con CRC-16 / Checksum.

    Restituisce il numero di byte del file inviati.
    """
    path = Path(file_path)
    if not path.is_file():
        raise XmodemTransferError(f"File non trovato: {path}")

    data = path.read_bytes()
    total_size = len(data)
    if total_size == 0:
        raise XmodemTransferError("Il file selezionato è vuoto.")

    def _log(msg: str) -> None:
        if on_log:
            try:
                on_log(msg)
            except Exception:
                pass

    def _prog(sent: int) -> None:
        if on_progress:
            try:
                on_progress(min(sent, total_size), total_size)
            except Exception:
                pass

    _log(
        f"In attesa del segnale di avvio XMODEM ('C' o NAK) dal router "
        f"(timeout {int(handshake_timeout_s)}s)..."
    )

    # 1) Attesa handshake dal ricevitore ('C' = CRC-16, NAK = Checksum)
    use_crc = True
    deadline = time.monotonic() + handshake_timeout_s
    got_handshake = False
    can_count = 0
    while time.monotonic() < deadline:
        if cancel_event and cancel_event.is_set():
            write_fn(bytes([CAN, CAN, CAN]))
            raise XmodemTransferError("Trasferimento XMODEM annullato dall'utente.")
        b = _read_byte_timeout(read_fn, 0.25, cancel_event)
        if b is None:
            continue
        if b == CRC_REQ:
            use_crc = True
            got_handshake = True
            _log("Handshake ricevuto ('C' -> modalità CRC-16).")
            break
        if b == NAK:
            use_crc = False
            got_handshake = True
            _log("Handshake ricevuto (NAK -> modalità Checksum).")
            break
        if b == CAN:
            can_count += 1
            if can_count >= 2:
                raise XmodemTransferError("Il router ha annullato il trasferimento (CAN).")

    if not got_handshake:
        raise XmodemTransferError(
            "Timeout attesa handshake XMODEM ('C'/NAK). "
            "Assicurati che il router sia pronto a ricevere via XMODEM (es. 'copy xmodem:' su Cisco o menu BootROM su Huawei)."
        )

    # 2) Invio pacchetti
    block_size = 1024 if (use_1k and use_crc) else 128
    header_byte = STX if block_size == 1024 else SOH
    _log(f"Avvio invio '{path.name}' ({total_size} byte) in blocchi da {block_size} byte...")

    seq = 1
    offset = 0
    last_pct = -10

    while offset < total_size:
        if cancel_event and cancel_event.is_set():
            write_fn(bytes([CAN, CAN, CAN]))
            raise XmodemTransferError("Trasferimento XMODEM annullato dall'utente.")

        remaining = total_size - offset
        # Se siamo in XMODEM-1K e restano <= 128 byte, usa un pacchetto finale da 128B (più efficiente e standard)
        cur_size = 128 if (block_size == 1024 and remaining <= 128) else block_size
        cur_header = SOH if cur_size == 128 else header_byte

        chunk = data[offset : offset + cur_size]
        if len(chunk) < cur_size:
            chunk = chunk + bytes([PAD_BYTE]) * (cur_size - len(chunk))

        if use_crc:
            crc = crc16_xmodem(chunk)
            trailer = bytes([(crc >> 8) & 0xFF, crc & 0xFF])
        else:
            trailer = bytes([sum(chunk) & 0xFF])

        packet = bytes([cur_header, seq & 0xFF, (255 - (seq & 0xFF)) & 0xFF]) + chunk + trailer

        acked = False
        for attempt in range(1, max_retries + 1):
            if cancel_event and cancel_event.is_set():
                write_fn(bytes([CAN, CAN, CAN]))
                raise XmodemTransferError("Trasferimento XMODEM annullato dall'utente.")

            write_fn(packet)
            resp = _read_byte_timeout(read_fn, packet_timeout_s, cancel_event)
            if resp == ACK:
                acked = True
                break
            if resp == CAN:
                resp2 = _read_byte_timeout(read_fn, 0.5, cancel_event)
                if resp2 == CAN:
                    raise XmodemTransferError(f"Trasferimento annullato dal router al blocco {seq}.")
            _log(f"Ritrasmissione blocco {seq} (tentativo {attempt}/{max_retries}, risposta={resp})...")

        if not acked:
            write_fn(bytes([CAN, CAN, CAN]))
            raise XmodemTransferError(f"Troppi errori consecutivi al blocco {seq}. Trasferimento interrotto.")

        offset += cur_size
        seq = (seq + 1) & 0xFF
        sent_real = min(offset, total_size)
        _prog(sent_real)
        pct = int((sent_real * 100) / total_size)
        if pct >= last_pct + 10 or pct == 100:
            last_pct = pct
            _log(f"Invio XMODEM: {pct}% ({sent_real}/{total_size} byte)")

    # 3) Chiusura EOT
    for _ in range(max_retries):
        write_fn(bytes([EOT]))
        resp = _read_byte_timeout(read_fn, packet_timeout_s, cancel_event)
        if resp == ACK:
            _prog(total_size)
            _log(f"Trasferimento XMODEM completato con successo ({total_size} byte)!")
            return total_size
        if resp == NAK:
            continue

    raise XmodemTransferError("Il router non ha confermato la fine trasmissione (EOT).")
