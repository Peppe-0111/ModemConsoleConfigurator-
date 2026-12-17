"""Scheda per caricare e inviare una configurazione completa da file locale scaricato."""

from __future__ import annotations

import tempfile
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.app_logger import get_app_logger
from app.command_builder import (
    CommandBuildError,
    build_tftp_config_commands,
    build_tftp_lan_setup_commands,
    build_usb_config_copy_commands,
    build_usb_config_list_commands,
    extract_placeholders,
    is_huawei_profile,
    normalize_config_filename_for_profile,
    prepare_config_lines,
    render_placeholders,
    resolve_tftp_config_filename,
)
from app.full_config_analyzer import analyze_full_config
from app.local_http_server import detect_local_ip_for_target
from app.local_tftp_server import SingleFileTftpServer
from app.models import DeviceProfile, TftpConfigRequest, UsbConfigCopyRequest


class FullConfigTab(QWidget):
    """Permette di selezionare un file configurazione completo, personalizzarlo e inviarlo via console, USB o TFTP."""

    send_script_requested = Signal(list, int, str)  # (lines, delay_ms, description)
    send_commands_requested = Signal(list, str)  # (lines, description) per elenco file USB / setup LAN TFTP
    send_operation_requested = Signal(list, int, str, bool, str)  # (lines, delay_ms, desc, wait_for_prompt, reboot_kind)
    tftp_server_starting = Signal()
    pause_requested = Signal()
    resume_requested = Signal()
    cancel_requested = Signal()
    backup_running_config_requested = Signal()
    _tftp_srv_log = Signal(str)
    _tftp_srv_progress = Signal(int, int)
    _tftp_srv_completed = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._profile: DeviceProfile | None = None
        self._raw_file_text: str = ""
        self._paused: bool = False
        self._local_tftp_server: SingleFileTftpServer | None = None
        self._tftp_temp_dir: tempfile.TemporaryDirectory[str] | None = None
        self._lan_target_host: str = "192.168.1.1"
        self._tftp_srv_log.connect(self._on_tftp_server_log)
        self._tftp_srv_progress.connect(self._on_tftp_server_progress)
        self._tftp_srv_completed.connect(self._on_tftp_server_completed)
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(6)

        self.mode_tabs = QTabWidget()

        # ---- Subtab 1: Invio da File Locale (Console) ----
        file_tab = QWidget()
        layout = QVBoxLayout(file_tab)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(8)

        # Selezione file locale
        file_group = QGroupBox("Selezione File Configurazione Completa")
        file_layout = QHBoxLayout(file_group)

        self.file_path_edit = QLineEdit()
        self.file_path_edit.setReadOnly(True)
        self.file_path_edit.setPlaceholderText("Seleziona un file scaricato (.txt, .cfg, .usr, .conf, .rsc)...")
        file_layout.addWidget(self.file_path_edit, 1)

        self.btn_open = QPushButton("Seleziona File...")
        self.btn_open.setObjectName("primaryButton")
        self.btn_open.clicked.connect(self._open_file)
        file_layout.addWidget(self.btn_open)

        self.btn_save_file = QPushButton("Salva File Modificato...")
        self.btn_save_file.setToolTip("Salva su PC la configurazione modificata nell'editor")
        self.btn_save_file.clicked.connect(self._save_modified_file)
        file_layout.addWidget(self.btn_save_file)

        self.btn_backup = QPushButton("Leggi Running-Config")
        self.btn_backup.setToolTip("Invia il comando di lettura configurazione corrente sul router")
        self.btn_backup.clicked.connect(self.backup_running_config_requested.emit)
        file_layout.addWidget(self.btn_backup)

        layout.addWidget(file_group)

        # Riepilogo compatto in sola lettura del file caricato (le modifiche LAN/Wi-Fi si fanno nella scheda 4)
        self.summary_label = QLabel("")
        self.summary_label.setObjectName("hintLabel")
        self.summary_label.setWordWrap(True)
        self.summary_label.setVisible(False)
        layout.addWidget(self.summary_label)

        # Tabella variabili opzionali (visibile solo se il file contiene {{VAR}})
        self.vars_group = QGroupBox("Variabili rilevate nel file ({{VAR}})")
        vars_layout = QVBoxLayout(self.vars_group)
        self.vars_table = QTableWidget(0, 2)
        self.vars_table.setHorizontalHeaderLabels(["Variabile", "Valore"])
        self.vars_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.vars_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.vars_table.setMaximumHeight(110)
        self.vars_table.itemChanged.connect(self._render_from_vars)
        vars_layout.addWidget(self.vars_table)
        self.vars_group.setVisible(False)
        layout.addWidget(self.vars_group)

        # Editor / Anteprima configurazione
        editor_group = QGroupBox("Anteprima / Modifica Configurazione Completa")
        editor_layout = QVBoxLayout(editor_group)

        self.editor = QPlainTextEdit()
        self.editor.setObjectName("codeEditor")
        self.editor.setPlaceholderText(
            "Seleziona un file di configurazione completo oppure incolla qui lo script da inviare al router..."
        )
        editor_layout.addWidget(self.editor, 1)

        # Opzioni invio
        opts_row = QHBoxLayout()
        opts_row.addWidget(QLabel("Ritardo tra righe (ms):"))
        self.delay_spin = QSpinBox()
        self.delay_spin.setRange(0, 5000)
        self.delay_spin.setSingleStep(20)
        self.delay_spin.setValue(120)
        opts_row.addWidget(self.delay_spin)

        self.chk_skip_comments = QCheckBox("Salta commenti")
        self.chk_skip_comments.setChecked(True)
        opts_row.addWidget(self.chk_skip_comments)

        self.chk_wrap_cfg = QCheckBox("Avvolgi in modalità config")
        self.chk_wrap_cfg.setChecked(False)
        self.chk_wrap_cfg.setToolTip("Aggiunge automaticamente configure terminal / system-view prima e end / return dopo")
        opts_row.addWidget(self.chk_wrap_cfg)

        self.chk_save_after = QCheckBox("Salva al termine")
        self.chk_save_after.setChecked(True)
        opts_row.addWidget(self.chk_save_after)
        opts_row.addStretch()
        editor_layout.addLayout(opts_row)

        layout.addWidget(editor_group, 1)

        # Barra di avanzamento e pulsanti controllo invio
        ctrl_row = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("In attesa")
        ctrl_row.addWidget(self.progress_bar, 1)

        self.btn_send = QPushButton("Invia Configurazione Completa")
        self.btn_send.setObjectName("successButton")
        self.btn_send.clicked.connect(self._start_send)
        ctrl_row.addWidget(self.btn_send)

        self.btn_pause = QPushButton("Pausa")
        self.btn_pause.setEnabled(False)
        self.btn_pause.clicked.connect(self._toggle_pause)
        ctrl_row.addWidget(self.btn_pause)

        self.btn_stop = QPushButton("Stop")
        self.btn_stop.setObjectName("dangerButton")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.cancel_requested.emit)
        ctrl_row.addWidget(self.btn_stop)

        layout.addLayout(ctrl_row)
        self.mode_tabs.addTab(file_tab, "Invio da File Locale (Console)")

        # ---- Subtab 2: Copia Configurazione Completa da Chiavetta USB (per Modem) ----
        self.mode_tabs.addTab(self._build_usb_config_subtab(), "Copia da Chiavetta USB (per Modem)")

        # ---- Subtab 3: Caricamento Configurazione Completa via TFTP (Server Integrato) ----
        self.mode_tabs.addTab(self._build_tftp_config_subtab(), "Caricamento via TFTP")
        outer.addWidget(self.mode_tabs, 1)

    def _build_usb_config_subtab(self) -> QWidget:
        widget = QWidget()
        v_layout = QVBoxLayout(widget)
        v_layout.setContentsMargins(6, 6, 6, 6)
        v_layout.setSpacing(8)

        self.usb_vendor_hint = QLabel(
            "Seleziona il profilo modem nella barra in alto: i comandi USB si adattano automaticamente "
            "(Huawei VRP, Aethra ATOS-NT, Cisco IOS/IOS-XE, ADB, MikroTik)."
        )
        self.usb_vendor_hint.setObjectName("hintLabel")
        self.usb_vendor_hint.setWordWrap(True)
        v_layout.addWidget(self.usb_vendor_hint)

        cfg_group = QGroupBox("Parametri Copia Configurazione da Chiavetta USB")
        form = QFormLayout(cfg_group)
        form.setSpacing(8)

        path_row = QHBoxLayout()
        self.usb_path_edit = QLineEdit("usb0:/")
        self.usb_path_edit.setPlaceholderText("es. usb0:/ (Huawei) • f: (Aethra) • usbflash0: (Cisco)")
        self.usb_path_edit.textChanged.connect(self._refresh_usb_preview)
        path_row.addWidget(self.usb_path_edit, 1)

        self.btn_usb_list = QPushButton("Elenca file su USB")
        self.btn_usb_list.setToolTip("Invia al modem il comando per elencare i file sulla chiavetta USB")
        self.btn_usb_list.clicked.connect(self._list_usb_files)
        path_row.addWidget(self.btn_usb_list)
        form.addRow("Percorso Chiavetta USB:", path_row)

        self.usb_file_edit = QLineEdit()
        self.usb_file_edit.setPlaceholderText("Nome esatto file sulla chiavetta (es. config_cliente.cfg / cliente.usr)")
        self.usb_file_edit.textChanged.connect(self._refresh_usb_preview)
        form.addRow("File Configurazione su USB:", self.usb_file_edit)

        self.usb_mode_combo = QComboBox()
        self.usb_mode_combo.addItem("Copia in Flash / Startup / defaultconf (Consigliato)", "startup")
        self.usb_mode_combo.addItem("Caricamento diretto / Running / userconf", "direct")
        self.usb_mode_combo.currentIndexChanged.connect(self._refresh_usb_preview)
        form.addRow("Modalità caricamento:", self.usb_mode_combo)

        self.usb_reload_chk = QCheckBox("Riavvia automaticamente al termine (senza chiedere conferma)")
        self.usb_reload_chk.setChecked(False)
        self.usb_reload_chk.setToolTip(
            "Se deselezionato (consigliato), l'app attende la fine della copia, imposta la configurazione "
            "e poi chiede se effettuare il riavvio"
        )
        self.usb_reload_chk.stateChanged.connect(self._refresh_usb_preview)
        form.addRow("", self.usb_reload_chk)

        v_layout.addWidget(cfg_group)

        prev_group = QGroupBox("Comandi CLI Generati per il Modem Attivo (modificabili prima dell'invio)")
        prev_layout = QVBoxLayout(prev_group)

        self.usb_preview_edit = QPlainTextEdit()
        self.usb_preview_edit.setObjectName("codeEditor")
        self.usb_preview_edit.setPlaceholderText(
            "Inserisci il nome del file sulla chiavetta USB per vedere i comandi specifici del modem..."
        )
        prev_layout.addWidget(self.usb_preview_edit, 1)

        usb_btn_row = QHBoxLayout()
        btn_usb_regen = QPushButton("Rigenera Comandi")
        btn_usb_regen.clicked.connect(self._refresh_usb_preview)
        usb_btn_row.addWidget(btn_usb_regen)

        btn_usb_copy = QPushButton("Copia Comandi")
        btn_usb_copy.clicked.connect(self._copy_usb_commands)
        usb_btn_row.addWidget(btn_usb_copy)

        usb_btn_row.addStretch()

        self.btn_usb_send = QPushButton("Avvia Copia Configurazione da USB")
        self.btn_usb_send.setObjectName("successButton")
        self.btn_usb_send.clicked.connect(self._send_usb_copy)
        usb_btn_row.addWidget(self.btn_usb_send)

        prev_layout.addLayout(usb_btn_row)
        v_layout.addWidget(prev_group, 1)
        return widget

    def _build_tftp_config_subtab(self) -> QWidget:
        widget = QWidget()
        v_layout = QVBoxLayout(widget)
        v_layout.setContentsMargins(6, 6, 6, 6)
        v_layout.setSpacing(8)

        self.tftp_vendor_hint = QLabel(
            "Carica una configurazione completa sul modem tramite il Server TFTP integrato (UDP 69). "
            "I comandi CLI si adattano al profilo attivo (Huawei, Cisco, Aethra, ADB, Imola, TP-Link). "
            "Su Huawei i file .txt vengono automaticamente esposti e caricati con estensione .cfg."
        )
        self.tftp_vendor_hint.setObjectName("hintLabel")
        self.tftp_vendor_hint.setWordWrap(True)
        v_layout.addWidget(self.tftp_vendor_hint)

        # Passo 1 opzionale: LAN + DHCP temporanea per modem sbiancati
        lan_grp = QGroupBox("Passo 1 (Opzionale — Modem Sbiancato) — Configura LAN + DHCP Temporanea via Console")
        lan_form = QFormLayout(lan_grp)
        lan_form.setSpacing(6)

        lan_row = QHBoxLayout()
        self.tftp_lan_iface_combo = QComboBox()
        self.tftp_lan_iface_combo.setEditable(True)
        self.tftp_lan_iface_combo.setMinimumWidth(165)
        self.tftp_lan_iface_combo.setToolTip("Porta LAN del modem collegata al PC (es. GigabitEthernet0/0/0, Vlanif1, eth0)")
        lan_row.addWidget(self.tftp_lan_iface_combo)

        lan_row.addWidget(QLabel("IP Modem:"))
        self.tftp_router_ip_edit = QLineEdit("192.168.1.1")
        self.tftp_router_ip_edit.setFixedWidth(110)
        lan_row.addWidget(self.tftp_router_ip_edit)

        lan_row.addWidget(QLabel("Mask:"))
        self.tftp_router_mask_edit = QLineEdit("255.255.255.0")
        self.tftp_router_mask_edit.setFixedWidth(110)
        lan_row.addWidget(self.tftp_router_mask_edit)

        self.chk_tftp_lan_dhcp = QCheckBox("Attiva DHCP")
        self.chk_tftp_lan_dhcp.setChecked(True)
        lan_row.addWidget(self.chk_tftp_lan_dhcp)
        lan_row.addStretch()
        lan_form.addRow("Porta LAN / IP:", lan_row)

        lan_btn_row = QHBoxLayout()
        self.btn_tftp_setup_lan = QPushButton("1. Configura LAN + DHCP sul Modem")
        self.btn_tftp_setup_lan.setObjectName("primaryButton")
        self.btn_tftp_setup_lan.setToolTip(
            "Invia via console IP LAN + server DHCP temporaneo sul modem così Windows riceve subito un IP sulla porta LAN"
        )
        self.btn_tftp_setup_lan.clicked.connect(self._send_tftp_lan_setup)
        lan_btn_row.addWidget(self.btn_tftp_setup_lan)

        self.btn_tftp_preview_lan = QPushButton("Mostra Comandi LAN")
        self.btn_tftp_preview_lan.clicked.connect(self._preview_tftp_lan_setup)
        lan_btn_row.addWidget(self.btn_tftp_preview_lan)
        lan_btn_row.addStretch()
        lan_form.addRow("", lan_btn_row)
        v_layout.addWidget(lan_grp)

        # Passo 2: File configurazione & Server TFTP integrato
        srv_grp = QGroupBox("Passo 2 — File Configurazione Completa & Server TFTP Integrato (UDP 69)")
        form = QFormLayout(srv_grp)
        form.setSpacing(6)

        file_row = QHBoxLayout()
        self.tftp_file_edit = QLineEdit()
        self.tftp_file_edit.setReadOnly(True)
        self.tftp_file_edit.setPlaceholderText("Seleziona file configurazione (.cfg, .txt, .usr, .conf, .rsc)...")
        self.tftp_file_edit.textChanged.connect(self._refresh_tftp_preview)
        file_row.addWidget(self.tftp_file_edit, 1)

        self.btn_tftp_pick = QPushButton("Seleziona File...")
        self.btn_tftp_pick.setObjectName("primaryButton")
        self.btn_tftp_pick.clicked.connect(self._pick_tftp_file)
        file_row.addWidget(self.btn_tftp_pick)

        self.btn_tftp_from_editor = QPushButton("Usa Config Scheda 1")
        self.btn_tftp_from_editor.setToolTip(
            "Usa la configurazione attualmente aperta/modificata nella scheda 'Invio da File Locale (Console)'"
        )
        self.btn_tftp_from_editor.clicked.connect(self._use_editor_config_for_tftp)
        file_row.addWidget(self.btn_tftp_from_editor)
        form.addRow("File Locale:", file_row)

        # Avviso automatico Huawei (.txt -> .cfg) + pulsante opzionale rinomina su disco
        self.tftp_huawei_note_widget = QWidget()
        hw_row = QHBoxLayout(self.tftp_huawei_note_widget)
        hw_row.setContentsMargins(0, 0, 0, 0)
        hw_row.setSpacing(8)
        self.tftp_huawei_note_label = QLabel("")
        self.tftp_huawei_note_label.setWordWrap(True)
        self.tftp_huawei_note_label.setStyleSheet("color: #f59e0b; font-weight: 600;")
        hw_row.addWidget(self.tftp_huawei_note_label, 1)

        self.btn_tftp_rename_cfg = QPushButton("Rinomina file locale in .cfg")
        self.btn_tftp_rename_cfg.setToolTip("Rinomina subito il file .txt sul PC in .cfg")
        self.btn_tftp_rename_cfg.clicked.connect(self._rename_local_tftp_txt_to_cfg)
        hw_row.addWidget(self.btn_tftp_rename_cfg)
        self.tftp_huawei_note_widget.setVisible(False)
        form.addRow("", self.tftp_huawei_note_widget)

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
        self.tftp_mode_combo = QComboBox()
        self.tftp_mode_combo.addItem("Startup / Flash / userconf (Consigliato)", "startup")
        self.tftp_mode_combo.addItem("Caricamento diretto / Running / defaultconf", "direct")
        self.tftp_mode_combo.currentIndexChanged.connect(self._refresh_tftp_preview)
        mode_row.addWidget(self.tftp_mode_combo, 1)

        self.tftp_reload_chk = QCheckBox("Riavvia automaticamente (senza chiedere)")
        self.tftp_reload_chk.setChecked(False)
        self.tftp_reload_chk.setToolTip(
            "Se deselezionato (consigliato), l'app attende la fine del download TFTP, imposta la configurazione "
            "e poi chiede se effettuare il riavvio"
        )
        self.tftp_reload_chk.stateChanged.connect(self._refresh_tftp_preview)
        mode_row.addWidget(self.tftp_reload_chk)
        form.addRow("Modalità caricamento:", mode_row)

        self.tftp_status_label = QLabel("Server TFTP locale: fermo.")
        self.tftp_status_label.setObjectName("hintLabel")
        form.addRow("Stato Server:", self.tftp_status_label)
        v_layout.addWidget(srv_grp)

        # Passo 3: Anteprima comandi CLI, avvio server TFTP e log
        cmd_grp = QGroupBox("Comandi CLI TFTP Generati per il Modem Attivo (modificabili prima dell'invio)")
        cmd_layout = QVBoxLayout(cmd_grp)
        cmd_layout.setSpacing(6)

        self.tftp_preview_edit = QPlainTextEdit()
        self.tftp_preview_edit.setObjectName("codeEditor")
        self.tftp_preview_edit.setMaximumHeight(95)
        self.tftp_preview_edit.setPlaceholderText(
            "Seleziona un file di configurazione per vedere i comandi TFTP specifici del modem..."
        )
        cmd_layout.addWidget(self.tftp_preview_edit)

        btn_row = QHBoxLayout()
        btn_tftp_regen = QPushButton("Rigenera")
        btn_tftp_regen.clicked.connect(self._refresh_tftp_preview)
        btn_row.addWidget(btn_tftp_regen)

        btn_tftp_copy = QPushButton("Copia Comandi")
        btn_tftp_copy.clicked.connect(self._copy_tftp_commands)
        btn_row.addWidget(btn_tftp_copy)
        btn_row.addStretch()

        self.btn_tftp_start_send = QPushButton("Avvia Server TFTP && Invia Comandi Console")
        self.btn_tftp_start_send.setObjectName("successButton")
        self.btn_tftp_start_send.clicked.connect(self._start_tftp_and_send_cli)
        btn_row.addWidget(self.btn_tftp_start_send)

        self.btn_tftp_only = QPushButton("Solo Avvia Server")
        self.btn_tftp_only.clicked.connect(self._start_tftp_only)
        btn_row.addWidget(self.btn_tftp_only)

        self.btn_tftp_stop = QPushButton("Ferma Server")
        self.btn_tftp_stop.setEnabled(False)
        self.btn_tftp_stop.clicked.connect(self.stop_local_tftp_server)
        btn_row.addWidget(self.btn_tftp_stop)
        cmd_layout.addLayout(btn_row)

        self.tftp_progress = QProgressBar()
        self.tftp_progress.setRange(0, 100)
        self.tftp_progress.setValue(0)
        self.tftp_progress.setFormat("Download TFTP verso router: %p%")
        cmd_layout.addWidget(self.tftp_progress)

        self.tftp_log = QPlainTextEdit()
        self.tftp_log.setObjectName("codeEditor")
        self.tftp_log.setReadOnly(True)
        self.tftp_log.setMaximumHeight(95)
        self.tftp_log.setPlaceholderText("Log server TFTP integrato (connessione del router e stato download)...")
        cmd_layout.addWidget(self.tftp_log)

        v_layout.addWidget(cmd_grp, 1)
        return widget

    def set_profile(self, profile: DeviceProfile) -> None:
        self._profile = profile
        default_delay = int(profile.serial.get("line_delay_ms", 120))
        self.delay_spin.setValue(default_delay)
        # Su ADB abilita automaticamente il comando iniziale 'configure' prima della conf completa
        self.chk_wrap_cfg.setChecked(bool(profile.cli.get("auto_wrap_config", False)))

        default_usb = str(profile.cli.get("default_usb_path", "usb0:/"))
        self.usb_path_edit.setText(default_usb)

        # Aggiorna etichette modalità ed istruzioni specifiche del modem
        pid = profile.id.lower()
        self.usb_mode_combo.blockSignals(True)
        self.tftp_mode_combo.blockSignals(True)
        if "huawei" in pid:
            self.usb_mode_combo.setItemText(0, "Huawei: Copia in flash:/ + startup saved-configuration (Consigliato)")
            self.usb_mode_combo.setItemText(1, "Huawei: Imposta startup direttamente da usb0:/")
            self.usb_vendor_hint.setText(
                f"Profilo attivo: {profile.name} — Copia il file dalla chiavetta ({default_usb}) in flash:/ "
                "e lo imposta come startup saved-configuration. Se il file su USB è .txt viene rinominato automaticamente in .cfg."
            )
            self.tftp_mode_combo.setItemText(0, "Huawei: tftp get (.cfg) + startup saved-configuration (Consigliato)")
            self.tftp_mode_combo.setItemText(1, "Huawei: tftp get (.cfg) + startup saved-configuration")
            self.tftp_vendor_hint.setText(
                f"Profilo attivo: {profile.name} — Scarica il file via TFTP sul modem e lo imposta con "
                "'startup saved-configuration'. Se il file locale è .txt viene esposto e rinominato automaticamente in .cfg."
            )
        elif "aethra" in pid:
            self.usb_mode_combo.setItemText(0, "Aethra: download FROM-DISK -> userconf (+ restart no-save-conf)")
            self.usb_mode_combo.setItemText(1, "Aethra: download FROM-DISK -> defaultconf (+ restart restore-default-conf)")
            self.usb_vendor_hint.setText(
                f"Profilo attivo: {profile.name} — Procedura ufficiale Aethra ATOS-NT da chiavetta USB ({default_usb}, es. f: o e:): "
                "usa 'download FROM-DISK' verso userconf o defaultconf (per file .usr/.txt)."
            )
            self.tftp_mode_combo.setItemText(0, "Aethra: download tftp -> userconf (Consigliato + restart no-save-conf)")
            self.tftp_mode_combo.setItemText(1, "Aethra: download tftp -> defaultconf (+ restart restore-default-conf)")
            self.tftp_vendor_hint.setText(
                f"Profilo attivo: {profile.name} — Scarica la configurazione via TFTP con 'download tftp <file> <IP_PC> userconf' "
                "oppure 'defaultconf'."
            )
        elif "cisco" in pid:
            self.usb_mode_combo.setItemText(0, "Cisco: Copia in nvram:startup-config (Consigliato + reload)")
            self.usb_mode_combo.setItemText(1, "Cisco: Copia in system:running-config (Merge live + wr)")
            self.usb_vendor_hint.setText(
                f"Profilo attivo: {profile.name} — Copia la configurazione da chiavetta ({default_usb}) in startup-config "
                "oppure la unisce direttamente in running-config."
            )
            self.tftp_mode_combo.setItemText(0, "Cisco: copy tftp:// -> nvram:startup-config (Consigliato + reload)")
            self.tftp_mode_combo.setItemText(1, "Cisco: copy tftp:// -> system:running-config (Merge live + wr)")
            self.tftp_vendor_hint.setText(
                f"Profilo attivo: {profile.name} — Copia la configurazione via TFTP in startup-config oppure direttamente in running-config."
            )
        elif "mikrotik" in pid:
            self.usb_mode_combo.setItemText(0, "MikroTik: /import file script .rsc da USB")
            self.usb_mode_combo.setItemText(1, "MikroTik: /system backup load (.backup) da USB")
            self.usb_vendor_hint.setText(
                f"Profilo attivo: {profile.name} — Importa script .rsc o ripristina .backup dalla chiavetta USB."
            )
            self.tftp_mode_combo.setItemText(0, "MikroTik: Comando TFTP generico (modificabile)")
            self.tftp_mode_combo.setItemText(1, "MikroTik: Comando TFTP generico (modificabile)")
            self.tftp_vendor_hint.setText(
                f"Profilo attivo: {profile.name} — Puoi adattare manualmente i comandi prima dell'invio."
            )
        else:
            self.usb_mode_combo.setItemText(0, f"{profile.vendor}: Copia / Carica configurazione da USB (Startup)")
            self.usb_mode_combo.setItemText(1, f"{profile.vendor}: Caricamento diretto da USB")
            self.usb_vendor_hint.setText(
                f"Profilo attivo: {profile.name} — Percorso USB predefinito: {default_usb}."
            )
            self.tftp_mode_combo.setItemText(0, f"{profile.vendor}: Carica configurazione via TFTP (Startup)")
            self.tftp_mode_combo.setItemText(1, f"{profile.vendor}: Caricamento diretto via TFTP")
            self.tftp_vendor_hint.setText(
                f"Profilo attivo: {profile.name} — Avvia il server TFTP integrato sul PC e invia i comandi CLI al modem."
            )
        self.usb_mode_combo.blockSignals(False)
        self.tftp_mode_combo.blockSignals(False)

        # Popola porte LAN per setup temporaneo TFTP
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

        if profile.connection.get("host"):
            self._lan_target_host = str(profile.connection["host"])
            self.tftp_pc_ip_edit.setText(detect_local_ip_for_target(self._lan_target_host))

        self._refresh_usb_preview()
        self._refresh_tftp_preview()

    def set_lan_host(self, host: str) -> None:
        if host.strip():
            self._lan_target_host = host.strip()
            self.tftp_pc_ip_edit.setText(detect_local_ip_for_target(self._lan_target_host))
            self._refresh_tftp_preview()

    def _list_usb_files(self) -> None:
        if not self._profile:
            return
        cmds = build_usb_config_list_commands(self._profile, self.usb_path_edit.text())
        self.send_commands_requested.emit(cmds, f"Elenco file su USB ({self._profile.vendor})")

    def _refresh_usb_preview(self) -> None:
        if not self._profile:
            return
        req = UsbConfigCopyRequest(
            usb_path=self.usb_path_edit.text(),
            config_file=self.usb_file_edit.text(),
            mode=str(self.usb_mode_combo.currentData()),
            include_reload=self.usb_reload_chk.isChecked(),
        )
        try:
            cmds = build_usb_config_copy_commands(self._profile, req)
            self.usb_preview_edit.setPlainText("\n".join(cmds))
        except CommandBuildError as exc:
            self.usb_preview_edit.setPlainText(f"# {exc}")

    def _copy_usb_commands(self) -> None:
        text = self.usb_preview_edit.toPlainText().strip()
        if text:
            QApplication.clipboard().setText(text)

    def _send_usb_copy(self) -> None:
        if not self._profile:
            return
        raw_lines = self.usb_preview_edit.toPlainText().splitlines()
        if not raw_lines or all(l.strip().startswith("#") or not l.strip() for l in raw_lines):
            QMessageBox.warning(
                self,
                "Nome file mancante",
                "Inserisci il nome del file di configurazione presente sulla chiavetta USB (es. config.cfg o cliente.usr).",
            )
            return
        lines = [l for l in raw_lines if not l.strip().startswith("#")]

        reload_warn = "\nATTENZIONE: il modem verrà RIAVVIATO al termine per applicare la configurazione!" if self.usb_reload_chk.isChecked() else ""
        reply = QMessageBox.question(
            self,
            "Conferma copia configurazione da USB",
            f"Verranno inviati i comandi USB per {self._profile.name}:\n\n"
            + "\n".join(lines)
            + f"{reload_warn}\n\nProcedere?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        is_direct = str(self.usb_mode_combo.currentData()) == "direct"
        reboot_kind = "usb_config_direct" if is_direct else "usb_config"
        self.send_operation_requested.emit(
            lines,
            -1,
            f"Copia Config Completa da USB ({self._profile.vendor})",
            True,
            reboot_kind,
        )

    def _open_file(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Seleziona file configurazione completa",
            "",
            "File Configurazione (*.txt *.cfg *.usr *.conf *.rsc *.cli);;Tutti i file (*.*)",
        )
        if not file_path:
            return
        try:
            raw = Path(file_path).read_bytes()
            try:
                content = raw.decode("utf-8")
            except UnicodeDecodeError:
                content = raw.decode("cp1252", errors="replace")
        except OSError as exc:
            get_app_logger().exception("CONFIG", f"Errore lettura file configurazione '{file_path}': {exc}", exc)
            QMessageBox.critical(self, "Errore lettura file", f"Impossibile leggere il file:\n{exc}")
            return

        self.file_path_edit.setText(file_path)
        self._raw_file_text = content
        self.editor.setPlainText(content)
        self._populate_vars(content)
        self._analyze_and_show_summary(content)
        if not self.tftp_file_edit.text().strip():
            self.tftp_file_edit.setText(file_path)

    def _analyze_and_show_summary(self, text: str) -> None:
        summary = analyze_full_config(text)
        self.summary_label.setText(summary.format_summary_line())
        self.summary_label.setVisible(True)

    def _save_modified_file(self) -> None:
        text = self.editor.toPlainText()
        if not text.strip():
            QMessageBox.warning(self, "Editor vuoto", "Non c'è alcuna configurazione da salvare.")
            return
        is_hw = is_huawei_profile(self._profile) or analyze_full_config(text).vendor == "Huawei"
        default_ext = ".cfg" if is_hw else ".txt"
        suggested = f"config_modificata{default_ext}"
        if self.file_path_edit.text().strip():
            p = Path(self.file_path_edit.text().strip())
            ext = ".cfg" if (is_hw and p.suffix.lower() in ("", ".txt")) else (p.suffix or default_ext)
            suggested = str(p.with_name(f"{p.stem}_modificata{ext}"))
        file_filter = (
            "File Configurazione Huawei (*.cfg);;File Configurazione (*.cfg *.txt *.usr);;Tutti i file (*.*)"
            if is_hw
            else "File Configurazione (*.txt *.cfg *.usr);;Tutti i file (*.*)"
        )
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Salva configurazione modificata",
            suggested,
            file_filter,
        )
        if not out_path:
            return
        try:
            Path(out_path).write_text(text, encoding="utf-8")
            QMessageBox.information(self, "Salvato", f"File salvato correttamente in:\n{out_path}")
        except OSError as exc:
            get_app_logger().exception("CONFIG", f"Errore salvataggio file configurazione '{out_path}': {exc}", exc)
            QMessageBox.critical(self, "Errore salvataggio", str(exc))

    # ---- Azioni Subtab 3: Caricamento Configurazione Completa via TFTP ----
    def _pick_tftp_file(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Seleziona file configurazione completa da caricare via TFTP",
            "",
            "File Configurazione (*.cfg *.txt *.usr *.conf *.rsc *.cli);;Tutti i file (*.*)",
        )
        if not file_path:
            return
        self.tftp_file_edit.setText(file_path)
        self.tftp_log.appendPlainText(f"[FILE] Selezionato: {file_path}")
        self._refresh_tftp_preview()

    def _use_editor_config_for_tftp(self) -> None:
        text = self.editor.toPlainText()
        if not text.strip():
            QMessageBox.warning(
                self,
                "Editor vuoto",
                "Carica prima un file o incolla una configurazione nella scheda 'Invio da File Locale (Console)'.",
            )
            return

        orig_path_str = self.file_path_edit.text().strip()
        if orig_path_str and Path(orig_path_str).is_file() and text == self._raw_file_text:
            self.tftp_file_edit.setText(orig_path_str)
            self.tftp_log.appendPlainText(f"[FILE] Caricato file dalla Scheda 1: {orig_path_str}")
            self._refresh_tftp_preview()
            return

        # L'utente ha modificato il testo nell'editor (o lo ha incollato): salva in un file temporaneo pronto per TFTP
        if self._tftp_temp_dir is None:
            self._tftp_temp_dir = tempfile.TemporaryDirectory(prefix="mcc_tftp_cfg_")
        base_name = Path(orig_path_str).name if orig_path_str else "config_completa.cfg"
        is_hw = is_huawei_profile(self._profile) or analyze_full_config(text).vendor == "Huawei"
        if is_hw and not base_name.lower().endswith((".cfg", ".zip")):
            base_name = Path(base_name).stem + ".cfg"
        safe_name = resolve_tftp_config_filename(self._profile, base_name) or "config_completa.cfg"
        out_path = Path(self._tftp_temp_dir.name) / safe_name
        out_path.write_text(text, encoding="utf-8")
        self.tftp_file_edit.setText(str(out_path))
        self.tftp_log.appendPlainText(f"[FILE] Configurazione modificata preparata per TFTP: {safe_name}")
        self._refresh_tftp_preview()

    def _rename_local_tftp_txt_to_cfg(self) -> None:
        file_str = self.tftp_file_edit.text().strip()
        if not file_str:
            return
        src = Path(file_str)
        if not src.is_file() or not src.name.lower().endswith(".txt"):
            return
        dst = src.with_name(normalize_config_filename_for_profile(self._profile, src.name))
        if dst == src:
            return
        if dst.exists():
            reply = QMessageBox.question(
                self,
                "File .cfg già esistente",
                f"Esiste già il file:\n{dst}\n\nVuoi sovrascriverlo con '{src.name}'?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            try:
                dst.unlink()
            except OSError as exc:
                QMessageBox.critical(self, "Errore rinomina", f"Impossibile sovrascrivere '{dst}':\n{exc}")
                return
        try:
            src.rename(dst)
        except OSError as exc:
            get_app_logger().exception("CONFIG", f"Errore rinomina '{src}' -> '{dst}': {exc}", exc)
            QMessageBox.critical(self, "Errore rinomina", f"Impossibile rinominare il file:\n{exc}")
            return

        if self.file_path_edit.text().strip() == str(src):
            self.file_path_edit.setText(str(dst))
        self.tftp_file_edit.setText(str(dst))
        self.tftp_log.appendPlainText(f"[HUAWEI] File locale rinominato: '{src.name}' -> '{dst.name}'.")
        get_app_logger().info("CONFIG", f"File Huawei rinominato in .cfg: {dst}")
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
        QTimer.singleShot(4500, self._detect_tftp_pc_ip)

    def _get_tftp_served_filename(self) -> str:
        file_str = self.tftp_file_edit.text().strip()
        if not file_str:
            return ""
        return resolve_tftp_config_filename(self._profile, file_str)

    def _update_huawei_txt_notice(self) -> None:
        file_str = self.tftp_file_edit.text().strip()
        if not file_str or not is_huawei_profile(self._profile):
            self.tftp_huawei_note_widget.setVisible(False)
            return
        orig_name = Path(file_str).name
        served_name = resolve_tftp_config_filename(self._profile, file_str)
        if orig_name.lower().endswith(".txt"):
            self.tftp_huawei_note_label.setText(
                f"Huawei VRP richiede .cfg: '{orig_name}' verrà esposto e caricato automaticamente come '{served_name}'."
            )
            self.btn_tftp_rename_cfg.setVisible(Path(file_str).is_file())
            self.tftp_huawei_note_widget.setVisible(True)
        else:
            self.tftp_huawei_note_widget.setVisible(False)

    def _refresh_tftp_preview(self) -> None:
        if not hasattr(self, "tftp_preview_edit"):
            return
        self._update_huawei_txt_notice()
        file_str = self.tftp_file_edit.text().strip()
        if not file_str:
            self.tftp_preview_edit.setPlainText(
                "# Seleziona un file di configurazione (.cfg, .txt, .usr) o clicca 'Usa Config Scheda 1'."
            )
            return
        req = TftpConfigRequest(
            pc_ip=self.tftp_pc_ip_edit.text(),
            config_file=file_str,
            mode=str(self.tftp_mode_combo.currentData() or "startup"),
            include_reload=self.tftp_reload_chk.isChecked(),
        )
        try:
            cmds = build_tftp_config_commands(self._profile, req)
            self.tftp_preview_edit.setPlainText("\n".join(cmds))
        except CommandBuildError as exc:
            self.tftp_preview_edit.setPlainText(f"# {exc}")

    def _copy_tftp_commands(self) -> None:
        text = self.tftp_preview_edit.toPlainText().strip()
        if text:
            QApplication.clipboard().setText(text)

    def _ensure_tftp_server_started(self) -> bool:
        file_str = self.tftp_file_edit.text().strip()
        if not file_str or not Path(file_str).is_file():
            QMessageBox.warning(self, "File mancante", "Seleziona prima un file di configurazione valido dal PC.")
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
            f"Server TFTP Config Completa avviato su UDP {actual_port} ({served_name}{rename_note}).",
        )
        return True

    def _start_tftp_only(self) -> None:
        self._ensure_tftp_server_started()

    def _start_tftp_and_send_cli(self) -> None:
        if not self._ensure_tftp_server_started():
            return
        raw_lines = self.tftp_preview_edit.toPlainText().splitlines()
        cmds = [line for line in raw_lines if not line.strip().startswith("#")]
        if not any(c.strip() for c in cmds):
            req = TftpConfigRequest(
                pc_ip=self.tftp_pc_ip_edit.text(),
                config_file=self.tftp_file_edit.text(),
                mode=str(self.tftp_mode_combo.currentData() or "startup"),
                include_reload=self.tftp_reload_chk.isChecked(),
            )
            try:
                cmds = build_tftp_config_commands(self._profile, req)
            except CommandBuildError as exc:
                QMessageBox.warning(self, "Dati incompleti", str(exc))
                return

        reload_warn = (
            "\nATTENZIONE: il modem verrà RIAVVIATO al termine per applicare la configurazione!"
            if self.tftp_reload_chk.isChecked()
            else ""
        )
        vendor_name = self._profile.name if self._profile else "Modem"
        reply = QMessageBox.question(
            self,
            "Conferma Caricamento Configurazione via TFTP",
            f"Il server TFTP integrato è attivo sul PC.\n\n"
            f"Verranno inviati i comandi TFTP per {vendor_name}:\n\n"
            + "\n".join(cmds[:12])
            + f"{reload_warn}\n\nProcedere?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        is_direct = str(self.tftp_mode_combo.currentData()) == "direct"
        reboot_kind = "tftp_config_direct" if is_direct else "tftp_config"
        vendor_short = self._profile.vendor if self._profile else "Modem"
        self.send_operation_requested.emit(
            cmds,
            -1,
            f"Caricamento Config Completa via TFTP ({vendor_short})",
            True,
            reboot_kind,
        )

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
        get_app_logger().info("TFTP", f"Download TFTP config completato dal router ({client_ip}).")

    def cleanup(self) -> None:
        self.stop_local_tftp_server(silent=True)
        if self._tftp_temp_dir is not None:
            try:
                self._tftp_temp_dir.cleanup()
            except OSError:
                pass
            self._tftp_temp_dir = None

    def _populate_vars(self, text: str) -> None:
        placeholders = extract_placeholders(text)
        self.vars_group.setVisible(bool(placeholders))
        self.vars_table.blockSignals(True)
        self.vars_table.setRowCount(len(placeholders))
        for row, key in enumerate(placeholders):
            k_item = QTableWidgetItem(key)
            k_item.setFlags(k_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.vars_table.setItem(row, 0, k_item)
            self.vars_table.setItem(row, 1, QTableWidgetItem(""))
        self.vars_table.blockSignals(False)

    def _render_from_vars(self) -> None:
        if not self._raw_file_text:
            return
        values: dict[str, str] = {}
        for row in range(self.vars_table.rowCount()):
            k_item = self.vars_table.item(row, 0)
            v_item = self.vars_table.item(row, 1)
            if k_item and v_item:
                values[k_item.text()] = v_item.text()
        self.editor.setPlainText(render_placeholders(self._raw_file_text, values))

    def _start_send(self) -> None:
        text = self.editor.toPlainText()
        if not text.strip():
            QMessageBox.warning(self, "Configurazione vuota", "Seleziona un file o incolla una configurazione.")
            return

        lines = prepare_config_lines(
            text,
            profile=self._profile,
            skip_comments=self.chk_skip_comments.isChecked(),
            skip_empty=True,
            wrap_with_config_mode=self.chk_wrap_cfg.isChecked(),
            save_after=self.chk_save_after.isChecked(),
        )
        if not lines:
            QMessageBox.warning(self, "Nessun comando", "Dopo il filtro non ci sono comandi da inviare.")
            return

        reply = QMessageBox.question(
            self,
            "Conferma invio configurazione completa",
            f"Verranno inviate {len(lines)} righe sulla console seriale (ritardo {self.delay_spin.value()} ms/riga).\n"
            "Procedere?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self.set_sending_state(True)
        self.progress_bar.setMaximum(len(lines))
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat(f"0 / {len(lines)}")
        self.send_operation_requested.emit(
            lines,
            self.delay_spin.value(),
            "Configurazione Completa da File",
            True,
            "config",
        )

    def _toggle_pause(self) -> None:
        if not self._paused:
            self._paused = True
            self.btn_pause.setText("Riprendi")
            self.pause_requested.emit()
        else:
            self._paused = False
            self.btn_pause.setText("Pausa")
            self.resume_requested.emit()

    def set_sending_state(self, sending: bool) -> None:
        self.btn_send.setEnabled(not sending)
        self.btn_pause.setEnabled(sending)
        self.btn_stop.setEnabled(sending)
        if not sending:
            self._paused = False
            self.btn_pause.setText("Pausa")

    def update_progress(self, current: int, total: int, line: str) -> None:
        self.progress_bar.setMaximum(max(1, total))
        self.progress_bar.setValue(current)
        self.progress_bar.setFormat(f"{current} / {total} ({int(current * 100 / max(1, total))}%)")
