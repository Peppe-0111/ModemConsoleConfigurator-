"""Scheda per caricare e inviare una configurazione completa da file locale scaricato."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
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
    build_usb_config_copy_commands,
    build_usb_config_list_commands,
    extract_placeholders,
    prepare_config_lines,
    render_placeholders,
)
from app.full_config_analyzer import analyze_full_config
from app.models import DeviceProfile, UsbConfigCopyRequest


class FullConfigTab(QWidget):
    """Permette di selezionare un file configurazione completo, personalizzarlo e inviarlo via console."""

    send_script_requested = Signal(list, int, str)  # (lines, delay_ms, description)
    send_commands_requested = Signal(list, str)  # (lines, description) per elenco file USB
    send_operation_requested = Signal(list, int, str, bool, str)  # (lines, delay_ms, desc, wait_for_prompt, reboot_kind)
    pause_requested = Signal()
    resume_requested = Signal()
    cancel_requested = Signal()
    backup_running_config_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._profile: DeviceProfile | None = None
        self._raw_file_text: str = ""
        self._paused: bool = False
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
        if "huawei" in pid:
            self.usb_mode_combo.setItemText(0, "Huawei: Copia in flash:/ + startup saved-configuration (Consigliato)")
            self.usb_mode_combo.setItemText(1, "Huawei: Imposta startup direttamente da usb0:/")
            self.usb_vendor_hint.setText(
                f"Profilo attivo: {profile.name} — Copia il file dalla chiavetta ({default_usb}) in flash:/ "
                "e lo imposta come startup saved-configuration (con riavvio opzionale rispondendo N al salvataggio vecchia conf)."
            )
        elif "aethra" in pid:
            self.usb_mode_combo.setItemText(0, "Aethra: download FROM-DISK -> defaultconf (+ restart restore-default-conf)")
            self.usb_mode_combo.setItemText(1, "Aethra: download FROM-DISK -> userconf (+ restart)")
            self.usb_vendor_hint.setText(
                f"Profilo attivo: {profile.name} — Procedura ufficiale Aethra ATOS-NT da chiavetta USB ({default_usb}, es. f: o e:): "
                "usa 'download FROM-DISK' verso defaultconf (per file .usr/.txt) o userconf."
            )
        elif "cisco" in pid:
            self.usb_mode_combo.setItemText(0, "Cisco: Copia in nvram:startup-config (Consigliato + reload)")
            self.usb_mode_combo.setItemText(1, "Cisco: Copia in system:running-config (Merge live + wr)")
            self.usb_vendor_hint.setText(
                f"Profilo attivo: {profile.name} — Copia la configurazione da chiavetta ({default_usb}) in startup-config "
                "oppure la unisce direttamente in running-config."
            )
        elif "mikrotik" in pid:
            self.usb_mode_combo.setItemText(0, "MikroTik: /import file script .rsc da USB")
            self.usb_mode_combo.setItemText(1, "MikroTik: /system backup load (.backup) da USB")
            self.usb_vendor_hint.setText(
                f"Profilo attivo: {profile.name} — Importa script .rsc o ripristina .backup dalla chiavetta USB."
            )
        else:
            self.usb_mode_combo.setItemText(0, f"{profile.vendor}: Copia / Carica configurazione da USB (Startup)")
            self.usb_mode_combo.setItemText(1, f"{profile.vendor}: Caricamento diretto da USB")
            self.usb_vendor_hint.setText(
                f"Profilo attivo: {profile.name} — Percorso USB predefinito: {default_usb}."
            )
        self.usb_mode_combo.blockSignals(False)
        self._refresh_usb_preview()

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

    def _analyze_and_show_summary(self, text: str) -> None:
        summary = analyze_full_config(text)
        self.summary_label.setText(summary.format_summary_line())
        self.summary_label.setVisible(True)

    def _save_modified_file(self) -> None:
        text = self.editor.toPlainText()
        if not text.strip():
            QMessageBox.warning(self, "Editor vuoto", "Non c'è alcuna configurazione da salvare.")
            return
        suggested = "config_modificata.txt"
        if self.file_path_edit.text().strip():
            p = Path(self.file_path_edit.text().strip())
            suggested = str(p.with_name(f"{p.stem}_modificata{p.suffix or '.txt'}"))
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Salva configurazione modificata",
            suggested,
            "File Configurazione (*.txt *.cfg *.usr);;Tutti i file (*.*)",
        )
        if not out_path:
            return
        try:
            Path(out_path).write_text(text, encoding="utf-8")
            QMessageBox.information(self, "Salvato", f"File salvato correttamente in:\n{out_path}")
        except OSError as exc:
            get_app_logger().exception("CONFIG", f"Errore salvataggio file configurazione '{out_path}': {exc}", exc)
            QMessageBox.critical(self, "Errore salvataggio", str(exc))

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
