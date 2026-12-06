"""Scheda 'Integrazioni Rapide': Wi-Fi (aggiungi/modifica), Cambio IP LAN e Porte Access/Trunk."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.command_builder import (
    CommandBuildError,
    build_lan_ip_commands,
    build_lan_vlan_commands,
    build_port_forward_commands,
    build_port_mode_commands,
    build_wifi_commands,
)
from app.models import (
    DeviceProfile,
    LanIpRequest,
    LanVlanRequest,
    PortForwardRequest,
    PortModeRequest,
    WifiConfigRequest,
)


class QuickConfigTab(QWidget):
    """Moduli rapidi guidati che generano e inviano comandi CLI secondo il profilo selezionato."""

    send_commands_requested = Signal(list, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._profile: DeviceProfile | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        self.subtabs = QTabWidget()
        self.subtabs.setUsesScrollButtons(True)
        self.subtabs.currentChanged.connect(self.refresh_preview)

        self.subtabs.addTab(self._build_wifi_subtab(), "Wi-Fi")
        self.subtabs.addTab(self._build_lan_subtab(), "IP LAN / DHCP")
        self.subtabs.addTab(self._build_lan_vlan_subtab(), "Nuova VLAN")
        self.subtabs.addTab(self._build_port_subtab(), "Access / Trunk")
        self.subtabs.addTab(self._build_port_forward_subtab(), "Port Forwarding")
        layout.addWidget(self.subtabs)

        # Pannello comune di anteprima e invio
        preview_group = QGroupBox("Anteprima Comandi CLI Generati (modificabili prima dell'invio)")
        preview_layout = QVBoxLayout(preview_group)

        self.preview_edit = QPlainTextEdit()
        self.preview_edit.setObjectName("codeEditor")
        self.preview_edit.setMinimumHeight(140)
        preview_layout.addWidget(self.preview_edit, 1)

        btn_row = QHBoxLayout()
        self.btn_refresh = QPushButton("Rigenera Comandi")
        self.btn_refresh.clicked.connect(self.refresh_preview)
        btn_row.addWidget(self.btn_refresh)

        self.btn_copy = QPushButton("Copia Comandi")
        self.btn_copy.clicked.connect(self._copy_commands)
        btn_row.addWidget(self.btn_copy)

        btn_row.addStretch()

        self.btn_send = QPushButton("Applica al Router")
        self.btn_send.setObjectName("primaryButton")
        self.btn_send.clicked.connect(self._send_commands)
        btn_row.addWidget(self.btn_send)

        preview_layout.addLayout(btn_row)
        layout.addWidget(preview_group, 1)

    # ---- Subtab 1: Wi-Fi ----
    def _build_wifi_subtab(self) -> QWidget:
        widget = QWidget()
        form = QFormLayout(widget)
        form.setContentsMargins(12, 12, 12, 12)
        form.setSpacing(8)

        self.wifi_action_combo = QComboBox()
        self.wifi_action_combo.addItem("Aggiungi nuova rete Wi-Fi (SSID)", "add")
        self.wifi_action_combo.addItem("Modifica rete Wi-Fi esistente", "modify")
        self.wifi_action_combo.currentIndexChanged.connect(self.refresh_preview)
        form.addRow("Operazione:", self.wifi_action_combo)

        self.wifi_radio_combo = QComboBox()
        self.wifi_radio_combo.setEditable(True)
        self.wifi_radio_combo.setToolTip("Scegli l'interfaccia Wi-Fi dal menu a tendina (o digitane una personalizzata)")
        self.wifi_radio_combo.currentTextChanged.connect(self.refresh_preview)
        form.addRow("Interfaccia Radio:", self.wifi_radio_combo)

        self.wifi_ssid_edit = QLineEdit()
        self.wifi_ssid_edit.setPlaceholderText("es. Ufficio-WiFi")
        self.wifi_ssid_edit.textChanged.connect(self.refresh_preview)
        form.addRow("Nome Rete (SSID):", self.wifi_ssid_edit)

        pass_row = QHBoxLayout()
        self.wifi_pass_edit = QLineEdit()
        self.wifi_pass_edit.setPlaceholderText("Minimo 8 caratteri WPA2/WPA3")
        self.wifi_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.wifi_pass_edit.textChanged.connect(self.refresh_preview)
        pass_row.addWidget(self.wifi_pass_edit, 1)

        self.chk_show_wifi_pass = QCheckBox("Mostra")
        self.chk_show_wifi_pass.toggled.connect(
            lambda checked: self.wifi_pass_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )
        pass_row.addWidget(self.chk_show_wifi_pass)
        form.addRow("Password Wi-Fi:", pass_row)

        self.wifi_vlan_edit = QLineEdit("10")
        self.wifi_vlan_edit.setPlaceholderText("es. 10")
        self.wifi_vlan_edit.textChanged.connect(self.refresh_preview)
        form.addRow("VLAN associata:", self.wifi_vlan_edit)

        self.wifi_band_combo = QComboBox()
        self.wifi_band_combo.addItems(["2.4GHz / 5GHz", "2.4GHz", "5GHz"])
        self.wifi_band_combo.currentIndexChanged.connect(self.refresh_preview)
        form.addRow("Banda:", self.wifi_band_combo)

        opts_row = QHBoxLayout()
        self.wifi_enabled_chk = QCheckBox("Wi-Fi Attivo")
        self.wifi_enabled_chk.setChecked(True)
        self.wifi_enabled_chk.stateChanged.connect(self.refresh_preview)
        opts_row.addWidget(self.wifi_enabled_chk)

        self.wifi_save_chk = QCheckBox("Salva configurazione al termine")
        self.wifi_save_chk.setChecked(True)
        self.wifi_save_chk.stateChanged.connect(self.refresh_preview)
        opts_row.addWidget(self.wifi_save_chk)
        opts_row.addStretch()
        form.addRow("Opzioni:", opts_row)

        return widget

    # ---- Subtab 2: Cambio IP LAN ----
    def _build_lan_subtab(self) -> QWidget:
        widget = QWidget()
        form = QFormLayout(widget)
        form.setContentsMargins(12, 12, 12, 12)
        form.setSpacing(8)

        self.lan_iface_combo = QComboBox()
        self.lan_iface_combo.setEditable(True)
        self.lan_iface_combo.setToolTip("Scegli l'interfaccia LAN dal menu a tendina (o digitane una personalizzata)")
        self.lan_iface_combo.currentTextChanged.connect(self.refresh_preview)
        form.addRow("Interfaccia LAN:", self.lan_iface_combo)

        self.lan_ip_edit = QLineEdit("192.168.10.1")
        self.lan_ip_edit.setPlaceholderText("es. 192.168.10.1")
        self.lan_ip_edit.textChanged.connect(self.refresh_preview)
        form.addRow("Nuovo Indirizzo IP:", self.lan_ip_edit)

        self.lan_mask_edit = QLineEdit("255.255.255.0")
        self.lan_mask_edit.setPlaceholderText("es. 255.255.255.0 oppure /24")
        self.lan_mask_edit.textChanged.connect(self.refresh_preview)
        form.addRow("Subnet Mask / CIDR:", self.lan_mask_edit)

        self.lan_dhcp_chk = QCheckBox("Aggiorna anche il pool DHCP della LAN")
        self.lan_dhcp_chk.stateChanged.connect(self._on_dhcp_toggled)
        form.addRow("", self.lan_dhcp_chk)

        dhcp_row = QHBoxLayout()
        self.lan_dhcp_pool_edit = QLineEdit("LAN_POOL")
        self.lan_dhcp_pool_edit.setPlaceholderText("Nome pool")
        self.lan_dhcp_pool_edit.textChanged.connect(self.refresh_preview)
        dhcp_row.addWidget(self.lan_dhcp_pool_edit)

        self.lan_dhcp_start_edit = QLineEdit()
        self.lan_dhcp_start_edit.setPlaceholderText("Inizio range / esclusioni")
        self.lan_dhcp_start_edit.textChanged.connect(self.refresh_preview)
        dhcp_row.addWidget(self.lan_dhcp_start_edit)

        self.lan_dhcp_end_edit = QLineEdit()
        self.lan_dhcp_end_edit.setPlaceholderText("Fine range / esclusioni")
        self.lan_dhcp_end_edit.textChanged.connect(self.refresh_preview)
        dhcp_row.addWidget(self.lan_dhcp_end_edit)

        self.lan_dns_edit = QLineEdit("8.8.8.8")
        self.lan_dns_edit.setPlaceholderText("DNS (es. 8.8.8.8)")
        self.lan_dns_edit.textChanged.connect(self.refresh_preview)
        dhcp_row.addWidget(self.lan_dns_edit)
        form.addRow("Dettagli DHCP:", dhcp_row)

        lan_opts = QHBoxLayout()
        self.lan_nat_chk = QCheckBox("Aggiorna anche NAT/ACL (NAT_DATI / acl 2002)")
        self.lan_nat_chk.setChecked(True)
        self.lan_nat_chk.stateChanged.connect(self.refresh_preview)
        lan_opts.addWidget(self.lan_nat_chk)

        self.lan_save_chk = QCheckBox("Salva configurazione al termine")
        self.lan_save_chk.setChecked(True)
        self.lan_save_chk.stateChanged.connect(self.refresh_preview)
        lan_opts.addWidget(self.lan_save_chk)
        lan_opts.addStretch()
        form.addRow("Opzioni:", lan_opts)

        self._on_dhcp_toggled()
        return widget

    # ---- Subtab 3: Aggiungi VLAN LAN (Nuova rete/sottorete LAN) ----
    def _build_lan_vlan_subtab(self) -> QWidget:
        widget = QWidget()
        form = QFormLayout(widget)
        form.setContentsMargins(12, 12, 12, 12)
        form.setSpacing(8)

        id_row = QHBoxLayout()
        self.nvlan_id_edit = QLineEdit("40")
        self.nvlan_id_edit.setFixedWidth(90)
        self.nvlan_id_edit.setPlaceholderText("es. 40")
        self.nvlan_id_edit.textChanged.connect(self.refresh_preview)
        id_row.addWidget(self.nvlan_id_edit)

        id_row.addWidget(QLabel("Nome VLAN:"))
        self.nvlan_name_edit = QLineEdit("LAN_OSPITI")
        self.nvlan_name_edit.setPlaceholderText("es. LAN_OSPITI / TELECAMERE / UFFICIO2")
        self.nvlan_name_edit.textChanged.connect(self.refresh_preview)
        id_row.addWidget(self.nvlan_name_edit, 1)

        id_row.addWidget(QLabel("Bridge ID (Aethra):"))
        self.nvlan_bridge_edit = QLineEdit("2")
        self.nvlan_bridge_edit.setFixedWidth(55)
        self.nvlan_bridge_edit.setToolTip("Su Aethra bridge0=Dati, bridge1=Voce, quindi usa 2, 3, ... per nuove VLAN LAN")
        self.nvlan_bridge_edit.textChanged.connect(self.refresh_preview)
        id_row.addWidget(self.nvlan_bridge_edit)
        form.addRow("ID VLAN:", id_row)

        ip_row = QHBoxLayout()
        self.nvlan_ip_edit = QLineEdit("192.168.40.1")
        self.nvlan_ip_edit.setPlaceholderText("es. 192.168.40.1")
        self.nvlan_ip_edit.textChanged.connect(self.refresh_preview)
        ip_row.addWidget(self.nvlan_ip_edit, 1)

        ip_row.addWidget(QLabel("Mask / CIDR:"))
        self.nvlan_mask_edit = QLineEdit("255.255.255.0")
        self.nvlan_mask_edit.setPlaceholderText("es. 255.255.255.0 o /24")
        self.nvlan_mask_edit.textChanged.connect(self.refresh_preview)
        ip_row.addWidget(self.nvlan_mask_edit, 1)
        form.addRow("IP Gateway VLAN:", ip_row)

        nvlan_ports_row = QHBoxLayout()
        self.nvlan_port_picker = QComboBox()
        self.nvlan_port_picker.setFixedWidth(185)
        self.nvlan_port_picker.setToolTip("Seleziona una porta del modem e clicca '+ Aggiungi' per aggiungerla all'elenco")
        nvlan_ports_row.addWidget(self.nvlan_port_picker)

        btn_add_nvlan_port = QPushButton("+ Aggiungi")
        btn_add_nvlan_port.clicked.connect(self._append_selected_nvlan_port)
        nvlan_ports_row.addWidget(btn_add_nvlan_port)

        self.nvlan_ports_edit = QLineEdit()
        self.nvlan_ports_edit.setPlaceholderText("Porte selezionate (separate da virgola)")
        self.nvlan_ports_edit.textChanged.connect(self.refresh_preview)
        nvlan_ports_row.addWidget(self.nvlan_ports_edit, 1)
        form.addRow("Assegna porte (opz.):", nvlan_ports_row)

        dhcp_row = QHBoxLayout()
        self.nvlan_dhcp_chk = QCheckBox("Crea Pool DHCP")
        self.nvlan_dhcp_chk.setChecked(True)
        self.nvlan_dhcp_chk.stateChanged.connect(self.refresh_preview)
        dhcp_row.addWidget(self.nvlan_dhcp_chk)

        self.nvlan_dhcp_start_edit = QLineEdit()
        self.nvlan_dhcp_start_edit.setPlaceholderText("Start IP (auto)")
        self.nvlan_dhcp_start_edit.textChanged.connect(self.refresh_preview)
        dhcp_row.addWidget(self.nvlan_dhcp_start_edit)

        self.nvlan_dhcp_end_edit = QLineEdit()
        self.nvlan_dhcp_end_edit.setPlaceholderText("End IP (auto)")
        self.nvlan_dhcp_end_edit.textChanged.connect(self.refresh_preview)
        dhcp_row.addWidget(self.nvlan_dhcp_end_edit)

        self.nvlan_dns_edit = QLineEdit("8.8.8.8")
        self.nvlan_dns_edit.setPlaceholderText("DNS")
        self.nvlan_dns_edit.setFixedWidth(115)
        self.nvlan_dns_edit.textChanged.connect(self.refresh_preview)
        dhcp_row.addWidget(self.nvlan_dns_edit)
        form.addRow("DHCP / DNS:", dhcp_row)

        opts_row = QHBoxLayout()
        self.nvlan_nat_chk = QCheckBox("Abilita NAT verso Internet (NAT_DATI / acl 2002)")
        self.nvlan_nat_chk.setChecked(True)
        self.nvlan_nat_chk.stateChanged.connect(self.refresh_preview)
        opts_row.addWidget(self.nvlan_nat_chk)

        self.nvlan_save_chk = QCheckBox("Salva configurazione al termine")
        self.nvlan_save_chk.setChecked(True)
        self.nvlan_save_chk.stateChanged.connect(self.refresh_preview)
        opts_row.addWidget(self.nvlan_save_chk)
        opts_row.addStretch()
        form.addRow("Opzioni:", opts_row)

        return widget

    # ---- Subtab 5: Port Forwarding (NAT Server / PROXY-INOUT) ----
    def _build_port_forward_subtab(self) -> QWidget:
        widget = QWidget()
        form = QFormLayout(widget)
        form.setContentsMargins(12, 12, 12, 12)
        form.setSpacing(8)

        proto_row = QHBoxLayout()
        self.pf_proto_combo = QComboBox()
        self.pf_proto_combo.addItem("TCP", "tcp")
        self.pf_proto_combo.addItem("UDP", "udp")
        self.pf_proto_combo.addItem("TCP + UDP", "both")
        self.pf_proto_combo.currentIndexChanged.connect(self.refresh_preview)
        proto_row.addWidget(self.pf_proto_combo)

        proto_row.addWidget(QLabel("Interfaccia WAN:"))
        self.pf_wan_combo = QComboBox()
        self.pf_wan_combo.setEditable(True)
        self.pf_wan_combo.setToolTip("Scegli l'interfaccia WAN dal menu a tendina (o digitane una personalizzata)")
        self.pf_wan_combo.currentTextChanged.connect(self.refresh_preview)
        proto_row.addWidget(self.pf_wan_combo, 1)
        form.addRow("Protocollo / WAN:", proto_row)

        pub_row = QHBoxLayout()
        self.pf_pub_ip_edit = QLineEdit()
        self.pf_pub_ip_edit.setPlaceholderText("Opzionale (vuoto = IP attuale interfaccia WAN)")
        self.pf_pub_ip_edit.textChanged.connect(self.refresh_preview)
        pub_row.addWidget(self.pf_pub_ip_edit, 1)

        pub_row.addWidget(QLabel("Porta Esterna:"))
        self.pf_ext_port_edit = QLineEdit("8080")
        self.pf_ext_port_edit.setFixedWidth(95)
        self.pf_ext_port_edit.textChanged.connect(self.refresh_preview)
        pub_row.addWidget(self.pf_ext_port_edit)
        form.addRow("IP Pubblico / Porta:", pub_row)

        int_row = QHBoxLayout()
        self.pf_int_ip_edit = QLineEdit("192.168.1.150")
        self.pf_int_ip_edit.setPlaceholderText("IP dispositivo LAN (es. DVR, server, PC)")
        self.pf_int_ip_edit.textChanged.connect(self.refresh_preview)
        int_row.addWidget(self.pf_int_ip_edit, 1)

        int_row.addWidget(QLabel("Porta Interna:"))
        self.pf_int_port_edit = QLineEdit("8080")
        self.pf_int_port_edit.setFixedWidth(95)
        self.pf_int_port_edit.textChanged.connect(self.refresh_preview)
        int_row.addWidget(self.pf_int_port_edit)
        form.addRow("IP Interno / Porta:", int_row)

        self.pf_desc_edit = QLineEdit("DVR / Server")
        self.pf_desc_edit.textChanged.connect(self.refresh_preview)
        form.addRow("Descrizione:", self.pf_desc_edit)

        self.pf_save_chk = QCheckBox("Salva configurazione al termine")
        self.pf_save_chk.setChecked(True)
        self.pf_save_chk.stateChanged.connect(self.refresh_preview)
        form.addRow("", self.pf_save_chk)

        return widget

    # ---- Subtab 3: Porte Access / Trunk ----
    def _build_port_subtab(self) -> QWidget:
        widget = QWidget()
        form = QFormLayout(widget)
        form.setContentsMargins(12, 12, 12, 12)
        form.setSpacing(8)

        self.port_iface_combo = QComboBox()
        self.port_iface_combo.setEditable(True)
        self.port_iface_combo.setToolTip("Scegli la porta del modem dal menu a tendina (o digitane una personalizzata)")
        self.port_iface_combo.currentTextChanged.connect(self.refresh_preview)
        form.addRow("Interfaccia / Porta:", self.port_iface_combo)

        self.port_desc_edit = QLineEdit()
        self.port_desc_edit.setPlaceholderText("es. Uplink Switch Piano 1 / PC Ufficio")
        self.port_desc_edit.textChanged.connect(self.refresh_preview)
        form.addRow("Descrizione porta:", self.port_desc_edit)

        self.port_mode_combo = QComboBox()
        self.port_mode_combo.addItem("Access (porta singola VLAN / utente)", "access")
        self.port_mode_combo.addItem("Trunk (trasporto più VLAN / uplink)", "trunk")
        self.port_mode_combo.currentIndexChanged.connect(self._on_port_mode_changed)
        form.addRow("Tipo di porta:", self.port_mode_combo)

        # Campi Access
        self.access_vlan_edit = QLineEdit("10")
        self.access_vlan_edit.setPlaceholderText("es. 10")
        self.access_vlan_edit.textChanged.connect(self.refresh_preview)
        self.access_vlan_label = QLabel("VLAN Access:")
        form.addRow(self.access_vlan_label, self.access_vlan_edit)

        self.voice_vlan_edit = QLineEdit()
        self.voice_vlan_edit.setPlaceholderText("Opzionale (es. 20 per telefono VoIP)")
        self.voice_vlan_edit.textChanged.connect(self.refresh_preview)
        self.voice_vlan_label = QLabel("Voice VLAN (opz.):")
        form.addRow(self.voice_vlan_label, self.voice_vlan_edit)

        # Campi Trunk
        self.native_vlan_edit = QLineEdit("1")
        self.native_vlan_edit.setPlaceholderText("es. 1")
        self.native_vlan_edit.textChanged.connect(self.refresh_preview)
        self.native_vlan_label = QLabel("Native / PVID VLAN:")
        form.addRow(self.native_vlan_label, self.native_vlan_edit)

        self.allowed_vlans_edit = QLineEdit("10,20,30")
        self.allowed_vlans_edit.setPlaceholderText("es. 10,20,30 oppure all")
        self.allowed_vlans_edit.textChanged.connect(self.refresh_preview)
        self.allowed_vlans_label = QLabel("VLAN consentite (Trunk):")
        form.addRow(self.allowed_vlans_label, self.allowed_vlans_edit)

        opts_row = QHBoxLayout()
        self.port_up_chk = QCheckBox("Porta Attiva (no shutdown)")
        self.port_up_chk.setChecked(True)
        self.port_up_chk.stateChanged.connect(self.refresh_preview)
        opts_row.addWidget(self.port_up_chk)

        self.port_save_chk = QCheckBox("Salva configurazione al termine")
        self.port_save_chk.setChecked(True)
        self.port_save_chk.stateChanged.connect(self.refresh_preview)
        opts_row.addWidget(self.port_save_chk)
        opts_row.addStretch()
        form.addRow("Opzioni:", opts_row)

        self._on_port_mode_changed()
        return widget

    def _on_dhcp_toggled(self) -> None:
        enabled = self.lan_dhcp_chk.isChecked()
        for w in (
            self.lan_dhcp_pool_edit,
            self.lan_dhcp_start_edit,
            self.lan_dhcp_end_edit,
            self.lan_dns_edit,
        ):
            w.setEnabled(enabled)
        self.refresh_preview()

    def _on_port_mode_changed(self) -> None:
        is_access = self.port_mode_combo.currentData() == "access"
        for w in (self.access_vlan_label, self.access_vlan_edit, self.voice_vlan_label, self.voice_vlan_edit):
            w.setVisible(is_access)
        for w in (self.native_vlan_label, self.native_vlan_edit, self.allowed_vlans_label, self.allowed_vlans_edit):
            w.setVisible(not is_access)
        self.refresh_preview()

    @staticmethod
    def _fill_combo(combo: QComboBox, items: list[str], default: str) -> None:
        combo.blockSignals(True)
        combo.clear()
        ordered: list[str] = []
        if default and default not in items:
            ordered.append(default)
        for it in items:
            if it and it not in ordered:
                ordered.append(it)
        if not ordered and default:
            ordered.append(default)
        for it in ordered:
            combo.addItem(it)
        if default:
            idx = combo.findText(default)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            else:
                combo.setCurrentText(default)
        combo.blockSignals(False)

    def _append_selected_nvlan_port(self) -> None:
        port = self.nvlan_port_picker.currentText().strip()
        if not port:
            return
        existing = [p.strip() for p in self.nvlan_ports_edit.text().split(",") if p.strip()]
        if port not in existing:
            existing.append(port)
            self.nvlan_ports_edit.setText(", ".join(existing))

    def set_profile(self, profile: DeviceProfile) -> None:
        self._profile = profile
        cli = profile.cli
        def_wifi = str(cli.get("default_wifi_interface", "Dot11Radio0"))
        def_lan = str(cli.get("default_lan_interface", "Vlan1"))
        def_port = str(cli.get("default_port_interface", "GigabitEthernet0/1"))
        def_wan = str(cli.get("default_wan_interface", "vcc2"))

        wifi_list = [str(x) for x in cli.get("wifi_interfaces", [def_wifi])]
        lan_list = [str(x) for x in cli.get("lan_interfaces", [def_lan])]
        port_list = [str(x) for x in cli.get("port_interfaces", [def_port])]
        wan_list = [str(x) for x in cli.get("wan_interfaces", [def_wan])]

        self._fill_combo(self.wifi_radio_combo, wifi_list, def_wifi)
        self._fill_combo(self.lan_iface_combo, lan_list, def_lan)
        self._fill_combo(self.port_iface_combo, port_list, def_port)
        self._fill_combo(self.nvlan_port_picker, port_list, def_port)
        self._fill_combo(self.pf_wan_combo, wan_list, def_wan)
        self.refresh_preview()

    def refresh_preview(self) -> None:
        if not self._profile:
            return
        idx = self.subtabs.currentIndex()
        try:
            if idx == 0:
                req = WifiConfigRequest(
                    action=str(self.wifi_action_combo.currentData()),
                    radio_interface=self.wifi_radio_combo.currentText(),
                    ssid=self.wifi_ssid_edit.text(),
                    password=self.wifi_pass_edit.text(),
                    vlan_id=self.wifi_vlan_edit.text(),
                    band=self.wifi_band_combo.currentText(),
                    enabled=self.wifi_enabled_chk.isChecked(),
                    save_after=self.wifi_save_chk.isChecked(),
                )
                commands = build_wifi_commands(self._profile, req)
            elif idx == 1:
                req = LanIpRequest(
                    interface=self.lan_iface_combo.currentText(),
                    ip_address=self.lan_ip_edit.text(),
                    subnet_mask=self.lan_mask_edit.text(),
                    configure_dhcp=self.lan_dhcp_chk.isChecked(),
                    dhcp_pool_name=self.lan_dhcp_pool_edit.text(),
                    dhcp_exclude_start=self.lan_dhcp_start_edit.text(),
                    dhcp_exclude_end=self.lan_dhcp_end_edit.text(),
                    dns_server=self.lan_dns_edit.text(),
                    update_nat=self.lan_nat_chk.isChecked(),
                    save_after=self.lan_save_chk.isChecked(),
                )
                commands = build_lan_ip_commands(self._profile, req)
            elif idx == 2:
                req = LanVlanRequest(
                    vlan_id=self.nvlan_id_edit.text(),
                    vlan_name=self.nvlan_name_edit.text(),
                    ip_address=self.nvlan_ip_edit.text(),
                    subnet_mask=self.nvlan_mask_edit.text(),
                    configure_dhcp=self.nvlan_dhcp_chk.isChecked(),
                    dhcp_start=self.nvlan_dhcp_start_edit.text(),
                    dhcp_end=self.nvlan_dhcp_end_edit.text(),
                    dns_server=self.nvlan_dns_edit.text(),
                    enable_nat=self.nvlan_nat_chk.isChecked(),
                    assign_ports=self.nvlan_ports_edit.text(),
                    bridge_id=self.nvlan_bridge_edit.text(),
                    save_after=self.nvlan_save_chk.isChecked(),
                )
                commands = build_lan_vlan_commands(self._profile, req)
            elif idx == 3:
                req = PortModeRequest(
                    interface=self.port_iface_combo.currentText(),
                    mode=str(self.port_mode_combo.currentData()),
                    description=self.port_desc_edit.text(),
                    access_vlan=self.access_vlan_edit.text(),
                    voice_vlan=self.voice_vlan_edit.text(),
                    native_vlan=self.native_vlan_edit.text(),
                    allowed_vlans=self.allowed_vlans_edit.text(),
                    admin_up=self.port_up_chk.isChecked(),
                    save_after=self.port_save_chk.isChecked(),
                )
                commands = build_port_mode_commands(self._profile, req)
            else:
                req = PortForwardRequest(
                    protocol=str(self.pf_proto_combo.currentData()),
                    wan_interface=self.pf_wan_combo.currentText(),
                    public_ip=self.pf_pub_ip_edit.text(),
                    external_port=self.pf_ext_port_edit.text(),
                    internal_ip=self.pf_int_ip_edit.text(),
                    internal_port=self.pf_int_port_edit.text(),
                    description=self.pf_desc_edit.text(),
                    save_after=self.pf_save_chk.isChecked(),
                )
                commands = build_port_forward_commands(self._profile, req)
            self.preview_edit.setPlainText("\n".join(commands))
        except CommandBuildError as exc:
            self.preview_edit.setPlainText(f"# {exc}")

    def _copy_commands(self) -> None:
        text = self.preview_edit.toPlainText().strip()
        if text:
            QApplication.clipboard().setText(text)

    def _send_commands(self) -> None:
        lines = [
            line
            for line in self.preview_edit.toPlainText().splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        if not lines:
            QMessageBox.warning(
                self,
                "Comandi non validi",
                "Compila correttamente i campi richiesti prima di applicare al router.",
            )
            return

        titles = [
            "Configurazione Wi-Fi",
            "Cambio IP LAN (+ DHCP / NAT)",
            "Aggiunta VLAN LAN",
            "Configurazione Porta Access/Trunk",
            "Port Forwarding (NAT)",
        ]
        desc = titles[self.subtabs.currentIndex()]
        self.send_commands_requested.emit(lines, desc)
