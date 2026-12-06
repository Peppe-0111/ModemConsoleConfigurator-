"""Scheda per personalizzare i profili vendor JSON e configurare le impostazioni generali."""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtCore import Qt

from app import __github_repo__, __github_token__, __version__
from app.models import AppSettings, DeviceProfile
from app.profile_manager import ProfileManager, ProfileValidationError


class ProfilesSettingsTab(QWidget):
    """Permette di modificare i profili CLI esistenti o crearne di nuovi per qualsiasi router/modem."""

    profiles_updated = Signal(str)  # selected profile_id
    settings_saved = Signal(AppSettings)
    check_updates_requested = Signal()

    def __init__(
        self,
        profile_manager: ProfileManager,
        settings: AppSettings,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._pm = profile_manager
        self._settings = settings
        self._build_ui()
        self.reload_profiles_list()
        self._load_settings_fields()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        hint = QLabel(
            "Qui puoi personalizzare i comandi CLI per ogni marca/modello di modem o router "
            "(aggiornamento USB, Wi-Fi, cambio IP LAN, porte Access/Trunk) oppure duplicare un profilo per crearne uno nuovo."
        )
        hint.setObjectName("hintLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Colonna sinistra: elenco profili + pulsanti
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 4, 0)

        self.profile_list = QListWidget()
        self.profile_list.currentItemChanged.connect(self._on_profile_selected)
        left_layout.addWidget(self.profile_list, 1)

        btn_dup = QPushButton("Duplica / Nuovo Profilo")
        btn_dup.clicked.connect(self._duplicate_selected)
        left_layout.addWidget(btn_dup)

        btn_imp = QPushButton("Importa Profilo JSON...")
        btn_imp.clicked.connect(self._import_profile)
        left_layout.addWidget(btn_imp)

        btn_exp = QPushButton("Esporta Profilo JSON...")
        btn_exp.clicked.connect(self._export_profile)
        left_layout.addWidget(btn_exp)

        btn_del = QPushButton("Elimina / Ripristina Profilo")
        btn_del.setObjectName("dangerButton")
        btn_del.clicked.connect(self._delete_selected)
        left_layout.addWidget(btn_del)

        splitter.addWidget(left)

        # Colonna destra: editor JSON profilo
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(4, 0, 0, 0)

        self.json_editor = QPlainTextEdit()
        self.json_editor.setObjectName("codeEditor")
        right_layout.addWidget(self.json_editor, 1)

        save_row = QHBoxLayout()
        save_row.addStretch()
        self.btn_save_profile = QPushButton("Salva Modifiche Profilo")
        self.btn_save_profile.setObjectName("successButton")
        self.btn_save_profile.clicked.connect(self._save_current_json)
        save_row.addWidget(self.btn_save_profile)
        right_layout.addLayout(save_row)

        splitter.addWidget(right)
        splitter.setSizes([210, 420])
        layout.addWidget(splitter, 1)

        # Gruppo impostazioni globali app
        settings_group = QGroupBox("Impostazioni Generali & Logging")
        form = QFormLayout(settings_group)

        log_row = QHBoxLayout()
        self.log_dir_edit = QLineEdit()
        log_row.addWidget(self.log_dir_edit, 1)
        btn_log_dir = QPushButton("Sfoglia...")
        btn_log_dir.clicked.connect(self._browse_log_dir)
        log_row.addWidget(btn_log_dir)
        form.addRow("Cartella Log automatici:", log_row)

        delay_row = QHBoxLayout()
        self.default_delay_spin = QSpinBox()
        self.default_delay_spin.setRange(0, 3000)
        self.default_delay_spin.setSingleStep(20)
        delay_row.addWidget(self.default_delay_spin)

        self.chk_auto_logs = QCheckBox("Salva automaticamente i log di ogni sessione console")
        delay_row.addWidget(self.chk_auto_logs)
        delay_row.addStretch()

        btn_save_settings = QPushButton("Salva Impostazioni")
        btn_save_settings.setObjectName("primaryButton")
        btn_save_settings.clicked.connect(self._save_app_settings)
        delay_row.addWidget(btn_save_settings)
        form.addRow("Ritardo predefinito (ms):", delay_row)

        layout.addWidget(settings_group)

        # Gruppo aggiornamenti automatici via GitHub Releases
        update_group = QGroupBox("Aggiornamenti Automatici (GitHub)")
        upd_form = QFormLayout(update_group)

        repo_row = QHBoxLayout()
        self.update_repo_edit = QLineEdit()
        self.update_repo_edit.setPlaceholderText("es. tuo-utente/ModemConsoleConfigurator")
        repo_row.addWidget(self.update_repo_edit, 1)

        self.btn_check_updates = QPushButton("Controlla aggiornamenti ora")
        self.btn_check_updates.clicked.connect(self._request_update_check)
        repo_row.addWidget(self.btn_check_updates)
        upd_form.addRow("Repository GitHub:", repo_row)

        self.update_token_edit = QLineEdit()
        self.update_token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.update_token_edit.setPlaceholderText(
            "Integrato automaticamente nella build (opzionale per sovrascriverlo)"
            if __github_token__
            else "Opzionale: token GitHub solo lettura per repository privati"
        )
        upd_form.addRow("Token GitHub (repo privato):", self.update_token_edit)

        upd_opts_row = QHBoxLayout()
        self.chk_auto_update = QCheckBox("Aggiorna automaticamente l'app (.exe) all'avvio")
        upd_opts_row.addWidget(self.chk_auto_update)
        upd_opts_row.addStretch()
        self.version_label = QLabel(f"Versione installata: v{__version__}")
        self.version_label.setObjectName("hintLabel")
        upd_opts_row.addWidget(self.version_label)
        upd_form.addRow("", upd_opts_row)

        layout.addWidget(update_group)

    def reload_profiles_list(self, select_id: str | None = None) -> None:
        self.profile_list.blockSignals(True)
        self.profile_list.clear()
        target_row = 0
        for i, profile in enumerate(self._pm.list_profiles()):
            suffix = " [Personalizzato]" if self._pm.is_user_override(profile.id) else ""
            item = QListWidgetItem(f"{profile.name}{suffix}")
            item.setData(Qt.ItemDataRole.UserRole, profile.id)
            self.profile_list.addItem(item)
            if select_id and profile.id == select_id:
                target_row = i
        self.profile_list.blockSignals(False)
        if self.profile_list.count() > 0:
            self.profile_list.setCurrentRow(target_row)
            self._on_profile_selected(self.profile_list.currentItem(), None)

    def _selected_profile_id(self) -> str | None:
        item = self.profile_list.currentItem()
        if not item:
            return None
        return str(item.data(Qt.ItemDataRole.UserRole))

    def _on_profile_selected(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        if not current:
            return
        profile_id = str(current.data(Qt.ItemDataRole.UserRole))
        profile = self._pm.get(profile_id)
        if profile:
            self.json_editor.setPlainText(
                json.dumps(profile.to_dict(), indent=2, ensure_ascii=False)
            )

    def _save_current_json(self) -> None:
        raw = self.json_editor.toPlainText()
        try:
            saved = self._pm.save_profile_from_json(raw)
        except ProfileValidationError as exc:
            QMessageBox.critical(self, "Profilo non valido", str(exc))
            return

        self.reload_profiles_list(select_id=saved.id)
        self.profiles_updated.emit(saved.id)
        QMessageBox.information(self, "Profilo salvato", f"Profilo '{saved.name}' salvato correttamente.")

    def _duplicate_selected(self) -> None:
        source_id = self._selected_profile_id()
        if not source_id:
            return
        new_name, ok = QInputDialog.getText(
            self,
            "Nuovo Profilo",
            "Inserisci il nome del nuovo profilo (es. Zyxel USG / TP-Link Omada):",
        )
        if not ok or not new_name.strip():
            return
        try:
            created = self._pm.duplicate_profile(source_id, new_name, new_name)
        except ProfileValidationError as exc:
            QMessageBox.critical(self, "Errore", str(exc))
            return
        self.reload_profiles_list(select_id=created.id)
        self.profiles_updated.emit(created.id)

    def _delete_selected(self) -> None:
        profile_id = self._selected_profile_id()
        if not profile_id:
            return
        if not self._pm.is_user_override(profile_id):
            QMessageBox.information(
                self,
                "Profilo predefinito",
                "I profili integrati non possono essere eliminati. Puoi modificarli (creando una copia personalizzata) o duplicarli.",
            )
            return
        reply = QMessageBox.question(
            self,
            "Conferma eliminazione",
            f"Eliminare la personalizzazione del profilo '{profile_id}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._pm.delete_user_profile(profile_id)
            self.reload_profiles_list()
            first = self._selected_profile_id() or ""
            self.profiles_updated.emit(first)

    def _import_profile(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(self, "Importa profilo JSON", "", "File JSON (*.json)")
        if not path_str:
            return
        try:
            imported = self._pm.import_profile(Path(path_str))
        except Exception as exc:
            QMessageBox.critical(self, "Errore importazione", str(exc))
            return
        self.reload_profiles_list(select_id=imported.id)
        self.profiles_updated.emit(imported.id)

    def _export_profile(self) -> None:
        profile_id = self._selected_profile_id()
        if not profile_id:
            return
        path_str, _ = QFileDialog.getSaveFileName(
            self,
            "Esporta profilo JSON",
            f"{profile_id}.json",
            "File JSON (*.json)",
        )
        if not path_str:
            return
        try:
            self._pm.export_profile(profile_id, Path(path_str))
            QMessageBox.information(self, "Esportato", f"Profilo esportato in:\n{path_str}")
        except Exception as exc:
            QMessageBox.critical(self, "Errore esportazione", str(exc))

    def _load_settings_fields(self) -> None:
        self.log_dir_edit.setText(self._settings.log_directory)
        self.default_delay_spin.setValue(int(self._settings.line_delay_ms))
        self.chk_auto_logs.setChecked(bool(self._settings.auto_save_logs))
        self.chk_auto_update.setChecked(bool(self._settings.auto_update_enabled))
        self.update_repo_edit.setText(self._settings.update_github_repo or __github_repo__)
        self.update_token_edit.setText(self._settings.update_github_token)

    def _browse_log_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Seleziona cartella log")
        if folder:
            self.log_dir_edit.setText(folder)

    def _apply_settings_from_fields(self) -> None:
        self._settings.log_directory = self.log_dir_edit.text().strip()
        self._settings.line_delay_ms = int(self.default_delay_spin.value())
        self._settings.auto_save_logs = self.chk_auto_logs.isChecked()
        self._settings.auto_update_enabled = self.chk_auto_update.isChecked()
        self._settings.update_github_repo = self.update_repo_edit.text().strip()
        self._settings.update_github_token = self.update_token_edit.text().strip()
        self.settings_saved.emit(self._settings)

    def _request_update_check(self) -> None:
        self._apply_settings_from_fields()
        self.check_updates_requested.emit()

    def _save_app_settings(self) -> None:
        self._apply_settings_from_fields()
        QMessageBox.information(self, "Impostazioni salvate", "Le impostazioni generali sono state salvate.")
