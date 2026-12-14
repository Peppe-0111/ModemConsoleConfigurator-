"""Test unitari per il sistema di logging diagnostico e il rilevamento errori modem."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.app_logger import AppLogger, ModemOutputErrorScanner


class TestAppLogger(unittest.TestCase):
    def test_log_levels_counts_and_filters(self) -> None:
        logger = AppLogger(max_entries=100)
        logger.debug("APP", "Messaggio debug")
        logger.info("CONNESSIONE", "Connesso a COM3")
        logger.warning("AUTO-LOGIN", "Password rifiutata, provo la successiva")
        logger.error("MODEM", "Error: Unrecognized command found at '^' position.", "Contesto Huawei")
        logger.critical("CRASH", "Crash critico simulato", "Traceback...")

        counts = logger.get_counts()
        self.assertEqual(counts["total"], 5)
        self.assertEqual(counts["errors"], 2)
        self.assertEqual(counts["warnings"], 1)
        self.assertEqual(counts["info"], 1)
        self.assertEqual(counts["debug"], 1)

        only_err = logger.get_entries(min_level="ERROR")
        self.assertEqual(len(only_err), 2)
        self.assertEqual([e.level for e in only_err], ["ERROR", "CRITICAL"])

        modem_only = logger.get_entries(category="MODEM")
        self.assertEqual(len(modem_only), 1)
        self.assertIn("Unrecognized command", modem_only[0].message)

        searched = logger.get_entries(search="com3")
        self.assertEqual(len(searched), 1)
        self.assertEqual(searched[0].category, "CONNESSIONE")

    def test_persistence_to_disk_and_exception_trace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp) / "logs"
            logger = AppLogger(log_dir=log_dir)
            logger.info("APP", "Avvio test")
            try:
                raise ValueError("Parametro IP errato")
            except ValueError as exc:
                entry = logger.exception("CONFIG", "Fallimento test", exc, extra_details="Campo: IP LAN")

            self.assertEqual(entry.level, "ERROR")
            self.assertIn("Campo: IP LAN", entry.details)
            self.assertIn("ValueError: Parametro IP errato", entry.details)

            self.assertIsNotNone(logger.log_file_path)
            assert logger.log_file_path is not None
            self.assertTrue(logger.log_file_path.is_file())
            content = logger.log_file_path.read_text(encoding="utf-8")
            self.assertIn("Avvio test", content)
            self.assertIn("ValueError: Parametro IP errato", content)

    def test_diagnostic_report_only_errors_and_full(self) -> None:
        logger = AppLogger()
        logger.info("CONNESSIONE", "Connesso a COM4")
        logger.error("TFTP", "Timeout trasferimento TFTP", "UDP 69 bloccata")

        report_err = logger.build_diagnostic_report(
            only_errors=True,
            context_info={"Profilo attivo": "Huawei AR"},
            console_tail="<Huawei>tftp 192.168.1.2 get fw.cc\nError: TFTP timeout\n",
        )
        self.assertIn("ERRORI RILEVATI (1)", report_err)
        self.assertIn("Timeout trasferimento TFTP", report_err)
        self.assertNotIn("Connesso a COM4", report_err)
        self.assertIn("Profilo attivo  : Huawei AR", report_err)
        self.assertIn("Error: TFTP timeout", report_err)

        report_full = logger.build_diagnostic_report(only_errors=False)
        self.assertIn("CRONOLOGIA EVENTI E ERRORI (2)", report_full)
        self.assertIn("Connesso a COM4", report_full)

    def test_listener_and_clear(self) -> None:
        logger = AppLogger()
        received: list[str] = []
        cb = lambda entry: received.append(entry.message)  # noqa: E731
        logger.add_listener(cb)
        logger.info("APP", "Uno")
        logger.error("APP", "Due")
        self.assertEqual(received, ["Uno", "Due"])

        logger.remove_listener(cb)
        logger.info("APP", "Tre")
        self.assertEqual(received, ["Uno", "Due"])

        logger.clear()
        self.assertEqual(logger.get_counts()["total"], 0)


class TestModemOutputErrorScanner(unittest.TestCase):
    def test_detects_vendor_cli_errors_and_ignores_benign_output(self) -> None:
        scanner = ModemOutputErrorScanner()
        output = (
            "<Huawei>display interface GigabitEthernet0/0/0\r\n"
            "  0 input errors, 0 CRC, 0 frame\r\n"
            "  Errors: 0\r\n"
            "[APP] Avvio operazione\r\n"
            "<Huawei>badcmd\r\n"
            "Error: Unrecognized command found at '^' position.\r\n"
            "Router#conf t\r\n"
            "% Invalid input detected at '^' marker.\r\n"
            "Login incorrect\r\n"
        )
        findings = scanner.feed(output)
        self.assertEqual(len(findings), 3)
        self.assertEqual(findings[0][0], "ERROR")
        self.assertIn("Unrecognized command", findings[0][1])
        self.assertEqual(findings[1][0], "ERROR")
        self.assertIn("Invalid input", findings[1][1])
        self.assertEqual(findings[2][0], "WARNING")
        self.assertIn("Login incorrect", findings[2][1])

    def test_handles_split_chunks_and_deduplicates_consecutive(self) -> None:
        scanner = ModemOutputErrorScanner()
        f1 = scanner.feed("Error: Failed to ")
        self.assertEqual(f1, [])
        f2 = scanner.feed("open file flash:/fw.cc\r\n")
        self.assertEqual(len(f2), 1)
        self.assertEqual(f2[0][0], "ERROR")
        self.assertIn("Failed to open file", f2[0][1])

        # Identica riga consecutiva non genera spam
        f3 = scanner.feed("Error: Failed to open file flash:/fw.cc\r\n")
        self.assertEqual(f3, [])


if __name__ == "__main__":
    unittest.main()
