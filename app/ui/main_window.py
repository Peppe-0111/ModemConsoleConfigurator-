"""Finestra principale di Modem Console Configurator (PySide6) - COM Seriale + LAN Telnet/SSH."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QObject, QThread, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressDialog,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app import __app_name__, __version__
from app.app_logger import ModemOutputErrorScanner, get_app_logger
from app.auto_updater import (
    ReleaseInfo,
    UpdateError,
    check_for_update,
    cleanup_old_update_artifacts,
    consume_update_notice,
    download_release_exe,
    get_effective_github_repo,
    get_effective_github_token,
    is_frozen_windows_exe,
    launch_windows_self_update,
)
from app.command_builder import build_post_operation_reboot_commands, build_reset_commands
from app.credentials_manager import CredentialsManager
from app.models import AppSettings, ConnectionSettings, DeviceProfile
from app.profile_manager import ProfileManager
from app.serial_engine import SerialConsoleEngine, list_available_ports, script_contains_reboot
from app.settings_manager import SettingsManager
from app.ui.credentials_dialog import CredentialsDialog
from app.ui.tab_cloud_minime import CloudMinimeTab
from app.ui.tab_full_config import FullConfigTab
from app.ui.tab_logs import LogsTab
from app.ui.tab_profiles import ProfilesSettingsTab
from app.ui.tab_quick_config import QuickConfigTab
from app.ui.tab_usb_update import UsbUpdateTab
from app.ui.terminal_widget import TerminalWidget


class SerialSignalBridge(QObject):
    """Ponte thread-safe tra i callback del thread console e il thread GUI Qt."""

    data_received = Signal(str)
    raw_data_received = Signal(str)
    status_changed = Signal(bool, str)
    error_occurred = Signal(str)
    login_event = Signal(str)
    script_progress = Signal(int, int, str)
    script_wait_state = Signal(bool, str)
    script_finished = Signal(bool, str)


class AutoUpdateWorker(QThread):
    """Thread in background che controlla GitHub Releases e scarica l'aggiornamento .exe."""

    update_available = Signal(object)  # ReleaseInfo
    download_progress = Signal(int, int)  # downloaded_bytes, total_bytes
    update_ready = Signal(object, str)  # ReleaseInfo, staged_exe_path
    up_to_date = Signal()
    update_failed = Signal(str)

    def __init__(
        self,
        github_repo: str,
        auto_download: bool,
        github_token: str = "",
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._github_repo = github_repo
        self._auto_download = auto_download
        self._github_token = github_token

    def run(self) -> None:
        try:
            release = check_for_update(
                self._github_repo,
                current_version=__version__,
                github_token=self._github_token,
            )
            if release is None:
                self.up_to_date.emit()
                return
            self.update_available.emit(release)
            if not self._auto_download:
                return
            staged_path = download_release_exe(
                release,
                progress_callback=lambda done, total: self.download_progress.emit(done, total),
                github_token=self._github_token,
            )
            self.update_ready.emit(release, str(staged_path))
        except UpdateError as exc:
            self.update_failed.emit(str(exc))
        except Exception as exc:
            self.update_failed.emit(f"Errore imprevisto durante l'aggiornamento: {exc}")


class ResetModemDialog(QDialog):
    """Finestra con conferma di sicurezza per Factory Reset o Solo Riavvio del modem attivo."""

    def __init__(self, profile: DeviceProfile, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Reset / Riavvio Modem — {profile.name}")
        self.setMinimumWidth(480)
        self._profile = profile

        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        warn = QLabel(
            f"Profilo attivo: {profile.name}\n"
            "ATTENZIONE: il Reset di Fabbrica cancella la configurazione salvata sul modem e lo riavvia!"
        )
        warn.setWordWrap(True)
        warn.setStyleSheet("color: #f59e0b; font-weight: 600;")
        layout.addWidget(warn)

        self.rb_factory = QRadioButton("Reset di Fabbrica (cancella configurazione + riavvio)")
        self.rb_factory.setChecked(True)
        self.rb_factory.toggled.connect(self._update_preview)
        layout.addWidget(self.rb_factory)

        self.rb_reboot = QRadioButton("Solo Riavvio (mantiene configurazione salvata)")
        self.rb_reboot.toggled.connect(self._update_preview)
        layout.addWidget(self.rb_reboot)

        layout.addWidget(QLabel("Comandi CLI che verranno inviati (modificabili prima dell'esecuzione):"))
        self.cmds_edit = QPlainTextEdit()
        self.cmds_edit.setObjectName("codeEditor")
        self.cmds_edit.setMaximumHeight(130)
        layout.addWidget(self.cmds_edit)

        self.chk_rearm_autologin = QCheckBox("Riattiva Auto-Login per il rientro automatico dopo il riavvio")
        self.chk_rearm_autologin.setChecked(True)
        layout.addWidget(self.chk_rearm_autologin)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.btn_confirm = QPushButton("Esegui Reset / Riavvio")
        self.btn_confirm.setObjectName("dangerButton")
        self.btn_confirm.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_confirm)

        btn_cancel = QPushButton("Annulla")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)
        layout.addLayout(btn_row)

        self._update_preview()

    def _update_preview(self) -> None:
        mode = "factory" if self.rb_factory.isChecked() else "reboot"
        cmds = build_reset_commands(self._profile, mode=mode)
        self.cmds_edit.setPlainText("\n".join(cmds))
        self.btn_confirm.setText("Conferma Reset di Fabbrica" if mode == "factory" else "Conferma Riavvio")

    def get_commands(self) -> list[str]:
        return self.cmds_edit.toPlainText().splitlines()

    def is_factory_mode(self) -> bool:
        return self.rb_factory.isChecked()

    def rearm_auto_login(self) -> bool:
        return self.chk_rearm_autologin.isChecked()


class SerialParamsDialog(QDialog):
    """Finestra di dialogo per modificare parametri seriali avanzati."""

    def __init__(self, current: ConnectionSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Parametri Avanzati Porta Console (COM)")
        self.setMinimumWidth(340)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.bytesize_combo = QComboBox()
        for v in (8, 7, 6, 5):
            self.bytesize_combo.addItem(str(v), v)
        self._select_data(self.bytesize_combo, current.bytesize)
        form.addRow("Data bits:", self.bytesize_combo)

        self.parity_combo = QComboBox()
        for label, code in [("None (N)", "N"), ("Even (E)", "E"), ("Odd (O)", "O"), ("Mark (M)", "M"), ("Space (S)", "S")]:
            self.parity_combo.addItem(label, code)
        self._select_data(self.parity_combo, current.parity)
        form.addRow("Parity:", self.parity_combo)

        self.stopbits_combo = QComboBox()
        for label, val in [("1", 1), ("1.5", 1.5), ("2", 2)]:
            self.stopbits_combo.addItem(label, val)
        self._select_data(self.stopbits_combo, current.stopbits)
        form.addRow("Stop bits:", self.stopbits_combo)

        self.xonxoff_chk = QCheckBox("Controllo di flusso software (XON/XOFF)")
        self.xonxoff_chk.setChecked(current.xonxoff)
        form.addRow("", self.xonxoff_chk)

        self.rtscts_chk = QCheckBox("Controllo di flusso hardware (RTS/CTS)")
        self.rtscts_chk.setChecked(current.rtscts)
        form.addRow("", self.rtscts_chk)

        self.delay_spin = QSpinBox()
        self.delay_spin.setRange(0, 5000)
        self.delay_spin.setSingleStep(20)
        self.delay_spin.setValue(current.line_delay_ms)
        form.addRow("Ritardo invio righe (ms):", self.delay_spin)

        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @staticmethod
    def _select_data(combo: QComboBox, value: object) -> None:
        idx = combo.findData(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def apply_to(self, settings: ConnectionSettings) -> ConnectionSettings:
        settings.bytesize = int(self.bytesize_combo.currentData())
        settings.parity = str(self.parity_combo.currentData())
        settings.stopbits = float(self.stopbits_combo.currentData())
        settings.xonxoff = self.xonxoff_chk.isChecked()
        settings.rtscts = self.rtscts_chk.isChecked()
        settings.line_delay_ms = int(self.delay_spin.value())
        return settings


class MainWindow(QMainWindow):
    """Finestra principale con barra connessione (COM / LAN Telnet / LAN SSH), 5 schede e terminale live."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{__app_name__} v{__version__}")
        self.setMinimumSize(760, 480)

        self.settings_manager = SettingsManager()
        self.app_settings: AppSettings = self.settings_manager.load()
        self.app_logger = get_app_logger()
        if self.app_settings.log_directory:
            self.app_logger.set_log_directory(Path(self.app_settings.log_directory))
        self._modem_error_scanner = ModemOutputErrorScanner()
        self.profile_manager = ProfileManager()
        self.credentials_manager = CredentialsManager(
            Path(self.app_settings.credentials_file)
            if self.app_settings.credentials_file
            else None
        )
        self.conn_settings = ConnectionSettings(
            baudrate=9600,
            line_delay_ms=self.app_settings.line_delay_ms,
            auto_login=self.app_settings.auto_login_enabled,
        )

        # Ponte segnali thread-safe per il motore console
        self.bridge = SerialSignalBridge()
        self.bridge.data_received.connect(self._on_serial_data)
        self.bridge.raw_data_received.connect(self._on_serial_raw_data)
        self.bridge.status_changed.connect(self._on_serial_status)
        self.bridge.error_occurred.connect(self._on_serial_error)
        self.bridge.login_event.connect(self._on_login_event)
        self.bridge.script_progress.connect(self._on_script_progress)
        self.bridge.script_wait_state.connect(self._on_script_wait_state)
        self.bridge.script_finished.connect(self._on_script_finished)

        self._active_op_description: str = ""
        self._active_op_reboot_kind: str = ""
        self._active_op_already_reboots: bool = False
        self._active_op_had_save: bool = True
        self._active_op_commands: list[str] = []
        self._logs_tab_index: int = -1
        self._saved_splitter_sizes: list[int] | None = None

        self.engine = SerialConsoleEngine(
            on_data=self.bridge.data_received.emit,
            on_raw_data=self.bridge.raw_data_received.emit,
            on_status=self.bridge.status_changed.emit,
            on_error=self.bridge.error_occurred.emit,
            on_login_event=self.bridge.login_event.emit,
        )

        self._update_worker: AutoUpdateWorker | None = None
        self._update_progress_dialog: QProgressDialog | None = None
        self._update_manual_check: bool = False

        self._build_ui()
        self._fit_to_screen()
        self._refresh_ports()
        self._load_profiles_into_combo(self.app_settings.default_profile_id)
        self.tab_cloud.refresh_catalog()

        # Avvia il controllo post-aggiornamento / auto-update subito dopo la visualizzazione
        QTimer.singleShot(350, self._run_startup_update_flow)

    @staticmethod
    def _wrap_scrollable(widget: QWidget) -> QScrollArea:
        """Inserisce una scheda in una QScrollArea trasparente così non forza mai la finestra oltre lo schermo."""
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        area.setWidget(widget)
        return area

    def _fit_to_screen(self) -> None:
        """Adatta automaticamente dimensioni, posizione e splitter della finestra allo schermo del PC."""
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            target_w = max(780, min(1260, int(avail.width() * 0.94)))
            target_h = max(500, min(780, int(avail.height() * 0.90)))
            target_w = min(target_w, avail.width())
            target_h = min(target_h, avail.height())
            self.resize(target_w, target_h)
            x = avail.x() + max(0, (avail.width() - target_w) // 2)
            y = avail.y() + max(0, (avail.height() - target_h) // 2)
            self.move(x, y)
        else:
            target_w = 1180
            self.resize(1180, 720)

        if hasattr(self, "_main_splitter"):
            self._main_splitter.setSizes([int(target_w * 0.58), int(target_w * 0.42)])

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(5)

        # ---- Riga 1: Profilo Router + Tipo Connessione + Stato ----
        row1 = QHBoxLayout()
        row1.setSpacing(6)

        row1.addWidget(QLabel("Profilo:"))
        self.profile_combo = QComboBox()
        self.profile_combo.setMinimumWidth(180)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)
        row1.addWidget(self.profile_combo, 1)

        row1.addWidget(QLabel("Connessione:"))
        self.conn_mode_combo = QComboBox()
        self.conn_mode_combo.addItem("Cavo Console (COM)", "serial")
        self.conn_mode_combo.addItem("LAN - Telnet", "telnet")
        self.conn_mode_combo.addItem("LAN - SSH", "ssh")
        self.conn_mode_combo.currentIndexChanged.connect(self._on_conn_mode_changed)
        row1.addWidget(self.conn_mode_combo)

        self.status_badge = QLabel("● Disconnesso")
        self.status_badge.setObjectName("statusDisconnected")
        row1.addWidget(self.status_badge)

        self.btn_connect = QPushButton("Connetti")
        self.btn_connect.setObjectName("primaryButton")
        self.btn_connect.setMinimumWidth(105)
        self.btn_connect.clicked.connect(self._toggle_connection)
        row1.addWidget(self.btn_connect)

        root.addLayout(row1)

        # ---- Riga 2a: Controlli Seriale COM ----
        self.serial_bar_widget = QWidget()
        s_bar = QHBoxLayout(self.serial_bar_widget)
        s_bar.setContentsMargins(0, 0, 0, 0)
        s_bar.setSpacing(6)

        s_bar.addWidget(QLabel("COM:"))
        self.port_combo = QComboBox()
        self.port_combo.setMinimumWidth(180)
        s_bar.addWidget(self.port_combo, 1)

        self.btn_refresh_ports = QPushButton("Aggiorna COM")
        self.btn_refresh_ports.clicked.connect(self._refresh_ports)
        s_bar.addWidget(self.btn_refresh_ports)

        s_bar.addWidget(QLabel("Baud:"))
        self.baud_combo = QComboBox()
        self.baud_combo.setEditable(True)
        for b in ("9600", "19200", "38400", "57600", "115200"):
            self.baud_combo.addItem(b)
        self.baud_combo.setCurrentText(str(self.conn_settings.baudrate))
        self.baud_combo.setFixedWidth(82)
        s_bar.addWidget(self.baud_combo)

        self.btn_serial_params = QPushButton("Parametri COM...")
        self.btn_serial_params.clicked.connect(self._open_serial_params_dialog)
        s_bar.addWidget(self.btn_serial_params)
        root.addWidget(self.serial_bar_widget)

        # ---- Riga 2b: Controlli LAN (Telnet / SSH per ADB e altri router) ----
        self.lan_bar_widget = QWidget()
        l_bar = QHBoxLayout(self.lan_bar_widget)
        l_bar.setContentsMargins(0, 0, 0, 0)
        l_bar.setSpacing(6)

        l_bar.addWidget(QLabel("IP Router (LAN):"))
        self.lan_host_edit = QLineEdit("192.168.1.1")
        self.lan_host_edit.setFixedWidth(135)
        self.lan_host_edit.textChanged.connect(self._on_lan_host_changed)
        l_bar.addWidget(self.lan_host_edit)

        l_bar.addWidget(QLabel("Porta:"))
        self.lan_port_spin = QSpinBox()
        self.lan_port_spin.setRange(1, 65535)
        self.lan_port_spin.setValue(23)
        self.lan_port_spin.setFixedWidth(68)
        l_bar.addWidget(self.lan_port_spin)

        l_bar.addStretch()
        self.lan_bar_widget.setVisible(False)
        root.addWidget(self.lan_bar_widget)

        # ---- Riga 3: Auto-Login Console (COM + LAN) e File Password Modem ----
        self.auth_bar_widget = QWidget()
        a_bar = QHBoxLayout(self.auth_bar_widget)
        a_bar.setContentsMargins(0, 0, 0, 0)
        a_bar.setSpacing(6)

        self.chk_auto_login = QCheckBox("Auto-Login")
        self.chk_auto_login.setChecked(self.app_settings.auto_login_enabled)
        self.chk_auto_login.setToolTip(
            "Inserisce automaticamente Username, Password e Password Enable (Cisco/Aethra) dal file credenziali"
        )
        self.chk_auto_login.stateChanged.connect(self._on_auto_login_toggled)
        a_bar.addWidget(self.chk_auto_login)

        self.device_state_combo = QComboBox()
        self.device_state_combo.addItem("Stato: Auto", "auto")
        self.device_state_combo.addItem("Già configurato", "configured")
        self.device_state_combo.addItem("Nuovo / Fabbrica", "factory")
        self.device_state_combo.setToolTip(
            "Scegli se provare prima le password dei modem già configurati, di fabbrica, oppure tutte in automatico"
        )
        a_bar.addWidget(self.device_state_combo)

        a_bar.addWidget(QLabel("Utente:"))
        self.login_user_edit = QLineEdit()
        self.login_user_edit.setPlaceholderText("Auto")
        self.login_user_edit.setMaximumWidth(100)
        self.login_user_edit.setToolTip("Lascia vuoto per usare automaticamente il File Password")
        a_bar.addWidget(self.login_user_edit)

        a_bar.addWidget(QLabel("Pwd:"))
        self.login_pass_edit = QLineEdit()
        self.login_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.login_pass_edit.setPlaceholderText("Auto")
        self.login_pass_edit.setMaximumWidth(100)
        self.login_pass_edit.setToolTip("Lascia vuoto per provare automaticamente le password dal file")
        a_bar.addWidget(self.login_pass_edit)

        a_bar.addWidget(QLabel("Enable:"))
        self.login_enable_edit = QLineEdit()
        self.login_enable_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.login_enable_edit.setPlaceholderText("Cisco")
        self.login_enable_edit.setMaximumWidth(95)
        self.login_enable_edit.setToolTip("Password enable opzionale (se vuota usa quelle nel File Password)")
        a_bar.addWidget(self.login_enable_edit)

        self.btn_credentials_file = QPushButton("File Password...")
        self.btn_credentials_file.setToolTip(
            "Apri e modifica il file con tutte le possibili password dei modem (nuovi, configurati e enable)"
        )
        self.btn_credentials_file.clicked.connect(self._open_credentials_dialog)
        a_bar.addWidget(self.btn_credentials_file)

        a_bar.addStretch()
        root.addWidget(self.auth_bar_widget)

        # ---- Area Centrale: Schede a sinistra + Terminale Console Live a destra ----
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        self._main_splitter = splitter

        self.tabs = QTabWidget()
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setMinimumWidth(380)

        self.tab_usb = UsbUpdateTab(credentials_manager=self.credentials_manager, engine=self.engine)
        self.tab_usb.send_commands_requested.connect(self._send_commands_default_delay)
        self.tab_usb.send_operation_requested.connect(self._send_operation_default_delay)
        self.tab_usb.reboot_prompt_requested.connect(self._ask_reboot_after_operation)
        idx0 = self.tabs.addTab(self._wrap_scrollable(self.tab_usb), "1. Aggiornamento")
        self.tabs.setTabToolTip(idx0, "Aggiornamento Firmware & Config via USB / Solo Console XMODEM / TFTP / SSH / Web")

        self.tab_cloud = CloudMinimeTab(self.app_settings)
        self.tab_cloud.send_commands_requested.connect(self._send_minimal_config_commands)
        self.tab_cloud.settings_changed.connect(self._save_settings)
        idx1 = self.tabs.addTab(self._wrap_scrollable(self.tab_cloud), "2. Minime")
        self.tabs.setTabToolTip(idx1, "Generatore Unificato Minime & Archivio File Fastweb / Vodafone / Wind3 / TIM")

        self.tab_full = FullConfigTab()
        self.tab_full.send_script_requested.connect(self._send_commands_with_delay)
        self.tab_full.send_commands_requested.connect(self._send_commands_default_delay)
        self.tab_full.send_operation_requested.connect(self._send_operation_with_delay)
        self.tab_full.tftp_server_starting.connect(lambda: self.tab_usb.stop_local_tftp_server(silent=True))
        self.tab_usb.tftp_server_starting.connect(lambda: self.tab_full.stop_local_tftp_server(silent=True))
        self.tab_full.pause_requested.connect(self.engine.pause_script)
        self.tab_full.resume_requested.connect(self.engine.resume_script)
        self.tab_full.cancel_requested.connect(self.engine.cancel_script)
        self.tab_full.backup_running_config_requested.connect(self._read_running_config)
        idx2 = self.tabs.addTab(self._wrap_scrollable(self.tab_full), "3. Config Completa")
        self.tabs.setTabToolTip(idx2, "Invio Configurazione Completa da File (Console), Chiavetta USB o Server TFTP Integrato")

        self.tab_quick = QuickConfigTab()
        self.tab_quick.send_commands_requested.connect(self._send_commands_default_delay)
        idx3 = self.tabs.addTab(self._wrap_scrollable(self.tab_quick), "4. Wi-Fi / LAN / Porte")
        self.tabs.setTabToolTip(idx3, "Moduli Rapidi: Wi-Fi, IP LAN + DHCP, Nuova VLAN, Porte Access/Trunk, Port Forwarding")

        self.tab_logs = LogsTab(
            app_logger=self.app_logger,
            context_provider=self._get_diagnostic_context,
            console_tail_provider=self._get_console_tail,
        )
        self.tab_logs.error_count_changed.connect(self._on_log_error_count_changed)
        self._logs_tab_index = self.tabs.addTab(self.tab_logs, "5. Log & Errori")
        self.tabs.setTabToolTip(
            self._logs_tab_index,
            "Registro completo degli errori dell'app, risposte di errore del modem e report diagnostici",
        )

        self.tab_profiles = ProfilesSettingsTab(self.profile_manager, self.app_settings)
        self.tab_profiles.profiles_updated.connect(self._load_profiles_into_combo)
        self.tab_profiles.settings_saved.connect(self._save_settings)
        self.tab_profiles.check_updates_requested.connect(self._check_updates_manual)
        self.tab_profiles.hide()

        splitter.addWidget(self.tabs)

        self.terminal = TerminalWidget()
        self.terminal.setMinimumWidth(300)
        self.terminal.set_default_paste_delay_ms(self.conn_settings.line_delay_ms)
        self.terminal.send_command_requested.connect(self._send_single_line)
        self.terminal.send_raw_requested.connect(self._send_raw_bytes)
        self.terminal.paste_lines_requested.connect(self._paste_lines_to_console)
        self.terminal.send_ctrl_c_requested.connect(self._send_ctrl_c)
        self.terminal.send_enter_requested.connect(self._send_enter)
        self.terminal.send_break_requested.connect(self._send_break)
        self.terminal.trigger_auto_login_requested.connect(self._trigger_auto_login)
        self.terminal.save_device_config_requested.connect(self._save_device_config)
        self.terminal.reset_device_requested.connect(self._open_reset_modem_dialog)
        self.terminal.force_continue_requested.connect(self._force_continue_script)
        self.terminal.cancel_script_requested.connect(self.engine.cancel_script)
        self.terminal.auto_pager_toggled.connect(self.engine.set_auto_pager)
        self.terminal.expand_toggled.connect(self._on_terminal_expand_toggled)
        splitter.addWidget(self.terminal)

        splitter.setSizes([720, 480])
        root.addWidget(splitter, 1)

        self.statusBar().showMessage(
            "Pronto. Usa Cavo Console (COM) per Huawei/Aethra/Cisco o Cavo LAN (Telnet/SSH) per ADB."
        )

    # ---- Gestione Modalità Connessione (COM / LAN Telnet / LAN SSH) ----
    def _on_conn_mode_changed(self) -> None:
        mode = str(self.conn_mode_combo.currentData())
        is_serial = mode == "serial"
        self.serial_bar_widget.setVisible(is_serial)
        self.lan_bar_widget.setVisible(not is_serial)
        if mode == "telnet" and self.lan_port_spin.value() == 22:
            self.lan_port_spin.setValue(23)
        elif mode == "ssh" and self.lan_port_spin.value() == 23:
            self.lan_port_spin.setValue(22)

    def _on_lan_host_changed(self, text: str) -> None:
        self.tab_usb.set_lan_host(text)
        self.tab_full.set_lan_host(text)

    def _refresh_ports(self) -> None:
        previous = self.port_combo.currentData()
        self.port_combo.clear()
        ports = list_available_ports(include_simulator=True)
        for p in ports:
            self.port_combo.addItem(p.label, p.device)
        if previous:
            idx = self.port_combo.findData(previous)
            if idx >= 0:
                self.port_combo.setCurrentIndex(idx)
        self.statusBar().showMessage(f"Rilevate {max(0, len(ports) - 1)} porte COM fisiche (+ Simulatore).")

    def _open_serial_params_dialog(self) -> None:
        dlg = SerialParamsDialog(self.conn_settings, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            dlg.apply_to(self.conn_settings)
            self.terminal.set_default_paste_delay_ms(self.conn_settings.line_delay_ms)
            self.statusBar().showMessage(
                f"Parametri seriali aggiornati: {self.conn_settings.bytesize}"
                f"{self.conn_settings.parity}{self.conn_settings.stopbits}, "
                f"ritardo {self.conn_settings.line_delay_ms} ms"
            )

    def _on_auto_login_toggled(self) -> None:
        self.app_settings.auto_login_enabled = self.chk_auto_login.isChecked()
        self.settings_manager.save(self.app_settings)

    def _open_credentials_dialog(self) -> None:
        dlg = CredentialsDialog(
            manager=self.credentials_manager,
            profiles=self.profile_manager.list_profiles(),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.app_settings.credentials_file = dlg.selected_file_path
            self.settings_manager.save(self.app_settings)
            count = len(self.credentials_manager.load())
            self.statusBar().showMessage(
                f"File credenziali salvato ({count} voci): {self.credentials_manager.file_path}"
            )

    def _trigger_auto_login(self) -> None:
        if not self._ensure_connected():
            return
        self.terminal.append_system_message("Riavvio Auto-Login con file credenziali...")
        self.engine.trigger_auto_login()

    def _toggle_connection(self) -> None:
        if self.engine.is_connected:
            self.engine.disconnect()
            return

        mode = str(self.conn_mode_combo.currentData())
        self.conn_settings.mode = mode
        self.conn_settings.auto_login = self.chk_auto_login.isChecked()
        self.conn_settings.device_state_hint = str(self.device_state_combo.currentData())
        self.conn_settings.username = self.login_user_edit.text().strip()
        self.conn_settings.password = self.login_pass_edit.text()
        self.conn_settings.enable_password = self.login_enable_edit.text()

        if mode == "serial":
            port = str(self.port_combo.currentData() or "")
            try:
                baud = int(self.baud_combo.currentText().strip())
            except ValueError:
                QMessageBox.warning(self, "Baud rate non valido", "Inserire un valore numerico valido per il baud rate.")
                return
            self.conn_settings.port = port
            self.conn_settings.baudrate = baud
        else:
            self.conn_settings.host = self.lan_host_edit.text().strip()
            self.conn_settings.tcp_port = int(self.lan_port_spin.value())

        profile = self._current_profile()
        enter_privileged: list[str] = []
        candidates = []
        all_creds = []
        if profile:
            self.conn_settings.line_ending = str(profile.serial.get("line_ending", "\r\n"))
            enter_privileged = list(profile.cli.get("enter_privileged", []))
            self.engine.set_pager_config(
                prompts=list(profile.cli.get("pager_prompts", ["--More--"])),
                continue_key=str(profile.cli.get("pager_continue_key", " ")),
                enabled=self.terminal.is_auto_pager_enabled(),
            )
            if self.conn_settings.auto_login:
                all_creds = self.credentials_manager.load()
                candidates = self.credentials_manager.get_candidates(
                    profile_id=profile.id,
                    vendor=profile.vendor,
                    state_hint=self.conn_settings.device_state_hint,
                )
        elif self.conn_settings.auto_login:
            all_creds = self.credentials_manager.load()
            candidates = self.credentials_manager.get_candidates(
                state_hint=self.conn_settings.device_state_hint,
            )

        log_dir = (
            Path(self.app_settings.log_directory)
            if self.app_settings.auto_save_logs and self.app_settings.log_directory
            else None
        )
        try:
            target_desc = (
                f"COM {self.conn_settings.port} @ {self.conn_settings.baudrate}"
                if mode == "serial"
                else f"{mode.upper()} {self.conn_settings.host}:{self.conn_settings.tcp_port}"
            )
            self.app_logger.info(
                "CONNESSIONE",
                f"Tentativo connessione: {target_desc}",
                f"Profilo: {profile.name if profile else 'N/D'} | Auto-Login: {self.conn_settings.auto_login} | Stato: {self.conn_settings.device_state_hint}",
            )
            self._modem_error_scanner.reset()
            self.engine.connect(
                self.conn_settings,
                log_dir=log_dir,
                credentials_candidates=candidates,
                all_credentials=all_creds,
                enter_privileged=enter_privileged,
            )
        except Exception as exc:
            self.app_logger.exception("CONNESSIONE", f"Errore connessione: {exc}", exc)
            QMessageBox.critical(self, "Errore connessione", str(exc))

    # ---- Profili ----
    def _load_profiles_into_combo(self, preferred_id: str | None = None) -> None:
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        profiles = self.profile_manager.list_profiles()
        vendor_counts: dict[str, int] = {}
        for p in profiles:
            key = (p.vendor or p.name).strip().lower()
            vendor_counts[key] = vendor_counts.get(key, 0) + 1

        selected_idx = 0
        for idx, profile in enumerate(profiles):
            vendor_label = (profile.vendor or profile.name).strip()
            label = (
                vendor_label
                if vendor_counts.get(vendor_label.lower(), 0) <= 1
                else f"{vendor_label} ({profile.name})"
            )
            self.profile_combo.addItem(label, profile.id)
            if preferred_id and profile.id == preferred_id:
                selected_idx = idx
        self.profile_combo.blockSignals(False)
        if profiles:
            self.profile_combo.setCurrentIndex(selected_idx)
            self._on_profile_changed()

    def _current_profile(self) -> DeviceProfile | None:
        pid = self.profile_combo.currentData()
        if not pid:
            return None
        return self.profile_manager.get(str(pid))

    def _on_profile_changed(self) -> None:
        profile = self._current_profile()
        if not profile:
            return
        self.app_settings.default_profile_id = profile.id
        self.settings_manager.save(self.app_settings)

        if not self.engine.is_connected:
            prof_conn = profile.get_serial_settings()
            self.conn_settings.baudrate = 9600
            self.conn_settings.bytesize = prof_conn.bytesize
            self.conn_settings.parity = prof_conn.parity
            self.conn_settings.stopbits = prof_conn.stopbits
            self.conn_settings.line_ending = prof_conn.line_ending
            self.conn_settings.line_delay_ms = prof_conn.line_delay_ms
            self.terminal.set_default_paste_delay_ms(self.conn_settings.line_delay_ms)
            self.baud_combo.setCurrentText("9600")

            # Imposta automaticamente il tipo di connessione consigliato dal profilo (es. Telnet LAN per ADB)
            mode_idx = self.conn_mode_combo.findData(profile.default_connection_mode)
            if mode_idx >= 0:
                self.conn_mode_combo.setCurrentIndex(mode_idx)
            if profile.connection.get("host"):
                self.lan_host_edit.setText(str(profile.connection["host"]))
            if profile.connection.get("tcp_port"):
                self.lan_port_spin.setValue(int(profile.connection["tcp_port"]))

        self.tab_usb.set_profile(profile)
        self.tab_cloud.set_profile(profile)
        self.tab_full.set_profile(profile)
        self.tab_quick.set_profile(profile)
        self.statusBar().showMessage(f"Modem selezionato: {profile.vendor}")

    def _save_settings(self, settings: AppSettings) -> None:
        self.app_settings = settings
        self.settings_manager.save(settings)
        if settings.log_directory:
            self.app_logger.set_log_directory(Path(settings.log_directory))

    def _get_diagnostic_context(self) -> dict[str, str]:
        profile = self._current_profile()
        mode = str(self.conn_mode_combo.currentData() or self.conn_settings.mode)
        if mode == "serial":
            target = f"{self.port_combo.currentData() or self.conn_settings.port} @ {self.baud_combo.currentText()} baud"
        else:
            target = f"{self.lan_host_edit.text().strip()}:{self.lan_port_spin.value()}"
        return {
            "Profilo attivo": f"{profile.name} ({profile.id})" if profile else "Nessuno",
            "Modalità": mode.upper(),
            "Destinazione": target,
            "Connesso": "Sì" if self.engine.is_connected else "No",
            "Auto-Login": "Attivo" if self.chk_auto_login.isChecked() else "Disattivo",
        }

    def _get_console_tail(self) -> str:
        return self.terminal.get_text() if hasattr(self, "terminal") else ""

    def _on_log_error_count_changed(self, error_count: int) -> None:
        if self._logs_tab_index < 0:
            return
        title = f"5. Log & Errori ({error_count})" if error_count > 0 else "5. Log & Errori"
        self.tabs.setTabText(self._logs_tab_index, title)

    # ---- Invio comandi e gestione script ----
    def _ensure_connected(self) -> bool:
        if self.engine.is_connected:
            return True
        QMessageBox.warning(
            self,
            "Dispositivo non connesso",
            "Connetti prima il modem/router (Cavo Console COM, Cavo LAN Telnet/SSH oppure Simulatore).",
        )
        return False

    def _send_single_line(self, line: str) -> None:
        if not self._ensure_connected():
            return
        try:
            self.engine.send_line(line)
        except Exception as exc:
            self.app_logger.exception("CONNESSIONE", f"Errore invio comando manuale: {exc}", exc)
            QMessageBox.warning(self, "Errore invio", str(exc))

    def _send_raw_bytes(self, data: bytes) -> None:
        if not self.engine.is_connected:
            self.statusBar().showMessage("Dispositivo non connesso: premi 'Connetti' per digitare nella console live.")
            return
        try:
            self.engine.send_raw(data)
        except Exception as exc:
            self.app_logger.exception("CONNESSIONE", f"Errore invio tastiera console live: {exc}", exc)
            self.statusBar().showMessage(f"Errore invio console live: {exc}")

    def _paste_lines_to_console(self, lines: list[str], delay_ms: int) -> None:
        if not self._ensure_connected():
            return
        if not lines:
            return
        if delay_ms <= 0:
            try:
                ending = self.conn_settings.line_ending or "\r\n"
                payload = (ending.join(lines) + ending).encode("utf-8")
                self.engine.send_raw(payload)
                self.statusBar().showMessage(f"Incollate {len(lines)} righe nella console live.")
            except Exception as exc:
                self.app_logger.exception("CONNESSIONE", f"Errore incolla in console live: {exc}", exc)
                QMessageBox.warning(self, "Errore incolla", str(exc))
            return
        self._send_commands_with_delay(
            lines,
            delay_ms,
            f"Incolla in console live ({len(lines)} righe)",
        )

    def _send_ctrl_c(self) -> None:
        if self._ensure_connected():
            self.engine.send_ctrl_c()

    def _send_enter(self) -> None:
        if self._ensure_connected():
            self.engine.send_enter()

    def _send_break(self) -> None:
        if not self._ensure_connected():
            return
        try:
            self.engine.send_break()
            self.terminal.append_system_message("Segnale Break inviato (stile Tera Term Alt+B).")
            self.terminal.focus_terminal()
        except Exception as exc:
            self.app_logger.exception("CONNESSIONE", f"Errore invio Break: {exc}", exc)
            QMessageBox.warning(self, "Errore Break", str(exc))

    def _on_terminal_expand_toggled(self, expanded: bool) -> None:
        if expanded:
            self._saved_splitter_sizes = self._main_splitter.sizes()
            self.tabs.setVisible(False)
            self.statusBar().showMessage(
                "Console Live espansa a tutta finestra (stile Tera Term). Premi 'Riduci' per tornare alle schede."
            )
        else:
            self.tabs.setVisible(True)
            if self._saved_splitter_sizes:
                self._main_splitter.setSizes(self._saved_splitter_sizes)
            self.statusBar().showMessage("Vista combinata ripristinata.")

    def _save_device_config(self) -> None:
        profile = self._current_profile()
        if not profile:
            return
        cmds = list(profile.cli.get("save_config", ["write memory"]))
        self._send_commands_default_delay(cmds, "Salvataggio configurazione router")

    def _open_reset_modem_dialog(self) -> None:
        if not self._ensure_connected():
            return
        profile = self._current_profile()
        if not profile:
            return
        dlg = ResetModemDialog(profile, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        cmds = dlg.get_commands()
        if not any(line.strip() for line in cmds):
            return
        label = (
            f"Reset di Fabbrica ({profile.vendor})"
            if dlg.is_factory_mode()
            else f"Riavvio Modem ({profile.vendor})"
        )
        # Usa un ritardo un po' più ampio (700 ms) e attesa prompt così il modem completa reset/conferme [Y/N]
        if dlg.rearm_auto_login() and self.engine._auto_login is not None:
            self.engine._auto_login.reset()
        self._send_commands_with_delay(
            cmds,
            max(700, self.conn_settings.line_delay_ms),
            label,
            wait_for_prompt=True,
            reboot_kind="",
        )

    def _read_running_config(self) -> None:
        profile = self._current_profile()
        if not profile:
            return
        cmds = list(profile.cli.get("show_running_config", ["show running-config"]))
        self._send_commands_default_delay(cmds, "Lettura Running-Config (salva poi con 'Esporta Log')")

    def _send_commands_default_delay(self, lines: list[str], description: str) -> None:
        self._send_commands_with_delay(lines, self.conn_settings.line_delay_ms, description)

    def _send_minimal_config_commands(self, lines: list[str], description: str) -> None:
        self._send_commands_with_delay(
            lines,
            self.conn_settings.line_delay_ms,
            description,
            wait_for_prompt=True,
            reboot_kind="config",
        )

    def _send_operation_default_delay(
        self,
        lines: list[str],
        description: str,
        wait_for_prompt: bool,
        reboot_kind: str,
    ) -> None:
        self._send_commands_with_delay(
            lines,
            self.conn_settings.line_delay_ms,
            description,
            wait_for_prompt=wait_for_prompt,
            reboot_kind=reboot_kind,
        )

    def _send_operation_with_delay(
        self,
        lines: list[str],
        delay_ms: int,
        description: str,
        wait_for_prompt: bool,
        reboot_kind: str,
    ) -> None:
        effective_delay = self.conn_settings.line_delay_ms if delay_ms < 0 else delay_ms
        self._send_commands_with_delay(
            lines,
            effective_delay,
            description,
            wait_for_prompt=wait_for_prompt,
            reboot_kind=reboot_kind,
        )

    def _force_continue_script(self) -> None:
        self.terminal.append_system_message("Proseguimento manuale richiesto dall'utente...")
        self.engine.force_continue_script()

    def _send_commands_with_delay(
        self,
        lines: list[str],
        delay_ms: int,
        description: str,
        wait_for_prompt: bool = False,
        reboot_kind: str = "",
    ) -> None:
        if not self._ensure_connected():
            self.tab_full.set_sending_state(False)
            return
        self._active_op_description = description
        self._active_op_reboot_kind = reboot_kind
        self._active_op_already_reboots = script_contains_reboot(lines)
        self._active_op_commands = list(lines)
        self._active_op_had_save = any(
            l.strip().lower() in ("save", "write", "wr", "write memory", "write mem", "configsave")
            or l.strip().lower().startswith("save ")
            for l in lines
        )

        wait_note = " (attesa completamento attiva)" if wait_for_prompt else ""
        self.app_logger.info(
            "SCRIPT",
            f"Avvio: {description} ({len(lines)} comandi){wait_note}",
            "\n".join(lines[:40]) + ("\n..." if len(lines) > 40 else ""),
        )
        self.terminal.append_system_message(f"Avvio: {description} ({len(lines)} comandi){wait_note}...")
        self.statusBar().showMessage(f"Invio in corso: {description}...")
        try:
            self.engine.send_script(
                lines=lines,
                delay_ms=delay_ms,
                on_progress=self.bridge.script_progress.emit,
                on_finished=self.bridge.script_finished.emit,
                wait_for_prompt=wait_for_prompt,
                on_wait_state=self.bridge.script_wait_state.emit if wait_for_prompt else None,
            )
        except Exception as exc:
            self._active_op_reboot_kind = ""
            self._active_op_commands = []
            self.terminal.set_wait_state(False)
            self.tab_full.set_sending_state(False)
            self.app_logger.exception("SCRIPT", f"Impossibile avviare script '{description}': {exc}", exc)
            QMessageBox.warning(self, "Impossibile inviare script", str(exc))

    def _ask_reboot_after_operation(
        self,
        description: str,
        reboot_kind: str,
        saved_config: bool = True,
    ) -> None:
        """Chiede all'utente se vuole riavviare il modem per applicare le modifiche/aggiornamenti."""
        if not self.engine.is_connected:
            return
        profile = self._current_profile()
        if not profile:
            return
        reboot_cmds = build_post_operation_reboot_commands(profile, reboot_kind)
        if not reboot_cmds:
            return

        cmd_preview = "\n".join(f"  {c if c else '<Invio>'}" for c in reboot_cmds)
        extra_note = ""
        if reboot_kind == "config" and not saved_config and "huawei" in profile.id.lower():
            extra_note = (
                "\n\nNota Huawei: 'reboot fast' riavvia senza salvare modifiche non salvate "
                "(assicurati che la configurazione sia stata salvata con 'save')."
            )

        reply = QMessageBox.question(
            self,
            "Operazione completata — Riavvio Modem",
            f"Operazione completata: {description}.\n\n"
            f"Vuoi effettuare il riavvio del modem ({profile.vendor}) per applicare le modifiche?\n\n"
            f"Comandi che verranno inviati:\n{cmd_preview}{extra_note}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            self.statusBar().showMessage(f"{description}: completata (riavvio rinviato dall'utente).")
            return

        if self.engine._auto_login is not None:
            self.engine._auto_login.reset()
        self._send_commands_with_delay(
            reboot_cmds,
            max(500, self.conn_settings.line_delay_ms),
            f"Riavvio Modem ({profile.vendor})",
            wait_for_prompt=True,
            reboot_kind="",
        )

    # ---- Slot segnali dal motore console ----
    def _on_serial_raw_data(self, raw_text: str) -> None:
        self.terminal.append_raw_output(raw_text)

    def _on_serial_data(self, text: str) -> None:
        findings = self._modem_error_scanner.feed(text)
        if findings:
            profile = self._current_profile()
            prof_label = profile.name if profile else "N/D"
            op_label = self._active_op_description or "Sessione interattiva"
            for level, line, context in findings:
                details = f"Profilo: {prof_label}\nOperazione: {op_label}\n\nContesto output modem:\n{context}"
                self.app_logger.log(level, "MODEM", line, details)

    def _on_serial_status(self, connected: bool, message: str) -> None:
        self.app_logger.info("CONNESSIONE", message)
        if connected:
            self.status_badge.setText("● Connesso")
            self.status_badge.setObjectName("statusConnected")
            self.btn_connect.setText("Disconnetti")
            self.btn_connect.setObjectName("dangerButton")
        else:
            self.status_badge.setText("● Disconnesso")
            self.status_badge.setObjectName("statusDisconnected")
            self.btn_connect.setText("Connetti")
            self.btn_connect.setObjectName("primaryButton")
            self.tab_full.set_sending_state(False)
            self.terminal.set_wait_state(False)

        for w in (self.status_badge, self.btn_connect):
            w.style().unpolish(w)
            w.style().polish(w)

        self.terminal.set_connected(connected)
        self.conn_mode_combo.setEnabled(not connected)
        self.serial_bar_widget.setEnabled(not connected)
        self.lan_bar_widget.setEnabled(not connected)
        self.terminal.append_system_message(message)
        self.statusBar().showMessage(message)
        if connected:
            self.terminal.focus_terminal()

    def _on_serial_error(self, error_msg: str) -> None:
        self.app_logger.error("CONNESSIONE", error_msg)
        self.terminal.append_system_message(f"ERRORE: {error_msg}")
        self.statusBar().showMessage(error_msg)

    def _on_login_event(self, message: str) -> None:
        low = message.lower()
        if any(tok in low for tok in ("fallit", "esaurit", "rifiutat", "errore", "timeout", "negat")):
            self.app_logger.warning("AUTO-LOGIN", message)
        else:
            self.app_logger.info("AUTO-LOGIN", message)
        self.terminal.append_system_message(message)
        self.statusBar().showMessage(message)

    def _on_script_progress(self, current: int, total: int, line: str) -> None:
        self.tab_full.update_progress(current, total, line)
        self.statusBar().showMessage(f"Invio riga {current}/{total}: {line[:60]}")

    def _on_script_wait_state(self, waiting: bool, message: str) -> None:
        self.terminal.set_wait_state(waiting, message)
        if waiting and message:
            self.statusBar().showMessage(message)

    def _on_script_finished(self, success: bool, message: str) -> None:
        self.tab_full.set_sending_state(False)
        self.terminal.set_wait_state(False)
        self.terminal.append_system_message(message)
        self.statusBar().showMessage(message)

        op_desc = self._active_op_description
        reboot_kind = self._active_op_reboot_kind
        already_reboots = self._active_op_already_reboots
        had_save = self._active_op_had_save
        op_cmds = list(self._active_op_commands)
        self._active_op_description = ""
        self._active_op_reboot_kind = ""
        self._active_op_already_reboots = False
        self._active_op_had_save = True
        self._active_op_commands = []

        if success:
            self.app_logger.info("SCRIPT", f"Completato ({op_desc or 'script'}): {message}")
        else:
            is_cancelled = "annullat" in message.lower() or "interrott" in message.lower() and "errore" not in message.lower()
            lvl = "WARNING" if is_cancelled else "ERROR"
            cmd_details = (
                "Comandi dello script:\n" + "\n".join(op_cmds[:40]) + ("\n..." if len(op_cmds) > 40 else "")
                if op_cmds
                else ""
            )
            self.app_logger.log(lvl, "SCRIPT", f"{op_desc or 'Script'}: {message}", cmd_details)

        if success and reboot_kind and not already_reboots and self.engine.is_connected:
            self._ask_reboot_after_operation(op_desc, reboot_kind, saved_config=had_save)
        elif not success and reboot_kind and "errore rilevato dal modem" in message.lower():
            QMessageBox.warning(
                self,
                "Operazione interrotta per errore dal modem",
                message,
            )

    # ---- Auto-Aggiornamento via GitHub Releases ----
    def _run_startup_update_flow(self) -> None:
        """Mostra il popup se l'app si è appena aggiornata; altrimenti controlla nuove release."""
        if is_frozen_windows_exe():
            cleanup_old_update_artifacts()
        notice = consume_update_notice(current_version=__version__)
        if notice is not None:
            details = f"{__app_name__} si è aggiornato automaticamente alla versione v{notice.to_version}!"
            if notice.from_version and notice.from_version != notice.to_version:
                details += f"\n(Versione precedente: v{notice.from_version})"
            if notice.release_notes:
                notes_preview = notice.release_notes[:900]
                if len(notice.release_notes) > 900:
                    notes_preview += "\n..."
                details += f"\n\nNovità della versione:\n{notes_preview}"
            self.statusBar().showMessage(f"App aggiornata automaticamente alla versione v{notice.to_version}.")
            QMessageBox.information(self, "Aggiornamento completato", details)
            return

        if not self.app_settings.auto_update_enabled:
            return
        repo = get_effective_github_repo(self.app_settings.update_github_repo)
        if not repo or not is_frozen_windows_exe():
            return
        self._start_update_check(repo, manual=False)

    def _check_updates_manual(self) -> None:
        repo = get_effective_github_repo(self.app_settings.update_github_repo)
        if not repo:
            QMessageBox.information(
                self,
                "Repository GitHub non configurato",
                "Inserisci prima il repository GitHub (es. utente/ModemConsoleConfigurator) "
                "nel campo 'Repository GitHub' nella scheda 5. Profili.",
            )
            return
        self._start_update_check(repo, manual=True)

    def _start_update_check(self, github_repo: str, manual: bool) -> None:
        if self._update_worker is not None and self._update_worker.isRunning():
            if manual:
                self.statusBar().showMessage("Controllo aggiornamenti già in corso...")
            return

        self._update_manual_check = manual
        if manual:
            self.statusBar().showMessage(f"Controllo aggiornamenti su GitHub ({github_repo})...")

        worker = AutoUpdateWorker(
            github_repo=github_repo,
            auto_download=is_frozen_windows_exe(),
            github_token=get_effective_github_token(self.app_settings.update_github_token),
            parent=self,
        )
        worker.update_available.connect(self._on_update_available)
        worker.download_progress.connect(self._on_update_download_progress)
        worker.update_ready.connect(self._on_update_ready)
        worker.up_to_date.connect(self._on_update_up_to_date)
        worker.update_failed.connect(self._on_update_failed)
        self._update_worker = worker
        worker.start()

    def _close_update_progress_dialog(self) -> None:
        if self._update_progress_dialog is not None:
            self._update_progress_dialog.close()
            self._update_progress_dialog.deleteLater()
            self._update_progress_dialog = None

    def _on_update_available(self, release: ReleaseInfo) -> None:
        if is_frozen_windows_exe():
            self.statusBar().showMessage(
                f"Nuova versione v{release.version} disponibile! Download aggiornamento automatico..."
            )
            dlg = QProgressDialog(
                f"Nuova versione v{release.version} trovata!\n"
                "Download dell'aggiornamento in corso, l'app si riavvierà automaticamente...",
                "",
                0,
                100,
                self,
            )
            dlg.setWindowTitle("Aggiornamento automatico")
            dlg.setCancelButton(None)
            dlg.setWindowModality(Qt.WindowModality.NonModal)
            dlg.setMinimumDuration(0)
            dlg.setValue(0)
            dlg.show()
            self._update_progress_dialog = dlg
            return

        if self._update_manual_check:
            msg = (
                f"È disponibile la nuova versione v{release.version} (attuale: v{__version__}).\n\n"
                "L'installazione automatica è attiva quando l'app viene eseguita dal file .exe su Windows."
            )
            if release.html_url:
                msg += f"\n\nPagina release:\n{release.html_url}"
            QMessageBox.information(self, "Aggiornamento disponibile", msg)

    def _on_update_download_progress(self, downloaded: int, total: int) -> None:
        if self._update_progress_dialog is None:
            return
        if total > 0:
            pct = min(100, int(downloaded * 100 / total))
            self._update_progress_dialog.setRange(0, 100)
            self._update_progress_dialog.setValue(pct)
            mb_done = downloaded / (1024 * 1024)
            mb_tot = total / (1024 * 1024)
            self._update_progress_dialog.setLabelText(
                f"Download aggiornamento in corso... {pct}% ({mb_done:.1f} / {mb_tot:.1f} MB)\n"
                "Al termine l'app si riavvierà automaticamente."
            )
        else:
            self._update_progress_dialog.setRange(0, 0)

    def _on_update_ready(self, release: ReleaseInfo, staged_exe_path: str) -> None:
        self._close_update_progress_dialog()

        if self.engine.is_connected:
            reply = QMessageBox.question(
                self,
                "Aggiornamento pronto",
                f"La nuova versione v{release.version} è stata scaricata.\n"
                "Sei attualmente connesso a un modem: vuoi disconnettere e riavviare ora per aggiornare?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self.statusBar().showMessage(
                    f"Aggiornamento v{release.version} rinviato: verrà applicato al prossimo riavvio."
                )
                return

        try:
            launch_windows_self_update(
                staged_exe=Path(staged_exe_path),
                release=release,
                current_version=__version__,
            )
        except UpdateError as exc:
            self.app_logger.error("UPDATER", f"Impossibile applicare aggiornamento v{release.version}: {exc}")
            QMessageBox.warning(self, "Impossibile applicare l'aggiornamento", str(exc))
            return

        self.app_logger.info("UPDATER", f"Avvio auto-aggiornamento verso v{release.version}.")
        self.statusBar().showMessage(f"Riavvio per completare l'aggiornamento a v{release.version}...")
        self.engine.disconnect()
        self.close()
        app_inst = QApplication.instance()
        if app_inst is not None:
            app_inst.quit()

    def _on_update_up_to_date(self) -> None:
        self._close_update_progress_dialog()
        if self._update_manual_check:
            self.app_logger.info("UPDATER", f"Nessun aggiornamento disponibile (versione corrente v{__version__}).")
            self.statusBar().showMessage(f"L'app è già aggiornata all'ultima versione (v{__version__}).")
            QMessageBox.information(
                self,
                "Nessun aggiornamento",
                f"Stai già usando l'ultima versione disponibile (v{__version__}).",
            )

    def _on_update_failed(self, error_msg: str) -> None:
        self._close_update_progress_dialog()
        self.app_logger.error("UPDATER", f"Controllo/download aggiornamento fallito: {error_msg}")
        if self._update_manual_check:
            self.statusBar().showMessage(f"Controllo aggiornamenti fallito: {error_msg}")
            QMessageBox.warning(self, "Errore controllo aggiornamenti", error_msg)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._close_update_progress_dialog()
        self.tab_logs.cleanup()
        self.tab_usb.cleanup()
        self.tab_full.cleanup()
        self.engine.disconnect()
        for worker in (
            self.tab_cloud._catalog_worker,
            self.tab_cloud._content_worker,
            self.tab_usb._check_worker,
            self.tab_usb._upload_worker,
            self._update_worker,
        ):
            if worker is not None and worker.isRunning():
                worker.wait(1500)
        super().closeEvent(event)
