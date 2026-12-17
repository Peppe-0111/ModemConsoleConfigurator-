"""Test per il server TFTP locale singolo-file (RFC 1350 + RFC 2347/2348 blksize/tsize)."""

from __future__ import annotations

import socket
import struct
import tempfile
import time
import unittest
from pathlib import Path

from app.local_tftp_server import OP_ACK, OP_DATA, OP_ERROR, OP_OACK, OP_RRQ, SingleFileTftpServer


def _tftp_download(port: int, filename: str, blksize: int | None = None) -> bytes:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(3.0)
    try:
        rrq = struct.pack("!H", OP_RRQ) + filename.encode() + b"\x00octet\x00"
        expected_blksize = 512
        if blksize is not None:
            rrq += f"blksize\x00{blksize}\x00tsize\x000\x00".encode()
            expected_blksize = blksize
        sock.sendto(rrq, ("127.0.0.1", port))

        data = bytearray()
        peer: tuple[str, int] | None = None
        expected_block = 1

        while True:
            pkt, addr = sock.recvfrom(2048)
            peer = addr
            op = struct.unpack("!H", pkt[:2])[0]
            if op == OP_ERROR:
                code = struct.unpack("!H", pkt[2:4])[0]
                msg = pkt[4:].rstrip(b"\x00").decode(errors="replace")
                raise RuntimeError(f"TFTP ERROR {code}: {msg}")
            if op == OP_OACK:
                sock.sendto(struct.pack("!HH", OP_ACK, 0), peer)
                continue
            if op == OP_DATA:
                blk = struct.unpack("!H", pkt[2:4])[0]
                assert blk == expected_block, f"Expected {expected_block}, got {blk}"
                chunk = pkt[4:]
                data.extend(chunk)
                sock.sendto(struct.pack("!HH", OP_ACK, blk), peer)
                expected_block += 1
                if len(chunk) < expected_blksize:
                    break
        return bytes(data)
    finally:
        sock.close()


class TestLocalTftpServer(unittest.TestCase):
    def test_tftp_standard_and_blksize_download_and_security(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fw = Path(tmp) / "AR610_V300R022SPH281.pat"
            payload = b"HUAWEI_VRP_PATCH_DATA_" * 300
            fw.write_bytes(payload)

            completed: list[str] = []
            srv = SingleFileTftpServer(
                file_path=fw,
                port=0,
                bind_host="127.0.0.1",
                on_completed=completed.append,
            )
            port = srv.start()
            self.assertGreater(port, 0)
            try:
                # 1) Download RFC 1350 standard (512 byte)
                got1 = _tftp_download(port, "AR610_V300R022SPH281.pat")
                self.assertEqual(got1, payload)

                # 2) Download veloce con opzione blksize=1024 + tsize
                got2 = _tftp_download(port, "AR610_V300R022SPH281.pat", blksize=1024)
                self.assertEqual(got2, payload)

                # 3) Sicurezza: qualsiasi altro file viene rifiutato
                with self.assertRaises(RuntimeError) as ctx:
                    _tftp_download(port, "altro_file.txt")
                self.assertIn("TFTP ERROR 1", str(ctx.exception))
                # Attendi che il thread di sessione processi l'ultimo ACK
                for _ in range(20):
                    if len(completed) >= 2:
                        break
                    time.sleep(0.02)
            finally:
                srv.stop()

            self.assertFalse(srv.is_running)
            self.assertGreaterEqual(len(completed), 2)

    def test_tftp_served_filename_alias_for_huawei_txt_to_cfg(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "13143700.txt"
            payload = b"#\nsysname HUAWEI-CLIENTE\n#\nreturn\n"
            src.write_bytes(payload)

            srv = SingleFileTftpServer(
                file_path=src,
                port=0,
                bind_host="127.0.0.1",
                served_filename="13143700.cfg",
            )
            port = srv.start()
            try:
                # Scarica usando l'alias .cfg richiesto da Huawei VRP
                got_cfg = _tftp_download(port, "13143700.cfg")
                self.assertEqual(got_cfg, payload)

                # Resta scaricabile anche con il nome sorgente .txt
                got_txt = _tftp_download(port, "13143700.txt")
                self.assertEqual(got_txt, payload)

                # Qualsiasi altro nome file viene rifiutato
                with self.assertRaises(RuntimeError) as ctx:
                    _tftp_download(port, "altro.cfg")
                self.assertIn("TFTP ERROR 1", str(ctx.exception))
            finally:
                srv.stop()


if __name__ == "__main__":
    unittest.main()
