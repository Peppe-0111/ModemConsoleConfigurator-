"""Finestra di gestione del file credenziali multi-modem (Username, Password, Enable)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.app_logger import get_app_logger
from app.credentials_manager import (
    STATE_LABELS,
    CredentialEntry,
    CredentialsManager,
)
from app.models import DeviceProfile


class CredentialEditDialog(QDialog):
    """Dialog per aggiungere o modificare una singola voce nel file credenziali."""

    def __init__(
        self,
        profiles: list[DeviceProfile],
        entry: CredentialEntry | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Modifica Credenziale Modem" if entry else "Nuova Credenziale Modem")
        self.setMinimumWidth(420)
        self._profiles = profiles

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(8)

        self.name_edit = QLineEdit(entry.name if entry else "")
        self.name_edit.setPlaceholderText("es. Cisco - Aziendale Principale")
        form.addRow("Nome descrittivo:", self.name_edit)

        self.profile_combo = QComboBox()
        self.profile_combo.addItem("Tutti i modem (*)", ("*", "Tutti"))
        for prof in profiles:
            self.profile_combo.addItem(prof.vendor or prof.name, (prof.id, prof.vendor))
        if entry:
            self._select_profile(entry.profile_id)
        form.addRow("Modem / Profilo:", self.profile_combo)

        self.state_combo = QComboBox()
        self.state_combo.addItem("Già configurato", "configured")
        self.state_combo.addItem("Nuovo / Fabbrica", "factory")
        self.state_combo.addItem("Qualsiasi", "any")
        if entry:
            idx = self.state_combo.findData(entry.state)
            if idx >= 0:
                self.state_combo.setCurrentIndex(idx)
        form.addRow("Stato modem:", self.state_combo)

        self.user_edit = QLineEdit(entry.username if entry else "")
        self.user_edit.setPlaceholderText("es. admin (lascia vuoto se chiede solo password)")
        form.addRow("Username:", self.user_edit)

        self.pass_edit = QLineEdit(entry.password if entry else "")
        self.pass_edit.setPlaceholderText("Password accesso console / Telnet / SSH")
        form.addRow("Password:", self.pass_edit)

        self.enable_edit = QLineEdit(entry.enable_password if entry else "")
        self.enable_edit.setPlaceholderText("Password 'enable' (es. Cisco / Aethra, opzionale)")
        form.addRow("Password Enable:", self.enable_edit)

        self.priority_spin = QSpinBox()
        self.priority_spin.setRange(1, 999)
        self.priority_spin.setValue(entry.priority if entry else 15)
        self.priority_spin.setToolTip("Numero più basso = provata per prima")
        form.addRow("Priorità (1 = prima):", self.priority_spin)

        self.chk_enabled = QCheckBox("Attiva (includi nei tentativi di Auto-Login)")
        self.chk_enabled.setChecked(entry.enabled if entry else True)
        form.addRow("", self.chk_enabled)

        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _select_profile(self, profile_id: str) -> None:
        target = (profile_id or "*").strip()
        for i in range(self.profile_combo.count()):
            data = self.profile_combo.itemData(i)
            if isinstance(data, tuple) and data[0] == target:
                self.profile_combo.setCurrentIndex(i)
                return

    def _validate_and_accept(self) -> None:
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, "Nome mancante", "Inserire un nome descrittivo per questa credenziale.")
            return
        self.accept()

    def build_entry(self) -> CredentialEntry:
        prof_id, vendor = self.profile_combo.currentData()
        return CredentialEntry(
            name=self.name_edit.text().strip(),
            profile_id=str(prof_id),
            vendor=str(vendor),
            state=str(self.state_combo.currentData()),
            username=self.user_edit.text().strip(),
            password=self.pass_edit.text(),
            enable_password=self.enable_edit.text(),
            priority=int(self.priority_spin.value()),
            enabled=self.chk_enabled.isChecked(),
        )


class CredentialsDialog(QDialog):
    """Gestisce il file credentials.json con tutte le possibili password dei modem."""

    def __init__(
        self,
        manager: CredentialsManager,
        profiles: list[DeviceProfile],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("File Password Modem (Auto-Login & Enable)")
        from PySide6.QtGui import QGuiApplication

        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            self.resize(min(840, int(avail.width() * 0.90)), min(500, int(avail.height() * 0.85)))
        else:
            self.resize(820, 480)

        self._manager = manager
        self._profiles = profiles
        self._entries: list[CredentialEntry] = self._manager.load()
        self._changed_file_path: str = str(self._manager.file_path)

        self._build_ui()
        self._refresh_table()

    @property
    def selected_file_path(self) -> str:
        return self._changed_file_path

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        hint = QLabel(
            "Inserisci qui tutte le possibili credenziali (sia per modem nuovi/di fabbrica che già configurati, "
            "incluse le password 'enable' di Cisco/Aethra). Quando ti connetti, l'app le proverà automaticamente in ordine di priorità."
        )
        hint.setWordWrap(True)
        hint.setObjectName("hintLabel")
        layout.addWidget(hint)

        # Percorso file credenziali
        file_row = QHBoxLayout()
        file_row.addWidget(QLabel("File credenziali:"))
        self.path_edit = QLineEdit(str(self._manager.file_path))
        self.path_edit.setReadOnly(True)
        file_row.addWidget(self.path_edit, 1)

        btn_choose = QPushButton("Cambia File...")
        btn_choose.setToolTip("Seleziona o crea un file credentials.json in un'altra cartella (es. OneDrive)")
        btn_choose.clicked.connect(self._change_file)
        file_row.addWidget(btn_choose)

        btn_import = QPushButton("Importa...")
        btn_import.clicked.connect(self._import_file)
        file_row.addWidget(btn_import)

        btn_export = QPushButton("Esporta...")
        btn_export.clicked.connect(self._export_file)
        file_row.addWidget(btn_export)
        layout.addLayout(file_row)

        # Tabella credenziali
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            ["Attiva", "Priorità", "Nome", "Modem", "Stato", "Username", "Password", "Enable"]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.doubleClicked.connect(self._edit_selected)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.table, 1)

        # Pulsanti azione
        actions = QHBoxLayout()
        btn_add = QPushButton("Aggiungi")
        btn_add.setObjectName("primaryButton")
        btn_add.clicked.connect(self._add_entry)
        actions.addWidget(btn_add)

        btn_edit = QPushButton("Modifica")
        btn_edit.clicked.connect(self._edit_selected)
        actions.addWidget(btn_edit)

        btn_del = QPushButton("Elimina")
        btn_del.setObjectName("dangerButton")
        btn_del.clicked.connect(self._delete_selected)
        actions.addWidget(btn_del)

        self.chk_show_pass = QCheckBox("Mostra password in chiaro")
        self.chk_show_pass.stateChanged.connect(self._refresh_table)
        actions.addWidget(self.chk_show_pass)

        actions.addStretch()

        btn_save = QPushButton("Salva e Chiudi")
        btn_save.setObjectName("successButton")
        btn_save.clicked.connect(self._save_and_close)
        actions.addWidget(btn_save)

        btn_cancel = QPushButton("Annulla")
        btn_cancel.clicked.connect(self.reject)
        actions.addWidget(btn_cancel)

        layout.addLayout(actions)

    def _mask(self, val: str) -> str:
        if not val:
            return "(vuota)"
        if self.chk_show_pass.isChecked():
            return val
        return "•" * min(10, max(4, len(val)))

    def _refresh_table(self) -> None:
        self._entries.sort(key=lambda e: (e.priority, e.name.lower()))
        self.table.setRowCount(len(self._entries))
        for row, entry in enumerate(self._entries):
            self.table.setItem(row, 0, QTableWidgetItem("Sì" if entry.enabled else "No"))
            self.table.setItem(row, 1, QTableWidgetItem(str(entry.priority)))
            self.table.setItem(row, 2, QTableWidgetItem(entry.name))
            self.table.setItem(row, 3, QTableWidgetItem(entry.vendor or entry.profile_id))
            self.table.setItem(row, 4, QTableWidgetItem(STATE_LABELS.get(entry.state, entry.state)))
            self.table.setItem(row, 5, QTableWidgetItem(entry.username or "(nessuno)"))
            self.table.setItem(row, 6, QTableWidgetItem(self._mask(entry.password)))
            self.table.setItem(row, 7, QTableWidgetItem(self._mask(entry.enable_password)))

    def _add_entry(self) -> None:
        dlg = CredentialEditDialog(self._profiles, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._entries.append(dlg.build_entry())
            self._refresh_table()

    def _edit_selected(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._entries):
            QMessageBox.information(self, "Seleziona una voce", "Seleziona prima una riga dalla tabella.")
            return
        dlg = CredentialEditDialog(self._profiles, entry=self._entries[row], parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._entries[row] = dlg.build_entry()
            self._refresh_table()

    def _delete_selected(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._entries):
            return
        entry = self._entries[row]
        reply = QMessageBox.question(
            self,
            "Conferma eliminazione",
            f"Eliminare la credenziale '{entry.name}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._entries.pop(row)
            self._refresh_table()

    def _change_file(self) -> None:
        path_str, _ = QFileDialog.getSaveFileName(
            self,
            "Seleziona o crea file credenziali (credentials.json)",
            str(self._manager.file_path),
            "File JSON (*.json)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not path_str:
            return
        self._manager.set_file_path(path_str)
        self._changed_file_path = str(self._manager.file_path)
        self.path_edit.setText(self._changed_file_path)
        self._entries = self._manager.load()
        self._refresh_table()

    def _import_file(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self, "Importa file credenziali JSON", "", "File JSON (*.json)"
        )
        if not path_str:
            return
        try:
            self._entries = self._manager.import_from(Path(path_str))
            self._refresh_table()
            QMessageBox.information(self, "Importato", f"Importate {len(self._entries)} credenziali.")
        except Exception as exc:
            get_app_logger().exception("CONFIG", f"Errore importazione credenziali: {exc}", exc)
            QMessageBox.critical(self, "Errore importazione", str(exc))

    def _export_file(self) -> None:
        path_str, _ = QFileDialog.getSaveFileName(
            self, "Esporta file credenziali JSON", "credentials.json", "File JSON (*.json)"
        )
        if not path_str:
            return
        try:
            self._manager.export_to(Path(path_str), self._entries)
            QMessageBox.information(self, "Esportato", f"Credenziali esportate in:\n{path_str}")
        except Exception as exc:
            get_app_logger().exception("CONFIG", f"Errore esportazione credenziali: {exc}", exc)
            QMessageBox.critical(self, "Errore esportazione", str(exc))

    def _save_and_close(self) -> None:
        try:
            self._manager.save(self._entries)
        except OSError as exc:
            get_app_logger().exception("CONFIG", f"Errore salvataggio credenziali: {exc}", exc)
            QMessageBox.critical(self, "Errore salvataggio", f"Impossibile salvare il file:\n{exc}")
            return
        self.accept()
