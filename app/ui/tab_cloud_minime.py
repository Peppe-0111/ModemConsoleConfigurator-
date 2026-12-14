"""Scheda per scaricare e applicare le configurazioni pronte 'Minime' dal proprio Cloud."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.app_logger import get_app_logger
from app.cloud_client import CloudClientError, CloudMinimalClient
from app.command_builder import (
    apply_minimal_network_params,
    detect_minimal_network_params,
    extract_template_variables,
    extract_unresolved_template_tokens,
    prepare_config_lines,
)
from app.models import AppSettings, CloudMinimalConfig, DeviceProfile
from app.settings_manager import get_builtin_minime_dir
from app.ui.unified_minimal_widget import UnifiedMinimalWidget


class CloudCatalogWorker(QThread):
    loaded = Signal(list, bool)
    failed = Signal(str)

    def __init__(self, client: CloudMinimalClient, settings: AppSettings) -> None:
        super().__init__()
        self.client = client
        self.settings = settings

    def run(self) -> None:
        try:
            items, from_cache = self.client.list_minimal_configs(self.settings)
            self.loaded.emit(items, from_cache)
        except CloudClientError as exc:
            self.failed.emit(str(exc))


class CloudContentWorker(QThread):
    loaded = Signal(str, bool)
    failed = Signal(str)

    def __init__(self, client: CloudMinimalClient, item: CloudMinimalConfig, settings: AppSettings) -> None:
        super().__init__()
        self.client = client
        self.item = item
        self.settings = settings

    def run(self) -> None:
        try:
            content, from_cache = self.client.fetch_config_content(self.item, self.settings)
            self.loaded.emit(content, from_cache)
        except CloudClientError as exc:
            self.failed.emit(str(exc))


class CloudMinimeTab(QWidget):
    """Elenca, scarica, personalizza le variabili e invia configurazioni 'Minime' dal cloud."""

    send_commands_requested = Signal(list, str)
    settings_changed = Signal(AppSettings)

    def __init__(self, settings: AppSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._profile: DeviceProfile | None = None
        self._client = CloudMinimalClient()
        self._all_items: list[CloudMinimalConfig] = []
        self._visible_items: list[CloudMinimalConfig] = []
        self._raw_template_text: str = ""
        self._catalog_worker: CloudCatalogWorker | None = None
        self._content_worker: CloudContentWorker | None = None
        self._build_ui()
        self._load_settings_into_ui()

    def _build_ui(self) -> None:
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(6, 6, 6, 6)
        outer_layout.setSpacing(6)

        self.mode_tabs = QTabWidget()

        # Subtab 1 (Default): Generatore Unificato Guidato (1 file minime_unificate.json)
        self.unified_widget = UnifiedMinimalWidget()
        self.unified_widget.send_commands_requested.connect(self.send_commands_requested.emit)
        self.mode_tabs.addTab(self.unified_widget, "Generatore Rapido Unificato (Modello + Tecnologia + Porte)")

        # Subtab 2: Archivio completo template originali / Cloud
        archive_tab = QWidget()
        layout = QVBoxLayout(archive_tab)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(8)

        # Gruppo 1: Sorgente Cloud
        src_group = QGroupBox("Sorgente Cloud - Configurazioni 'Minime'")
        src_form = QFormLayout(src_group)
        src_form.setSpacing(6)

        self.source_type_combo = QComboBox()
        self.source_type_combo.addItem("Cartella Cloud sincronizzata (OneDrive / GDrive / Nextcloud)", "local_folder")
        self.source_type_combo.addItem("URL Catalogo Cloud (index.json su HTTPS/HTTP)", "http_index")
        self.source_type_combo.addItem("URL Diretto singolo file configurazione", "direct_url")
        self.source_type_combo.currentIndexChanged.connect(self._on_source_type_changed)
        src_form.addRow("Tipo sorgente:", self.source_type_combo)

        path_row = QHBoxLayout()
        self.url_or_dir_edit = QLineEdit()
        self.url_or_dir_edit.setPlaceholderText("Inserisci URL del cloud o seleziona la cartella sincronizzata...")
        path_row.addWidget(self.url_or_dir_edit, 1)

        self.btn_browse_dir = QPushButton("Sfoglia...")
        self.btn_browse_dir.clicked.connect(self._browse_folder)
        path_row.addWidget(self.btn_browse_dir)

        self.btn_builtin_lib = QPushButton("Libreria Operatori")
        self.btn_builtin_lib.setToolTip("Carica la libreria integrata con i template reali Fastweb, Vodafone, Wind3 e TIM")
        self.btn_builtin_lib.clicked.connect(self._use_builtin_library)
        path_row.addWidget(self.btn_builtin_lib)

        self.btn_sync = QPushButton("Aggiorna")
        self.btn_sync.setObjectName("primaryButton")
        self.btn_sync.clicked.connect(self.refresh_catalog)
        path_row.addWidget(self.btn_sync)

        self.btn_open_single_file = QPushButton("Apri File...")
        self.btn_open_single_file.setToolTip(
            "Apri direttamente un singolo file di configurazione minima dal PC per cambiare IP CPE, POP e VLAN"
        )
        self.btn_open_single_file.clicked.connect(self._open_single_local_file)
        path_row.addWidget(self.btn_open_single_file)
        src_form.addRow("Percorso / URL:", path_row)

        auth_row = QHBoxLayout()
        self.auth_combo = QComboBox()
        self.auth_combo.addItem("Nessuna autenticazione", "none")
        self.auth_combo.addItem("Bearer Token", "bearer")
        self.auth_combo.addItem("Basic Auth (User/Pass)", "basic")
        self.auth_combo.currentIndexChanged.connect(self._update_auth_fields)
        auth_row.addWidget(self.auth_combo)

        self.token_edit = QLineEdit()
        self.token_edit.setPlaceholderText("Token / API Key")
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        auth_row.addWidget(self.token_edit, 1)

        self.user_edit = QLineEdit()
        self.user_edit.setPlaceholderText("Username")
        auth_row.addWidget(self.user_edit)

        self.pass_edit = QLineEdit()
        self.pass_edit.setPlaceholderText("Password")
        self.pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        auth_row.addWidget(self.pass_edit)
        src_form.addRow("Autenticazione:", auth_row)

        layout.addWidget(src_group)

        # Barra filtri Operatore + Modem + Ricerca + Stato
        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)

        filter_row.addWidget(QLabel("Operatore:"))
        self.operator_filter_combo = QComboBox()
        self.operator_filter_combo.addItem("Tutti", "")
        self.operator_filter_combo.addItem("Fastweb", "Fastweb")
        self.operator_filter_combo.addItem("Vodafone", "Vodafone")
        self.operator_filter_combo.addItem("Wind3", "Wind3")
        self.operator_filter_combo.addItem("TIM", "TIM")
        self.operator_filter_combo.addItem("Generico", "Generico")
        self.operator_filter_combo.currentIndexChanged.connect(self._populate_table)
        filter_row.addWidget(self.operator_filter_combo)

        filter_row.addWidget(QLabel("Modem:"))
        self.vendor_filter_combo = QComboBox()
        for label, val in [
            ("Tutti", ""),
            ("Huawei", "Huawei"),
            ("Aethra", "Aethra"),
            ("Cisco", "Cisco"),
            ("ADB", "ADB"),
            ("MikroTik", "MikroTik"),
        ]:
            self.vendor_filter_combo.addItem(label, val)
        self.vendor_filter_combo.currentIndexChanged.connect(self._populate_table)
        filter_row.addWidget(self.vendor_filter_combo)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Cerca modello o tecnologia (es. 617, gpon, 43xx, sv6044, fttc, efm)...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._populate_table)
        filter_row.addWidget(self.search_edit, 1)

        self.chk_filter_profile = QCheckBox("Solo profilo attivo")
        self.chk_filter_profile.stateChanged.connect(self._populate_table)
        filter_row.addWidget(self.chk_filter_profile)

        self.status_label = QLabel("Pronto.")
        self.status_label.setObjectName("hintLabel")
        filter_row.addWidget(self.status_label)
        layout.addLayout(filter_row)

        # Splitter verticale: Tabella configurazioni sopra, Variabili + Anteprima sotto
        splitter = QSplitter(Qt.Orientation.Vertical)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Operatore", "Modem", "Categoria / Tecnologia", "Template Configurazione Minima"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        splitter.addWidget(self.table)

        bottom_widget = QWidget()
        bottom_layout = QVBoxLayout(bottom_widget)
        bottom_layout.setContentsMargins(0, 4, 0, 0)
        bottom_layout.setSpacing(6)

        # Pannello rapido IP CPE / IP POP / VLAN / Hostname
        net_group = QGroupBox("Parametri Configurazione Minima (IP CPE / IP POP / VLAN)")
        net_grid = QGridLayout(net_group)
        net_grid.setSpacing(6)

        net_grid.addWidget(QLabel("IP CPE:"), 0, 0)
        self.cpe_ip_edit = QLineEdit()
        self.cpe_ip_edit.setPlaceholderText("es. 10.20.30.2")
        self.cpe_ip_edit.textChanged.connect(self._render_preview_from_vars)
        net_grid.addWidget(self.cpe_ip_edit, 0, 1)

        net_grid.addWidget(QLabel("Mask / CIDR:"), 0, 2)
        self.cpe_mask_edit = QLineEdit()
        self.cpe_mask_edit.setPlaceholderText("es. 255.255.255.252 o /30")
        self.cpe_mask_edit.textChanged.connect(self._render_preview_from_vars)
        net_grid.addWidget(self.cpe_mask_edit, 0, 3)

        net_grid.addWidget(QLabel("IP POP (GW):"), 0, 4)
        self.pop_ip_edit = QLineEdit()
        self.pop_ip_edit.setPlaceholderText("es. 10.20.30.1")
        self.pop_ip_edit.textChanged.connect(self._render_preview_from_vars)
        net_grid.addWidget(self.pop_ip_edit, 0, 5)

        net_grid.addWidget(QLabel("VLAN:"), 1, 0)
        self.vlan_edit = QLineEdit()
        self.vlan_edit.setPlaceholderText("es. 835")
        self.vlan_edit.textChanged.connect(self._render_preview_from_vars)
        net_grid.addWidget(self.vlan_edit, 1, 1)

        net_grid.addWidget(QLabel("Hostname:"), 1, 2)
        self.hostname_edit = QLineEdit()
        self.hostname_edit.setPlaceholderText("es. CPE-Cliente01 (opzionale)")
        self.hostname_edit.textChanged.connect(self._render_preview_from_vars)
        net_grid.addWidget(self.hostname_edit, 1, 3)

        self.chk_show_voce = QCheckBox("WAN Voce (Vodafone)")
        self.chk_show_voce.setToolTip("Mostra i campi aggiuntivi IP Voce / Mask Voce / BNG Voce per i template Vodafone")
        self.chk_show_voce.stateChanged.connect(self._toggle_voce_fields)
        net_grid.addWidget(self.chk_show_voce, 1, 4)

        self.btn_clear_net_params = QPushButton("Pulisci Campi")
        self.btn_clear_net_params.clicked.connect(self._clear_network_params)
        net_grid.addWidget(self.btn_clear_net_params, 1, 5)

        # Riga opzionale WAN Voce (Vodafone: VLAN 1035 / vcc1)
        self.lbl_voce_ip = QLabel("IP CPE Voce:")
        self.voce_ip_edit = QLineEdit()
        self.voce_ip_edit.setPlaceholderText("es. 1.244.34.136")
        self.voce_ip_edit.textChanged.connect(self._render_preview_from_vars)

        self.lbl_voce_mask = QLabel("Mask Voce:")
        self.voce_mask_edit = QLineEdit()
        self.voce_mask_edit.setPlaceholderText("es. 255.255.240.0 o /20")
        self.voce_mask_edit.textChanged.connect(self._render_preview_from_vars)

        self.lbl_voce_bng = QLabel("IP BNG Voce:")
        self.voce_bng_edit = QLineEdit()
        self.voce_bng_edit.setPlaceholderText("es. 1.244.32.1")
        self.voce_bng_edit.textChanged.connect(self._render_preview_from_vars)

        net_grid.addWidget(self.lbl_voce_ip, 2, 0)
        net_grid.addWidget(self.voce_ip_edit, 2, 1)
        net_grid.addWidget(self.lbl_voce_mask, 2, 2)
        net_grid.addWidget(self.voce_mask_edit, 2, 3)
        net_grid.addWidget(self.lbl_voce_bng, 2, 4)
        net_grid.addWidget(self.voce_bng_edit, 2, 5)
        self._voce_widgets = (
            self.lbl_voce_ip,
            self.voce_ip_edit,
            self.lbl_voce_mask,
            self.voce_mask_edit,
            self.lbl_voce_bng,
            self.voce_bng_edit,
        )
        for w in self._voce_widgets:
            w.setVisible(False)

        self.detected_params_label = QLabel(
            "Compila IP CPE, Mask/CIDR, IP POP e VLAN: vengono aggiornati in automatico sia i segnaposto <...> / {{...}} che i vecchi valori già presenti nel file."
        )
        self.detected_params_label.setObjectName("hintLabel")
        self.detected_params_label.setWordWrap(True)
        net_grid.addWidget(self.detected_params_label, 3, 0, 1, 6)

        bottom_layout.addWidget(net_group)

        # Tabella eventuali altri segnaposto {{VAR}} / <VAR> personalizzati
        self.var_label = QLabel("Altre variabili nel template (<VAR> / {{VAR}}):")
        self.var_label.setObjectName("hintLabel")
        bottom_layout.addWidget(self.var_label)

        self.vars_table = QTableWidget(0, 2)
        self.vars_table.setHorizontalHeaderLabels(["Variabile", "Valore da inserire"])
        self.vars_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.vars_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.vars_table.setMaximumHeight(95)
        self.vars_table.itemChanged.connect(self._render_preview_from_vars)
        bottom_layout.addWidget(self.vars_table)
        self.var_label.setVisible(False)
        self.vars_table.setVisible(False)

        self.preview_edit = QPlainTextEdit()
        self.preview_edit.setObjectName("codeEditor")
        self.preview_edit.setPlaceholderText("Seleziona una configurazione minima dall'elenco sopra o apri un file locale...")
        bottom_layout.addWidget(self.preview_edit, 1)

        action_row = QHBoxLayout()
        self.chk_skip_comments = QCheckBox("Salta righe commento (! / #)")
        self.chk_skip_comments.setChecked(True)
        action_row.addWidget(self.chk_skip_comments)

        self.chk_save_after = QCheckBox("Salva configurazione al termine")
        self.chk_save_after.setChecked(False)
        action_row.addWidget(self.chk_save_after)

        action_row.addStretch()

        self.btn_apply = QPushButton("Applica Configurazione Minima al Router")
        self.btn_apply.setObjectName("successButton")
        self.btn_apply.clicked.connect(self._apply_minimal_config)
        action_row.addWidget(self.btn_apply)

        bottom_layout.addLayout(action_row)
        splitter.addWidget(bottom_widget)
        splitter.setSizes([170, 320])
        layout.addWidget(splitter, 1)

        self.mode_tabs.addTab(archive_tab, "Archivio File Reali (Fastweb / Vodafone / Wind3 / TIM)")
        outer_layout.addWidget(self.mode_tabs, 1)

    def _load_settings_into_ui(self) -> None:
        idx = self.source_type_combo.findData(self._settings.cloud_source_type)
        if idx >= 0:
            self.source_type_combo.setCurrentIndex(idx)

        auth_idx = self.auth_combo.findData(self._settings.cloud_auth_type)
        if auth_idx >= 0:
            self.auth_combo.setCurrentIndex(auth_idx)

        self.token_edit.setText(self._settings.cloud_token)
        self.user_edit.setText(self._settings.cloud_username)
        self.pass_edit.setText(self._settings.cloud_password)
        self._on_source_type_changed()
        self._update_auth_fields()

    def _on_source_type_changed(self) -> None:
        stype = str(self.source_type_combo.currentData())
        is_local = stype == "local_folder"
        self.btn_browse_dir.setVisible(is_local)
        if is_local:
            self.url_or_dir_edit.setText(self._settings.cloud_local_dir)
            self.url_or_dir_edit.setPlaceholderText("Cartella locale sincronizzata (es. C:\\Users\\...\\OneDrive\\Minime)")
        else:
            self.url_or_dir_edit.setText(self._settings.cloud_url)
            self.url_or_dir_edit.setPlaceholderText("https://tuo-cloud.it/minime/index.json")

    def _update_auth_fields(self) -> None:
        auth = str(self.auth_combo.currentData())
        self.token_edit.setVisible(auth == "bearer")
        self.user_edit.setVisible(auth == "basic")
        self.pass_edit.setVisible(auth == "basic")

    def _browse_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Seleziona cartella cloud configurazioni minime")
        if folder:
            self.url_or_dir_edit.setText(folder)
            self.refresh_catalog()

    def _use_builtin_library(self) -> None:
        builtin = get_builtin_minime_dir()
        idx = self.source_type_combo.findData("local_folder")
        if idx >= 0:
            self.source_type_combo.setCurrentIndex(idx)
        self.url_or_dir_edit.setText(str(builtin))
        self.refresh_catalog()

    def _toggle_voce_fields(self) -> None:
        show = self.chk_show_voce.isChecked()
        for w in self._voce_widgets:
            w.setVisible(show)

    def _sync_settings_from_ui(self) -> AppSettings:
        stype = str(self.source_type_combo.currentData())
        self._settings.cloud_source_type = stype
        if stype == "local_folder":
            self._settings.cloud_local_dir = self.url_or_dir_edit.text().strip()
        else:
            self._settings.cloud_url = self.url_or_dir_edit.text().strip()
        self._settings.cloud_auth_type = str(self.auth_combo.currentData())
        self._settings.cloud_token = self.token_edit.text().strip()
        self._settings.cloud_username = self.user_edit.text().strip()
        self._settings.cloud_password = self.pass_edit.text()
        self.settings_changed.emit(self._settings)
        return self._settings

    def set_profile(self, profile: DeviceProfile) -> None:
        self._profile = profile
        self.unified_widget.set_profile(profile)
        self._populate_table()

    def refresh_catalog(self) -> None:
        settings = self._sync_settings_from_ui()
        self.status_label.setText("Caricamento catalogo dal cloud...")
        self.btn_sync.setEnabled(False)

        self._catalog_worker = CloudCatalogWorker(self._client, settings)
        self._catalog_worker.loaded.connect(self._on_catalog_loaded)
        self._catalog_worker.failed.connect(self._on_catalog_failed)
        self._catalog_worker.start()

    def _on_catalog_loaded(self, items: list[CloudMinimalConfig], from_cache: bool) -> None:
        self.btn_sync.setEnabled(True)
        self._all_items = items
        cache_note = " (da cache offline)" if from_cache else ""
        self.status_label.setText(f"Trovate {len(items)} configurazioni minime{cache_note}.")
        self._populate_table()

    def _on_catalog_failed(self, error_msg: str) -> None:
        self.btn_sync.setEnabled(True)
        self.status_label.setText("Errore caricamento cloud.")
        get_app_logger().error("CLOUD", f"Errore caricamento catalogo minime: {error_msg}")
        QMessageBox.warning(self, "Errore Cloud", error_msg)

    def _populate_table(self) -> None:
        filter_by_profile = self.chk_filter_profile.isChecked() and self._profile is not None
        op_filter = str(self.operator_filter_combo.currentData() or "").lower()
        vendor_filter = str(self.vendor_filter_combo.currentData() or "").lower()
        search_q = self.search_edit.text().strip().lower()

        filtered: list[CloudMinimalConfig] = []
        for item in self._all_items:
            if filter_by_profile and item.profile_id and self._profile is not None and item.profile_id != self._profile.id:
                continue
            item_op = (item.operator or "Generico").lower()
            if op_filter and item_op != op_filter:
                continue
            if vendor_filter and item.vendor.lower() != vendor_filter:
                continue
            if search_q:
                haystack = f"{item.name} {item.operator} {item.vendor} {item.category} {item.description}".lower()
                if not all(tok in haystack for tok in search_q.split()):
                    continue
            filtered.append(item)

        self._visible_items = filtered
        self.table.setRowCount(len(self._visible_items))
        for row, item in enumerate(self._visible_items):
            self.table.setItem(row, 0, QTableWidgetItem(item.operator or "Generico"))
            self.table.setItem(row, 1, QTableWidgetItem(item.vendor))
            self.table.setItem(row, 2, QTableWidgetItem(item.category or item.version))
            self.table.setItem(row, 3, QTableWidgetItem(item.name))

        self.status_label.setText(f"{len(self._visible_items)} / {len(self._all_items)} template")

    def _on_selection_changed(self) -> None:
        selected = self.table.currentRow()
        if selected < 0 or selected >= len(self._visible_items):
            return
        item = self._visible_items[selected]
        self.status_label.setText(f"Scaricamento '{item.name}'...")
        self._content_worker = CloudContentWorker(self._client, item, self._settings)
        self._content_worker.loaded.connect(self._on_content_loaded)
        self._content_worker.failed.connect(self._on_content_failed)
        self._content_worker.start()

    def _on_content_loaded(self, content: str, from_cache: bool) -> None:
        self._raw_template_text = content
        cache_note = " (cache offline)" if from_cache else ""
        self.status_label.setText(f"Configurazione caricata{cache_note}.")
        self._populate_placeholders(content)
        self._update_detected_banner(content)
        self._render_preview_from_vars()

    def _open_single_local_file(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Apri file configurazione minima",
            "",
            "Configurazioni (*.cfg *.conf *.txt *.rsc *.cli);;Tutti i file (*.*)",
        )
        if not path_str:
            return
        try:
            content = Path(path_str).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            QMessageBox.critical(self, "Errore lettura file", f"Impossibile leggere il file:\n{exc}")
            return
        self._raw_template_text = content
        self.status_label.setText(f"File locale caricato: {Path(path_str).name}")
        self._populate_placeholders(content)
        self._update_detected_banner(content)
        self._render_preview_from_vars()

    def _clear_network_params(self) -> None:
        for field in (
            self.cpe_ip_edit,
            self.cpe_mask_edit,
            self.pop_ip_edit,
            self.vlan_edit,
            self.hostname_edit,
            self.voce_ip_edit,
            self.voce_mask_edit,
            self.voce_bng_edit,
        ):
            field.blockSignals(True)
            field.clear()
            field.blockSignals(False)
        self._render_preview_from_vars()

    def _update_detected_banner(self, content: str) -> None:
        detected = detect_minimal_network_params(content)
        has_voce = bool(detected.get("has_voce"))
        self.chk_show_voce.blockSignals(True)
        self.chk_show_voce.setChecked(has_voce)
        self.chk_show_voce.blockSignals(False)
        self._toggle_voce_fields()

        parts: list[str] = []
        if detected["ip_cpe"]:
            mask_info = f"/{detected['cpe_cidr']}" if detected["cpe_cidr"] else ""
            parts.append(f"CPE: {detected['ip_cpe']}{mask_info}")
        if detected["ip_pop"]:
            parts.append(f"POP: {detected['ip_pop']}")
        if detected["vlan"]:
            parts.append(f"VLAN: {detected['vlan']}")
        if detected["ip_voce"]:
            vmask = f"/{detected['voce_cidr']}" if detected["voce_cidr"] else ""
            parts.append(f"Voce: {detected['ip_voce']}{vmask}")
        if detected["ip_bng_voce"]:
            parts.append(f"BNG Voce: {detected['ip_bng_voce']}")
        if detected["hostname"]:
            parts.append(f"Host: {detected['hostname']}")
        if parts:
            self.detected_params_label.setText(
                "Valori rilevati nel file: "
                + "  •  ".join(parts)
                + "  (scrivi i nuovi valori sopra per sostituirli automaticamente)"
            )
        else:
            extra = " + campi WAN Voce Vodafone" if has_voce else ""
            self.detected_params_label.setText(
                f"Template con segnaposto: compila IP CPE, Mask/CIDR, IP POP, VLAN{extra} sopra per aggiornare lo script."
            )

    def _on_content_failed(self, error_msg: str) -> None:
        self.status_label.setText("Errore download configurazione.")
        get_app_logger().error("CLOUD", f"Errore download configurazione minima: {error_msg}")
        QMessageBox.warning(self, "Errore download", error_msg)

    def _populate_placeholders(self, content: str) -> None:
        placeholders = extract_template_variables(content)
        self.vars_table.blockSignals(True)
        self.vars_table.setRowCount(len(placeholders))
        for row, key in enumerate(placeholders):
            key_item = QTableWidgetItem(key)
            key_item.setFlags(key_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.vars_table.setItem(row, 0, key_item)
            self.vars_table.setItem(row, 1, QTableWidgetItem(""))
        self.vars_table.blockSignals(False)
        has_extra = len(placeholders) > 0
        self.var_label.setVisible(has_extra)
        self.vars_table.setVisible(has_extra)

    def _render_preview_from_vars(self) -> None:
        if not self._raw_template_text:
            return
        values: dict[str, str] = {}
        for row in range(self.vars_table.rowCount()):
            k_item = self.vars_table.item(row, 0)
            v_item = self.vars_table.item(row, 1)
            if k_item and v_item:
                values[k_item.text()] = v_item.text()
        rendered = apply_minimal_network_params(
            self._raw_template_text,
            ip_cpe=self.cpe_ip_edit.text(),
            cpe_mask_or_cidr=self.cpe_mask_edit.text(),
            ip_pop=self.pop_ip_edit.text(),
            vlan=self.vlan_edit.text(),
            hostname=self.hostname_edit.text(),
            extra_placeholders=values,
            ip_voce=self.voce_ip_edit.text(),
            voce_mask_or_cidr=self.voce_mask_edit.text(),
            ip_bng_voce=self.voce_bng_edit.text(),
        )
        self.preview_edit.setPlainText(rendered)

    def _apply_minimal_config(self) -> None:
        text = self.preview_edit.toPlainText()
        if not text.strip():
            QMessageBox.warning(self, "Nessuna configurazione", "Seleziona prima una configurazione minima.")
            return

        unresolved = extract_unresolved_template_tokens(text)
        if unresolved:
            reply = QMessageBox.question(
                self,
                "Variabili non compilate",
                "Ci sono ancora variabili non sostituite:\n"
                + ", ".join(unresolved)
                + "\n\nVuoi inviare comunque la configurazione?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        lines = prepare_config_lines(
            text,
            profile=self._profile,
            skip_comments=self.chk_skip_comments.isChecked(),
            skip_empty=True,
            save_after=self.chk_save_after.isChecked(),
        )
        if not lines:
            QMessageBox.warning(self, "Script vuoto", "Nessun comando valido da inviare.")
            return

        self.send_commands_requested.emit(lines, "Configurazione Minima da Cloud")
