import os
import logging
from datetime import datetime
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QTableView, QScrollArea,
                               QLineEdit, QTextEdit, QLabel, QPushButton, QHeaderView, QMessageBox, QComboBox)
from PySide6.QtGui import (QStandardItemModel, QStandardItem, QDesktopServices,
                           QPixmap, QPainter, QColor, QIntValidator)
from PySide6.QtCore import Qt, QSortFilterProxyModel, QFile, QUrl, Signal, QRect
from PySide6.QtUiTools import QUiLoader

from Structure.Database import (
    get_mods_for_update_view,
    get_mod_image,
    get_script_last_execution,
    update_mod_note,
    update_mod_nexus_id,
    get_all_mods_updates,
)
from Structure.Paths import APP_ROOT, GRAPHICS_DIR
from Structure.Language_Manager import tr, tr_fmt, get_language_manager
from Structure.GUI.UI_Theme import get_theme_color
from Structure.GUI.UI_Utils import (
    make_button_premium,
    load_mod_preview_pixmap,
    format_date_display,
    format_date_sort,
    set_status_label,
)
from Structure.Starfield_Mod_Update import (
    step_check_previous_update,
    step_prepare_update,
    step_create_backup,
    step_uninstall_mods,
    auto_rollback,
    ModUpdateScanner,
    resolve_update_status,
)
from Structure.GUI.Window_Mod_Update_Overlay import Window_Mod_Update_Overlay


class CheckboxHeaderView(QHeaderView):
    """Kopfzeile mit integrierter Checkbox für Sammelauswahl (Alle auswählen / abwählen)."""
    check_state_changed = Signal(bool)

    def __init__(self, target_column=1, orientation=Qt.Orientation.Horizontal, parent=None):
        super().__init__(orientation, parent)
        self.target_column = target_column
        self.is_checked = True
        self.check_icon_path = os.path.join(GRAPHICS_DIR, "Icon_Check.svg")
        self.check_pixmap = None
        if os.path.exists(self.check_icon_path):
            self.check_pixmap = QPixmap(self.check_icon_path).scaled(12, 12, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)

    def set_checked(self, checked: bool):
        if self.is_checked != checked:
            self.is_checked = checked
            self.viewport().update()

    def paintSection(self, painter, rect, logicalIndex):
        painter.save()
        super().paintSection(painter, rect, logicalIndex)
        painter.restore()

        if logicalIndex == self.target_column:
            box_size = 14
            x = rect.x() + 4
            y = rect.y() + (rect.height() - box_size) // 2
            box_rect = QRect(x, y, box_size, box_size)

            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not self.isEnabled():
                painter.setOpacity(0.5)

            color_brand = get_theme_color("ACCENT_BRAND", "#D7A64B")
            color_hover = get_theme_color("ACCENT_ACTION_HOVER", "#5B7A9E")
            color_surface = get_theme_color("SURFACE_PRIMARY", "#FFFFFF")
            color_disabled = get_theme_color("SURFACE_DISABLED", "#30363D")

            if self.is_checked:
                painter.setBrush(color_brand)
                painter.setPen(color_hover)
                painter.drawRect(box_rect)
                if self.check_pixmap:
                    px = x + (box_size - self.check_pixmap.width()) // 2
                    py = y + (box_size - self.check_pixmap.height()) // 2
                    painter.drawPixmap(px, py, self.check_pixmap)
            else:
                painter.setBrush(color_surface if self.isEnabled() else color_disabled)
                painter.setPen(color_hover)
                painter.drawRect(box_rect)
            painter.restore()

    def mousePressEvent(self, event):
        if not self.isEnabled():
            return
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            idx = self.logicalIndexAt(pos)
            if idx == self.target_column:
                self.is_checked = not self.is_checked
                self.viewport().update()
                self.check_state_changed.emit(self.is_checked)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            idx = self.logicalIndexAt(pos)
            if idx == self.target_column:
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            idx = self.logicalIndexAt(pos)
            if idx == self.target_column:
                self.is_checked = not self.is_checked
                self.viewport().update()
                self.check_state_changed.emit(self.is_checked)
                event.accept()
                return
        super().mouseDoubleClickEvent(event)


class Page_Update(QWidget):
    data_updated = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("Page_Update")
        self.current_mode = "updates"
        self.setup_ui()
        get_language_manager().language_changed.connect(self.retranslate_ui)
        self.retranslate_ui(reload_data=False)

    def showEvent(self, event):
        super().showEvent(event)
        if not hasattr(self, "_first_show_done"):
            self._first_show_done = True
            self.load_data()
        self.apply_environment_security()

    def apply_environment_security(self):
        """
        Wendet die hierarchische Sperrmatrix auf Update-Aktionen an:
        1. Laufendes Update (is_update_running oder time_end is None in aktiven States) -> Gesperrt
        2. Warte-/Fehlerzustand (State 5 = Abgebrochen, State 11 = Validierung fehlerhaft) -> 'Update prüfen' aktiv, 'Update starten' gesperrt
        3. Umgebungs-Schutz (Fremdsystem oder fehlende Spieldateien) -> Gesperrt mit exaktem Sperrgrund
        4. Checkbox-Auswahl (Keine Mod in Tabelle ausgewählt) -> Gesperrt mit Hinweis
        5. Normalzustand -> 'Update starten' aktiv
        """
        is_running = getattr(self, "is_update_running", False)
        last_exec = get_script_last_execution("Starfield_Mod_Update.py")
        state_id = last_exec.get("State") if last_exec else None
        time_end = last_exec.get("Time_End") if last_exec else None

        # 1. Laufendes Update
        if is_running or (last_exec and not time_end and state_id in (1, 2, 3, 6, 7, 8, 9)):
            if hasattr(self, "btn_resolve_update_status") and self.btn_resolve_update_status:
                self.btn_resolve_update_status.setEnabled(False)
            if hasattr(self, "btn_start_update") and self.btn_start_update:
                self.btn_start_update.setEnabled(False)
                self.btn_start_update.setToolTip(tr(171))
            return

        # 2. Warteposition / Validierungsfehler
        if state_id in (5, 11):
            if hasattr(self, "btn_resolve_update_status") and self.btn_resolve_update_status:
                self.btn_resolve_update_status.setEnabled(True)
            if hasattr(self, "btn_start_update") and self.btn_start_update:
                self.btn_start_update.setEnabled(False)
                self.btn_start_update.setToolTip(tr(172))
            return

        # In allen regulären Zuständen ist 'Update prüfen' deaktiviert
        if hasattr(self, "btn_resolve_update_status") and self.btn_resolve_update_status:
            self.btn_resolve_update_status.setEnabled(False)

        # 3. Umgebungs-Schutz (Fremdsystem / Pfade)
        from Structure.Environment_Controller import get_game_environment_status
        env_ready, reason = get_game_environment_status()
        if not env_ready:
            if hasattr(self, "btn_start_update") and self.btn_start_update:
                self.btn_start_update.setEnabled(False)
                self.btn_start_update.setToolTip(reason if reason else tr(174))
            return

        # 4. Checkbox-Auswahl prüfen
        has_checked_mods = False
        if hasattr(self, "model") and self.model is not None:
            for r in range(self.model.rowCount()):
                it = self.model.item(r, 1)
                if it and it.checkState() == Qt.CheckState.Checked:
                    has_checked_mods = True
                    break

        if not has_checked_mods:
            if hasattr(self, "btn_start_update") and self.btn_start_update:
                self.btn_start_update.setEnabled(False)
                self.btn_start_update.setToolTip(tr(173))
            return

        # 5. Normalzustand / Bereit
        if hasattr(self, "btn_start_update") and self.btn_start_update:
            self.btn_start_update.setEnabled(True)
            self.btn_start_update.setToolTip("")

    def setup_ui(self):
        ui_file_path = os.path.join(APP_ROOT, "Structure", "GUI", "Page_Update.ui")

        loader = QUiLoader()
        ui_file = QFile(ui_file_path)
        if not ui_file.open(QFile.OpenModeFlag.ReadOnly):
            logging.error(tr_fmt(1658, path=ui_file_path))  # Konnte UI-Datei nicht öffnen
            return

        ui = loader.load(ui_file, self)
        ui_file.close()

        self.main_layout = QHBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.addWidget(ui)

        # Referenzen auf UI-Widgets
        self.table_view = ui.findChild(QTableView, "master_table")
        self.detail_frame = ui.findChild(QWidget, "detail_view")
        self.scroll_area_detail = ui.findChild(QScrollArea, "scroll_area_detail")
        vsb = self.scroll_area_detail.verticalScrollBar()
        vsb.rangeChanged.connect(self.update_scrollbar_visibility)
        self.update_scrollbar_visibility(vsb.minimum(), vsb.maximum())

        self.current_mod_id = ""
        self.current_mod_data = None

        # Überschriften referenzieren
        self.lbl_filter = ui.findChild(QLabel, "lbl_filter")
        self.lbl_details = ui.findChild(QLabel, "lbl_details")
        self.lbl_install_process = ui.findChild(QLabel, "lbl_install_process")

        # Labels referenzieren
        self.lbl_mode_filter_label = ui.findChild(QLabel, "lbl_mode_filter_label")
        self.lbl_name_label = ui.findChild(QLabel, "lbl_name_label")
        self.lbl_name_catalog_label = ui.findChild(QLabel, "lbl_name_catalog_label")
        self.lbl_id_catalog_label = ui.findChild(QLabel, "lbl_id_catalog_label")
        self.lbl_author_label = ui.findChild(QLabel, "lbl_author_label")
        self.lbl_id_nexus_label = ui.findChild(QLabel, "lbl_id_nexus_label")
        self.lbl_url_label = ui.findChild(QLabel, "lbl_url_label")
        self.lbl_date_inst_label = ui.findChild(QLabel, "lbl_date_inst_label")
        self.lbl_date_avail_label = ui.findChild(QLabel, "lbl_date_avail_label")
        self.lbl_ver_inst_label = ui.findChild(QLabel, "lbl_ver_inst_label")
        self.lbl_ver_avail_label = ui.findChild(QLabel, "lbl_ver_avail_label")
        self.lbl_note_label = ui.findChild(QLabel, "lbl_note_label")
        self.lbl_image_label = ui.findChild(QLabel, "lbl_image_label")
        self.lbl_update_label = ui.findChild(QLabel, "lbl_update_label")

        # Filter "Anzeige" initialisieren
        self.cmb_mode_filter = ui.findChild(QComboBox, "cmb_mode_filter")
        if self.cmb_mode_filter:
            self.cmb_mode_filter.addItem(tr(161), "updates")
            self.cmb_mode_filter.addItem(tr(162), "reinstall")
            self.cmb_mode_filter.addItem(tr(163), "restore")
            self.cmb_mode_filter.setCurrentIndex(0)
            self.cmb_mode_filter.currentIndexChanged.connect(self.on_mode_filter_changed)

        # Details-Felder referenzieren
        self.inp_name_online = ui.findChild(QLineEdit, "inp_name_online")
        self.inp_name_catalog = ui.findChild(QLineEdit, "inp_name_catalog")
        self.inp_id_catalog = ui.findChild(QLineEdit, "inp_id_catalog")
        self.inp_author = ui.findChild(QLineEdit, "inp_author")
        self.inp_id_nexus = ui.findChild(QLineEdit, "inp_id_nexus")
        if self.inp_id_nexus:
            self.inp_id_nexus.setValidator(QIntValidator(1, 999999999, self))
        self.inp_url = ui.findChild(QTextEdit, "inp_url")
        self.inp_note = ui.findChild(QTextEdit, "inp_note")
        self.inp_date_inst = ui.findChild(QLineEdit, "inp_date_inst")
        self.inp_ver_inst = ui.findChild(QLineEdit, "inp_ver_inst")
        self.inp_date_avail = ui.findChild(QLineEdit, "inp_date_avail")
        self.inp_ver_avail = ui.findChild(QLineEdit, "inp_ver_avail")
        self.lbl_preview_image = ui.findChild(QLabel, "lbl_preview_image")
        self.inp_last_update_date = ui.findChild(QLineEdit, "inp_last_update_date")
        self.lbl_last_update_reason = ui.findChild(QLabel, "lbl_last_update_reason")

        self.btn_open_url = ui.findChild(QPushButton, "btn_open_url")
        if self.btn_open_url:
            make_button_premium(self.btn_open_url, os.path.join(APP_ROOT, "Graphics", "Icon_Downstream.svg"), tr(164))
            self.btn_open_url.clicked.connect(self.open_mod_url)

        self.btn_save = ui.findChild(QPushButton, "btn_save_detail")
        if self.btn_save:
            make_button_premium(self.btn_save, os.path.join(APP_ROOT, "Graphics", "Icon_Save.svg"), tr(166))
            self.btn_save.clicked.connect(self.save_detail_data)

        self.btn_discard = ui.findChild(QPushButton, "btn_discard_detail")
        if self.btn_discard:
            make_button_premium(self.btn_discard, os.path.join(APP_ROOT, "Graphics", "Icon_Discard.svg"), tr(165))
            self.btn_discard.clicked.connect(self.discard_detail_data)

        self.btn_start_update = ui.findChild(QPushButton, "btn_start_update")
        if self.btn_start_update:
            make_button_premium(
                self.btn_start_update,
                os.path.join(APP_ROOT, "Graphics", "Icon_Update.svg"),
                tr(167),
                centered=False,
                variant="blue"
            )
            self.btn_start_update.clicked.connect(self.on_start_update_clicked)
            self.apply_environment_security()

        self.btn_resolve_update_status = ui.findChild(QPushButton, "btn_resolve_update_status")
        if self.btn_resolve_update_status:
            make_button_premium(
                self.btn_resolve_update_status,
                os.path.join(APP_ROOT, "Graphics", "Icon_Update.svg"),
                tr(168),
                centered=False,
                variant="red"
            )
            self.btn_resolve_update_status.clicked.connect(self.on_resolve_update_status_clicked)

        self.overlay_window = None
        self.is_update_running = False

        # Tabelle konfigurieren
        self.table_view.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.table_view.verticalHeader().setVisible(False)

        self.proxy_model = QSortFilterProxyModel()
        self.SORT_ROLE = Qt.ItemDataRole.UserRole + 1
        self.proxy_model.setSortRole(self.SORT_ROLE)

        # Custom Header mit Checkbox für Spalte 1 (Update)
        self.header = CheckboxHeaderView(target_column=1, orientation=Qt.Orientation.Horizontal, parent=self.table_view)
        self.table_view.setHorizontalHeader(self.header)
        self.header.setSortIndicatorShown(True)
        self.header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.header.check_state_changed.connect(self.toggle_all_updates)

        self.table_view.setModel(self.proxy_model)
        self.table_view.selectionModel().selectionChanged.connect(self.on_row_selected)

    def retranslate_ui(self, *_args, reload_data: bool = True):
        """Aktualisiert alle UI-Texte, Labels, Buttons und Tooltips bei Sprachwechsel."""
        # 1. Abschnittsüberschriften (Length = 35)
        if hasattr(self, 'lbl_filter') and self.lbl_filter:
            self.lbl_filter.setText(tr(144))
        if hasattr(self, 'lbl_details') and self.lbl_details:
            self.lbl_details.setText(tr(145))
        if hasattr(self, 'lbl_install_process') and self.lbl_install_process:
            self.lbl_install_process.setText(tr(146))

        # 2. Formular-Labels (Length = 13)
        if hasattr(self, 'lbl_mode_filter_label') and self.lbl_mode_filter_label:
            self.lbl_mode_filter_label.setText(tr(147))
        if hasattr(self, 'lbl_name_label') and self.lbl_name_label:
            self.lbl_name_label.setText(tr(148))
        if hasattr(self, 'lbl_name_catalog_label') and self.lbl_name_catalog_label:
            self.lbl_name_catalog_label.setText(tr(149))
        if hasattr(self, 'lbl_id_catalog_label') and self.lbl_id_catalog_label:
            self.lbl_id_catalog_label.setText(tr(150))
        if hasattr(self, 'lbl_author_label') and self.lbl_author_label:
            self.lbl_author_label.setText(tr(151))
        if hasattr(self, 'lbl_id_nexus_label') and self.lbl_id_nexus_label:
            self.lbl_id_nexus_label.setText(tr(152))
        if hasattr(self, 'lbl_url_label') and self.lbl_url_label:
            self.lbl_url_label.setText(tr(153))
        if hasattr(self, 'lbl_date_inst_label') and self.lbl_date_inst_label:
            self.lbl_date_inst_label.setText(tr(154))
        if hasattr(self, 'lbl_date_avail_label') and self.lbl_date_avail_label:
            self.lbl_date_avail_label.setText(tr(155))
        if hasattr(self, 'lbl_ver_inst_label') and self.lbl_ver_inst_label:
            self.lbl_ver_inst_label.setText(tr(156))
        if hasattr(self, 'lbl_ver_avail_label') and self.lbl_ver_avail_label:
            self.lbl_ver_avail_label.setText(tr(157))
        if hasattr(self, 'lbl_note_label') and self.lbl_note_label:
            self.lbl_note_label.setText(tr(158))
        if hasattr(self, 'lbl_image_label') and self.lbl_image_label:
            self.lbl_image_label.setText(tr(159))
        if hasattr(self, 'lbl_update_label') and self.lbl_update_label:
            self.lbl_update_label.setText(tr(160))

        # 3. Combobox Filter-Modus (Length = 25)
        if hasattr(self, 'cmb_mode_filter') and self.cmb_mode_filter and self.cmb_mode_filter.count() >= 3:
            cur_idx = self.cmb_mode_filter.currentIndex()
            self.cmb_mode_filter.blockSignals(True)
            self.cmb_mode_filter.setItemText(0, tr(161))
            self.cmb_mode_filter.setItemText(1, tr(162))
            self.cmb_mode_filter.setItemText(2, tr(163))
            self.cmb_mode_filter.setCurrentIndex(cur_idx)
            self.cmb_mode_filter.blockSignals(False)

        # 4. Buttons
        if hasattr(self, 'btn_open_url') and self.btn_open_url:
            self.btn_open_url.setText(tr(164))
        if hasattr(self, 'btn_discard') and self.btn_discard:
            self.btn_discard.setText(tr(165))
        if hasattr(self, 'btn_save') and self.btn_save:
            self.btn_save.setText(tr(166))
        if hasattr(self, 'btn_start_update') and self.btn_start_update:
            self.btn_start_update.setText(tr(167))
        if hasattr(self, 'btn_resolve_update_status') and self.btn_resolve_update_status:
            self.btn_resolve_update_status.setText(tr(168))

        # 5. Tabellen-Header & Tooltips
        self.update_header_labels()
        self.apply_environment_security()

        # 6. Fallback Vorschaubild wenn leer
        if hasattr(self, 'lbl_preview_image') and self.lbl_preview_image:
            if not self.lbl_preview_image.pixmap() or self.lbl_preview_image.pixmap().isNull():
                self.lbl_preview_image.setText(tr(170))

        # 7. Daten neu laden (aktualisiert Tabelle mit SQL-Join-Status & Update-Feedback in aktiver Sprache)
        if reload_data:
            self.load_data()

    def update_scrollbar_visibility(self, min_val, max_val):
        vsb = self.scroll_area_detail.verticalScrollBar()
        needed = min_val < max_val
        vsb.setProperty("needed", needed)
        vsb.style().unpolish(vsb)
        vsb.style().polish(vsb)

    def log(self, msg: str):
        """Callback für die Update-Pipeline (Logging erfolgt dezentral in Starfield_LOH_Mod_Update_Creations.log)."""
        pass

    def format_date_display(self, raw_date: str) -> str:
        """Formatiert ein beliebiges Eingabedatum (YYYY-MM-DD, YYYY-MM-DD HH:MM:SS oder DD.MM.YYYY) als DD.MM.YYYY."""
        return format_date_display(raw_date)

    def format_date_sort(self, raw_date: str) -> str:
        """Erzeugt einen ISO-Sortierschlüssel (YYYY-MM-DD) für ein Datum."""
        return format_date_sort(raw_date)

    def on_mode_filter_changed(self, index):
        """Wird aufgerufen, wenn der Benutzer im Filter 'Anzeige' einen anderen Modus wählt."""
        if self.cmb_mode_filter:
            from Structure.Paths import get_setting
            if get_setting("Auto_Save", 0) == 1 and getattr(self, "current_mod_id", None):
                self.save_detail_data()
            mode_map = {0: "updates", 1: "reinstall", 2: "restore"}
            self.current_mode = mode_map.get(self.cmb_mode_filter.currentIndex(), "updates")
            self.load_data()

    def update_header_labels(self):
        """Aktualisiert die Tabellenkopf-Texte und den Tooltip der Checkbox-Spalte."""
        if hasattr(self, 'model') and self.model:
            self.model.setHorizontalHeaderLabels([
                tr(175), "", tr(177), tr(178), tr(179),
                tr(180), tr(181), tr(182), tr(183), tr(184)
            ])
            if hasattr(self, 'header') and self.header:
                self.header.setToolTip(tr(176))

    def get_active_backup_path(self) -> str | None:
        """Findet das aktive Sicherungsverzeichnis für Starfield_Mod_Update."""
        if getattr(self, "current_backup_path", None) and os.path.isdir(self.current_backup_path):
            return self.current_backup_path
        from Structure.Paths import BACKUPS_DIR
        backup_root = os.path.join(BACKUPS_DIR, "Starfield_Mod_Update")
        if not os.path.exists(backup_root):
            # Fallback für Altbestände
            backup_root = os.path.join(BACKUPS_DIR, "LOH_Workspace", "Starfield_Mod_Update")
        if os.path.exists(backup_root):
            subdirs = [os.path.join(backup_root, d) for d in os.listdir(backup_root) if os.path.isdir(os.path.join(backup_root, d))]
            subdirs.sort(key=lambda p: os.path.getmtime(p), reverse=True)
            for d in subdirs:
                if os.path.exists(os.path.join(d, "ContentCatalog.txt")):
                    return d
        return None

    def on_resolve_update_status_clicked(self):
        """Wird aufgerufen, wenn der Benutzer auf 'Update prüfen' klickt."""
        backup_path = self.get_active_backup_path()
        if not backup_path:
            QMessageBox.warning(
                self,
                tr(187),
                tr(188)
            )
            return

        try:
            success = resolve_update_status(backup_path, log_callback=self.log, parent_widget=self)
        except Exception as e:
            logging.error(tr_fmt(1659, func="resolve_update_status", err=e), exc_info=True)  # Fehler bei resolve_update_status
            QMessageBox.critical(
                self,
                tr(189),
                tr_fmt(190, error=str(e))
            )

        self.load_data()
        self.data_updated.emit()

    def update_last_execution_display(self):
        """Aktualisiert die Anzeige des letzten Update-Status (Datum & Grund) aus LOH_Executions."""
        if not self.inp_last_update_date or not self.lbl_last_update_reason:
            return
        last_exec = get_script_last_execution("Starfield_Mod_Update.py")
        if not last_exec or not last_exec.get("Date"):
            self.inp_last_update_date.clear()
            self.lbl_last_update_reason.clear()
            self.apply_environment_security()
            return

        date_val = last_exec.get("Date") or ""
        reason = last_exec.get("State_name") or ""
        state_id = last_exec.get("State")
        time_end = last_exec.get("Time_End")

        self.inp_last_update_date.setText(self.format_date_display(date_val))

        # Farbliche Unterscheidung nach semantischen Status-Varianten:
        # Grün (status_success): State 4 ('Update erfolgreich'), State 10 ('Rollback erfolgreich'), State 13 ('Update / Rollback erfolgreich')
        # Rot (status_critical): State 5 ('Update manuell abgebrochen'), State 11 ('Validierung fehlerhaft')
        # Gelb/Amber (status_warning): Zwischenstände 1, 2, 3, 6, 7, 8, 9, 12 ('Validierung erfolgreich')
        if state_id in (4, 10, 13):
            set_status_label(self.lbl_last_update_reason, reason, "status_success")
        elif state_id in (5, 11):
            set_status_label(self.lbl_last_update_reason, reason, "status_critical")
        elif state_id in (1, 2, 3, 6, 7, 8, 9, 12):
            set_status_label(self.lbl_last_update_reason, reason, "status_warning")
        else:
            fail_reason = reason if reason else tr(169)
            variant = "status_success" if time_end else "status_critical"
            set_status_label(self.lbl_last_update_reason, fail_reason, variant)

        # Schaltflächenzustände hierarchisch anwenden
        self.apply_environment_security()

    def load_data(self):
        """Lädt alle Mods basierend auf dem gewählten Anzeigemodus ('updates', 'reinstall', 'restore')."""
        from Structure.Paths import get_setting
        if not getattr(self, '_loading_data', False) and get_setting("Auto_Save", 0) == 1 and getattr(self, "current_mod_id", None):
            self.save_detail_data()

        self._loading_data = True
        try:
            self.update_last_execution_display()
            prev_mod_id = getattr(self, "current_mod_id", None)
            self.model = QStandardItemModel()
            mode = getattr(self, "current_mode", "updates")
            mods_data = get_mods_for_update_view(mode)

            self.clear_detail_form()

            # Prüfen, ob ein aktiver oder unvollständiger Update-Lauf vorliegt
            active_updates = get_all_mods_updates()
            active_update_mod_ids = {u.get("Mod_ID") for u in active_updates} if active_updates else set()
            is_pending_update = bool(active_update_mod_ids)

            # Checkbox-Standard: bei 'updates' alle angehakt, bei 'reinstall'/'restore' alle ausgehakt
            is_default_checked = (mode == "updates")

            for row_data in mods_data:
                m_id = row_data["ID"]
                item_id = QStandardItem(str(m_id))
                item_id.setData(row_data, Qt.ItemDataRole.UserRole)

                # Checkbox für Update / Auswahl
                if is_pending_update:
                    is_row_checked = (m_id in active_update_mod_ids)
                else:
                    is_row_checked = is_default_checked

                row_check_state = Qt.CheckState.Checked if is_row_checked else Qt.CheckState.Unchecked
                row_sort_val = 1 if is_row_checked else 0

                item_check = QStandardItem()
                item_check.setCheckable(True)
                item_check.setCheckState(row_check_state)
                item_check.setData(row_sort_val, self.SORT_ROLE)

                if is_pending_update:
                    flags = item_check.flags() & ~Qt.ItemFlag.ItemIsEnabled & ~Qt.ItemFlag.ItemIsUserCheckable
                    item_check.setFlags(flags)

                name = row_data.get("Name_Online") or row_data.get("Name_ContentCatalog") or ""
                item_name = QStandardItem(name)
                item_name.setData(name, self.SORT_ROLE)

                # Installiert (Datum)
                raw_inst_date = row_data.get("Date_installed") or ""
                item_date_inst = QStandardItem(self.format_date_display(raw_inst_date))
                item_date_inst.setData(self.format_date_sort(raw_inst_date), self.SORT_ROLE)

                # Version (installiert)
                ver_inst = row_data.get("Version_installed") or ""
                item_ver_inst = QStandardItem(ver_inst)
                item_ver_inst.setData(ver_inst, self.SORT_ROLE)

                # Verfügbar (Datum)
                raw_avail_date = row_data.get("Date_available") or ""
                item_date_avail = QStandardItem(self.format_date_display(raw_avail_date))
                item_date_avail.setData(self.format_date_sort(raw_avail_date), self.SORT_ROLE)

                # Version (verfügbar)
                ver_avail = row_data.get("Version_available") or ""
                item_ver_avail = QStandardItem(ver_avail)
                item_ver_avail.setData(ver_avail, self.SORT_ROLE)

                # Update (Datum aus Mods_Updates)
                raw_update_date = row_data.get("Date_update") or ""
                item_date_update = QStandardItem(self.format_date_display(raw_update_date))
                item_date_update.setData(self.format_date_sort(raw_update_date), self.SORT_ROLE)

                # Version (Update aus Mods_Updates)
                ver_update = row_data.get("Version_update") or ""
                item_ver_update = QStandardItem(ver_update)
                item_ver_update.setData(ver_update, self.SORT_ROLE)

                # Status (aus Mods_Updates_States)
                status_update = row_data.get("State_update_name") or ""
                item_status_update = QStandardItem(status_update)
                item_status_update.setData(status_update, self.SORT_ROLE)

                self.model.appendRow([
                    item_id, item_check, item_name,
                    item_date_inst, item_ver_inst,
                    item_date_avail, item_ver_avail,
                    item_date_update, item_ver_update,
                    item_status_update
                ])

            # Header-Beschriftungen setzen (Spalte 1 ohne Text für Checkbox)
            self.update_header_labels()

            self.model.itemChanged.connect(self.on_item_changed)
            self.proxy_model.setSourceModel(self.model)

            # Spaltenbreiten einrichten
            self.table_view.hideColumn(0)  # ID verbergen
            self.table_view.setColumnWidth(1, 35)  # Update Checkbox linksbündig gefluchtet
            self.table_view.resizeColumnToContents(2)  # Name
            self.table_view.resizeColumnToContents(3)  # Installiert
            self.table_view.resizeColumnToContents(4)  # Version
            self.table_view.resizeColumnToContents(5)  # Verfügbar
            self.table_view.resizeColumnToContents(6)  # Version
            self.table_view.resizeColumnToContents(7)  # Update
            self.table_view.resizeColumnToContents(8)  # Version
            self.table_view.resizeColumnToContents(9)  # Status

            header = self.table_view.horizontalHeader()
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
            header.setSectionResizeMode(9, QHeaderView.ResizeMode.Stretch)

            if is_pending_update:
                self.header.setEnabled(False)
                all_checked = (len(active_update_mod_ids) == len(mods_data)) if mods_data else False
                self.header.set_checked(all_checked)
            else:
                self.header.setEnabled(True)
                self.header.set_checked(is_default_checked)

            self.table_view.sortByColumn(2, Qt.SortOrder.AscendingOrder)
            self.apply_environment_security()

            if prev_mod_id:
                if not self.select_mod_by_id(prev_mod_id):
                    if self.model.rowCount() > 0:
                        self.table_view.selectRow(0)
            elif self.model.rowCount() > 0:
                self.table_view.selectRow(0)
        finally:
            self._loading_data = False

    def toggle_all_updates(self, checked: bool):
        """Schaltet den Update-Status aller Zeilen um."""
        if not hasattr(self, 'model') or self.model is None or (hasattr(self, 'header') and self.header and not self.header.isEnabled()):
            return
        self._updating_all = True
        try:
            target_state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            sort_val = 1 if checked else 0
            for r in range(self.model.rowCount()):
                item = self.model.item(r, 1)
                if item:
                    item.setCheckState(target_state)
                    item.setData(sort_val, self.SORT_ROLE)
        finally:
            self._updating_all = False

        self.header.set_checked(checked)
        self.table_view.viewport().update()
        self.apply_environment_security()

    def on_item_changed(self, item):
        """Prüft, ob alle Checkboxen an/aus sind und passt die Header-Checkbox an."""
        if getattr(self, '_updating_all', False) or item.column() != 1:
            return
        all_checked = True
        for r in range(self.model.rowCount()):
            it = self.model.item(r, 1)
            if it and it.checkState() != Qt.CheckState.Checked:
                all_checked = False
                break
        self.header.set_checked(all_checked)
        self.apply_environment_security()

    def set_checkboxes_enabled(self, enabled: bool):
        """Aktiviert oder sperrt die Interaktion mit den Checkboxen (Tabelle und Header)."""
        if hasattr(self, "header") and self.header:
            self.header.setEnabled(enabled)
            self.header.viewport().update()
        if hasattr(self, "model") and self.model:
            for r in range(self.model.rowCount()):
                item_check = self.model.item(r, 1)
                if item_check:
                    flags = item_check.flags()
                    if enabled:
                        flags |= (Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                    else:
                        flags &= ~(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                    item_check.setFlags(flags)
        if hasattr(self, "table_view") and self.table_view:
            self.table_view.viewport().update()

    def on_row_selected(self, selected, deselected):
        from Structure.Paths import get_setting
        if not getattr(self, '_loading_data', False) and get_setting("Auto_Save", 0) == 1 and getattr(self, "current_mod_id", None):
            self.save_detail_data()

        indexes = self.table_view.selectionModel().selectedRows()
        if not indexes:
            self.clear_detail_form()
            return

        proxy_index = indexes[0]
        source_index = self.proxy_model.mapToSource(proxy_index)
        row = source_index.row()

        mod_data = self.model.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if not mod_data:
            return

        self.current_mod_data = mod_data
        self.load_mod_details_to_ui(mod_data)

    def load_mod_details_to_ui(self, mod_data):
        self.current_mod_id = str(mod_data.get("ID", ""))

        self.inp_name_online.setText(mod_data.get("Name_Online") or "")
        self.inp_name_catalog.setText(mod_data.get("Name_ContentCatalog") or "")
        self.inp_id_catalog.setText(mod_data.get("ID_ContentCatalog") or "")
        user_nexus = (mod_data.get("User_Nexus") or "").strip()
        platform_id = mod_data.get("Platform_ID")
        from Structure.Paths import get_setting
        replace_author_active = bool(get_setting("Replace_Author_With_Nexus_User", False))
        if replace_author_active and platform_id == 2 and user_nexus:
            self.inp_author.setText(user_nexus)
        else:
            self.inp_author.setText(mod_data.get("Author") or "")
        if hasattr(self, 'inp_id_nexus') and self.inp_id_nexus:
            id_nexus_val = mod_data.get("ID_Nexus")
            self.inp_id_nexus.setText(str(id_nexus_val) if id_nexus_val else "")
        self.inp_url.setPlainText(mod_data.get("URL") or "")
        self.inp_note.setPlainText(mod_data.get("Note") or "")

        self.inp_date_inst.setText(self.format_date_display(mod_data.get("Date_installed") or ""))
        self.inp_ver_inst.setText(mod_data.get("Version_installed") or "")

        self.inp_date_avail.setText(self.format_date_display(mod_data.get("Date_available") or ""))
        self.inp_ver_avail.setText(mod_data.get("Version_available") or "")

        # Vorschaubild laden
        if self.lbl_preview_image:
            img_data = get_mod_image(int(self.current_mod_id)) if self.current_mod_id else None
            scaled_pixmap = load_mod_preview_pixmap(img_data, 210, 118)
            if scaled_pixmap:
                self.lbl_preview_image.setPixmap(scaled_pixmap)
                self.lbl_preview_image.setText("")
            else:
                self.lbl_preview_image.setText(tr(170))
                self.lbl_preview_image.setPixmap(QPixmap())

    def clear_detail_form(self):
        self.current_mod_id = ""
        self.current_mod_data = None
        self.inp_name_online.clear()
        self.inp_name_catalog.clear()
        self.inp_id_catalog.clear()
        self.inp_author.clear()
        if hasattr(self, 'inp_id_nexus') and self.inp_id_nexus:
            self.inp_id_nexus.clear()
        self.inp_url.clear()
        self.inp_note.clear()
        self.inp_date_inst.clear()
        self.inp_ver_inst.clear()
        self.inp_date_avail.clear()
        self.inp_ver_avail.clear()
        if self.lbl_preview_image:
            self.lbl_preview_image.setText(tr(170))
            self.lbl_preview_image.setPixmap(QPixmap())

    def open_mod_url(self):
        url_text = self.inp_url.toPlainText().strip()
        if url_text:
            QDesktopServices.openUrl(QUrl(url_text))

    def save_detail_data(self):
        """Speichert geänderte Notiz und Nexus-Mod-ID der ausgewählten Mod in die Datenbank und aktualisiert das Model."""
        if not self.current_mod_id or not self.current_mod_data:
            return
        new_note = self.inp_note.toPlainText().strip() if self.inp_note else ""
        orig_note = (self.current_mod_data.get("Note") or "").strip()

        id_nexus_str = self.inp_id_nexus.text().strip() if hasattr(self, 'inp_id_nexus') and self.inp_id_nexus else ""
        new_id_nexus = int(id_nexus_str) if id_nexus_str.isdigit() and int(id_nexus_str) > 0 else None
        orig_id_nexus = self.current_mod_data.get("ID_Nexus")

        note_changed = (new_note != orig_note)
        id_nexus_changed = (new_id_nexus != orig_id_nexus)

        if not note_changed and not id_nexus_changed:
            return

        any_saved = False
        if note_changed:
            if update_mod_note(int(self.current_mod_id), new_note):
                self.current_mod_data["Note"] = new_note
                any_saved = True

        if id_nexus_changed:
            if update_mod_nexus_id(int(self.current_mod_id), new_id_nexus):
                self.current_mod_data["ID_Nexus"] = new_id_nexus
                any_saved = True

        if any_saved:
            if hasattr(self, 'model') and self.model:
                for r in range(self.model.rowCount()):
                    item_id = self.model.item(r, 0)
                    if item_id and item_id.text() == str(self.current_mod_id):
                        row_dict = item_id.data(Qt.ItemDataRole.UserRole)
                        if isinstance(row_dict, dict):
                            if note_changed:
                                row_dict["Note"] = new_note
                            if id_nexus_changed:
                                row_dict["ID_Nexus"] = new_id_nexus
                            item_id.setData(row_dict, Qt.ItemDataRole.UserRole)
                        break
            self.data_updated.emit()

    def discard_detail_data(self):
        """Verwirft Änderungen im Notiz- und ID-Nexus-Feld und lädt den Datenbank-Ausgangszustand."""
        if not self.current_mod_data:
            return
        if self.inp_note:
            self.inp_note.setPlainText(self.current_mod_data.get("Note") or "")
        if hasattr(self, 'inp_id_nexus') and self.inp_id_nexus:
            val = self.current_mod_data.get("ID_Nexus")
            self.inp_id_nexus.setText(str(val) if val else "")

    def get_selected_row_viewport_offset(self) -> int:
        """Gibt den relativen Zeilenabstand der ausgewählten Zeile zur oberen Kante des sichtbaren Viewports zurück."""
        indexes = self.table_view.selectionModel().selectedRows()
        if not indexes:
            return 0
        proxy_row = indexes[0].row()
        vscroll = self.table_view.verticalScrollBar().value()
        return max(0, proxy_row - vscroll)

    def select_mod_by_id(self, mod_id: int | str, offset_from_top: int = None) -> bool:
        """Wählt eine Mod anhand ihrer Mod-ID aus und passt optional die Scrollposition an."""
        if not mod_id or not hasattr(self, 'model') or not self.model:
            return False
        target_mod_id = str(mod_id)
        for r in range(self.model.rowCount()):
            item_id = self.model.item(r, 0)
            if item_id and item_id.text() == target_mod_id:
                source_index = self.model.index(r, 0)
                proxy_index = self.proxy_model.mapFromSource(source_index)
                if proxy_index.isValid():
                    proxy_row = proxy_index.row()
                    self.table_view.selectRow(proxy_row)
                    # Falls die Zeile bereits selektiert war (z. B. nach clear_detail_form), Details direkt laden
                    if self.current_mod_id != target_mod_id:
                        mod_data = item_id.data(Qt.ItemDataRole.UserRole)
                        if mod_data:
                            self.current_mod_data = mod_data
                            self.load_mod_details_to_ui(mod_data)
                    if offset_from_top is not None:
                        vscroll = max(0, proxy_row - offset_from_top)
                        self.table_view.verticalScrollBar().setValue(vscroll)
                    else:
                        from PySide6.QtWidgets import QAbstractItemView
                        self.table_view.scrollTo(proxy_index, QAbstractItemView.ScrollHint.EnsureVisible)
                    return True
        return False

    def on_start_update_clicked(self):
        """Sammelt alle angehakten Mods, führt die Backup-Vorbereitung aus und öffnet das Overlay."""
        if not hasattr(self, 'model') or self.model is None:
            return

        selected_mods = []
        for r in range(self.model.rowCount()):
            item_check = self.model.item(r, 1)
            if item_check and item_check.checkState() == Qt.CheckState.Checked:
                item_id = self.model.item(r, 0)
                mod_data = item_id.data(Qt.ItemDataRole.UserRole)
                if mod_data:
                    selected_mods.append(mod_data)

        if not selected_mods:
            QMessageBox.information(
                self,
                tr(185),
                tr(186)
            )
            return

        mode_text = self.cmb_mode_filter.currentText() if self.cmb_mode_filter else "Updates"
        mode_key = getattr(self, "current_mode", "updates")
        mode_info = (mode_text, mode_key)

        # Schritt 1: Prüfen des vorherigen Updates (Sicherheitsdialog falls unvollständig)
        proceed = step_check_previous_update(parent_widget=self, log_callback=self.log, mode_info=mode_info)
        if not proceed:
            return

        try:
            self.is_update_running = True
            if hasattr(self, "btn_start_update") and self.btn_start_update:
                self.btn_start_update.setEnabled(False)
            if hasattr(self, "btn_resolve_update_status") and self.btn_resolve_update_status:
                self.btn_resolve_update_status.setEnabled(False)

            # Schritt 2: Vorbereiten des Updates (LOH_Executions & Mods_Updates initialisieren)
            step_prepare_update(selected_mods, log_callback=self.log, mode_info=mode_info)

            # Schritt 3: Sicherung erstellen
            backup_path = step_create_backup(selected_mods, log_callback=self.log)
            self.current_backup_path = backup_path

            # Schritt 4: Deinstallation der Mods
            uninstall_ok = step_uninstall_mods(selected_mods, backup_path, log_callback=self.log)
            if not uninstall_ok:
                auto_rollback(backup_path, log_callback=self.log)
                self.is_update_running = False
                self.load_data()
                QMessageBox.critical(
                    self,
                    tr(191),
                    tr(192)
                )
                return

            # Nach Deinstallation: Tabelle sauber aus der Datenbank neu laden (inkl. gesperrter Checkboxen & Sprachstatus)
            self.load_data()

            # Schritt 5: Overlay & Scanner starten
            if self.overlay_window is not None:
                try:
                    self.overlay_window.close()
                except Exception:
                    pass

            self.overlay_window = Window_Mod_Update_Overlay(selected_mods)

            # Scanner instanziieren
            self.scanner = ModUpdateScanner(
                selected_mods=selected_mods,
                backup_dir=backup_path,
                overlay_window=self.overlay_window,
                parent_page=self
            )

            # Bei Schließen des Overlays: Scanner stoppen, Abschluss/Rollback prüfen und Daten neu laden
            self.overlay_window.closed.connect(self.on_overlay_closed)

            # Startpositionierung: Immer am oberen rechten Bildschirmrand mit dezentem Abstand (25px)
            from PySide6.QtWidgets import QApplication
            screen = (self.screen() if hasattr(self, "screen") and self.screen() else None) or QApplication.primaryScreen()
            if screen:
                geo = screen.geometry()
                margin_right = 25
                margin_top = 25
                x = geo.x() + geo.width() - self.overlay_window.width() - margin_right
                y = geo.y() + margin_top
                self.overlay_window.move(x, y)

            self.overlay_window.show()
            self.scanner.start_scanner()

        except Exception as e:
            self.is_update_running = False
            self.load_data()
            logging.error(tr_fmt(1660, err=e))  # Fehler beim Starten des Mod-Updates
            QMessageBox.critical(
                self,
                tr(193),
                tr_fmt(194, error=str(e))
            )

    def on_overlay_closed(self):
        """Wird aufgerufen wenn das Overlay geschlossen wird."""
        if hasattr(self, 'scanner') and self.scanner:
            self.scanner.stop_scanner()
        if hasattr(self, 'current_backup_path') and self.current_backup_path:
            try:
                from Structure.Starfield_Mod_Update import step_complete_or_rollback
                step_complete_or_rollback(self.current_backup_path, log_callback=self.log, parent_widget=self)
            except Exception as e:
                logging.error(tr_fmt(1659, func="step_complete_or_rollback", err=e))  # Fehler bei step_complete_or_rollback
        self.is_update_running = False
        self.load_data()
        self.data_updated.emit()

