"""Test per il trasferimento seriale XMODEM / XMODEM-1K (CRC-16 e Checksum)."""

from __future__ import annotations

import queue
import tempfile
import threading
import unittest
from pathlib import Path

from app.xmodem_sender import (
    ACK,
    CRC_REQ,
    EOT,
    NAK,
    PAD_BYTE,
    SOH,
    STX,
    crc16_xmodem,
    estimate_serial_transfer_seconds,
    format_duration_it,
    send_file_xmodem,
)


class _BytePipe:
    def __init__(self) -> None:
        self._q: queue.Queue[int] = queue.Queue()

    def write(self, data: bytes) -> int:
        for b in data:
            self._q.put(b)
        return len(data)

    def read(self, n: int = 1) -> bytes:
        out = bytearray()
        for _ in range(n):
            try:
                out.append(self._q.get(timeout=0.05))
            except queue.Empty:
                break
        return bytes(out)


class TestXmodemSender(unittest.TestCase):
    def test_xmodem_1k_crc_with_retry_and_exact_payload(self) -> None:
        tx_to_rx = _BytePipe()
        rx_to_tx = _BytePipe()
        payload = bytes(range(256)) * 10 + b"END_OF_CISCO_CONFIG"

        received = bytearray()
        errors: list[str] = []

        def _fake_receiver() -> None:
            try:
                # Chiede XMODEM CRC-16
                rx_to_tx.write(bytes([CRC_REQ]))
                forced_nak_once = True
                while True:
                    hdr = b""
                    while not hdr:
                        hdr = tx_to_rx.read(1)
                    b0 = hdr[0]
                    if b0 == EOT:
                        rx_to_tx.write(bytes([ACK]))
                        break
                    blk_size = 1024 if b0 == STX else 128
                    assert b0 in (SOH, STX), f"Unexpected header {b0}"
                    rest = bytearray()
                    while len(rest) < 2 + blk_size + 2:
                        rest.extend(tx_to_rx.read(2 + blk_size + 2 - len(rest)))
                    seq, inv_seq = rest[0], rest[1]
                    assert (seq + inv_seq) == 255
                    chunk = bytes(rest[2 : 2 + blk_size])
                    crc_rx = (rest[-2] << 8) | rest[-1]
                    assert crc_rx == crc16_xmodem(chunk)
                    if forced_nak_once:
                        forced_nak_once = False
                        rx_to_tx.write(bytes([NAK]))
                        continue
                    received.extend(chunk)
                    rx_to_tx.write(bytes([ACK]))
            except Exception as exc:
                errors.append(str(exc))

        t = threading.Thread(target=_fake_receiver, daemon=True)
        t.start()

        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "startup.cfg"
            fp.write_bytes(payload)
            progress: list[tuple[int, int]] = []
            sent = send_file_xmodem(
                file_path=fp,
                read_fn=rx_to_tx.read,
                write_fn=tx_to_rx.write,
                use_1k=True,
                handshake_timeout_s=5.0,
                packet_timeout_s=2.0,
                on_progress=lambda s, tot: progress.append((s, tot)),
            )

        t.join(timeout=3.0)
        self.assertEqual(errors, [])
        self.assertEqual(sent, len(payload))
        self.assertEqual(bytes(received[: len(payload)]), payload)
        # Verifica che il padding finale siano tutti 0x1A
        self.assertTrue(all(b == PAD_BYTE for b in received[len(payload) :]))
        self.assertEqual(progress[-1], (len(payload), len(payload)))

    def test_eta_helpers(self) -> None:
        sec_cfg = estimate_serial_transfer_seconds(10 * 1024, 115200)
        self.assertLess(sec_cfg, 2.0)
        self.assertIn("sec", format_duration_it(sec_cfg))
        sec_big = estimate_serial_transfer_seconds(60 * 1024 * 1024, 9600)
        self.assertIn("ore", format_duration_it(sec_big))


if __name__ == "__main__":
    unittest.main()
