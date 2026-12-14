"""Scheda 'Log & Errori': visualizzazione live di errori, avvisi, trace e report diagnostici."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.app_logger import LOG_CATEGORIES, AppLogger, LogEntry, get_app_logger, level_at_least
from app.settings_manager import get_default_logs_dir, get_user_data_dir


_LEVEL_FG = {
    "CRITICAL": QColor("#fca5a5"),
    "ERROR": QColor("#f87171"),
    "WARNING": QColor("#fbbf24"),
    "INFO": QColor("#93c5fd"),
    "DEBUG": QColor("#94a3b8"),
}

_LEVEL_BG = {
    "CRITICAL": QColor(127, 29, 29, 95),
    "ERROR": QColor(127, 29, 29, 60),
    "WARNING": QColor(120, 53, 15, 45),
}


class SavedLogsDialog(QDialog):
    """Finestra per consultare i file di log salvati su disco (sessioni precedenti, console e updater)."""

    def __init__(self, log_dir: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("File di Log Salvati su Disco")
        self.resize(860, 520)
        self._log_dir = log_dir
        self._build_ui()
        self._load_files()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(6)

        info = QLabel(f"Cartella log: {self._log_dir}")
        info.setObjectName("hintLabel")
        info.setWordWrap(True)
        root.addWidget(info)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.file_list = QListWidget()
        self.file_list.setMinimumWidth(240)
        self.file_list.currentItemChanged.connect(self._on_file_selected)
        splitter.addWidget(self.file_list)

        self.viewer = QPlainTextEdit()
        self.viewer.setObjectName("codeEditor")
        self.viewer.setReadOnly(True)
        splitter.addWidget(self.viewer)
        splitter.setSizes([270, 560])
        root.addWidget(splitter, 1)

        btn_row = QHBoxLayout()
        self.btn_refresh = QPushButton("Aggiorna elenco")
        self.btn_refresh.clicked.connect(self._load_files)
        btn_row.addWidget(self.btn_refresh)

        self.btn_copy = QPushButton("Copia contenuto")
        self.btn_copy.clicked.connect(self._copy_current)
        btn_row.addWidget(self.btn_copy)

        self.btn_open_folder = QPushButton("Apri Cartella")
        self.btn_open_folder.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._log_dir)))
        )
        btn_row.addWidget(self.btn_open_folder)

        btn_row.addStretch()
        btn_close = QPushButton("Chiudi")
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_close)
        root.addLayout(btn_row)

    def _collect_log_files(self) -> list[Path]:
        files: list[Path] = []
        if self._log_dir.exists():
            for p in self._log_dir.glob("*.log"):
                if p.is_file():
                    files.append(p)
            for p in self._log_dir.glob("*.txt"):
                if p.is_file():
                    files.append(p)
        updater_log = get_user_data_dir() / "updates" / "updater.log"
        if updater_log.is_file() and updater_log not in files:
            files.append(updater_log)
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return files

    def _load_files(self) -> None:
        self.file_list.clear()
        self.viewer.clear()
        files = self._collect_log_files()
        if not files:
            self.viewer.setPlainText("Nessun file di log trovato nella cartella.")
            return
        for path in files:
            size_kb = max(1, (path.stat().st_size + 1023) // 1024)
            mtime = datetime.fromtimestamp(path.stat().st_mtime).strftime("%d/%m %H:%M")
            label = f"{path.name}\n({mtime} — {size_kb} KB)"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            self.file_list.addItem(item)
        self.file_list.setCurrentRow(0)

    def _on_file_selected(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        if current is None:
            return
        path = Path(str(current.data(Qt.ItemDataRole.UserRole)))
        try:
            data = path.read_bytes()
            # Se il file è molto grande, mostra gli ultimi 256 KB
            truncated = False
            if len(data) > 256 * 1024:
                data = data[-256 * 1024 :]
                truncated = True
            text = data.decode("utf-8", errors="replace")
            if truncated:
                text = "[... contenuto precedente omesso, mostrati gli ultimi 256 KB ...]\n\n" + text
            self.viewer.setPlainText(text)
            self.viewer.verticalScrollBar().setValue(self.viewer.verticalScrollBar().maximum())
        except OSError as exc:
            self.viewer.setPlainText(f"Impossibile leggere il file:\n{exc}")

    def _copy_current(self) -> None:
        text = self.viewer.toPlainText()
        if text:
            QApplication.clipboard().setText(text)
            QMessageBox.information(self, "Copiato", "Contenuto del file di log copiato negli appunti.")


class LogsTab(QWidget):
    """Scheda '5. Log & Errori' per monitorare in tempo reale errori dell'app e del modem."""

    _entry_received = Signal(object)  # LogEntry (bridge thread-safe)
    error_count_changed = Signal(int)

    def __init__(
        self,
        app_logger: AppLogger | None = None,
        context_provider: Callable[[], dict[str, str]] | None = None,
        console_tail_provider: Callable[[], str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._logger = app_logger or get_app_logger()
        self._context_provider = context_provider
        self._console_tail_provider = console_tail_provider
        self._displayed_entries: list[LogEntry] = []

        self._build_ui()
        self._entry_received.connect(self._on_entry_ui)
        self._logger.add_listener(self._on_entry_any_thread)
        self.reload_table()

    def cleanup(self) -> None:
        self._logger.remove_listener(self._on_entry_any_thread)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # ---- Riepilogo + Azioni Rapide ----
        top_box = QGroupBox("Diagnostica, Errori App e Risposte Errore del Modem")
        top_layout = QVBoxLayout(top_box)
        top_layout.setSpacing(6)

        stats_row = QHBoxLayout()
        stats_row.setSpacing(10)

        self.lbl_errors = QLabel("Errori: 0")
        self.lbl_errors.setStyleSheet("font-weight: 700; color: #94a3b8;")
        stats_row.addWidget(self.lbl_errors)

        self.lbl_warnings = QLabel("Avvisi: 0")
        self.lbl_warnings.setStyleSheet("font-weight: 700; color: #94a3b8;")
        stats_row.addWidget(self.lbl_warnings)

        self.lbl_total = QLabel("Totale voci: 0")
        self.lbl_total.setObjectName("hintLabel")
        stats_row.addWidget(self.lbl_total)

        stats_row.addStretch()

        self.chk_autoscroll = QCheckBox("Auto-scroll")
        self.chk_autoscroll.setChecked(True)
        stats_row.addWidget(self.chk_autoscroll)
        top_layout.addLayout(stats_row)

        # Filtri
        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)

        filter_row.addWidget(QLabel("Livello:"))
        self.level_combo = QComboBox()
        self.level_combo.addItem("Tutti i livelli", "ALL")
        self.level_combo.addItem("Solo Errori (ERROR/CRITICAL)", "ERROR")
        self.level_combo.addItem("Errori + Avvisi (WARNING+)", "WARNING")
        self.level_combo.addItem("INFO e superiori", "INFO")
        self.level_combo.addItem("Solo DEBUG+", "DEBUG")
        self.level_combo.currentIndexChanged.connect(self.reload_table)
        filter_row.addWidget(self.level_combo)

        filter_row.addWidget(QLabel("Categoria:"))
        self.category_combo = QComboBox()
        self.category_combo.addItem("Tutte", "TUTTE")
        for cat in LOG_CATEGORIES:
            self.category_combo.addItem(cat, cat)
        self.category_combo.currentIndexChanged.connect(self.reload_table)
        filter_row.addWidget(self.category_combo)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Cerca errore, comando, IP, modem...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.reload_table)
        filter_row.addWidget(self.search_edit, 1)
        top_layout.addLayout(filter_row)

        # Pulsanti azione
        actions_row = QHBoxLayout()
        actions_row.setSpacing(6)

        self.btn_copy_errors = QPushButton("Copia Errori")
        self.btn_copy_errors.setObjectName("dangerButton")
        self.btn_copy_errors.setToolTip(
            "Copia negli appunti tutti gli errori rilevati + info di sistema, pronti da incollare per correggerli"
        )
        self.btn_copy_errors.clicked.connect(self._copy_errors_report)
        actions_row.addWidget(self.btn_copy_errors)

        self.btn_copy_all = QPushButton("Copia Report Completo")
        self.btn_copy_all.setObjectName("primaryButton")
        self.btn_copy_all.setToolTip("Copia il report completo (tutti gli eventi + ultime righe console)")
        self.btn_copy_all.clicked.connect(self._copy_full_report)
        actions_row.addWidget(self.btn_copy_all)

        self.btn_export = QPushButton("Esporta Report...")
        self.btn_export.clicked.connect(self._export_report)
        actions_row.addWidget(self.btn_export)

        self.btn_saved_logs = QPushButton("Log Salvati...")
        self.btn_saved_logs.setToolTip("Visualizza i file di log salvati su disco delle sessioni precedenti")
        self.btn_saved_logs.clicked.connect(self._open_saved_logs_dialog)
        actions_row.addWidget(self.btn_saved_logs)

        self.btn_open_dir = QPushButton("Cartella Log")
        self.btn_open_dir.setToolTip("Apri la cartella dei log diagnostici su disco")
        self.btn_open_dir.clicked.connect(self._open_logs_folder)
        actions_row.addWidget(self.btn_open_dir)

        actions_row.addStretch()

        self.btn_clear = QPushButton("Pulisci")
        self.btn_clear.clicked.connect(self._clear_logs)
        actions_row.addWidget(self.btn_clear)
        top_layout.addLayout(actions_row)

        root.addWidget(top_box)

        # ---- Splitter: Tabella Eventi + Pannello Dettaglio ----
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Ora", "Livello", "Categoria", "Messaggio"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(23)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)

        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        splitter.addWidget(self.table)

        detail_wrap = QWidget()
        detail_layout = QVBoxLayout(detail_wrap)
        detail_layout.setContentsMargins(0, 2, 0, 0)
        detail_layout.setSpacing(4)

        detail_hdr = QHBoxLayout()
        lbl_det = QLabel("Dettaglio voce selezionata (traceback, comando, risposta modem):")
        lbl_det.setObjectName("hintLabel")
        detail_hdr.addWidget(lbl_det)
        detail_hdr.addStretch()

        self.btn_copy_selected = QPushButton("Copia Dettaglio")
        self.btn_copy_selected.clicked.connect(self._copy_selected_detail)
        detail_hdr.addWidget(self.btn_copy_selected)
        detail_layout.addLayout(detail_hdr)

        self.detail_view = QPlainTextEdit()
        self.detail_view.setObjectName("codeEditor")
        self.detail_view.setReadOnly(True)
        self.detail_view.setPlaceholderText(
            "Seleziona una riga nella tabella sopra per vedere tutti i dettagli dell'errore..."
        )
        detail_layout.addWidget(self.detail_view, 1)

        splitter.addWidget(detail_wrap)
        splitter.setSizes([340, 150])
        root.addWidget(splitter, 1)

        self.lbl_log_file = QLabel("")
        self.lbl_log_file.setObjectName("hintLabel")
        self.lbl_log_file.setWordWrap(True)
        root.addWidget(self.lbl_log_file)
        self._refresh_file_label()

    def _refresh_file_label(self) -> None:
        path = self._logger.log_file_path
        if path:
            self.lbl_log_file.setText(f"Salvataggio automatico attivo su: {path}")
        else:
            self.lbl_log_file.setText("Salvataggio automatico log su disco non attivo.")

    def _on_entry_any_thread(self, entry: LogEntry) -> None:
        self._entry_received.emit(entry)

    def _on_entry_ui(self, entry: LogEntry) -> None:
        self._refresh_file_label()
        self._update_counters()
        if self._matches_filters(entry):
            self._append_row(entry)
            if self.chk_autoscroll.isChecked():
                self.table.scrollToBottom()

    def _current_min_level(self) -> str | None:
        val = str(self.level_combo.currentData() or "ALL")
        return None if val == "ALL" else val

    def _current_category(self) -> str:
        return str(self.category_combo.currentData() or "TUTTE")

    def _matches_filters(self, entry: LogEntry) -> bool:
        min_lvl = self._current_min_level()
        if min_lvl and not level_at_least(entry.level, min_lvl):
            return False
        cat = self._current_category()
        if cat != "TUTTE" and entry.category != cat:
            return False
        q = self.search_edit.text().strip().lower()
        if q:
            haystack = f"{entry.timestamp} {entry.level} {entry.category} {entry.message} {entry.details}".lower()
            if q not in haystack:
                return False
        return True

    def reload_table(self) -> None:
        entries = self._logger.get_entries(
            min_level=self._current_min_level(),
            category=self._current_category(),
            search=self.search_edit.text(),
        )
        self.table.setRowCount(0)
        self._displayed_entries.clear()
        for entry in entries:
            self._append_row(entry)
        self._update_counters()
        if self.chk_autoscroll.isChecked() and self.table.rowCount() > 0:
            self.table.scrollToBottom()

    def _append_row(self, entry: LogEntry) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self._displayed_entries.append(entry)

        it_time = QTableWidgetItem(entry.short_time)
        it_lvl = QTableWidgetItem(entry.level)
        it_cat = QTableWidgetItem(entry.category)
        msg_preview = entry.message + ("  [+dettagli]" if entry.details else "")
        it_msg = QTableWidgetItem(msg_preview)
        it_msg.setToolTip(entry.message)

        fg = _LEVEL_FG.get(entry.level, QColor("#e6edf3"))
        bold = QFont()
        bold.setBold(True)
        it_lvl.setForeground(QBrush(fg))
        it_lvl.setFont(bold)

        if entry.level in ("ERROR", "CRITICAL"):
            it_msg.setForeground(QBrush(QColor("#fecaca")))
        elif entry.level == "WARNING":
            it_msg.setForeground(QBrush(QColor("#fde68a")))

        bg = _LEVEL_BG.get(entry.level)
        for col, item in enumerate((it_time, it_lvl, it_cat, it_msg)):
            if bg is not None:
                item.setBackground(QBrush(bg))
            self.table.setItem(row, col, item)

    def _update_counters(self) -> None:
        counts = self._logger.get_counts()
        err_n = counts["errors"]
        warn_n = counts["warnings"]
        tot_n = counts["total"]

        self.lbl_errors.setText(f"Errori: {err_n}")
        self.lbl_errors.setStyleSheet(
            "font-weight: 700; color: #f87171;" if err_n > 0 else "font-weight: 700; color: #94a3b8;"
        )
        self.lbl_warnings.setText(f"Avvisi: {warn_n}")
        self.lbl_warnings.setStyleSheet(
            "font-weight: 700; color: #fbbf24;" if warn_n > 0 else "font-weight: 700; color: #94a3b8;"
        )
        self.lbl_total.setText(f"Totale voci: {tot_n}")
        self.error_count_changed.emit(err_n)

    def _on_selection_changed(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            self.detail_view.clear()
            return
        idx = rows[0].row()
        if 0 <= idx < len(self._displayed_entries):
            entry = self._displayed_entries[idx]
            lines = [
                f"Timestamp : {entry.timestamp}",
                f"Livello   : {entry.level}",
                f"Categoria : {entry.category}",
                f"Messaggio : {entry.message}",
            ]
            if entry.details:
                lines.append("")
                lines.append("--- Dettagli ---")
                lines.append(entry.details)
            self.detail_view.setPlainText("\n".join(lines))

    def _build_report(self, *, only_errors: bool) -> str:
        ctx = self._context_provider() if self._context_provider else None
        tail = self._console_tail_provider() if self._console_tail_provider else ""
        return self._logger.build_diagnostic_report(
            only_errors=only_errors,
            context_info=ctx,
            console_tail=tail,
        )

    def _copy_errors_report(self) -> None:
        counts = self._logger.get_counts()
        if counts["errors"] == 0:
            QMessageBox.information(
                self,
                "Nessun errore",
                "Non risultano errori in questa sessione. Puoi comunque usare 'Copia Report Completo'.",
            )
            return
        report = self._build_report(only_errors=True)
        QApplication.clipboard().setText(report)
        QMessageBox.information(
            self,
            "Errori copiati",
            f"Copiati {counts['errors']} errori + dati diagnostici negli appunti.\n"
            "Puoi incollarli direttamente per analizzarli e correggerli.",
        )

    def _copy_full_report(self) -> None:
        report = self._build_report(only_errors=False)
        QApplication.clipboard().setText(report)
        QMessageBox.information(
            self,
            "Report copiato",
            "Report diagnostico completo copiato negli appunti.",
        )

    def _copy_selected_detail(self) -> None:
        text = self.detail_view.toPlainText().strip()
        if not text:
            QMessageBox.information(self, "Nessuna selezione", "Seleziona prima una voce dalla tabella.")
            return
        QApplication.clipboard().setText(text)

    def _export_report(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = f"report_diagnostico_modem_{stamp}.log"
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Esporta Report Diagnostico Completo",
            default_name,
            "File di Log (*.log *.txt);;Tutti i file (*.*)",
        )
        if not file_path:
            return
        try:
            report = self._build_report(only_errors=False)
            Path(file_path).write_text(report, encoding="utf-8")
            QMessageBox.information(
                self,
                "Report esportato",
                f"Report diagnostico salvato in:\n{file_path}",
            )
        except OSError as exc:
            self._logger.exception("APP", f"Errore esportazione report log: {exc}", exc)
            QMessageBox.critical(self, "Errore salvataggio", f"Impossibile salvare il report:\n{exc}")

    def _get_effective_log_dir(self) -> Path:
        return self._logger.log_dir or get_default_logs_dir()

    def _open_logs_folder(self) -> None:
        folder = self._get_effective_log_dir()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _open_saved_logs_dialog(self) -> None:
        folder = self._get_effective_log_dir()
        folder.mkdir(parents=True, exist_ok=True)
        dlg = SavedLogsDialog(folder, self)
        dlg.exec()

    def _clear_logs(self) -> None:
        self._logger.clear()
        self.detail_view.clear()
        self.reload_table()
