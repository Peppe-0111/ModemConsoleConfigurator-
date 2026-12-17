"""Scheda 'Aggiornamento Firmware': supporta USB, Solo Console (XMODEM), Console + TFTP Integrato, SSH+HTTP (ADB) e Web."""

from __future__ import annotations

import threading
import time
import urllib.parse
from pathlib import Path

from PySide6.QtCore import QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.app_logger import get_app_logger
from app.command_builder import (
    CommandBuildError,
    build_tftp_config_commands,
    build_tftp_lan_setup_commands,
    build_usb_list_commands,
    build_usb_update_commands,
    is_huawei_profile,
    resolve_tftp_config_filename,
)
from app.credentials_manager import CredentialsManager
from app.local_http_server import SingleFileHttpServer, detect_local_ip_for_target
from app.local_tftp_server import SingleFileTftpServer
from app.models import DeviceProfile, TftpConfigRequest, UsbUpdateRequest
from app.serial_engine import SerialConsoleEngine
from app.web_upgrader import (
    WebUpgradeError,
    WebUpgradeTarget,
    check_web_reachable,
    detect_local_gateway_ip,
    open_upgrade_page,
    upload_firmware_http,
)
from app.xmodem_sender import (
    XmodemTransferError,
    estimate_serial_transfer_seconds,
    format_duration_it,
    send_file_xmodem,
)


class _WebCheckWorker(QThread):
    finished_check = Signal(bool, str)

    def __init__(self, target: WebUpgradeTarget) -> None:
        super().__init__()
        self.target = target

    def run(self) -> None:
        ok, msg = check_web_reachable(self.target)
        self.finished_check.emit(ok, msg)


class _WebUploadWorker(QThread):
    progress_log = Signal(str)
    succeeded = Signal(int, str)
    failed = Signal(str)

    def __init__(
        self,
        target: WebUpgradeTarget,
        firmware_file: Path,
        fallback_credentials: list[tuple[str, str]] | None = None,
    ) -> None:
        super().__init__()
        self.target = target
        self.firmware_file = firmware_file
        self.fallback_credentials = list(fallback_credentials or [])

    def run(self) -> None:
        try:
            status, body = upload_firmware_http(
                self.target,
                self.firmware_file,
                on_log=self.progress_log.emit,
                fallback_credentials=self.fallback_credentials,
            )
            self.succeeded.emit(status, body)
        except WebUpgradeError as exc:
            self.failed.emit(str(exc))


class _XmodemWorker(QThread):
    progress_log = Signal(str)
    progress_bytes = Signal(int, int)
    succeeded = Signal(int)
    failed = Signal(str)

    def __init__(
        self,
        engine: SerialConsoleEngine,
        file_path: Path,
        use_1k: bool = True,
        pre_commands: list[str] | None = None,
    ) -> None:
        super().__init__()
        self.engine = engine
        self.file_path = file_path
        self.use_1k = use_1k
        self.pre_commands = list(pre_commands or [])
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        acquired = False
        try:
            if not self.engine.is_connected:
                raise XmodemTransferError("Connetti prima il router sulla porta console (COM) nella barra in alto.")

            if self.pre_commands:
                self.progress_log.emit("Invio comandi preparazione XMODEM sul router...")
                for cmd in self.pre_commands:
                    if self.cancel_event.is_set():
                        raise XmodemTransferError("Trasferimento XMODEM annullato dall'utente.")
                    self.engine.send_line(cmd)
                    time.sleep(0.45)
                time.sleep(0.6)

            transport = self.engine.acquire_binary_transport()
            acquired = True
            sent = send_file_xmodem(
                file_path=self.file_path,
                read_fn=transport.read,
                write_fn=transport.write,
                use_1k=self.use_1k,
                cancel_event=self.cancel_event,
                on_log=self.progress_log.emit,
                on_progress=self.progress_bytes.emit,
            )
            self.succeeded.emit(sent)
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            if acquired:
                self.engine.release_binary_transport()


class UsbUpdateTab(QWidget):
    """Gestisce aggiornamenti e config via USB, Solo Console (XMODEM), Console+TFTP, SSH+HTTP (ADB) e Web."""

    send_commands_requested = Signal(list, str)  # (commands, description)
    send_operation_requested = Signal(list, str, bool, str)  # (commands, description, wait_for_prompt, reboot_kind)
    reboot_prompt_requested = Signal(str, str)  # (description, reboot_kind)
    tftp_server_starting = Signal()
    _http_srv_log = Signal(str)
    _http_srv_progress = Signal(int, int)
    _http_srv_completed = Signal(str)
    _tftp_srv_log = Signal(str)
    _tftp_srv_progress = Signal(int, int)
    _tftp_srv_completed = Signal(str)

    def __init__(
        self,
        credentials_manager: CredentialsManager | None = None,
        engine: SerialConsoleEngine | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._profile: DeviceProfile | None = None
        self._credentials_manager = credentials_manager
        self._engine = engine
        self._check_worker: _WebCheckWorker | None = None
        self._upload_worker: _WebUploadWorker | None = None
        self._xmodem_worker: _XmodemWorker | None = None
        self._local_http_server: SingleFileHttpServer | None = None
        self._local_tftp_server: SingleFileTftpServer | None = None
        self._lan_target_host: str = "192.168.1.1"
        self._http_srv_log.connect(self._on_http_server_log)
        self._http_srv_progress.connect(self._on_http_server_progress)
        self._http_srv_completed.connect(self._on_http_server_completed)
        self._tftp_srv_log.connect(self._on_tftp_server_log)
        self._tftp_srv_progress.connect(self._on_tftp_server_progress)
        self._tftp_srv_completed.connect(self._on_tftp_server_completed)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        self.method_tabs = QTabWidget()
        self.method_tabs.setUsesScrollButtons(True)
        self.method_tabs.addTab(self._build_usb_subtab(), "USB (CLI)")
        self.method_tabs.addTab(self._build_xmodem_subtab(), "Solo Console (XMODEM)")
        self.method_tabs.addTab(self._build_tftp_subtab(), "Console + TFTP")
        self.method_tabs.addTab(self._build_ssh_http_subtab(), "SSH + HTTP (ADB)")
        self.method_tabs.addTab(self._build_web_subtab(), "Web")
        layout.addWidget(self.method_tabs, 1)

    # ---- Sotto-scheda 1: Aggiornamento da Chiavetta USB (CLI) ----
    def _build_usb_subtab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        intro = QLabel(
            "Inserisci la chiavetta USB nel router (Huawei, Aethra, Cisco) con il file firmware. "
            "Usa 'Elenca file su USB' per leggere il nome esatto dal terminale, poi avvia l'aggiornamento."
        )
        intro.setObjectName("hintLabel")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        params_group = QGroupBox("Parametri Aggiornamento da Chiavetta USB")
        form = QFormLayout(params_group)
        form.setSpacing(8)

        usb_row = QHBoxLayout()
        self.usb_path_edit = QLineEdit("usbflash0:")
        self.usb_path_edit.setPlaceholderText("es. usbflash0:  oppure  usb0:/  oppure  usb:")
        self.usb_path_edit.textChanged.connect(self.refresh_preview)
        usb_row.addWidget(self.usb_path_edit, 1)

        self.btn_list_usb = QPushButton("Elenca file su USB")
        self.btn_list_usb.setToolTip("Invia il comando dir/show storage per vedere i file sulla chiavetta USB")
        self.btn_list_usb.clicked.connect(self._list_usb_files)
        usb_row.addWidget(self.btn_list_usb)
        form.addRow("Percorso USB:", usb_row)

        self.firmware_edit = QLineEdit()
        self.firmware_edit.setPlaceholderText("es. router-os-v17.9.4a.bin")
        self.firmware_edit.textChanged.connect(self.refresh_preview)
        form.addRow("Nome file firmware:", self.firmware_edit)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Copia da USB in Flash + Imposta Boot (consigliato)", "copy_and_boot")
        self.mode_combo.addItem("Comando diretto di aggiornamento da USB", "direct")
        self.mode_combo.addItem("Comando manuale personalizzato", "custom")
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        form.addRow("Modalità aggiornamento:", self.mode_combo)

        self.custom_cmd_edit = QLineEdit()
        self.custom_cmd_edit.setPlaceholderText("es. copy usbflash0:firmware.bin flash:")
        self.custom_cmd_edit.setEnabled(False)
        self.custom_cmd_edit.textChanged.connect(self.refresh_preview)
        form.addRow("Comando personalizzato:", self.custom_cmd_edit)

        self.chk_reload = QCheckBox("Riavvia automaticamente al termine (senza chiedere conferma)")
        self.chk_reload.setToolTip(
            "Se deselezionato (consigliato), al termine dell'aggiornamento l'app attende la fine del trasferimento, "
            "imposta IOS/patch e chiede se riavviare il modem"
        )
        self.chk_reload.stateChanged.connect(self.refresh_preview)
        form.addRow("", self.chk_reload)

        layout.addWidget(params_group)

        preview_group = QGroupBox("Comandi da inviare al router (modificabili prima dell'esecuzione)")
        preview_layout = QVBoxLayout(preview_group)

        self.preview_edit = QPlainTextEdit()
        self.preview_edit.setObjectName("codeEditor")
        self.preview_edit.setPlaceholderText("Inserisci il nome del file firmware per generare i comandi...")
        preview_layout.addWidget(self.preview_edit, 1)

        btn_row = QHBoxLayout()
        self.btn_regenerate = QPushButton("Rigenera Anteprima")
        self.btn_regenerate.clicked.connect(self.refresh_preview)
        btn_row.addWidget(self.btn_regenerate)
        btn_row.addStretch()

        self.btn_execute = QPushButton("Avvia Aggiornamento USB")
        self.btn_execute.setObjectName("primaryButton")
        self.btn_execute.clicked.connect(self._execute_update)
        btn_row.addWidget(self.btn_execute)

        preview_layout.addLayout(btn_row)
        layout.addWidget(preview_group, 1)
        # ---- Sotto-scheda 2: Trasferimento via SOLO Console (XMODEM / XMODEM-1K) ----
        return widget

    def _build_xmodem_subtab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        intro = QLabel(
            "Trasferisce Firmware, Patch o Configurazioni Complete utilizzando SOLO il cavo console seriale (COM) "
            "via XMODEM / XMODEM-1K (senza USB né cavo LAN). Supporta Cisco ('copy xmodem:' e ROMMON 'xmodem -c'), "
            "Huawei BootROM (Ctrl+B -> Serial/XMODEM) e Aethra bootloader. "
            "Nota: per file firmware grandi (>15 MB) il cavo seriale richiede molto tempo — in quel caso usa 'Console + TFTP Integrato'."
        )
        intro.setWordWrap(True)
        intro.setObjectName("hintLabel")
        layout.addWidget(intro)

        grp = QGroupBox("File da Trasferire via Solo Console (XMODEM)")
        form = QFormLayout(grp)
        form.setSpacing(6)

        frow = QHBoxLayout()
        self.xm_file_edit = QLineEdit()
        self.xm_file_edit.setReadOnly(True)
        self.xm_file_edit.setPlaceholderText("Seleziona firmware (.bin, .cc, .pat, .bg8544e) oppure config (.cfg, .txt, .usr)...")
        self.xm_file_edit.textChanged.connect(self._refresh_xmodem_preview)
        frow.addWidget(self.xm_file_edit, 1)

        self.btn_xm_pick = QPushButton("Seleziona File...")
        self.btn_xm_pick.setObjectName("primaryButton")
        self.btn_xm_pick.clicked.connect(self._pick_xmodem_file)
        frow.addWidget(self.btn_xm_pick)
        form.addRow("File Locale:", frow)

        opt_row = QHBoxLayout()
        self.xm_type_combo = QComboBox()
        self.xm_type_combo.addItem("Firmware / IOS / Patch", "firmware")
        self.xm_type_combo.addItem("Configurazione Completa (.cfg / .usr / .txt)", "config")
        self.xm_type_combo.currentIndexChanged.connect(self._refresh_xmodem_preview)
        opt_row.addWidget(self.xm_type_combo)

        self.xm_proto_combo = QComboBox()
        self.xm_proto_combo.addItem("XMODEM-1K (1024 byte — Veloce)", True)
        self.xm_proto_combo.addItem("XMODEM Standard (128 byte — Compatibile)", False)
        opt_row.addWidget(self.xm_proto_combo)

        self.chk_xm_precmd = QCheckBox("Invia prima comando preparazione CLI (es. Cisco 'copy xmodem:')")
        self.chk_xm_precmd.setChecked(True)
        self.chk_xm_precmd.stateChanged.connect(self._refresh_xmodem_preview)
        opt_row.addWidget(self.chk_xm_precmd)
        opt_row.addStretch()
        form.addRow("Modalità:", opt_row)

        self.xm_eta_label = QLabel("Seleziona un file per calcolare il tempo stimato al baudrate della porta COM.")
        self.xm_eta_label.setObjectName("hintLabel")
        self.xm_eta_label.setWordWrap(True)
        form.addRow("Tempo stimato:", self.xm_eta_label)

        layout.addWidget(grp)

        cmd_grp = QGroupBox("Comandi di Preparazione (opzionali) & Avanzamento XMODEM")
        cl = QVBoxLayout(cmd_grp)
        cl.setSpacing(6)

        self.xm_precmd_edit = QPlainTextEdit()
        self.xm_precmd_edit.setObjectName("codeEditor")
        self.xm_precmd_edit.setMaximumHeight(68)
        cl.addWidget(self.xm_precmd_edit)

        b_row = QHBoxLayout()
        self.btn_xm_start = QPushButton("Avvia Trasferimento XMODEM su Console")
        self.btn_xm_start.setObjectName("successButton")
        self.btn_xm_start.clicked.connect(self._start_xmodem_transfer)
        b_row.addWidget(self.btn_xm_start)

        self.btn_xm_cancel = QPushButton("Annulla XMODEM")
        self.btn_xm_cancel.setEnabled(False)
        self.btn_xm_cancel.clicked.connect(self._cancel_xmodem_transfer)
        b_row.addWidget(self.btn_xm_cancel)
        b_row.addStretch()
        cl.addLayout(b_row)

        self.xm_progress = QProgressBar()
        self.xm_progress.setRange(0, 100)
        self.xm_progress.setValue(0)
        self.xm_progress.setFormat("Invio seriale XMODEM: %p%")
        cl.addWidget(self.xm_progress)

        self.xm_log = QPlainTextEdit()
        self.xm_log.setObjectName("codeEditor")
        self.xm_log.setReadOnly(True)
        self.xm_log.setMaximumHeight(110)
        self.xm_log.setPlaceholderText("Log trasferimento XMODEM (handshake 'C'/NAK, pacchetti e stato)...")
        cl.addWidget(self.xm_log)

        layout.addWidget(cmd_grp, 1)
        self._refresh_xmodem_preview()
        return widget

    # ---- Sotto-scheda 3: Console + Server TFTP Integrato (Huawei / Cisco / Aethra / Imola / TP-Link) ----
    def _build_tftp_subtab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        intro = QLabel(
            "Carica Firmware, Patch (.pat) o Configurazioni Complete (.cfg / .usr / .txt) su Huawei, Cisco, Aethra, "
            "Tiesse Imola e TP-Link pilotando tutto dalla console con il Server TFTP integrato. "
            "Se il modem è sbiancato e il PC non riceve un IP, usa prima il Passo 1 per attivare LAN + DHCP sul modem."
        )
        intro.setWordWrap(True)
        intro.setObjectName("hintLabel")
        layout.addWidget(intro)

        # Passo 1: Configurazione LAN + DHCP temporanea sul modem sbiancato
        lan_grp = QGroupBox("Passo 1 (Modem Sbiancato) — Configura LAN + DHCP Temporanea sul Modem via Console")
        lan_form = QFormLayout(lan_grp)
        lan_form.setSpacing(6)

        lan_row1 = QHBoxLayout()
        self.tftp_lan_iface_combo = QComboBox()
        self.tftp_lan_iface_combo.setEditable(True)
        self.tftp_lan_iface_combo.setMinimumWidth(175)
        self.tftp_lan_iface_combo.setToolTip("Porta LAN del modem collegata al PC (es. GigabitEthernet0/0/0, Vlanif1, eth0)")
        lan_row1.addWidget(self.tftp_lan_iface_combo)

        lan_row1.addWidget(QLabel("IP Modem:"))
        self.tftp_router_ip_edit = QLineEdit("192.168.1.1")
        self.tftp_router_ip_edit.setFixedWidth(115)
        lan_row1.addWidget(self.tftp_router_ip_edit)

        lan_row1.addWidget(QLabel("Mask:"))
        self.tftp_router_mask_edit = QLineEdit("255.255.255.0")
        self.tftp_router_mask_edit.setFixedWidth(115)
        lan_row1.addWidget(self.tftp_router_mask_edit)

        self.chk_tftp_lan_dhcp = QCheckBox("Attiva DHCP (assegna IP al PC)")
        self.chk_tftp_lan_dhcp.setChecked(True)
        lan_row1.addWidget(self.chk_tftp_lan_dhcp)
        lan_row1.addStretch()
        lan_form.addRow("Porta LAN / IP:", lan_row1)

        lan_btn_row = QHBoxLayout()
        self.btn_tftp_setup_lan = QPushButton("1. Configura LAN + DHCP sul Modem")
        self.btn_tftp_setup_lan.setObjectName("primaryButton")
        self.btn_tftp_setup_lan.setToolTip(
            "Invia via console IP LAN + server DHCP temporaneo sul modem (Huawei/Cisco/Aethra) così Windows riceve subito un IP"
        )
        self.btn_tftp_setup_lan.clicked.connect(self._send_tftp_lan_setup)
        lan_btn_row.addWidget(self.btn_tftp_setup_lan)

        self.btn_tftp_preview_lan = QPushButton("Mostra Comandi LAN")
        self.btn_tftp_preview_lan.clicked.connect(self._preview_tftp_lan_setup)
        lan_btn_row.addWidget(self.btn_tftp_preview_lan)
        lan_btn_row.addStretch()
        lan_form.addRow("", lan_btn_row)

        layout.addWidget(lan_grp)

        grp = QGroupBox("Passo 2 — File Locale & Server TFTP Integrato sul PC (UDP 69)")
        form = QFormLayout(grp)
        form.setSpacing(6)

        frow = QHBoxLayout()
        self.tftp_file_edit = QLineEdit()
        self.tftp_file_edit.setReadOnly(True)
        self.tftp_file_edit.setPlaceholderText("Seleziona IOS/Patch (.cc, .pat, .bin, .bg8544e, .tgz) o Config (.cfg, .usr, .txt)...")
        self.tftp_file_edit.textChanged.connect(self._refresh_tftp_preview)
        frow.addWidget(self.tftp_file_edit, 1)

        self.btn_tftp_pick = QPushButton("Seleziona File...")
        self.btn_tftp_pick.setObjectName("primaryButton")
        self.btn_tftp_pick.clicked.connect(self._pick_tftp_file)
        frow.addWidget(self.btn_tftp_pick)
        form.addRow("File Locale:", frow)

        net_row = QHBoxLayout()
        self.tftp_pc_ip_edit = QLineEdit(detect_local_ip_for_target(self._lan_target_host))
        self.tftp_pc_ip_edit.setPlaceholderText("IP LAN del PC (es. 192.168.1.2)")
        self.tftp_pc_ip_edit.textChanged.connect(self._refresh_tftp_preview)
        net_row.addWidget(self.tftp_pc_ip_edit, 1)

        btn_tftp_ip = QPushButton("Rileva IP PC")
        btn_tftp_ip.clicked.connect(self._detect_tftp_pc_ip)
        net_row.addWidget(btn_tftp_ip)

        net_row.addWidget(QLabel("Porta UDP:"))
        self.tftp_port_spin = QSpinBox()
        self.tftp_port_spin.setRange(1, 65535)
        self.tftp_port_spin.setValue(69)
        net_row.addWidget(self.tftp_port_spin)
        form.addRow("IP Server TFTP (PC):", net_row)

        mode_row = QHBoxLayout()
        self.tftp_type_combo = QComboBox()
        self.tftp_type_combo.addItem("Firmware / IOS / Patch (.cc, .pat, .bin, .bg8544e)", "firmware")
        self.tftp_type_combo.addItem("Configurazione Completa (.cfg, .usr, .txt)", "config")
        self.tftp_type_combo.currentIndexChanged.connect(self._refresh_tftp_preview)
        mode_row.addWidget(self.tftp_type_combo, 1)

        self.chk_tftp_reload = QCheckBox("Riavvia automaticamente (senza chiedere)")
        self.chk_tftp_reload.setChecked(False)
        self.chk_tftp_reload.setToolTip(
            "Se deselezionato (consigliato), l'app attende la fine del trasferimento TFTP, imposta IOS/patch/config "
            "e poi chiede se effettuare il riavvio"
        )
        self.chk_tftp_reload.stateChanged.connect(self._refresh_tftp_preview)
        mode_row.addWidget(self.chk_tftp_reload)
        form.addRow("Tipo Trasferimento:", mode_row)

        self.tftp_status_label = QLabel("Server TFTP locale: fermo.")
        self.tftp_status_label.setObjectName("hintLabel")
        form.addRow("Stato Server:", self.tftp_status_label)

        layout.addWidget(grp)

        cmd_grp = QGroupBox("Comandi CLI inviati via Console (specifici per il modem selezionato)")
        cl = QVBoxLayout(cmd_grp)
        cl.setSpacing(6)

        self.tftp_preview_edit = QPlainTextEdit()
        self.tftp_preview_edit.setObjectName("codeEditor")
        self.tftp_preview_edit.setMaximumHeight(100)
        cl.addWidget(self.tftp_preview_edit)

        b_row = QHBoxLayout()
        self.btn_tftp_start_send = QPushButton("Avvia Server TFTP && Invia Comandi Console")
        self.btn_tftp_start_send.setObjectName("successButton")
        self.btn_tftp_start_send.clicked.connect(self._start_tftp_and_send_cli)
        b_row.addWidget(self.btn_tftp_start_send)

        self.btn_tftp_only = QPushButton("Solo Avvia Server TFTP")
        self.btn_tftp_only.clicked.connect(self._start_tftp_only)
        b_row.addWidget(self.btn_tftp_only)

        self.btn_tftp_stop = QPushButton("Ferma Server TFTP")
        self.btn_tftp_stop.setEnabled(False)
        self.btn_tftp_stop.clicked.connect(self.stop_local_tftp_server)
        b_row.addWidget(self.btn_tftp_stop)
        b_row.addStretch()
        cl.addLayout(b_row)

        self.tftp_progress = QProgressBar()
        self.tftp_progress.setRange(0, 100)
        self.tftp_progress.setValue(0)
        self.tftp_progress.setFormat("Download TFTP verso router: %p%")
        cl.addWidget(self.tftp_progress)

        self.tftp_log = QPlainTextEdit()
        self.tftp_log.setObjectName("codeEditor")
        self.tftp_log.setReadOnly(True)
        self.tftp_log.setMaximumHeight(105)
        self.tftp_log.setPlaceholderText("Log server TFTP integrato (connessione del router e stato download)...")
        cl.addWidget(self.tftp_log)

        layout.addWidget(cmd_grp, 1)
        self._refresh_tftp_preview()
        return widget

    # ---- Sotto-scheda 4: Aggiornamento via SSH + Server HTTP Locale (ADB VM B8802) ----
    def _build_ssh_http_subtab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        intro = QLabel(
            "Aggiorna il firmware ADB VM B8802 (.sig) direttamente via console SSH: l'app avvia un server HTTP "
            "temporaneo sul tuo PC (sulla scheda LAN collegata al modem) e invia al modem il comando "
            "'system -> upgrade -> firmwareFromHttp'. Se Windows Firewall mostra un avviso, clicca 'Consenti accesso'."
        )
        intro.setWordWrap(True)
        intro.setObjectName("hintLabel")
        layout.addWidget(intro)

        srv_group = QGroupBox("File Locale (.sig) & Server HTTP sul PC")
        form = QFormLayout(srv_group)
        form.setSpacing(6)

        file_row = QHBoxLayout()
        self.ssh_file_edit = QLineEdit()
        self.ssh_file_edit.setReadOnly(True)
        self.ssh_file_edit.setPlaceholderText("Seleziona il file firmware ADB (.sig) o config dal PC...")
        self.ssh_file_edit.textChanged.connect(self._refresh_ssh_http_preview)
        file_row.addWidget(self.ssh_file_edit, 1)

        self.btn_ssh_pick = QPushButton("Seleziona File .sig...")
        self.btn_ssh_pick.setObjectName("primaryButton")
        self.btn_ssh_pick.clicked.connect(self._pick_ssh_firmware)
        file_row.addWidget(self.btn_ssh_pick)
        form.addRow("File Firmware:", file_row)

        net_row = QHBoxLayout()
        self.ssh_local_ip_edit = QLineEdit(detect_local_ip_for_target(self._lan_target_host))
        self.ssh_local_ip_edit.setPlaceholderText("IP LAN del tuo PC (es. 192.168.1.100)")
        self.ssh_local_ip_edit.textChanged.connect(self._refresh_ssh_http_preview)
        net_row.addWidget(self.ssh_local_ip_edit, 1)

        self.btn_detect_pc_ip = QPushButton("Rileva IP PC")
        self.btn_detect_pc_ip.setToolTip("Rileva automaticamente l'IP LAN del PC che raggiunge il modem")
        self.btn_detect_pc_ip.clicked.connect(self._detect_pc_lan_ip)
        net_row.addWidget(self.btn_detect_pc_ip)

        net_row.addWidget(QLabel("Porta HTTP:"))
        self.ssh_http_port_spin = QSpinBox()
        self.ssh_http_port_spin.setRange(1024, 65535)
        self.ssh_http_port_spin.setValue(8088)
        self.ssh_http_port_spin.valueChanged.connect(self._refresh_ssh_http_preview)
        net_row.addWidget(self.ssh_http_port_spin)
        form.addRow("IP LAN del PC:", net_row)

        self.ssh_mode_combo = QComboBox()
        self.ssh_mode_combo.addItem(
            "Firmware HTTP con riavvio automatico (firmwareFromHttp — Consigliato)",
            "ssh_http_firmware",
        )
        self.ssh_mode_combo.addItem(
            "Firmware HTTP senza riavvio automatico (firmwareFromHttpAsync)",
            "ssh_http_firmware_async",
        )
        self.ssh_mode_combo.addItem(
            "Carica Configurazione via HTTP (configurationFromHttp)",
            "ssh_http_config",
        )
        self.ssh_mode_combo.currentIndexChanged.connect(self._refresh_ssh_http_preview)
        form.addRow("Comando ADB:", self.ssh_mode_combo)

        self.ssh_server_status = QLabel("Server HTTP locale: fermo.")
        self.ssh_server_status.setObjectName("hintLabel")
        form.addRow("Stato Server:", self.ssh_server_status)

        layout.addWidget(srv_group)

        # Anteprima comandi SSH + pulsanti azione
        cmd_group = QGroupBox("Comandi CLI/SSH inviati al Modem (modificabili prima dell'invio)")
        cmd_layout = QVBoxLayout(cmd_group)
        cmd_layout.setSpacing(6)

        self.ssh_preview_edit = QPlainTextEdit()
        self.ssh_preview_edit.setObjectName("codeEditor")
        self.ssh_preview_edit.setMaximumHeight(95)
        cmd_layout.addWidget(self.ssh_preview_edit)

        btn_row = QHBoxLayout()
        self.btn_ssh_start_and_send = QPushButton("Avvia Server HTTP && Invia Comando SSH")
        self.btn_ssh_start_and_send.setObjectName("successButton")
        self.btn_ssh_start_and_send.clicked.connect(self._start_http_and_send_ssh)
        btn_row.addWidget(self.btn_ssh_start_and_send)

        self.btn_ssh_only_server = QPushButton("Solo Avvia Server HTTP")
        self.btn_ssh_only_server.setToolTip("Avvia il server HTTP locale e copia l'URL negli appunti senza inviare comandi")
        self.btn_ssh_only_server.clicked.connect(self._start_http_server_only)
        btn_row.addWidget(self.btn_ssh_only_server)

        self.btn_ssh_stop_server = QPushButton("Ferma Server")
        self.btn_ssh_stop_server.setEnabled(False)
        self.btn_ssh_stop_server.clicked.connect(self.stop_local_http_server)
        btn_row.addWidget(self.btn_ssh_stop_server)

        self.btn_ssh_help = QPushButton("Verifica Sintassi (?)")
        self.btn_ssh_help.setToolTip("Invia 'system -> upgrade -> firmwareFromHttp ?' sul terminale SSH per vedere i parametri")
        self.btn_ssh_help.clicked.connect(self._check_adb_upgrade_syntax)
        btn_row.addWidget(self.btn_ssh_help)
        btn_row.addStretch()
        cmd_layout.addLayout(btn_row)

        self.ssh_progress_bar = QProgressBar()
        self.ssh_progress_bar.setRange(0, 100)
        self.ssh_progress_bar.setValue(0)
        self.ssh_progress_bar.setFormat("Trasferimento HTTP al modem: %p%")
        cmd_layout.addWidget(self.ssh_progress_bar)

        self.ssh_log = QPlainTextEdit()
        self.ssh_log.setObjectName("codeEditor")
        self.ssh_log.setReadOnly(True)
        self.ssh_log.setMaximumHeight(110)
        self.ssh_log.setPlaceholderText("Log del server HTTP locale (connessione del modem ADB e stato download)...")
        cmd_layout.addWidget(self.ssh_log)

        layout.addWidget(cmd_group, 1)
        self._refresh_ssh_http_preview()
        return widget

    # ---- Sotto-scheda 3: Aggiornamento via Web (Browser / HTTP Upload) ----
    def _build_web_subtab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        self.web_notes_label = QLabel(
            "Per i modem ADB (collegati via cavo LAN): seleziona il file di aggiornamento scaricato sul PC, "
            "apri la pagina Web del modem nel browser oppure usa l'upload HTTP diretto se supportato."
        )
        self.web_notes_label.setObjectName("hintLabel")
        self.web_notes_label.setWordWrap(True)
        layout.addWidget(self.web_notes_label)

        # Gruppo Indirizzo Web Modem + Credenziali WebGUI
        target_group = QGroupBox("Indirizzo & Accesso WebGUI del Modem (Cavo LAN)")
        form = QFormLayout(target_group)
        form.setSpacing(6)

        addr_row = QHBoxLayout()
        self.web_scheme_combo = QComboBox()
        self.web_scheme_combo.addItems(["http", "https"])
        self.web_scheme_combo.setFixedWidth(75)
        addr_row.addWidget(self.web_scheme_combo)

        self.web_host_edit = QLineEdit("192.168.1.1")
        self.web_host_edit.setPlaceholderText("IP del modem (es. 192.168.1.1)")
        addr_row.addWidget(self.web_host_edit, 1)

        addr_row.addWidget(QLabel("Porta:"))
        self.web_port_spin = QSpinBox()
        self.web_port_spin.setRange(1, 65535)
        self.web_port_spin.setValue(80)
        self.web_port_spin.setFixedWidth(75)
        addr_row.addWidget(self.web_port_spin)

        self.btn_detect_ip = QPushButton("Rileva IP LAN")
        self.btn_detect_ip.setToolTip("Rileva automaticamente l'IP del gateway/modem collegato via cavo LAN")
        self.btn_detect_ip.clicked.connect(self._detect_lan_gateway)
        addr_row.addWidget(self.btn_detect_ip)

        self.btn_web_check = QPushButton("Verifica WebGUI")
        self.btn_web_check.clicked.connect(self._check_web_gui)
        addr_row.addWidget(self.btn_web_check)
        form.addRow("Indirizzo Modem:", addr_row)

        cred_row = QHBoxLayout()
        self.web_user_edit = QLineEdit("admin")
        self.web_user_edit.setPlaceholderText("Username WebGUI")
        self.web_user_edit.setFixedWidth(130)
        cred_row.addWidget(self.web_user_edit)

        self.web_pass_edit = QLineEdit()
        self.web_pass_edit.setPlaceholderText("Password WebGUI (vuoto = prova File Password)")
        self.web_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        cred_row.addWidget(self.web_pass_edit, 1)

        self.chk_show_web_pass = QCheckBox("Mostra")
        self.chk_show_web_pass.toggled.connect(
            lambda checked: self.web_pass_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )
        cred_row.addWidget(self.chk_show_web_pass)
        form.addRow("Login WebGUI:", cred_row)

        self.web_page_path_edit = QLineEdit("/ui/dboard/system/upgrade")
        self.web_page_path_edit.setPlaceholderText("es. /ui/dboard/system/upgrade  oppure  /")
        form.addRow("Pagina Upgrade:", self.web_page_path_edit)

        self.web_status_label = QLabel("Pronto.")
        self.web_status_label.setObjectName("hintLabel")
        form.addRow("Stato:", self.web_status_label)

        layout.addWidget(target_group)

        # Gruppo Selezione File Firmware Locale + Invio Automatico / Browser
        file_group = QGroupBox("File Aggiornamento Firmware (dal PC) & Avvio via LAN")
        file_form = QFormLayout(file_group)
        file_form.setSpacing(6)

        file_row = QHBoxLayout()
        self.web_file_edit = QLineEdit()
        self.web_file_edit.setReadOnly(True)
        self.web_file_edit.setPlaceholderText("Seleziona il file firmware scaricato (.sig, .bin, .img, .pkg, .upg, .tar)...")
        file_row.addWidget(self.web_file_edit, 1)

        self.btn_pick_fw = QPushButton("Seleziona File...")
        self.btn_pick_fw.setObjectName("primaryButton")
        self.btn_pick_fw.clicked.connect(self._pick_web_firmware)
        file_row.addWidget(self.btn_pick_fw)

        self.btn_copy_fw_path = QPushButton("Copia Percorso")
        self.btn_copy_fw_path.setToolTip("Copia il percorso del file negli appunti per incollarlo nel browser")
        self.btn_copy_fw_path.clicked.connect(self._copy_fw_path)
        file_row.addWidget(self.btn_copy_fw_path)
        file_form.addRow("File Firmware:", file_row)

        open_row = QHBoxLayout()
        self.btn_upload_http = QPushButton("Aggiorna Firmware ADB via LAN (Automatico)")
        self.btn_upload_http.setObjectName("successButton")
        self.btn_upload_http.setToolTip(
            "Esegue login WebGUI automatico con cookie, rileva il form di upload (e token CSRF) e carica il firmware"
        )
        self.btn_upload_http.clicked.connect(self._upload_via_http)
        open_row.addWidget(self.btn_upload_http)

        self.btn_open_browser = QPushButton("Apri Pagina nel Browser")
        self.btn_open_browser.setToolTip("Apre la pagina Web del modem nel browser e copia il percorso file negli appunti")
        self.btn_open_browser.clicked.connect(self._open_in_browser)
        open_row.addWidget(self.btn_open_browser)
        open_row.addStretch()
        file_form.addRow("", open_row)

        layout.addWidget(file_group)

        # Gruppo Opzioni Avanzate & Log
        direct_group = QGroupBox("Opzioni Avanzate Endpoint (lascia vuoto per rilevamento automatico) & Log")
        d_form = QFormLayout(direct_group)
        d_form.setSpacing(6)

        ep_row = QHBoxLayout()
        self.web_upload_path_edit = QLineEdit("")
        self.web_upload_path_edit.setPlaceholderText("Vuoto = rilevamento automatico del form dalla WebGUI ADB")
        ep_row.addWidget(self.web_upload_path_edit, 1)

        ep_row.addWidget(QLabel("Campo form:"))
        self.web_field_edit = QLineEdit("firmware")
        self.web_field_edit.setFixedWidth(120)
        ep_row.addWidget(self.web_field_edit)
        d_form.addRow("Endpoint manuale:", ep_row)

        self.web_log = QPlainTextEdit()
        self.web_log.setObjectName("codeEditor")
        self.web_log.setReadOnly(True)
        self.web_log.setMaximumHeight(130)
        self.web_log.setPlaceholderText("Log passo-passo aggiornamento ADB via LAN...")
        d_form.addRow("Log:", self.web_log)

        layout.addWidget(direct_group, 1)
        return widget

    # ---- Sincronizzazione profilo e host LAN ----
    def set_profile(self, profile: DeviceProfile) -> None:
        self._profile = profile
        default_usb = str(profile.cli.get("default_usb_path", "usb0:"))
        self.usb_path_edit.setText(default_usb)

        web_cfg = profile.web_upgrade or {}
        if web_cfg:
            scheme = str(web_cfg.get("scheme", "http"))
            idx = self.web_scheme_combo.findText(scheme)
            if idx >= 0:
                self.web_scheme_combo.setCurrentIndex(idx)
            self.web_port_spin.setValue(int(web_cfg.get("port", 80)))
            self.web_page_path_edit.setText(str(web_cfg.get("page_path", "/")))
            self.web_upload_path_edit.setText(str(web_cfg.get("upload_path", "")))
            self.web_field_edit.setText(str(web_cfg.get("file_field", "firmware")))
            if web_cfg.get("notes"):
                self.web_notes_label.setText(str(web_cfg["notes"]))

        if profile.connection.get("host"):
            self.web_host_edit.setText(str(profile.connection["host"]))
        if profile.connection.get("username"):
            self.web_user_edit.setText(str(profile.connection["username"]))

        # Seleziona automaticamente il metodo predefinito del profilo:
        # - ssh_http -> tab 3 (ADB VM B8802: SSH + Server HTTP locale)
        # - web      -> tab 4 (WebGUI / Browser)
        # - usb      -> tab 0 (Chiavetta USB CLI)
        method = profile.default_upgrade_method
        if method == "ssh_http":
            self.method_tabs.setCurrentIndex(3)
        elif method == "web":
            self.method_tabs.setCurrentIndex(4)
        else:
            self.method_tabs.setCurrentIndex(0)
        if profile.connection.get("host"):
            self._lan_target_host = str(profile.connection["host"])
            pc_ip = detect_local_ip_for_target(self._lan_target_host)
            self.ssh_local_ip_edit.setText(pc_ip)
            self.tftp_pc_ip_edit.setText(pc_ip)

        # Popola il menu a tendina delle porte LAN temporanee per TFTP (Huawei, Cisco, Aethra, ecc.)
        if hasattr(self, "tftp_lan_iface_combo"):
            def_tftp_lan = str(
                profile.cli.get("default_tftp_lan_interface")
                or profile.cli.get("default_lan_interface")
                or "GigabitEthernet0/0/0"
            )
            candidates: list[str] = [def_tftp_lan]
            for key in ("lan_interfaces", "port_interfaces"):
                for item in profile.cli.get(key, []):
                    s = str(item)
                    if s and s not in candidates:
                        candidates.append(s)
            self.tftp_lan_iface_combo.blockSignals(True)
            self.tftp_lan_iface_combo.clear()
            for c in candidates:
                self.tftp_lan_iface_combo.addItem(c)
            self.tftp_lan_iface_combo.setCurrentText(def_tftp_lan)
            self.tftp_lan_iface_combo.blockSignals(False)

        self.refresh_preview()
        self._refresh_xmodem_preview()
        self._refresh_tftp_preview()
        self._refresh_ssh_http_preview()

    def set_lan_host(self, host: str) -> None:
        if host.strip():
            self._lan_target_host = host.strip()
            self.web_host_edit.setText(self._lan_target_host)
            pc_ip = detect_local_ip_for_target(self._lan_target_host)
            self.ssh_local_ip_edit.setText(pc_ip)
            self.tftp_pc_ip_edit.setText(pc_ip)
            self._refresh_tftp_preview()
            self._refresh_ssh_http_preview()

    # ---- Azioni USB ----
    def _on_mode_changed(self) -> None:
        is_custom = self.mode_combo.currentData() == "custom"
        self.custom_cmd_edit.setEnabled(is_custom)
        self.refresh_preview()

    def refresh_preview(self) -> None:
        if not self._profile:
            return
        mode = str(self.mode_combo.currentData())
        req = UsbUpdateRequest(
            usb_path=self.usb_path_edit.text(),
            firmware_file=self.firmware_edit.text(),
            mode="direct" if mode == "direct" else "copy_and_boot",
            include_reload=self.chk_reload.isChecked(),
            custom_command=self.custom_cmd_edit.text() if mode == "custom" else "",
        )
        try:
            commands = build_usb_update_commands(self._profile, req)
            self.preview_edit.setPlainText("\n".join(commands))
        except CommandBuildError as exc:
            self.preview_edit.setPlainText(f"# {exc}")

    def _list_usb_files(self) -> None:
        if not self._profile:
            return
        cmds = build_usb_list_commands(self._profile, self.usb_path_edit.text())
        self.send_commands_requested.emit(cmds, "Elenco file sulla chiavetta USB")

    def _execute_update(self) -> None:
        raw_lines = self.preview_edit.toPlainText().splitlines()
        commands = [line for line in raw_lines if not line.strip().startswith("#")]
        if not any(line.strip() for line in commands):
            QMessageBox.warning(
                self,
                "Dati incompleti",
                "Inserisci il nome del file firmware USB o un comando personalizzato valido.",
            )
            return

        reply = QMessageBox.question(
            self,
            "Conferma Aggiornamento Firmware USB",
            "Stai per inviare i seguenti comandi di aggiornamento al router:\n\n"
            + "\n".join(commands[:12])
            + ("\n..." if len(commands) > 12 else "")
            + "\n\nVuoi procedere?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.send_operation_requested.emit(commands, "Aggiornamento firmware da USB", True, "usb_firmware")

    # ---- Azioni Solo Console (XMODEM / XMODEM-1K) ----
    def _pick_xmodem_file(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Seleziona file firmware, patch o configurazione per XMODEM",
            "",
            "Firmware e Config (*.bin *.cc *.pat *.bg8544e *.atosnt.p *.pkg *.tgz *.cfg *.txt *.usr);;Tutti i file (*.*)",
        )
        if path_str:
            self.xm_file_edit.setText(path_str)
            ext = Path(path_str).suffix.lower()
            if ext in (".cfg", ".txt", ".usr", ".rsc", ".conf"):
                self.xm_type_combo.setCurrentIndex(1)
            else:
                self.xm_type_combo.setCurrentIndex(0)
            self.xm_log.appendPlainText(f"[FILE] Selezionato: {path_str}")
            self._refresh_xmodem_preview()

    def _refresh_xmodem_preview(self) -> None:
        if not hasattr(self, "xm_precmd_edit"):
            return
        file_str = self.xm_file_edit.text().strip()
        if not file_str:
            self.xm_eta_label.setText("Seleziona un file per calcolare il tempo stimato al baudrate della porta COM.")
            self.xm_precmd_edit.setPlainText("# Nessun comando di preparazione (oppure seleziona un file).")
            return

        path = Path(file_str)
        if path.is_file():
            size = path.stat().st_size
            baud = (
                self._engine.current_settings.baudrate
                if (self._engine and self._engine.current_settings.baudrate)
                else (self._profile.serial.get("baudrate", 9600) if self._profile else 9600)
            )
            eta_cur = estimate_serial_transfer_seconds(size, int(baud))
            eta_115 = estimate_serial_transfer_seconds(size, 115200)
            size_lbl = f"{size / (1024 * 1024):.2f} MB" if size >= 1024 * 1024 else f"{size / 1024:.1f} KB"
            warn = ""
            if eta_cur > 600:
                warn = "  ⚠ File grande per la seriale: consigliato 'Console + TFTP Integrato' (molto più veloce)!"
            self.xm_eta_label.setText(
                f"Dimensione: {size_lbl}  •  A {baud} baud: {format_duration_it(eta_cur)}  "
                f"(a 115200 baud: {format_duration_it(eta_115)}){warn}"
            )

        if not self.chk_xm_precmd.isChecked():
            self.xm_precmd_edit.setPlainText("# Avvio diretto XMODEM (il router deve essere già in attesa del segnale 'C'/NAK).")
            return

        kind = str(self.xm_type_combo.currentData() or "firmware")
        tpl_key = "xmodem_prepare_config" if kind == "config" else "xmodem_prepare_firmware"
        tpl = self._profile.templates.get(tpl_key, []) if self._profile else []
        if tpl:
            rendered = [line.format(filename=path.name) for line in tpl]
            self.xm_precmd_edit.setPlainText("\n".join(rendered))
        else:
            vendor = self._profile.vendor if self._profile else "questo modem"
            self.xm_precmd_edit.setPlainText(
                f"# Su {vendor} metti il modem in ricezione XMODEM (es. Huawei BootROM Ctrl+B -> Serial/XMODEM, "
                f"o ROMMON 'xmodem -c') poi clicca 'Avvia Trasferimento XMODEM'."
            )

    def _start_xmodem_transfer(self) -> None:
        if self._engine is None or not self._engine.is_connected:
            QMessageBox.warning(
                self,
                "Console non connessa",
                "Connetti prima il cavo console (COM) nella barra in alto prima di avviare XMODEM.",
            )
            return

        file_str = self.xm_file_edit.text().strip()
        if not file_str or not Path(file_str).is_file():
            QMessageBox.warning(self, "File mancante", "Seleziona prima un file valido dal PC.")
            return

        pre_cmds: list[str] = []
        if self.chk_xm_precmd.isChecked():
            pre_cmds = [
                line
                for line in self.xm_precmd_edit.toPlainText().splitlines()
                if not line.strip().startswith("#")
            ]
            # Rimuovi righe vuote finali se era solo commento
            if not any(c.strip() for c in pre_cmds):
                pre_cmds = []

        use_1k = bool(self.xm_proto_combo.currentData())
        self.btn_xm_start.setEnabled(False)
        self.btn_xm_cancel.setEnabled(True)
        self.xm_progress.setValue(0)
        self.xm_log.appendPlainText(f"[XMODEM] Avvio invio '{Path(file_str).name}' (1K={use_1k})...")

        self._xmodem_worker = _XmodemWorker(
            engine=self._engine,
            file_path=Path(file_str),
            use_1k=use_1k,
            pre_commands=pre_cmds,
        )
        self._xmodem_worker.progress_log.connect(lambda m: self.xm_log.appendPlainText(f"[XMODEM] {m}"))
        self._xmodem_worker.progress_bytes.connect(self._on_xmodem_progress)
        self._xmodem_worker.succeeded.connect(self._on_xmodem_ok)
        self._xmodem_worker.failed.connect(self._on_xmodem_err)
        self._xmodem_worker.start()

    def _cancel_xmodem_transfer(self) -> None:
        if self._xmodem_worker and self._xmodem_worker.isRunning():
            self._xmodem_worker.cancel()
            self.xm_log.appendPlainText("[XMODEM] Richiesta interruzione in corso...")

    def _on_xmodem_progress(self, sent: int, total: int) -> None:
        if total > 0:
            self.xm_progress.setValue(min(100, int((sent * 100) / total)))

    def _on_xmodem_ok(self, total_bytes: int) -> None:
        self.btn_xm_start.setEnabled(True)
        self.btn_xm_cancel.setEnabled(False)
        self.xm_progress.setValue(100)
        self.xm_log.appendPlainText(f"[OK] Trasferimento XMODEM completato ({total_bytes} byte).")
        get_app_logger().info("XMODEM", f"Trasferimento XMODEM completato ({total_bytes} byte).")
        kind = str(self.xm_type_combo.currentData() or "firmware")
        reboot_kind = "usb_config" if kind == "config" else "xmodem"
        self.reboot_prompt_requested.emit(
            f"Trasferimento XMODEM completato ({total_bytes} byte)",
            reboot_kind,
        )

    def _on_xmodem_err(self, error_msg: str) -> None:
        self.btn_xm_start.setEnabled(True)
        self.btn_xm_cancel.setEnabled(False)
        self.xm_log.appendPlainText(f"[ERRORE] {error_msg}")
        get_app_logger().error("XMODEM", f"Errore trasferimento XMODEM: {error_msg}")
        QMessageBox.warning(self, "Errore XMODEM", error_msg)

    # ---- Azioni Console + Server TFTP Integrato (Huawei / Cisco / Aethra / Imola / TP-Link) ----
    def _pick_tftp_file(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Seleziona firmware, patch o configurazione da servire via TFTP",
            "",
            "Firmware e Config (*.cc *.pat *.bin *.bg8544e *.bg6200L *.atosnt.p *.pkg *.tgz *.cfg *.usr *.txt);;Tutti i file (*.*)",
        )
        if path_str:
            self.tftp_file_edit.setText(path_str)
            ext = Path(path_str).suffix.lower()
            if ext in (".cfg", ".usr", ".txt", ".rsc", ".conf"):
                self.tftp_type_combo.setCurrentIndex(1)
            else:
                self.tftp_type_combo.setCurrentIndex(0)
            self.tftp_log.appendPlainText(f"[FILE] Selezionato: {path_str}")
            self._refresh_tftp_preview()

    def _detect_tftp_pc_ip(self) -> None:
        target = self.tftp_router_ip_edit.text().strip() or self._lan_target_host
        detected = detect_local_ip_for_target(target)
        self.tftp_pc_ip_edit.setText(detected)
        self.tftp_log.appendPlainText(f"[LAN] IP locale del PC rilevato verso {target}: {detected}")
        self._refresh_tftp_preview()

    def _build_tftp_lan_commands(self) -> list[str]:
        if not self._profile:
            raise CommandBuildError("Seleziona prima un profilo dispositivo.")
        return build_tftp_lan_setup_commands(
            self._profile,
            interface=self.tftp_lan_iface_combo.currentText(),
            router_ip=self.tftp_router_ip_edit.text(),
            mask_or_cidr=self.tftp_router_mask_edit.text(),
            enable_dhcp=self.chk_tftp_lan_dhcp.isChecked(),
        )

    def _preview_tftp_lan_setup(self) -> None:
        try:
            cmds = self._build_tftp_lan_commands()
        except CommandBuildError as exc:
            QMessageBox.warning(self, "Parametri LAN non validi", str(exc))
            return
        self.tftp_log.appendPlainText("[ANTEPRIMA LAN+DHCP]\n" + "\n".join(cmds))

    def _send_tftp_lan_setup(self) -> None:
        try:
            cmds = self._build_tftp_lan_commands()
        except CommandBuildError as exc:
            QMessageBox.warning(self, "Parametri LAN non validi", str(exc))
            return

        reply = QMessageBox.question(
            self,
            "Configura LAN + DHCP Temporanea sul Modem",
            "Stai per inviare via console i seguenti comandi per attivare LAN + DHCP sul modem "
            "così il PC riceve subito un IP sulla porta LAN:\n\n"
            + "\n".join(cmds)
            + "\n\nProcedere?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self.tftp_log.appendPlainText(
            f"[LAN] Invio configurazione LAN+DHCP ({self.tftp_lan_iface_combo.currentText()} = {self.tftp_router_ip_edit.text()})..."
        )
        self.send_commands_requested.emit(cmds, "Configurazione LAN + DHCP temporanea per TFTP")
        # Rileva automaticamente l'IP ottenuto dal PC dopo ~4.5 secondi (tempo di negoziazione DHCP Windows)
        QTimer.singleShot(4500, self._detect_tftp_pc_ip)

    def _get_tftp_served_filename(self) -> str:
        file_str = self.tftp_file_edit.text().strip()
        if not file_str:
            return ""
        kind = str(self.tftp_type_combo.currentData() or "firmware")
        if kind == "config":
            return resolve_tftp_config_filename(self._profile, file_str)
        return Path(file_str).name

    def _build_tftp_commands(self) -> list[str]:
        file_str = self.tftp_file_edit.text().strip()
        if not file_str:
            return []
        pc_ip = self.tftp_pc_ip_edit.text().strip() or "192.168.1.2"
        kind = str(self.tftp_type_combo.currentData() or "firmware")

        if kind == "config":
            return build_tftp_config_commands(
                self._profile,
                TftpConfigRequest(
                    pc_ip=pc_ip,
                    config_file=file_str,
                    mode="startup",
                    include_reload=self.chk_tftp_reload.isChecked(),
                ),
            )

        filename = Path(file_str).name
        if filename.lower().endswith(".pat") and self._profile and "tftp_patch" in self._profile.templates:
            tpl_key = "tftp_patch"
        else:
            tpl_key = "tftp_firmware"

        cmds: list[str] = []
        if self._profile and tpl_key in self._profile.templates:
            cmds = [line.format(pc_ip=pc_ip, filename=filename) for line in self._profile.templates[tpl_key]]
        else:
            cmds = [f"tftp {pc_ip} get {filename}"]

        if self.chk_tftp_reload.isChecked() and self._profile:
            reload_tpl = self._profile.templates.get("usb_reload", ["reload"])
            cmds.extend(reload_tpl)
        return cmds

    def _refresh_tftp_preview(self) -> None:
        if not hasattr(self, "tftp_preview_edit"):
            return
        file_str = self.tftp_file_edit.text().strip()
        if not file_str:
            self.tftp_preview_edit.setPlainText(
                "# Seleziona un file Firmware/Patch (.cc/.pat/.bin/.bg8544e) o Config (.cfg/.usr/.txt) dal PC."
            )
            return
        cmds = self._build_tftp_commands()
        kind = str(self.tftp_type_combo.currentData() or "firmware")
        orig_name = Path(file_str).name
        served_name = self._get_tftp_served_filename()
        header = (
            f"# Huawei VRP: '{orig_name}' verrà esposto e caricato automaticamente come '{served_name}'\n"
            if kind == "config" and is_huawei_profile(self._profile) and orig_name.lower().endswith(".txt")
            else ""
        )
        self.tftp_preview_edit.setPlainText(header + "\n".join(cmds))

    def _ensure_tftp_server_started(self) -> bool:
        file_str = self.tftp_file_edit.text().strip()
        if not file_str or not Path(file_str).is_file():
            QMessageBox.warning(self, "File mancante", "Seleziona prima un file valido dal PC.")
            return False

        self.tftp_server_starting.emit()
        self.stop_local_tftp_server(silent=True)
        src_path = Path(file_str)
        served_name = self._get_tftp_served_filename() or src_path.name
        port = int(self.tftp_port_spin.value())
        srv = SingleFileTftpServer(
            file_path=src_path,
            port=port,
            on_log=self._tftp_srv_log.emit,
            on_progress=self._tftp_srv_progress.emit,
            on_completed=self._tftp_srv_completed.emit,
            served_filename=served_name,
        )
        try:
            actual_port = srv.start()
        except Exception as exc:
            get_app_logger().exception("TFTP", f"Impossibile avviare il server TFTP su UDP {port}: {exc}", exc)
            QMessageBox.critical(self, "Errore Server TFTP", str(exc))
            return False

        self._local_tftp_server = srv
        self.tftp_progress.setValue(0)
        self.btn_tftp_stop.setEnabled(True)
        rename_note = f" (da '{src_path.name}')" if served_name.lower() != src_path.name.lower() else ""
        self.tftp_status_label.setText(
            f"Server TFTP ATTIVO su UDP {actual_port} ({self.tftp_pc_ip_edit.text().strip()}) -> {served_name}{rename_note}"
        )
        self.tftp_log.appendPlainText(
            f"[TFTP] Server avviato su porta UDP {actual_port}, pronto per '{served_name}'{rename_note}."
        )
        get_app_logger().info(
            "TFTP",
            f"Server TFTP avviato su UDP {actual_port} ({served_name}{rename_note}).",
        )
        return True

    def _start_tftp_only(self) -> None:
        self._ensure_tftp_server_started()

    def _start_tftp_and_send_cli(self) -> None:
        if not self._ensure_tftp_server_started():
            return
        cmds = [
            line
            for line in self.tftp_preview_edit.toPlainText().splitlines()
            if not line.strip().startswith("#")
        ]
        if not any(c.strip() for c in cmds):
            cmds = self._build_tftp_commands()
        reply = QMessageBox.question(
            self,
            "Conferma Invio Comandi TFTP via Console",
            "Il server TFTP integrato è attivo sul PC.\n\n"
            "Stai per inviare via console i seguenti comandi:\n\n"
            + "\n".join(cmds[:12])
            + "\n\nProcedere?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply == QMessageBox.StandardButton.Yes:
            kind = str(self.tftp_type_combo.currentData() or "firmware")
            reboot_kind = "tftp_config" if kind == "config" else "tftp_firmware"
            desc = (
                "Trasferimento configurazione TFTP via console"
                if kind == "config"
                else "Aggiornamento firmware/patch TFTP via console"
            )
            self.send_operation_requested.emit(cmds, desc, True, reboot_kind)

    def stop_local_tftp_server(self, silent: bool = False) -> None:
        if self._local_tftp_server is not None:
            self._local_tftp_server.stop()
            self._local_tftp_server = None
        if hasattr(self, "btn_tftp_stop"):
            self.btn_tftp_stop.setEnabled(False)
            self.tftp_status_label.setText("Server TFTP locale: fermo.")
            if not silent:
                self.tftp_log.appendPlainText("[TFTP] Server TFTP fermato.")

    def _on_tftp_server_log(self, msg: str) -> None:
        self.tftp_log.appendPlainText(f"[TFTP] {msg}")
        low = msg.lower()
        if any(tok in low for tok in ("errore", "error", "timeout", "fallit", "failed", "rifiut")):
            get_app_logger().error("TFTP", msg)
        elif any(tok in low for tok in ("avviso", "warning", "ritent", "retry")):
            get_app_logger().warning("TFTP", msg)
        else:
            get_app_logger().info("TFTP", msg)

    def _on_tftp_server_progress(self, sent: int, total: int) -> None:
        if total > 0:
            self.tftp_progress.setValue(min(100, int((sent * 100) / total)))

    def _on_tftp_server_completed(self, client_ip: str) -> None:
        self.tftp_progress.setValue(100)
        self.tftp_status_label.setText(f"Download TFTP completato dal router ({client_ip})!")
        get_app_logger().info("TFTP", f"Download TFTP completato dal router ({client_ip}).")

    # ---- Azioni SSH + Server HTTP Locale (ADB VM B8802) ----
    def _pick_ssh_firmware(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Seleziona file firmware ADB (.sig) o configurazione",
            "",
            "File Firmware ADB (*.sig *.bin *.img *.pkg *.upg *.tar *.tar.gz);;Tutti i file (*.*)",
        )
        if path_str:
            self.ssh_file_edit.setText(path_str)
            self.ssh_log.appendPlainText(f"[FILE] Selezionato: {path_str}")
            self._refresh_ssh_http_preview()

    def _detect_pc_lan_ip(self) -> None:
        detected = detect_local_ip_for_target(self._lan_target_host)
        self.ssh_local_ip_edit.setText(detected)
        self.ssh_log.appendPlainText(f"[LAN] IP locale del PC rilevato: {detected}")
        self._refresh_ssh_http_preview()

    def _build_ssh_http_url(self, actual_port: int | None = None) -> str:
        fw_path = self.ssh_file_edit.text().strip()
        filename = Path(fw_path).name if fw_path else "firmware.sig"
        ip = self.ssh_local_ip_edit.text().strip() or "192.168.1.10"
        port = actual_port if actual_port is not None else int(self.ssh_http_port_spin.value())
        return f"http://{ip}:{port}/{urllib.parse.quote(filename)}"

    def _build_ssh_http_commands(self, actual_port: int | None = None) -> list[str]:
        tpl_key = str(self.ssh_mode_combo.currentData() or "ssh_http_firmware")
        url = self._build_ssh_http_url(actual_port=actual_port)
        defaults = {
            "ssh_http_firmware": ["system", "upgrade", f"firmwareFromHttp {url}"],
            "ssh_http_firmware_async": ["system", "upgrade", f"firmwareFromHttpAsync {url}"],
            "ssh_http_config": ["system", "upgrade", f"configurationFromHttp {url}"],
        }
        if self._profile and tpl_key in self._profile.templates:
            return [line.format(http_url=url) for line in self._profile.templates[tpl_key]]
        return defaults.get(tpl_key, defaults["ssh_http_firmware"])

    def _refresh_ssh_http_preview(self) -> None:
        if not hasattr(self, "ssh_preview_edit"):
            return
        if not self.ssh_file_edit.text().strip():
            self.ssh_preview_edit.setPlainText("# Seleziona un file firmware (.sig) dal PC per generare il comando SSH.")
            return
        port = self._local_http_server.port if (self._local_http_server and self._local_http_server.is_running) else None
        cmds = self._build_ssh_http_commands(actual_port=port)
        self.ssh_preview_edit.setPlainText("\n".join(cmds))

    def _ensure_http_server_started(self) -> str | None:
        fw_path_str = self.ssh_file_edit.text().strip()
        if not fw_path_str:
            QMessageBox.warning(self, "File mancante", "Seleziona prima il file firmware (.sig) dal PC.")
            return None
        fw_path = Path(fw_path_str)
        if not fw_path.is_file():
            QMessageBox.warning(self, "File non trovato", f"Il file non esiste:\n{fw_path}")
            return None

        self.stop_local_http_server(silent=True)
        port = int(self.ssh_http_port_spin.value())
        server = SingleFileHttpServer(
            file_path=fw_path,
            port=port,
            on_log=self._http_srv_log.emit,
            on_progress=self._http_srv_progress.emit,
            on_completed=self._http_srv_completed.emit,
        )
        try:
            actual_port = server.start()
        except Exception as exc:
            get_app_logger().exception("HTTP", f"Impossibile avviare server HTTP locale: {exc}", exc)
            QMessageBox.critical(self, "Errore Server HTTP", f"Impossibile avviare il server HTTP locale:\n{exc}")
            return None

        self._local_http_server = server
        if actual_port != port:
            self.ssh_http_port_spin.blockSignals(True)
            self.ssh_http_port_spin.setValue(actual_port)
            self.ssh_http_port_spin.blockSignals(False)

        url = server.build_url(self.ssh_local_ip_edit.text().strip())
        self.ssh_progress_bar.setValue(0)
        self.ssh_server_status.setText(f"Server HTTP ATTIVO su porta {actual_port} -> {url}")
        self.btn_ssh_stop_server.setEnabled(True)
        self.ssh_log.appendPlainText(f"[HTTP] Server avviato: {url}")
        return url

    def _start_http_server_only(self) -> None:
        url = self._ensure_http_server_started()
        if url:
            QApplication.clipboard().setText(url)
            self._refresh_ssh_http_preview()
            self.ssh_log.appendPlainText("[HTTP] URL copiato negli appunti. Invia il comando sul terminale SSH.")

    def _start_http_and_send_ssh(self) -> None:
        url = self._ensure_http_server_started()
        if not url:
            return
        # Rigenera comandi con la porta effettiva (se la porta era già occupata e ne è stata assegnata un'altra)
        raw_lines = [
            line.strip()
            for line in self.ssh_preview_edit.toPlainText().splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        if not raw_lines or "http://" not in "\n".join(raw_lines):
            raw_lines = self._build_ssh_http_commands(actual_port=self._local_http_server.port if self._local_http_server else None)
            self.ssh_preview_edit.setPlainText("\n".join(raw_lines))

        reply = QMessageBox.question(
            self,
            "Conferma Aggiornamento Firmware via SSH + HTTP",
            "Il server HTTP locale è attivo e pronto.\n\n"
            "Stai per inviare i seguenti comandi sulla console SSH del modem:\n\n"
            + "\n".join(raw_lines)
            + "\n\nAssicurati che il modem sia connesso in SSH e procedi?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply == QMessageBox.StandardButton.Yes:
            tpl_key = str(self.ssh_mode_combo.currentData() or "ssh_http_firmware")
            if tpl_key == "ssh_http_firmware":
                # firmwareFromHttp riavvia automaticamente il modem ADB al termine
                self.send_commands_requested.emit(raw_lines, "Aggiornamento firmware ADB via SSH + HTTP")
            else:
                reboot_kind = "usb_config" if tpl_key == "ssh_http_config" else "usb_firmware"
                desc = (
                    "Caricamento configurazione ADB via SSH + HTTP"
                    if tpl_key == "ssh_http_config"
                    else "Aggiornamento firmware ADB via SSH + HTTP (async)"
                )
                self.send_operation_requested.emit(raw_lines, desc, True, reboot_kind)

    def _check_adb_upgrade_syntax(self) -> None:
        tpl_key = str(self.ssh_mode_combo.currentData() or "ssh_http_firmware")
        cmd_map = {
            "ssh_http_firmware": "firmwareFromHttp ?",
            "ssh_http_firmware_async": "firmwareFromHttpAsync ?",
            "ssh_http_config": "configurationFromHttp ?",
        }
        cmds = ["system", "upgrade", cmd_map.get(tpl_key, "firmwareFromHttp ?")]
        self.send_commands_requested.emit(cmds, "Verifica sintassi comando upgrade ADB")

    def stop_local_http_server(self, silent: bool = False) -> None:
        if self._local_http_server is not None:
            self._local_http_server.stop()
            self._local_http_server = None
        if hasattr(self, "btn_ssh_stop_server"):
            self.btn_ssh_stop_server.setEnabled(False)
            self.ssh_server_status.setText("Server HTTP locale: fermo.")
            if not silent:
                self.ssh_log.appendPlainText("[HTTP] Server HTTP locale fermato.")

    def _on_http_server_log(self, msg: str) -> None:
        self.ssh_log.appendPlainText(f"[HTTP] {msg}")
        low = msg.lower()
        if any(tok in low for tok in ("errore", "error", "timeout", "fallit", "failed", "404")):
            get_app_logger().error("HTTP", msg)
        else:
            get_app_logger().info("HTTP", msg)

    def _on_http_server_progress(self, sent: int, total: int) -> None:
        if total > 0:
            pct = min(100, int((sent * 100) / total))
            self.ssh_progress_bar.setValue(pct)

    def _on_http_server_completed(self, client_ip: str) -> None:
        self.ssh_progress_bar.setValue(100)
        self.ssh_server_status.setText(f"Download completato dal modem ({client_ip})! Attendi il riavvio.")
        get_app_logger().info("HTTP", f"Download HTTP completato dal modem ({client_ip}).")

    def cleanup(self) -> None:
        self.stop_local_http_server(silent=True)
        self.stop_local_tftp_server(silent=True)
        if self._xmodem_worker and self._xmodem_worker.isRunning():
            self._xmodem_worker.cancel()
            self._xmodem_worker.wait(1500)

    # ---- Azioni Web Upgrade (Browser / HTTP Upload) ----
    def _build_web_target(self) -> WebUpgradeTarget:
        return WebUpgradeTarget(
            host=self.web_host_edit.text().strip() or "192.168.1.1",
            scheme=self.web_scheme_combo.currentText(),
            port=int(self.web_port_spin.value()),
            page_path=self.web_page_path_edit.text().strip() or "/",
            upload_path=self.web_upload_path_edit.text().strip(),
            file_field=self.web_field_edit.text().strip() or "firmware",
            username=self.web_user_edit.text().strip(),
            password=self.web_pass_edit.text(),
        )

    def _detect_lan_gateway(self) -> None:
        gw = detect_local_gateway_ip()
        self.web_host_edit.setText(gw)
        self.web_status_label.setText(f"IP gateway LAN rilevato: {gw}")
        self.web_log.appendPlainText(f"[LAN] Gateway rilevato automaticamente: {gw}")

    def _check_web_gui(self) -> None:
        target = self._build_web_target()
        self.web_status_label.setText("Verifica connessione alla WebGUI...")
        self.btn_web_check.setEnabled(False)
        self._check_worker = _WebCheckWorker(target)
        self._check_worker.finished_check.connect(self._on_web_checked)
        self._check_worker.start()

    def _on_web_checked(self, ok: bool, msg: str) -> None:
        self.btn_web_check.setEnabled(True)
        self.web_status_label.setText(msg)
        self.web_log.appendPlainText(f"[CHECK] {msg}")
        if ok:
            get_app_logger().info("WEB", f"Verifica WebGUI OK: {msg}")
        else:
            get_app_logger().warning("WEB", f"Verifica WebGUI fallita: {msg}")

    def _pick_web_firmware(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Seleziona file aggiornamento firmware",
            "",
            "File Firmware (*.sig *.bin *.img *.pkg *.upg *.tar *.tar.gz *.fw);;File ADB (.sig);;Tutti i file (*.*)",
        )
        if path_str:
            self.web_file_edit.setText(path_str)
            self.web_log.appendPlainText(f"[FILE] Selezionato: {path_str}")

    def _copy_fw_path(self) -> None:
        text = self.web_file_edit.text().strip()
        if not text:
            QMessageBox.information(self, "Nessun file", "Seleziona prima un file firmware.")
            return
        QApplication.clipboard().setText(text)
        self.web_status_label.setText("Percorso file copiato negli appunti.")

    def _open_in_browser(self) -> None:
        target = self._build_web_target()
        if self.web_file_edit.text().strip():
            QApplication.clipboard().setText(self.web_file_edit.text().strip())
        url = open_upgrade_page(target)
        self.web_log.appendPlainText(f"[WEB] Aperta pagina nel browser: {url}")
        if self.web_file_edit.text().strip():
            self.web_status_label.setText("Browser aperto! Il percorso del file firmware è già copiato negli appunti.")

    def _upload_via_http(self) -> None:
        fw_path = self.web_file_edit.text().strip()
        if not fw_path:
            QMessageBox.warning(self, "File mancante", "Seleziona prima il file firmware da caricare.")
            return

        target = self._build_web_target()
        dest_desc = (
            target.build_upload_url()
            if target.upload_path.strip()
            else f"{target.build_page_url()} (login + rilevamento automatico form)"
        )
        reply = QMessageBox.question(
            self,
            "Conferma Aggiornamento Firmware via Web/LAN",
            f"Caricare il file:\n{fw_path}\n\nverso:\n{dest_desc}\n\nProcedere?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        fallback_creds: list[tuple[str, str]] = []
        if self._credentials_manager is not None:
            pid = self._profile.id if self._profile else "adb_router"
            vendor = self._profile.vendor if self._profile else "ADB"
            for entry in self._credentials_manager.get_candidates(profile_id=pid, vendor=vendor):
                if entry.username or entry.password:
                    fallback_creds.append((entry.username or "admin", entry.password))

        self.btn_upload_http.setEnabled(False)
        self.web_status_label.setText("Aggiornamento firmware via LAN in corso...")
        self.web_log.appendPlainText(f"[AVVIO] Invio {Path(fw_path).name} -> {dest_desc}")

        self._upload_worker = _WebUploadWorker(target, Path(fw_path), fallback_credentials=fallback_creds)
        self._upload_worker.progress_log.connect(self._on_upload_progress)
        self._upload_worker.succeeded.connect(self._on_upload_ok)
        self._upload_worker.failed.connect(self._on_upload_err)
        self._upload_worker.start()

    def _on_upload_progress(self, msg: str) -> None:
        self.web_status_label.setText(msg)
        self.web_log.appendPlainText(f"[WEB] {msg}")

    def _on_upload_ok(self, status: int, snippet: str) -> None:
        self.btn_upload_http.setEnabled(True)
        self.web_status_label.setText(f"Upload completato (HTTP {status}).")
        self.web_log.appendPlainText(f"[OK HTTP {status}] {snippet[:400]}")
        get_app_logger().info("WEB", f"Upload firmware Web completato (HTTP {status}).", snippet[:400])
        QMessageBox.information(
            self,
            "Upload inviato",
            f"Il file firmware è stato inviato al modem (HTTP {status}).\n"
            "Attendi il riavvio del dispositivo senza spegnerlo.",
        )

    def _on_upload_err(self, error_msg: str) -> None:
        self.btn_upload_http.setEnabled(True)
        self.web_status_label.setText("Upload HTTP fallito.")
        self.web_log.appendPlainText(f"[ERRORE] {error_msg}")
        get_app_logger().error("WEB", f"Upload firmware HTTP fallito: {error_msg}")
        QMessageBox.warning(
            self,
            "Upload HTTP non riuscito",
            f"{error_msg}\n\nSuggerimento: usa 'Apri Pagina Aggiornamento nel Browser' se il modem richiede login via pagina Web.",
        )
