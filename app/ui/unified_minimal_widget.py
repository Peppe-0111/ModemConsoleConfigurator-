"""Widget guidato per generare configurazioni minime da un unico file unificato (Modello + Tecnologia + Porte)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.command_builder import CommandBuildError
from app.models import DeviceProfile
from app.unified_minimal_generator import UnifiedMinimalCatalog, UnifiedMinimalRequest


class UnifiedMinimalWidget(QWidget):
    """Generatore guidato: scegli Operatore, Modello Modem, Tecnologia, Porta WAN/LAN e IP -> script pronto."""

    send_commands_requested = Signal(list, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.catalog = UnifiedMinimalCatalog()
        self._build_ui()
        self._populate_vendors()
        self._populate_technologies()
        self._on_vendor_changed()
        self._on_operator_or_tech_changed()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        # ---- Gruppo 1: Operatore, Modello Modem, Tecnologia e Porte WAN/LAN ----
        dev_group = QGroupBox("1. Scegli Operatore, Modello Modem, Tecnologia e Porte Reali (Catalogo Unificato)")
        g1 = QGridLayout(dev_group)
        g1.setSpacing(6)

        g1.addWidget(QLabel("Operatore:"), 0, 0)
        self.operator_combo = QComboBox()
        self.operator_combo.addItem("Fastweb", "Fastweb")
        self.operator_combo.addItem("Vodafone", "Vodafone")
        self.operator_combo.addItem("Wind3", "Wind3")
        self.operator_combo.addItem("TIM", "TIM")
        self.operator_combo.currentIndexChanged.connect(self._on_operator_or_tech_changed)
        g1.addWidget(self.operator_combo, 0, 1)

        g1.addWidget(QLabel("Marca:"), 0, 2)
        self.vendor_combo = QComboBox()
        self.vendor_combo.currentIndexChanged.connect(self._on_vendor_changed)
        g1.addWidget(self.vendor_combo, 0, 3)

        g1.addWidget(QLabel("Modello Modem:"), 0, 4)
        self.model_combo = QComboBox()
        self.model_combo.setMinimumWidth(220)
        self.model_combo.currentIndexChanged.connect(self._on_model_or_tech_changed)
        g1.addWidget(self.model_combo, 0, 5)

        g1.addWidget(QLabel("Tecnologia:"), 1, 0)
        self.tech_combo = QComboBox()
        self.tech_combo.currentIndexChanged.connect(self._on_operator_or_tech_changed)
        g1.addWidget(self.tech_combo, 1, 1, 1, 3)

        g1.addWidget(QLabel("Velocità / Tier:"), 1, 4)
        speed_row = QHBoxLayout()
        self.speed_combo = QComboBox()
        self.speed_combo.addItem("Auto / Standard", "auto")
        self.speed_combo.addItem("1 Gbps", "1000")
        self.speed_combo.addItem("2.5 Gbps (2500-full)", "2500-full")
        self.speed_combo.addItem("10 Gbps (10G-full)", "10G-full")
        self.speed_combo.currentIndexChanged.connect(self.refresh_preview)
        speed_row.addWidget(self.speed_combo)

        self.fw_tier_combo = QComboBox()
        self.fw_tier_combo.addItem("FW Enterprise (entity)", "enterprise")
        self.fw_tier_combo.addItem("FW Small (saetta)", "small")
        self.fw_tier_combo.currentIndexChanged.connect(self.refresh_preview)
        speed_row.addWidget(self.fw_tier_combo)
        g1.addLayout(speed_row, 1, 5)

        g1.addWidget(QLabel("Porta WAN:"), 2, 0)
        self.wan_port_combo = QComboBox()
        self.wan_port_combo.setEditable(True)
        self.wan_port_combo.setToolTip("Porte WAN reali del modello scelto (puoi anche scriverne una personalizzata)")
        self.wan_port_combo.currentTextChanged.connect(self.refresh_preview)
        g1.addWidget(self.wan_port_combo, 2, 1, 1, 2)

        g1.addWidget(QLabel("Porta LAN:"), 2, 3)
        self.lan_port_combo = QComboBox()
        self.lan_port_combo.setEditable(True)
        self.lan_port_combo.setToolTip("Interfaccia LAN reale del modello scelto")
        self.lan_port_combo.currentTextChanged.connect(self.refresh_preview)
        g1.addWidget(self.lan_port_combo, 2, 4, 1, 2)

        self.hw_notes_label = QLabel("")
        self.hw_notes_label.setObjectName("hintLabel")
        self.hw_notes_label.setWordWrap(True)
        g1.addWidget(self.hw_notes_label, 3, 0, 1, 6)

        # Riga extra opzionale ADSL (VPI/VCI) o LTE (APN)
        self.extra_tech_widget = QWidget()
        et_row = QHBoxLayout(self.extra_tech_widget)
        et_row.setContentsMargins(0, 0, 0, 0)
        self.lbl_vpi = QLabel("VPI:")
        self.vpi_edit = QLineEdit("8")
        self.vpi_edit.setFixedWidth(55)
        self.vpi_edit.textChanged.connect(self.refresh_preview)
        self.lbl_vci = QLabel("VCI:")
        self.vci_edit = QLineEdit("35")
        self.vci_edit.setFixedWidth(55)
        self.vci_edit.textChanged.connect(self.refresh_preview)
        self.lbl_apn = QLabel("APN 4G/5G:")
        self.apn_edit = QLineEdit("aziende.fastweb.it")
        self.apn_edit.textChanged.connect(self.refresh_preview)
        for w in (self.lbl_vpi, self.vpi_edit, self.lbl_vci, self.vci_edit, self.lbl_apn, self.apn_edit):
            et_row.addWidget(w)
        et_row.addStretch()
        self.extra_tech_widget.setVisible(False)
        g1.addWidget(self.extra_tech_widget, 4, 0, 1, 6)

        layout.addWidget(dev_group)

        # ---- Gruppo 2: IP CPE / Mask / POP / VLAN / Hostname / LAN / Voce ----
        ip_group = QGroupBox("2. Parametri IP (CPE / POP / VLAN) e Opzioni")
        g2 = QGridLayout(ip_group)
        g2.setSpacing(6)

        g2.addWidget(QLabel("IP CPE:"), 0, 0)
        self.ip_cpe_edit = QLineEdit()
        self.ip_cpe_edit.setPlaceholderText("es. 10.20.30.2")
        self.ip_cpe_edit.textChanged.connect(self.refresh_preview)
        g2.addWidget(self.ip_cpe_edit, 0, 1)

        g2.addWidget(QLabel("Mask / CIDR:"), 0, 2)
        self.cpe_mask_edit = QLineEdit("255.255.255.252")
        self.cpe_mask_edit.setPlaceholderText("255.255.255.252 o /30")
        self.cpe_mask_edit.textChanged.connect(self.refresh_preview)
        g2.addWidget(self.cpe_mask_edit, 0, 3)

        g2.addWidget(QLabel("IP POP / PE:"), 0, 4)
        self.ip_pop_edit = QLineEdit()
        self.ip_pop_edit.setPlaceholderText("es. 10.20.30.1")
        self.ip_pop_edit.textChanged.connect(self.refresh_preview)
        g2.addWidget(self.ip_pop_edit, 0, 5)

        g2.addWidget(QLabel("VLAN Dati:"), 1, 0)
        self.vlan_edit = QLineEdit("90")
        self.vlan_edit.setPlaceholderText("FW: 90/100 • VF: 1036/1037")
        self.vlan_edit.textChanged.connect(self.refresh_preview)
        g2.addWidget(self.vlan_edit, 1, 1)

        g2.addWidget(QLabel("Hostname:"), 1, 2)
        self.hostname_edit = QLineEdit()
        self.hostname_edit.setPlaceholderText("opzionale (es. CPE-Sede01)")
        self.hostname_edit.textChanged.connect(self.refresh_preview)
        g2.addWidget(self.hostname_edit, 1, 3)

        self.chk_config_lan = QCheckBox("Configura anche LAN:")
        self.chk_config_lan.stateChanged.connect(self._on_lan_toggled)
        g2.addWidget(self.chk_config_lan, 1, 4)

        lan_ip_row = QHBoxLayout()
        self.lan_ip_edit = QLineEdit("192.168.1.1")
        self.lan_ip_edit.setPlaceholderText("IP LAN")
        self.lan_ip_edit.textChanged.connect(self.refresh_preview)
        lan_ip_row.addWidget(self.lan_ip_edit)
        self.lan_mask_edit = QLineEdit("/24")
        self.lan_mask_edit.setFixedWidth(55)
        self.lan_mask_edit.textChanged.connect(self.refresh_preview)
        lan_ip_row.addWidget(self.lan_mask_edit)
        g2.addLayout(lan_ip_row, 1, 5)

        # Riga Vodafone Voce (visibile automaticamente quando Operatore = Vodafone)
        self.voce_widget = QWidget()
        vr = QHBoxLayout(self.voce_widget)
        vr.setContentsMargins(0, 0, 0, 0)
        vr.setSpacing(6)
        vr.addWidget(QLabel("WAN Voce (opz.):"))
        self.ip_voce_edit = QLineEdit()
        self.ip_voce_edit.setPlaceholderText("IP CPE Voce (es. 1.39.130.194)")
        self.ip_voce_edit.textChanged.connect(self.refresh_preview)
        vr.addWidget(self.ip_voce_edit, 1)

        self.voce_mask_edit = QLineEdit("255.255.240.0")
        self.voce_mask_edit.setPlaceholderText("Mask Voce")
        self.voce_mask_edit.setFixedWidth(115)
        self.voce_mask_edit.textChanged.connect(self.refresh_preview)
        vr.addWidget(self.voce_mask_edit)

        self.ip_bng_voce_edit = QLineEdit()
        self.ip_bng_voce_edit.setPlaceholderText("IP BNG Voce (es. 1.39.128.1)")
        self.ip_bng_voce_edit.textChanged.connect(self.refresh_preview)
        vr.addWidget(self.ip_bng_voce_edit, 1)

        vr.addWidget(QLabel("VLAN Voce:"))
        self.vlan_voce_edit = QLineEdit("1035")
        self.vlan_voce_edit.setFixedWidth(55)
        self.vlan_voce_edit.textChanged.connect(self.refresh_preview)
        vr.addWidget(self.vlan_voce_edit)
        g2.addWidget(self.voce_widget, 2, 0, 1, 6)

        opts_row = QHBoxLayout()
        self.chk_op_mgmt = QCheckBox("Includi AAA / Gestione Operatore")
        self.chk_op_mgmt.setChecked(True)
        self.chk_op_mgmt.stateChanged.connect(self.refresh_preview)
        opts_row.addWidget(self.chk_op_mgmt)

        self.chk_save_after = QCheckBox("Salva configurazione al termine")
        self.chk_save_after.setChecked(True)
        self.chk_save_after.stateChanged.connect(self.refresh_preview)
        opts_row.addWidget(self.chk_save_after)
        opts_row.addStretch()
        g2.addLayout(opts_row, 3, 0, 1, 6)

        layout.addWidget(ip_group)

        # ---- Anteprima CLI generata + Pulsanti azione ----
        self.preview_edit = QPlainTextEdit()
        self.preview_edit.setObjectName("codeEditor")
        self.preview_edit.setPlaceholderText("Compila IP CPE e IP POP sopra per generare la configurazione minima...")
        layout.addWidget(self.preview_edit, 1)

        btn_row = QHBoxLayout()
        btn_copy = QPushButton("Copia Comandi")
        btn_copy.clicked.connect(self._copy_commands)
        btn_row.addWidget(btn_copy)

        btn_save_file = QPushButton("Salva su File...")
        btn_save_file.clicked.connect(self._save_to_file)
        btn_row.addWidget(btn_save_file)

        btn_row.addStretch()

        self.btn_apply = QPushButton("Applica Configurazione Minima al Router")
        self.btn_apply.setObjectName("successButton")
        self.btn_apply.clicked.connect(self._apply_commands)
        btn_row.addWidget(self.btn_apply)
        layout.addLayout(btn_row)

        self._on_lan_toggled()

    def _populate_vendors(self) -> None:
        self.vendor_combo.blockSignals(True)
        self.vendor_combo.clear()
        for v in self.catalog.list_vendors():
            self.vendor_combo.addItem(v, v)
        self.vendor_combo.blockSignals(False)

    def _populate_technologies(self) -> None:
        self.tech_combo.blockSignals(True)
        self.tech_combo.clear()
        for t in self.catalog.technologies:
            self.tech_combo.addItem(t.name, t.id)
        self.tech_combo.blockSignals(False)

    def set_profile(self, profile: DeviceProfile) -> None:
        idx = self.vendor_combo.findData(profile.vendor)
        if idx >= 0:
            self.vendor_combo.setCurrentIndex(idx)

    def _on_vendor_changed(self) -> None:
        vendor = str(self.vendor_combo.currentData() or "")
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        for m in self.catalog.list_models(vendor):
            self.model_combo.addItem(m.name, m.id)
        self.model_combo.blockSignals(False)
        self._on_model_or_tech_changed()

    def _on_operator_or_tech_changed(self) -> None:
        op = str(self.operator_combo.currentData() or "Fastweb")
        tech_id = str(self.tech_combo.currentData() or "")
        tech = self.catalog.get_tech(tech_id)
        is_vf = op.lower() == "vodafone"

        self.voce_widget.setVisible(is_vf)
        if tech is not None:
            suggested_vlan = tech.vodafone_vlan if is_vf else tech.fastweb_vlan
            self.vlan_edit.blockSignals(True)
            self.vlan_edit.setText(suggested_vlan)
            self.vlan_edit.blockSignals(False)

        is_atm = tech_id in ("adsl", "shdsl_atm")
        is_lte = tech_id == "lte_4g_5g"
        self.extra_tech_widget.setVisible(is_atm or is_lte)
        for w in (self.lbl_vpi, self.vpi_edit, self.lbl_vci, self.vci_edit):
            w.setVisible(is_atm)
        for w in (self.lbl_apn, self.apn_edit):
            w.setVisible(is_lte)

        self._on_model_or_tech_changed()

    def _on_model_or_tech_changed(self) -> None:
        model_id = str(self.model_combo.currentData() or "")
        tech_id = str(self.tech_combo.currentData() or "")
        op = str(self.operator_combo.currentData() or "Fastweb")
        model = self.catalog.get_model(model_id)
        if not model:
            return

        self.hw_notes_label.setText(f"Porte hardware ({model.name}): {model.hardware_notes}")
        self.fw_tier_combo.setVisible(model.vendor.lower() == "aethra" and op.lower() == "fastweb")

        # Aggiorna porte WAN reali per questo modello + tecnologia
        self.wan_port_combo.blockSignals(True)
        self.wan_port_combo.clear()
        for p in model.get_wan_ports_for(tech_id):
            self.wan_port_combo.addItem(p)
        self.wan_port_combo.blockSignals(False)

        # Aggiorna porte LAN reali per questo modello
        self.lan_port_combo.blockSignals(True)
        self.lan_port_combo.clear()
        for p in model.lan_ports:
            self.lan_port_combo.addItem(p)
        self.lan_port_combo.blockSignals(False)

        self.refresh_preview()

    def _on_lan_toggled(self) -> None:
        en = self.chk_config_lan.isChecked()
        self.lan_ip_edit.setEnabled(en)
        self.lan_mask_edit.setEnabled(en)
        self.refresh_preview()

    def _build_request(self) -> UnifiedMinimalRequest:
        return UnifiedMinimalRequest(
            operator=str(self.operator_combo.currentData() or "Fastweb"),
            model_id=str(self.model_combo.currentData() or ""),
            tech_id=str(self.tech_combo.currentData() or ""),
            wan_port=self.wan_port_combo.currentText().strip(),
            lan_port=self.lan_port_combo.currentText().strip(),
            ip_cpe=self.ip_cpe_edit.text().strip(),
            cpe_mask_or_cidr=self.cpe_mask_edit.text().strip(),
            ip_pop=self.ip_pop_edit.text().strip(),
            vlan=self.vlan_edit.text().strip(),
            hostname=self.hostname_edit.text().strip(),
            configure_lan=self.chk_config_lan.isChecked(),
            lan_ip=self.lan_ip_edit.text().strip(),
            lan_mask_or_cidr=self.lan_mask_edit.text().strip(),
            ip_voce=self.ip_voce_edit.text().strip(),
            voce_mask_or_cidr=self.voce_mask_edit.text().strip(),
            ip_bng_voce=self.ip_bng_voce_edit.text().strip(),
            vlan_voce=self.vlan_voce_edit.text().strip(),
            link_speed_mode=str(self.speed_combo.currentData() or "auto"),
            fastweb_tier=str(self.fw_tier_combo.currentData() or "enterprise"),
            vpi=self.vpi_edit.text().strip(),
            vci=self.vci_edit.text().strip(),
            apn=self.apn_edit.text().strip(),
            include_operator_mgmt=self.chk_op_mgmt.isChecked(),
            save_after=self.chk_save_after.isChecked(),
        )

    def refresh_preview(self) -> None:
        try:
            cmds = self.catalog.generate(self._build_request())
            self.preview_edit.setPlainText("\n".join(cmds))
        except CommandBuildError as exc:
            self.preview_edit.setPlainText(f"# {exc}")

    def _copy_commands(self) -> None:
        text = self.preview_edit.toPlainText().strip()
        if text:
            QApplication.clipboard().setText(text)

    def _save_to_file(self) -> None:
        text = self.preview_edit.toPlainText().strip()
        if not text or text.startswith("# Inserire"):
            QMessageBox.warning(self, "Configurazione incompleta", "Compila prima IP CPE e IP POP.")
            return
        op = str(self.operator_combo.currentData() or "minima").lower()
        model_id = str(self.model_combo.currentData() or "modem")
        path_str, _ = QFileDialog.getSaveFileName(
            self,
            "Salva configurazione minima generata",
            f"minima_{op}_{model_id}.txt",
            "File Configurazione (*.txt *.cfg);;Tutti i file (*.*)",
        )
        if not path_str:
            return
        try:
            Path(path_str).write_text(text + "\n", encoding="utf-8")
            QMessageBox.information(self, "Salvato", f"Configurazione minima salvata in:\n{path_str}")
        except OSError as exc:
            QMessageBox.critical(self, "Errore salvataggio", str(exc))

    def _apply_commands(self) -> None:
        lines = [
            line
            for line in self.preview_edit.toPlainText().splitlines()
            if line.strip() and not line.strip().startswith(("#", "!"))
        ]
        if not lines:
            QMessageBox.warning(
                self,
                "Parametri incompleti",
                "Compila IP CPE e IP POP prima di inviare la configurazione minima al modem.",
            )
            return
        op = str(self.operator_combo.currentData() or "")
        model_name = self.model_combo.currentText()
        self.send_commands_requested.emit(lines, f"Minima {op} ({model_name})")
