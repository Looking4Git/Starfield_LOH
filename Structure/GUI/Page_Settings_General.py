import os
import sys
import ctypes
import json
import logging
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, 
    QLabel, QLineEdit, QPushButton, QFileDialog, QMessageBox, QFrame, QCheckBox, QComboBox
)

from PySide6.QtGui import QIcon
from PySide6.QtCore import Qt, QSize, Signal, QThread

from Structure.Paths import (
    get_setting, set_setting, STARFIELD_GAME_DATA_PATH, DATA_DIR, APP_ROOT,
    resolve_path, to_storable_path,
    GRAPHICS_DIR, DEFAULT_GAME_PATH, SETTINGS_FILE, SETTINGS_DEFAULT_FILE
)
from Structure.LOH_Change_Data_Path import change_data_path, validate_data_path
from Structure.LOH_Reset import reset_database
from Structure.GUI.UI_Theme import set_dark_title_bar, setup_starfield_theme, get_current_theme_mode
from Structure.GUI.UI_Utils import make_button_premium, set_status_label
from Structure.Controls.LOH_Control_TickSlider import LOH_Control_TickSlider
from Structure.Language_Manager import get_language_manager, tr, tr_fmt

_set_dark_title_bar = set_dark_title_bar

THEME_INDEX_MAP = {0: "light", 1: "mixed", 2: "dark"}
THEME_CODE_TO_INDEX = {"light": 0, "mixed": 1, "dark": 2}


class NexusKeyValidatorWorker(QThread):
    """
    Asynchroner Hintergrund-Worker zur Validierung des Nexus API-Keys mit bis zu 3 Versuchen bei Timeouts.
    Blockiert niemals den Qt-Haupt-Thread oder den Programmstart.
    """
    status_signal = Signal(str, str)   # (Text, Variant)
    finished_result = Signal(dict)     # Ergebnis-Dictionary

    def __init__(self, api_key: str, parent=None):
        super().__init__(parent)
        self.api_key = api_key
        self.max_attempts = 3
        self.timeout_sec = 8

    def run(self):
        clean_key = (self.api_key or "").strip()
        if not clean_key:
            return

        from Structure.Nexus_Fetch_API import validate_nexus_api_key

        last_error_msg = ""
        for attempt in range(1, self.max_attempts + 1):
            if self.isInterruptionRequested():
                return

            if attempt > 1:
                self.status_signal.emit(
                    tr_fmt(321, attempt=attempt, total=self.max_attempts),
                    "status_neutral"
                )
                # Kurze Pause (500 ms) vor dem Neuversuch, unterbrechbar
                for _ in range(5):
                    if self.isInterruptionRequested():
                        return
                    self.msleep(100)

            try:
                res = validate_nexus_api_key(clean_key, timeout=self.timeout_sec)
            except Exception as e:
                res = {"valid": False, "message": f"Verbindungsfehler: {e}"}

            if self.isInterruptionRequested():
                return

            if res.get("valid"):
                user_name = res.get("user_name", tr(1641))  # Fallback Unbekannt
                daily_rem = res.get("daily_remaining", 0)
                daily_lim = res.get("daily_limit", 0)
                self.status_signal.emit(
                    tr_fmt(322, user=user_name, remaining=daily_rem, limit=daily_lim),  # Erfolgsmeldung API-Key gültig
                    "status_success"
                )
                self.finished_result.emit(res)
                return

            msg = res.get("message", tr(1642))  # Fallback API-Key ungültig
            last_error_msg = msg

            # Sofortiger Abbruch ohne Retries bei Authentifizierungs- oder Kontingentfehlern
            if res.get("fatal") or any(term in msg.lower() for term in ["401", "403", "429"]):
                self.status_signal.emit(
                    f"⚠ {msg}.",
                    "status_critical"
                )
                self.finished_result.emit(res)
                return

        # Nach Ablauf aller Versuche
        if not self.isInterruptionRequested():
            self.status_signal.emit(
                tr_fmt(323, attempts=self.max_attempts, error=last_error_msg),
                "status_warning"
            )
            self.finished_result.emit({"valid": False, "message": last_error_msg})


class Page_Settings_General(QWidget):
    """
    Unterseite für Allgemeine Einstellungen (u. a. Dateipfade und Programm-Reset).
    """
    data_updated = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Page_Settings_General")
        self._validator_thread: NexusKeyValidatorWorker | None = None
        self.setup_ui()
        get_language_manager().language_changed.connect(self.on_language_manager_changed)

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 10, 10)
        layout.setSpacing(0)

        # -------------------------------------------------------------
        # 1. Abschnitt: Dateipfade
        # -------------------------------------------------------------
        lbl_col_width = 185

        self.lbl_section_paths = QLabel(tr(277))
        self.lbl_section_paths.setObjectName("lbl_details")
        layout.addWidget(self.lbl_section_paths)
        layout.addSpacing(6)

        form_layout = QFormLayout()
        form_layout.setContentsMargins(0, 0, 0, 0)
        form_layout.setSpacing(8)
        form_layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)

        self.lbl_path = QLabel(tr(282))
        self.lbl_path.setFixedWidth(lbl_col_width)

        path_row_layout = QHBoxLayout()
        path_row_layout.setSpacing(8)

        self.inp_starfield_data = QLineEdit()
        current_path = get_setting("starfield_data", STARFIELD_GAME_DATA_PATH) or DEFAULT_GAME_PATH
        self.inp_starfield_data.setText(current_path)
        self.inp_starfield_data.setFixedHeight(32)
        self.inp_starfield_data.editingFinished.connect(self.on_path_edited)
        self.inp_starfield_data.textChanged.connect(self.on_text_changed)
        path_row_layout.addWidget(self.inp_starfield_data, 1)

        # Kompakter Icon-Only Button für den Dateidialog
        self.btn_browse = QPushButton()
        self.btn_browse.setObjectName("btn_browse")
        self.btn_browse.setFixedSize(36, 32)
        self.btn_browse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_browse.setIcon(QIcon(os.path.join(GRAPHICS_DIR, "Icon_Folder.svg")))
        self.btn_browse.setIconSize(QSize(20, 20))
        self.btn_browse.setToolTip(tr(298))
        self.btn_browse.clicked.connect(self.browse_directory)
        path_row_layout.addWidget(self.btn_browse)

        self.btn_reauthorize_system = QPushButton()
        self.btn_reauthorize_system.setObjectName("btn_reauthorize_system")
        self.btn_reauthorize_system.setFixedSize(36, 32)
        self.btn_reauthorize_system.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reauthorize_system.setIcon(QIcon(os.path.join(GRAPHICS_DIR, "Icon_Update.svg")))
        self.btn_reauthorize_system.setIconSize(QSize(22, 22))
        self.btn_reauthorize_system.setToolTip(tr(299))
        self.btn_reauthorize_system.clicked.connect(self.on_reauthorize_system)
        path_row_layout.addWidget(self.btn_reauthorize_system)

        form_layout.addRow(self.lbl_path, path_row_layout)

        # Statusanzeige (unter dem Eingabefeld ausgerichtet)
        self.lbl_status = QLabel()
        form_layout.addRow("", self.lbl_status)

        # Zeile 2: Datenverzeichnis
        self.lbl_data_path = QLabel(tr(283))
        self.lbl_data_path.setFixedWidth(lbl_col_width)

        data_row_layout = QHBoxLayout()
        data_row_layout.setSpacing(8)

        self.inp_data_path = QLineEdit()
        current_data = get_setting("LOH_data", get_setting("data_path", "Data"))
        self.inp_data_path.setText(current_data)
        self.inp_data_path.setFixedHeight(32)
        self.inp_data_path.editingFinished.connect(self.on_data_path_edited)
        self.inp_data_path.textChanged.connect(self.on_data_path_text_changed)
        data_row_layout.addWidget(self.inp_data_path, 1)

        self.btn_browse_data = QPushButton()
        self.btn_browse_data.setObjectName("btn_browse_data")
        self.btn_browse_data.setFixedSize(36, 32)
        self.btn_browse_data.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_browse_data.setIcon(QIcon(os.path.join(GRAPHICS_DIR, "Icon_Folder.svg")))
        self.btn_browse_data.setIconSize(QSize(20, 20))
        self.btn_browse_data.setToolTip(tr(300))
        self.btn_browse_data.clicked.connect(self.browse_data_directory)
        data_row_layout.addWidget(self.btn_browse_data)

        self.btn_reset_data_path = QPushButton()
        self.btn_reset_data_path.setObjectName("btn_reset_data_path")
        self.btn_reset_data_path.setFixedSize(36, 32)
        self.btn_reset_data_path.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset_data_path.setIcon(QIcon(os.path.join(GRAPHICS_DIR, "Icon_Update.svg")))
        self.btn_reset_data_path.setIconSize(QSize(22, 22))
        self.btn_reset_data_path.setToolTip(tr(301))
        self.btn_reset_data_path.clicked.connect(self.reset_default_data_path)
        data_row_layout.addWidget(self.btn_reset_data_path)

        form_layout.addRow(self.lbl_data_path, data_row_layout)

        self.lbl_data_status = QLabel()
        form_layout.addRow("", self.lbl_data_status)

        layout.addLayout(form_layout)
        self.update_status_display(current_path)
        self.update_data_status_display(current_data)

        # -------------------------------------------------------------
        # 2. Abschnitt: Nexus Mods
        # -------------------------------------------------------------
        layout.addSpacing(12)

        sep_nexus = QFrame()
        sep_nexus.setObjectName("detail_separator")
        sep_nexus.setFrameShape(QFrame.Shape.HLine)
        sep_nexus.setFrameShadow(QFrame.Shadow.Plain)
        sep_nexus.setFixedHeight(4)
        layout.addWidget(sep_nexus)
        layout.addSpacing(8)

        self.lbl_section_nexus = QLabel(tr(278))
        self.lbl_section_nexus.setObjectName("lbl_details")
        layout.addWidget(self.lbl_section_nexus)
        layout.addSpacing(8)

        form_nexus_layout = QFormLayout()
        form_nexus_layout.setContentsMargins(0, 0, 0, 0)
        form_nexus_layout.setSpacing(8)
        form_nexus_layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)

        self.lbl_api_key = QLabel(tr(284))
        self.lbl_api_key.setFixedWidth(lbl_col_width)

        api_row_layout = QHBoxLayout()
        api_row_layout.setSpacing(8)

        self.inp_nexus_api_key = QLineEdit()
        self.inp_nexus_api_key.setObjectName("inp_nexus_api_key")
        self.inp_nexus_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        current_api_key = get_setting("api_key", "") or ""
        self.inp_nexus_api_key.setText(current_api_key)
        self.inp_nexus_api_key.setFixedHeight(32)
        self.inp_nexus_api_key.editingFinished.connect(self.on_nexus_api_key_edited)
        self.inp_nexus_api_key.textChanged.connect(self.on_nexus_api_key_text_changed)
        api_row_layout.addWidget(self.inp_nexus_api_key, 1)

        self.btn_toggle_api_key = QPushButton()
        self.btn_toggle_api_key.setObjectName("btn_toggle_api_key")
        self.btn_toggle_api_key.setFixedSize(36, 32)
        self.btn_toggle_api_key.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle_api_key.setIcon(QIcon(os.path.join(GRAPHICS_DIR, "Icon_Eye.svg")))
        self.btn_toggle_api_key.setIconSize(QSize(22, 22))
        self.btn_toggle_api_key.setToolTip(tr(302))
        self.btn_toggle_api_key.clicked.connect(self.toggle_api_key_visibility)
        api_row_layout.addWidget(self.btn_toggle_api_key)

        form_nexus_layout.addRow(self.lbl_api_key, api_row_layout)

        self.lbl_nexus_status = QLabel()
        self.lbl_nexus_status.setObjectName("lbl_nexus_status")
        form_nexus_layout.addRow("", self.lbl_nexus_status)

        layout.addLayout(form_nexus_layout)
        self.update_nexus_status_display(current_api_key)

        # -------------------------------------------------------------
        # 3. Abschnitt: Allgemein
        # -------------------------------------------------------------
        layout.addSpacing(12)

        sep_general = QFrame()
        sep_general.setObjectName("detail_separator")
        sep_general.setFrameShape(QFrame.Shape.HLine)
        sep_general.setFrameShadow(QFrame.Shadow.Plain)
        sep_general.setFixedHeight(4)
        layout.addWidget(sep_general)
        layout.addSpacing(8)

        self.lbl_general_section = QLabel(tr(279))
        self.lbl_general_section.setObjectName("lbl_details")
        layout.addWidget(self.lbl_general_section)
        layout.addSpacing(6)

        # Sprache (Oberste Zeile im Abschnitt Allgemein)
        lang_row = QHBoxLayout()
        lang_row.setSpacing(8)
        self.lbl_language = QLabel(tr(1))
        self.lbl_language.setObjectName("lbl_language")
        self.lbl_language.setFixedWidth(lbl_col_width)
        lang_row.addWidget(self.lbl_language)

        self.cb_language = QComboBox()
        self.cb_language.setObjectName("cb_language")
        self.cb_language.setFixedWidth(242)
        self._populate_language_combo()
        self.cb_language.currentIndexChanged.connect(self.on_language_changed)
        lang_row.addWidget(self.cb_language)

        self.lbl_language_status = QLabel()
        self.lbl_language_status.setObjectName("lbl_language_status")
        self.lbl_language_status.setWordWrap(True)
        lang_row.addSpacing(12)
        lang_row.addWidget(self.lbl_language_status, 1, alignment=Qt.AlignmentFlag.AlignVCenter)

        layout.addLayout(lang_row)
        self.update_language_status_display()
        layout.addSpacing(10)

        self.chk_auto_save = QCheckBox(tr(290))
        self.chk_auto_save.setObjectName("chk_auto_save")
        auto_save_val = get_setting("Auto_Save", 0)
        self.chk_auto_save.setChecked(auto_save_val == 1)
        self.chk_auto_save.stateChanged.connect(self.on_auto_save_changed)
        layout.addWidget(self.chk_auto_save)
        layout.addSpacing(6)

        self.chk_link_selection = QCheckBox(tr(291))
        self.chk_link_selection.setObjectName("chk_link_selection")
        link_selection_val = get_setting("Link_Mod_Selection", 1)
        self.chk_link_selection.setChecked(link_selection_val in (1, True, "1"))
        self.chk_link_selection.stateChanged.connect(self.on_link_selection_changed)
        layout.addWidget(self.chk_link_selection)
        layout.addSpacing(6)

        self.chk_backup_strategy = QCheckBox(tr(292))
        self.chk_backup_strategy.setObjectName("chk_backup_strategy")
        backup_strat_val = get_setting("Starfield_Mod_Update_Backup_Strategy", False)
        self.chk_backup_strategy.setChecked(bool(backup_strat_val))
        self.chk_backup_strategy.stateChanged.connect(self.on_backup_strategy_changed)
        layout.addWidget(self.chk_backup_strategy)

        # -------------------------------------------------------------
        # 4. Abschnitt: Anzeige
        # -------------------------------------------------------------
        layout.addSpacing(12)

        sep_display = QFrame()
        sep_display.setObjectName("detail_separator")
        sep_display.setFrameShape(QFrame.Shape.HLine)
        sep_display.setFrameShadow(QFrame.Shadow.Plain)
        sep_display.setFixedHeight(4)
        layout.addWidget(sep_display)
        layout.addSpacing(8)

        self.lbl_display_section = QLabel(tr(280))
        self.lbl_display_section.setObjectName("lbl_details")
        layout.addWidget(self.lbl_display_section)
        layout.addSpacing(6)

        # Farbschema / Theme-Modus
        theme_row = QHBoxLayout()
        theme_row.setSpacing(8)
        self.lbl_theme = QLabel(tr(285))
        self.lbl_theme.setObjectName("lbl_theme")
        self.lbl_theme.setFixedWidth(lbl_col_width)
        theme_row.addWidget(self.lbl_theme)

        self.combo_theme_mode = QComboBox()
        self.combo_theme_mode.setObjectName("combo_theme_mode")
        self.combo_theme_mode.addItem(tr(287), "light")
        self.combo_theme_mode.addItem(tr(288), "mixed")
        self.combo_theme_mode.addItem(tr(289), "dark")
        self.combo_theme_mode.setFixedWidth(242)

        current_theme = get_current_theme_mode()
        self.combo_theme_mode.setCurrentIndex(THEME_CODE_TO_INDEX.get(current_theme, 1))
        self.combo_theme_mode.currentIndexChanged.connect(self.on_theme_mode_changed)
        theme_row.addWidget(self.combo_theme_mode)
        theme_row.addStretch()

        layout.addLayout(theme_row)
        layout.addSpacing(10)

        # Skalierung / UI Scale (LOH_Control_TickSlider)
        scale_row = QHBoxLayout()
        scale_row.setSpacing(8)
        self.lbl_scale = QLabel(tr(286))
        self.lbl_scale.setObjectName("lbl_scale")
        self.lbl_scale.setFixedWidth(lbl_col_width)
        scale_row.addWidget(self.lbl_scale, alignment=Qt.AlignmentFlag.AlignTop)

        current_scale = int(get_setting("ui_scale", 100))
        self.session_active_scale = current_scale
        self.scale_slider = LOH_Control_TickSlider(active_scale=current_scale)
        self.scale_slider.setObjectName("scale_slider")
        self.scale_slider.setFixedWidth(680)
        self.scale_slider.set_scale(current_scale)
        self.scale_slider.scale_changed.connect(self.on_scale_changed)
        scale_row.addWidget(self.scale_slider, alignment=Qt.AlignmentFlag.AlignTop)

        self.lbl_scale_restart_hint = QLabel(tr(304))
        self.lbl_scale_restart_hint.setObjectName("lbl_scale_restart_hint")
        set_status_label(self.lbl_scale_restart_hint, tr(304), "status_warning")
        self.lbl_scale_restart_hint.setVisible(False)
        scale_row.addSpacing(16)
        scale_row.addWidget(self.lbl_scale_restart_hint, alignment=Qt.AlignmentFlag.AlignTop)
        scale_row.addStretch()

        layout.addLayout(scale_row)
        layout.addSpacing(10)

        self.chk_dynamic_dock_expand = QCheckBox(tr(293))
        self.chk_dynamic_dock_expand.setObjectName("chk_dynamic_dock_expand")
        dynamic_dock_val = get_setting("Dynamic_Dock_Expand", False)
        self.chk_dynamic_dock_expand.setChecked(bool(dynamic_dock_val))
        self.chk_dynamic_dock_expand.stateChanged.connect(self.on_dynamic_dock_expand_changed)
        layout.addWidget(self.chk_dynamic_dock_expand)
        layout.addSpacing(6)

        self.chk_replace_author_nexus = QCheckBox(tr(294))
        self.chk_replace_author_nexus.setObjectName("chk_replace_author_nexus")
        replace_author_val = get_setting("Replace_Author_With_Nexus_User", False)
        self.chk_replace_author_nexus.setChecked(bool(replace_author_val))
        self.chk_replace_author_nexus.stateChanged.connect(self.on_replace_author_nexus_changed)
        layout.addWidget(self.chk_replace_author_nexus)
        layout.addSpacing(6)

        self.chk_prefer_content_bar = QCheckBox(tr(295))
        self.chk_prefer_content_bar.setObjectName("chk_prefer_content_bar")
        prefer_content_bar_val = get_setting("Prefer_Content_BarChart", False)
        self.chk_prefer_content_bar.setChecked(bool(prefer_content_bar_val))
        self.chk_prefer_content_bar.stateChanged.connect(self.on_prefer_content_bar_changed)
        layout.addWidget(self.chk_prefer_content_bar)
        layout.addSpacing(6)

        self.chk_prefer_classification_tiles = QCheckBox(tr(296))
        self.chk_prefer_classification_tiles.setObjectName("chk_prefer_classification_tiles")
        prefer_class_val = get_setting("Prefer_Classification_Tiles", False)
        self.chk_prefer_classification_tiles.setChecked(bool(prefer_class_val))
        self.chk_prefer_classification_tiles.stateChanged.connect(self.on_prefer_classification_tiles_changed)
        layout.addWidget(self.chk_prefer_classification_tiles)
        layout.addSpacing(6)

        self.chk_prefer_tiles = QCheckBox(tr(297))
        self.chk_prefer_tiles.setObjectName("chk_prefer_tiles")
        prefer_val = get_setting("Prefer_Conflict_Tiles", False)
        self.chk_prefer_tiles.setChecked(bool(prefer_val))
        self.chk_prefer_tiles.stateChanged.connect(self.on_prefer_tiles_changed)
        layout.addWidget(self.chk_prefer_tiles)

        # -------------------------------------------------------------
        # 5. Abschnitt: Zurücksetzen
        # -------------------------------------------------------------
        layout.addSpacing(12)

        sep = QFrame()
        sep.setObjectName("detail_separator")
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFrameShadow(QFrame.Shadow.Plain)
        sep.setFixedHeight(4)
        layout.addWidget(sep)
        layout.addSpacing(8)

        self.lbl_reset_section = QLabel(tr(281))
        self.lbl_reset_section.setObjectName("lbl_details")
        layout.addWidget(self.lbl_reset_section)
        layout.addSpacing(4)

        self.lbl_reset_desc = QLabel(tr(305))
        self.lbl_reset_desc.setObjectName("lbl_reset_desc")
        self.lbl_reset_desc.setProperty("variant", "description")
        self.lbl_reset_desc.setWordWrap(True)
        layout.addWidget(self.lbl_reset_desc)
        layout.addSpacing(10)

        # Standardisierter Aktionsbutton: 32px Höhe, 242px Breite, linksbündig mit Discard-Icon
        reset_btn_row = QHBoxLayout()
        reset_btn_row.setContentsMargins(0, 0, 0, 0)
        self.btn_reset = QPushButton()
        self.btn_reset.setObjectName("btn_danger")
        self.btn_reset.setFixedWidth(242)
        self.btn_reset.setFixedHeight(32)
        make_button_premium(
            self.btn_reset,
            os.path.join(GRAPHICS_DIR, "Icon_DBreset.svg"),
            tr(306),
            variant="red",
            icon_size=18,
            spacing=10,
            padding_left=8
        )
        self.btn_reset.clicked.connect(self.on_reset_clicked)
        reset_btn_row.addWidget(self.btn_reset)
        reset_btn_row.addStretch()
        layout.addLayout(reset_btn_row)


        # Vertikaler Spacer nach unten
        layout.addStretch()

    def _populate_language_combo(self):
        """Befüllt das Sprach-Dropdown mit den verfügbaren Sprachen aus der DB."""
        self.cb_language.blockSignals(True)
        self.cb_language.clear()
        mgr = get_language_manager()
        languages = mgr.get_available_languages()
        active_code = mgr.active_code
        for lang in languages:
            # Zeigt die Spalte "Language" an (z. B. "Deutsch", "English")
            self.cb_language.addItem(lang["name"], lang["code"])
        idx = self.cb_language.findData(active_code)
        if idx >= 0:
            self.cb_language.setCurrentIndex(idx)
        self.cb_language.blockSignals(False)

    def on_language_changed(self, index: int):
        """Reagiert auf Benutzerauswahl im Sprach-Dropdown."""
        new_code = self.cb_language.currentData()
        if new_code:
            mgr = get_language_manager()
            mgr.set_active_language(new_code)
            self.retranslate_ui()
            self.data_updated.emit()

    def on_language_manager_changed(self, lang_code: str):
        """Reagiert auf externe Sprachwechsel-Signale."""
        idx = self.cb_language.findData(lang_code)
        if idx >= 0 and self.cb_language.currentIndex() != idx:
            self.cb_language.blockSignals(True)
            self.cb_language.setCurrentIndex(idx)
            self.cb_language.blockSignals(False)
        self.retranslate_ui()

    def retranslate_ui(self):
        """Aktualisiert alle übersetzbaren Texte auf Page_Settings_General."""
        # Abschnitts-Labels
        self.lbl_section_paths.setText(tr(277))
        self.lbl_section_nexus.setText(tr(278))
        self.lbl_general_section.setText(tr(279))
        self.lbl_display_section.setText(tr(280))
        self.lbl_reset_section.setText(tr(281))

        # Formular-Labels
        self.lbl_path.setText(tr(282))
        self.lbl_data_path.setText(tr(283))
        self.lbl_api_key.setText(tr(284))
        self.lbl_language.setText(tr(1))
        self.lbl_theme.setText(tr(285))
        self.lbl_scale.setText(tr(286))

        # Farbschema-Dropdown
        self.combo_theme_mode.blockSignals(True)
        self.combo_theme_mode.setItemText(0, tr(287))
        self.combo_theme_mode.setItemText(1, tr(288))
        self.combo_theme_mode.setItemText(2, tr(289))
        self.combo_theme_mode.blockSignals(False)

        # Restart-Hinweis
        self.lbl_scale_restart_hint.setText(tr(304))

        # Checkboxen
        self.chk_auto_save.setText(tr(290))
        self.chk_link_selection.setText(tr(291))
        self.chk_backup_strategy.setText(tr(292))
        self.chk_dynamic_dock_expand.setText(tr(293))
        self.chk_replace_author_nexus.setText(tr(294))
        self.chk_prefer_content_bar.setText(tr(295))
        self.chk_prefer_classification_tiles.setText(tr(296))
        self.chk_prefer_tiles.setText(tr(297))

        # Tooltips
        self.btn_browse.setToolTip(tr(298))
        self.btn_reauthorize_system.setToolTip(tr(299))
        self.btn_browse_data.setToolTip(tr(300))
        self.btn_reset_data_path.setToolTip(tr(301))
        if self.inp_nexus_api_key.echoMode() == QLineEdit.EchoMode.Password:
            self.btn_toggle_api_key.setToolTip(tr(302))
        else:
            self.btn_toggle_api_key.setToolTip(tr(303))

        # Reset-Bereich
        self.lbl_reset_desc.setText(tr(305))
        make_button_premium(
            self.btn_reset,
            os.path.join(GRAPHICS_DIR, "Icon_DBreset.svg"),
            tr(306),
            variant="red",
            icon_size=18,
            spacing=10,
            padding_left=8
        )

        # Statusanzeigen aktualisieren
        self.update_status_display(self.inp_starfield_data.text())
        self.update_data_status_display(self.inp_data_path.text())
        self.update_nexus_status_display(self.inp_nexus_api_key.text())
        self.update_language_status_display()

    def on_auto_save_changed(self, state):
        """Speichert die Präferenz für automatisches Speichern in den Settings."""
        val = 1 if (state == Qt.CheckState.Checked.value or state == 2) else 0
        set_setting("settings", "Auto_Save", val)
        self.data_updated.emit()

    def on_link_selection_changed(self, state):
        """Speichert die Präferenz für gekoppelte Mod-Markierung in den Settings."""
        val = 1 if (state == Qt.CheckState.Checked.value or state == 2) else 0
        set_setting("settings", "Link_Mod_Selection", val)
        self.data_updated.emit()

    def on_backup_strategy_changed(self, state):
        """Speichert die Präferenz für Mod-Update-Sicherungen in den Settings."""
        val = (state == Qt.CheckState.Checked.value or state == 2)
        set_setting("settings", "Starfield_Mod_Update_Backup_Strategy", val)
        self.data_updated.emit()

    def on_replace_author_nexus_changed(self, state):
        """Speichert die Präferenz für das Ersetzen des Autors durch den Nexus-Benutzer in den Settings."""
        val = (state == Qt.CheckState.Checked.value or state == 2)
        set_setting("settings", "Replace_Author_With_Nexus_User", val)
        self.data_updated.emit()

    def on_prefer_content_bar_changed(self, state):
        """Speichert die Präferenz für Balkendiagramme im Inhalte-Abschnitt in den Settings."""
        val = (state == Qt.CheckState.Checked.value or state == 2)
        set_setting("settings", "Prefer_Content_BarChart", val)
        self.data_updated.emit()

    def on_prefer_classification_tiles_changed(self, state):
        """Speichert die Kachel-Präferenz für die Klassifikation in den Settings."""
        val = (state == Qt.CheckState.Checked.value or state == 2)
        set_setting("settings", "Prefer_Classification_Tiles", val)
        self.data_updated.emit()

    def on_prefer_tiles_changed(self, state):
        """Speichert die Kachel-Präferenz in den Settings."""
        val = (state == Qt.CheckState.Checked.value or state == 2)
        set_setting("settings", "Prefer_Conflict_Tiles", val)
        self.data_updated.emit()

    def on_dynamic_dock_expand_changed(self, state):
        """Speichert die dynamische Dockbereich-Erweiterung in den Settings."""
        val = (state == Qt.CheckState.Checked.value or state == 2)
        set_setting("settings", "Dynamic_Dock_Expand", val)
        self.data_updated.emit()

    def on_theme_mode_changed(self, index: int):
        """Reagiert auf die Umschaltung des Farbschemas und aktiviert das Theme sofort."""
        mode = THEME_INDEX_MAP.get(index, "mixed")
        if mode:
            set_setting("settings", "theme_mode", mode)
            setup_starfield_theme(theme_mode=mode)
            self.data_updated.emit()

    def on_scale_changed(self, new_scale: int):
        """Speichert die gewünschte Oberflächen-Skalierung in den Settings."""
        set_setting("settings", "ui_scale", new_scale)
        if hasattr(self, "lbl_scale_restart_hint") and self.lbl_scale_restart_hint:
            self.lbl_scale_restart_hint.setVisible(new_scale != getattr(self, "session_active_scale", 100))
        self.data_updated.emit()


    def on_nexus_api_key_edited(self):
        """Speichert den Nexus API-Key bei Abschluss der Texteingabe und prüft den Status."""
        val = self.inp_nexus_api_key.text().strip()
        set_setting("nexus", "api_key", val)
        import Structure.Paths as P
        P.DPAPI_HARDWARE_MISMATCH = False
        self.update_nexus_status_display(val)
        self.data_updated.emit()

    def on_nexus_api_key_text_changed(self, text: str):
        """Reagiert auf Textänderungen (z. B. sofortige Statusanpassung bei Leeren)."""
        val = text.strip()
        if not val:
            set_setting("nexus", "api_key", "")
            self.update_nexus_status_display("")
            self.data_updated.emit()

    def update_nexus_status_display(self, api_key: str):
        """Aktualisiert die Statusanzeige für den Nexus API-Key asynchron mit offiziellen Starfield-Farben."""
        self._stop_validator_thread()

        from Structure.Paths import is_dpapi_hardware_mismatch
        if is_dpapi_hardware_mismatch():
            set_status_label(
                self.lbl_nexus_status,
                tr(318),
                "status_warning"
            )
            return

        clean_key = (api_key or "").strip()
        if not clean_key:
            set_status_label(
                self.lbl_nexus_status,
                tr(319),
                "status_warning"
            )
            return

        set_status_label(self.lbl_nexus_status, tr(320), "status_neutral")

        self._validator_thread = NexusKeyValidatorWorker(clean_key, self)
        self._validator_thread.status_signal.connect(self._on_nexus_status_updated)
        self._validator_thread.finished_result.connect(self._on_nexus_validation_finished)
        self._validator_thread.start()

    def _on_nexus_status_updated(self, text: str, variant: str):
        """Aktualisiert das Status-Label thread-sicher über Qt-Signale."""
        set_status_label(self.lbl_nexus_status, text, variant)

    def _on_nexus_validation_finished(self, result: dict):
        """Wird ausgelöst, wenn die Hintergrundvalidierung des Nexus API-Keys abgeschlossen ist."""
        self.data_updated.emit()

    def _stop_validator_thread(self):
        """Beendet einen eventuell laufenden Validierungs-Worker geordnet."""
        if self._validator_thread and self._validator_thread.isRunning():
            self._validator_thread.requestInterruption()
            self._validator_thread.quit()
            self._validator_thread.wait(500)
            self._validator_thread = None

    def closeEvent(self, event):
        """Stellt sicher, dass Hintergrund-Threads beim Schließen beendet werden."""
        self._stop_validator_thread()
        super().closeEvent(event)

    def toggle_api_key_visibility(self):
        """Schaltet zwischen verdecktem und Klartext-Echo-Modus um."""
        if self.inp_nexus_api_key.echoMode() == QLineEdit.EchoMode.Password:
            self.inp_nexus_api_key.setEchoMode(QLineEdit.EchoMode.Normal)
            self.btn_toggle_api_key.setIcon(QIcon(os.path.join(GRAPHICS_DIR, "Icon_Eye_Off.svg")))
            self.btn_toggle_api_key.setToolTip(tr(303))
        else:
            self.inp_nexus_api_key.setEchoMode(QLineEdit.EchoMode.Password)
            self.btn_toggle_api_key.setIcon(QIcon(os.path.join(GRAPHICS_DIR, "Icon_Eye.svg")))
            self.btn_toggle_api_key.setToolTip(tr(302))

    def update_language_status_display(self):
        """Aktualisiert die Vollständigkeitsanzeige der aktiven Sprachdatei über Design-System-Statusfarben."""
        mgr = get_language_manager()
        cov = mgr.get_language_coverage()
        loaded = cov["total_loaded"]
        total = cov["total_nodes"]

        if cov["is_complete"]:
            set_status_label(
                self.lbl_language_status,
                tr_fmt(1678, loaded=loaded, total=total),  # Alle Sprachinhalte vollständig geladen
                "status_success",
            )
            return

        variant = "status_critical" if loaded == 0 else "status_warning"
        if loaded == 0 or mgr.active_code == mgr.primary_fallback_code:
            text = tr_fmt(1680, loaded=loaded, total=total)  # Übersetzungstabelle unvollständig (Platzhalter-Hinweis)
        else:
            text = tr_fmt(1679, loaded=loaded, total=total)  # Übersetzungstabelle unvollständig (Englisch-Fallback-Hinweis)
        set_status_label(self.lbl_language_status, text, variant)

    def update_status_display(self, path: str):
        """Aktualisiert die Statusanzeige mit offiziellen Starfield-Statusfarben."""
        from Structure.Environment_Controller import is_primary_system
        if not is_primary_system():
            set_status_label(self.lbl_status, tr(307), "status_warning")
            return

        if not path or not path.strip():
            set_status_label(self.lbl_status, tr(308), "status_warning")
            return

        clean_path = path.strip()
        if not os.path.isdir(clean_path):
            set_status_label(self.lbl_status, tr(309), "status_warning")
            return

        from Structure.Paths import STARFIELD_PLUGINS_PATH, STARFIELD_CONTENT_CATALOG_PATH
        if not os.path.isfile(STARFIELD_PLUGINS_PATH):
            set_status_label(self.lbl_status, tr(310), "status_warning")
            return

        if not os.path.isfile(STARFIELD_CONTENT_CATALOG_PATH):
            set_status_label(self.lbl_status, tr(311), "status_warning")
            return

        set_status_label(self.lbl_status, tr(312), "status_success")

    def on_reauthorize_system(self):
        """Öffnet den Bestätigungsdialog zur Reautorisierung des aktuellen Rechners als Primärsystem."""
        msg = QMessageBox(self)
        msg.setWindowTitle(tr(324))
        msg.setIcon(QMessageBox.Icon.Warning)
        _set_dark_title_bar(msg)

        msg.setText(tr(325))
        btn_yes = msg.addButton(tr(326), QMessageBox.ButtonRole.YesRole)
        btn_cancel = msg.addButton(tr(271), QMessageBox.ButtonRole.RejectRole)
        msg.setDefaultButton(btn_cancel)
        msg.exec()

        if msg.clickedButton() == btn_yes:
            from Structure.Environment_Controller import reauthorize_current_system, get_game_environment_status
            reauthorize_current_system()

            current_path = self.inp_starfield_data.text().strip()
            self.update_status_display(current_path)

            env_ready, reason = get_game_environment_status()
            main_log = logging.getLogger("Starfield_LOH")
            if env_ready:
                main_log.info(tr(1643))  # Log System reautorisiert bereit
            else:
                main_log.warning(tr_fmt(1644, reason=reason))  # Log System reautorisiert nicht bereit

            info = QMessageBox(self)
            info.setWindowTitle(tr(327))
            info.setIcon(QMessageBox.Icon.Information)
            _set_dark_title_bar(info)
            if env_ready:
                info.setText(tr(328))
            else:
                info.setText(tr_fmt(329, reason=reason))
            info.exec()

            self.data_updated.emit()

    def on_text_changed(self, text: str):
        """Reagiert live auf Texteingaben für die Statusanzeige."""
        self.update_status_display(text)

    def on_path_edited(self):
        """Speichert den Pfad bei Abschluss der Texteingabe."""
        new_path = self.inp_starfield_data.text().strip()
        set_setting("paths", "starfield_data", new_path)
        from Structure.Environment_Controller import invalidate_environment_cache, get_game_environment_status
        invalidate_environment_cache()
        self.update_status_display(new_path)
        env_ready, reason = get_game_environment_status()
        main_log = logging.getLogger("Starfield_LOH")
        if env_ready:
            main_log.info(tr_fmt(1645, path=new_path))  # Log Spieleverzeichnis geändert bereit
        else:
            main_log.warning(tr_fmt(1646, path=new_path, reason=reason))  # Log Spieleverzeichnis geändert nicht bereit
        self.data_updated.emit()

    def browse_directory(self):
        """Öffnet den nativen Verzeichnisdialog zur Pfadauswahl."""
        current_path = self.inp_starfield_data.text().strip()
        start_dir = current_path if os.path.isdir(current_path) else os.path.dirname(DEFAULT_GAME_PATH)
        
        selected_dir = QFileDialog.getExistingDirectory(
            self,
            tr(330),
            start_dir,
            QFileDialog.Option.ShowDirsOnly
        )

        if selected_dir:
            normalized_dir = os.path.normpath(selected_dir)
            self.inp_starfield_data.setText(normalized_dir)
            set_setting("paths", "starfield_data", normalized_dir)
            from Structure.Environment_Controller import invalidate_environment_cache, get_game_environment_status
            invalidate_environment_cache()
            self.update_status_display(normalized_dir)
            env_ready, reason = get_game_environment_status()
            main_log = logging.getLogger("Starfield_LOH")
            if env_ready:
                main_log.info(tr_fmt(1645, path=normalized_dir))  # Log Spieleverzeichnis per Dialog geändert bereit
            else:
                main_log.warning(tr_fmt(1646, path=normalized_dir, reason=reason))  # Log Spieleverzeichnis per Dialog geändert nicht bereit
            self.data_updated.emit()

    def update_data_status_display(self, path: str):
        """Aktualisiert die Statusanzeige für das Datenverzeichnis."""
        if not path or not path.strip():
            set_status_label(self.lbl_data_status, tr(313), "status_warning")
            return

        resolved = resolve_path(path, "Data")
        if os.path.isdir(resolved):
            is_rel = not os.path.isabs(path) or os.path.normpath(resolved).startswith(os.path.normpath(APP_ROOT))
            mode_str = tr(314) if is_rel else tr_fmt(315, path=resolved)
            set_status_label(self.lbl_data_status, tr_fmt(316, mode=mode_str), "status_success")
        else:
            set_status_label(self.lbl_data_status, tr_fmt(317, path=resolved), "status_warning")

    def on_data_path_text_changed(self, text: str):
        self.update_data_status_display(text)

    def on_data_path_edited(self):
        new_path = self.inp_data_path.text().strip()
        if not new_path:
            return
        self._prompt_and_change_data_path(new_path)

    def browse_data_directory(self):
        from Structure.Workers import is_any_worker_running, get_active_worker_descriptions
        if is_any_worker_running():
            active_names = ", ".join(get_active_worker_descriptions()) or "Hintergrundprozess"
            warn_box = QMessageBox(self)
            warn_box.setWindowTitle(tr(332))
            warn_box.setText(tr_fmt(333, processes=active_names))
            warn_box.setIcon(QMessageBox.Icon.Warning)
            warn_box.setStandardButtons(QMessageBox.StandardButton.Ok)
            btn_ok = warn_box.button(QMessageBox.StandardButton.Ok)
            if btn_ok:
                btn_ok.setText(tr(132))
            _set_dark_title_bar(warn_box)
            warn_box.exec()
            return

        current_path = resolve_path(self.inp_data_path.text().strip(), "Data")
        start_dir = current_path if os.path.isdir(current_path) else APP_ROOT
        
        selected_dir = QFileDialog.getExistingDirectory(
            self,
            tr(331),
            start_dir,
            QFileDialog.Option.ShowDirsOnly
        )

        if selected_dir:
            self._prompt_and_change_data_path(selected_dir)

    def reset_default_data_path(self):
        self._prompt_and_change_data_path("Data")

    def _prompt_and_change_data_path(self, target_path: str):
        from Structure.Workers import is_any_worker_running, get_active_worker_descriptions
        if is_any_worker_running():
            active_names = ", ".join(get_active_worker_descriptions()) or "Hintergrundprozess"
            warn_box = QMessageBox(self)
            warn_box.setWindowTitle(tr(332))
            warn_box.setText(tr_fmt(333, processes=active_names))
            warn_box.setIcon(QMessageBox.Icon.Warning)
            warn_box.setStandardButtons(QMessageBox.StandardButton.Ok)
            btn_ok = warn_box.button(QMessageBox.StandardButton.Ok)
            if btn_ok:
                btn_ok.setText(tr(132))
            _set_dark_title_bar(warn_box)
            warn_box.exec()
            self.inp_data_path.setText(get_setting("LOH_data", get_setting("data_path", "Data")))
            self.update_data_status_display(self.inp_data_path.text())
            return

        resolved = resolve_path(target_path, "Data")
        from Structure.Paths import DATA_DIR as active_dir
        if os.path.normpath(resolved) == os.path.normpath(active_dir):
            self.update_data_status_display(target_path)
            return


        # Bestätigung für Umzug anfordern
        msg_box = QMessageBox(self)
        msg_box.setWindowTitle(tr(334))
        msg_box.setText(tr_fmt(335, target=resolved))
        msg_box.setIcon(QMessageBox.Icon.Question)
        msg_box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        btn_yes = msg_box.button(QMessageBox.StandardButton.Yes)
        btn_no = msg_box.button(QMessageBox.StandardButton.No)
        if btn_yes:
            btn_yes.setText(tr(130))
        if btn_no:
            btn_no.setText(tr(131))
        _set_dark_title_bar(msg_box)

        if msg_box.exec() == QMessageBox.StandardButton.Yes:
            success, msg = change_data_path(target_path, copy_existing_data=True)
            if success:
                storable = to_storable_path(resolved)
                self.inp_data_path.setText(storable)
                self.update_data_status_display(storable)
                from Structure.Environment_Controller import get_game_environment_status
                env_ready, reason = get_game_environment_status()
                main_log = logging.getLogger("Starfield_LOH")
                if env_ready:
                    main_log.info(tr_fmt(1647, path=storable))  # Log Datenverzeichnis geändert bereit
                else:
                    main_log.warning(tr_fmt(1648, path=storable, reason=reason))  # Log Datenverzeichnis geändert nicht bereit
                info = QMessageBox(self)
                info.setWindowTitle(tr(336))
                info.setText(msg)
                info.setIcon(QMessageBox.Icon.Information)
                info.setStandardButtons(QMessageBox.StandardButton.Ok)
                btn_ok = info.button(QMessageBox.StandardButton.Ok)
                if btn_ok:
                    btn_ok.setText(tr(132))
                _set_dark_title_bar(info)
                info.exec()
                self.data_updated.emit()
            else:
                crit = QMessageBox(self)
                crit.setWindowTitle(tr(337))
                crit.setText(msg)
                crit.setIcon(QMessageBox.Icon.Critical)
                crit.setStandardButtons(QMessageBox.StandardButton.Ok)
                btn_ok = crit.button(QMessageBox.StandardButton.Ok)
                if btn_ok:
                    btn_ok.setText(tr(132))
                _set_dark_title_bar(crit)
                crit.exec()

        else:
            # Zurücksetzen auf aktuellen Pfad
            self.inp_data_path.setText(get_setting("LOH_data", get_setting("data_path", "Data")))
            self.update_data_status_display(self.inp_data_path.text())

    def on_reset_clicked(self):
        """Zeigt den modalen Dark-Mode-Sicherheitsdialog und führt bei Bestätigung den Reset aus."""
        msg_box = QMessageBox(self)
        msg_box.setWindowTitle(tr(338))
        msg_box.setText(tr(339))
        msg_box.setIcon(QMessageBox.Icon.Warning)
        msg_box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        
        btn_yes = msg_box.button(QMessageBox.StandardButton.Yes)
        btn_no = msg_box.button(QMessageBox.StandardButton.No)
        if btn_yes:
            btn_yes.setText(tr(130))
        if btn_no:
            btn_no.setText(tr(131))
        msg_box.setDefaultButton(QMessageBox.StandardButton.No)
        set_dark_title_bar(msg_box)

        ret = msg_box.exec()
        if ret == QMessageBox.StandardButton.Yes:
            # 1. Datenbank zurücksetzen
            reset_database()

            # 2. Programmeinstellungen zurücksetzen (paths & settings)
            try:
                cfg = {}
                if os.path.exists(SETTINGS_FILE):
                    with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                        cfg = json.load(f)

                # Default-Vorlage laden
                default_cfg = {}
                if os.path.exists(SETTINGS_DEFAULT_FILE):
                    with open(SETTINGS_DEFAULT_FILE, "r", encoding="utf-8") as f:
                        default_cfg = json.load(f)

                cfg["paths"] = default_cfg.get("paths", {"starfield_data": DEFAULT_GAME_PATH, "LOH_data": "Data"})
                cfg["nexus"] = default_cfg.get("nexus", {"api_key": ""})
                cfg["settings"] = default_cfg.get("settings", {
                    "Auto_Save": 1,
                    "Link_Mod_Selection": 1,
                    "Limit_Warning_Percentage": 90,
                    "theme_mode": "mixed",
                    "ui_scale": 100,
                    "Replace_Author_With_Nexus_User": False,
                    "Prefer_Content_BarChart": False,
                    "Prefer_Classification_Tiles": True,
                    "Prefer_Conflict_Tiles": True,
                    "Starfield_Mod_Update_Backup_Strategy": False,
                    "Dynamic_Dock_Expand": False
                })
                cfg["creation_engine_limits"] = default_cfg.get("creation_engine_limits", {
                    "Limit_Full_Master": 254,
                    "Limit_Medium_Master": 1024,
                    "Limit_Small_Master": 4096,
                    "Projection_PointerHandles_Core": 1200000,
                    "Projection_PointerHandles_Mods": 23,
                    "Limit_PointerHandles": 2097152
                })
                with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, indent=2)
            except Exception as e:
                print(tr_fmt(1649, err=e))  # Fehler beim Zurücksetzen der Settings

            # Sprache gemäß Default-Vorlage ("auto" -> OS-Sprache oder Englisch) direkt auflösen und anwenden
            get_language_manager().reload_configuration(emit_signal=True)

            # 3. Pfadanzeige und Checkboxen auf Seite aktualisieren
            def_settings = cfg.get("settings", {})
            self.inp_starfield_data.setText(DEFAULT_GAME_PATH)
            self.update_status_display(DEFAULT_GAME_PATH)
            self.inp_nexus_api_key.setText("")
            self.update_nexus_status_display("")

            # Skalierungs-Slider auf Standard 100 % zurücksetzen
            self.scale_slider.blockSignals(True)
            self.scale_slider.set_scale(100)
            self.scale_slider.set_active_scale(getattr(self, "session_active_scale", 100))
            self.scale_slider.blockSignals(False)
            if hasattr(self, "lbl_scale_restart_hint") and self.lbl_scale_restart_hint:
                self.lbl_scale_restart_hint.setVisible(100 != getattr(self, "session_active_scale", 100))

            # Signale blockieren, damit beim Setzen der Defaults keine unvollständigen Schreibvorgänge triggern
            for chk in [self.chk_auto_save, self.chk_link_selection, self.chk_backup_strategy, self.chk_dynamic_dock_expand, self.chk_replace_author_nexus, self.chk_prefer_content_bar, self.chk_prefer_classification_tiles, self.chk_prefer_tiles]:
                chk.blockSignals(True)

            self.chk_auto_save.setChecked(def_settings.get("Auto_Save", 1) == 1)
            self.chk_link_selection.setChecked(def_settings.get("Link_Mod_Selection", 1) in (1, True, "1"))
            self.chk_backup_strategy.setChecked(bool(def_settings.get("Starfield_Mod_Update_Backup_Strategy", False)))
            self.chk_dynamic_dock_expand.setChecked(bool(def_settings.get("Dynamic_Dock_Expand", False)))
            self.chk_replace_author_nexus.setChecked(bool(def_settings.get("Replace_Author_With_Nexus_User", False)))
            self.chk_prefer_content_bar.setChecked(bool(def_settings.get("Prefer_Content_BarChart", False)))
            self.chk_prefer_classification_tiles.setChecked(bool(def_settings.get("Prefer_Classification_Tiles", True)))
            self.chk_prefer_tiles.setChecked(bool(def_settings.get("Prefer_Conflict_Tiles", True)))

            for chk in [self.chk_auto_save, self.chk_link_selection, self.chk_backup_strategy, self.chk_dynamic_dock_expand, self.chk_replace_author_nexus, self.chk_prefer_content_bar, self.chk_prefer_classification_tiles, self.chk_prefer_tiles]:
                chk.blockSignals(False)

            # 4. Bestätigungsdialog anzeigen
            info_box = QMessageBox(self)
            info_box.setWindowTitle(tr(340))
            info_box.setText(tr(341))
            info_box.setIcon(QMessageBox.Icon.Information)
            info_box.addButton(tr(132), QMessageBox.ButtonRole.AcceptRole)
            _set_dark_title_bar(info_box)
            info_box.exec()

            # Signal emittieren
            from Structure.Environment_Controller import invalidate_environment_cache, get_game_environment_status
            invalidate_environment_cache()
            env_ready, reason = get_game_environment_status()
            main_log = logging.getLogger("Starfield_LOH")
            if env_ready:
                main_log.info(tr(1650))  # Log System zurückgesetzt bereit
            else:
                main_log.info(tr_fmt(1651, reason=reason))  # Log System zurückgesetzt nicht bereit
            self.data_updated.emit()
