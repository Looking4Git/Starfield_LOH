import os
import json
import logging
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QVBoxLayout, QTableView, QFrame, QScrollArea,
                               QLineEdit, QComboBox, QTextEdit, QLabel, QTreeView, QCheckBox,
                               QPushButton, QMessageBox, QFormLayout, QProxyStyle, QStyle, QSizePolicy,
                               QStyledItemDelegate, QStyleOptionViewItem)
from PySide6.QtGui import QStandardItemModel, QStandardItem, QPen, QColor, QIcon, QIntValidator, QPalette, QPainter, QBrush
from PySide6.QtCore import Qt, QSortFilterProxyModel, QFile, Signal, QSize, QItemSelectionModel
from PySide6.QtUiTools import QUiLoader

from Structure.Database import (get_profiles, get_load_order, update_load_order_active,
                                 get_lookup_data, get_creation_categories_for_ui,
                                 create_profile, copy_profile, delete_profile,
                                 update_mod_category_and_note, update_profile_description,
                                 update_load_order_positions, get_mod_requirements_for_ui,
                                 delete_mod_requirement, add_mod_requirement, get_mod_dependencies_for_ui,
                                 apply_all_classifier_categories, has_classifier_categories, get_script_last_execution,
                                 apply_sorter_to_profile, apply_sorter_to_all_profiles,
                                 check_sorter_prerequisites,
                                 has_sorter_results, get_mod_conflicts_for_ui,
                                 get_mod_conflict_avoidance_for_ui,
                                 get_cascade_for_mod, get_cascade_for_deactivation)
from Structure.Paths import APP_ROOT
from Structure.Language_Manager import tr, tr_fmt, get_language_manager
from Structure.GUI.Dialog_Profil import ProfileDialog
from Structure.GUI.Dialog_Mod_Selection import ModSelectionDialog
from Structure.GUI.Dialog_Mod_Activation_Cascade import Dialog_Mod_Activation_Cascade
from Structure.Starfield_LoadOrder_Import import import_plugins_to_profile, validate_plugins_for_import
from Structure.Starfield_Profile_Activation import activate_profile
from Structure.Controls import LOH_Control_EmbeddedScrollTree
from Structure.GUI.UI_Theme import get_theme_color, get_current_theme_mode

class LimitBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(14)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.limit = 100
        self.core_val = 0
        self.mod_val = 0

    def set_values(self, core, mod, limit):
        self.core_val = core
        self.mod_val = mod
        self.limit = max(1, limit)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        
        w = self.width()
        h = self.height()
        
        theme_mode = get_current_theme_mode()
        has_border = (theme_mode != "mixed")
        
        # Hintergrund zeichnen
        bg_color = get_theme_color("SURFACE_PRIMARY", fallback="#ECECEC")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(bg_color))
        painter.drawRect(0, 0, w, h)
        
        total_val = self.core_val + self.mod_val
        from Structure.Paths import get_setting
        warning_pct = get_setting("Limit_Warning_Percentage", 90) / 100.0
        is_critical = (total_val / self.limit) >= warning_pct
        
        core_color = get_theme_color("STATUS_WARNING", fallback="#E06236")
        mod_color = get_theme_color("STATUS_CRITICAL", fallback="#C72138") if is_critical else get_theme_color("ACCENT_BRAND", fallback="#D7A64B")
        
        inner_w = max(0, w - 2) if has_border else w
        inner_h = max(0, h - 2) if has_border else h
        ox = 1 if has_border else 0
        oy = 1 if has_border else 0
        
        core_w = int((self.core_val / self.limit) * inner_w)
        mod_w = int((self.mod_val / self.limit) * inner_w)
        
        # Verhindern, dass über die Gesamtbreite gezeichnet wird
        if core_w + mod_w > inner_w:
            if core_w > inner_w:
                core_w = inner_w
                mod_w = 0
            else:
                mod_w = inner_w - core_w
                
        painter.setPen(Qt.PenStyle.NoPen)
        if core_w > 0:
            painter.setBrush(QBrush(core_color))
            painter.drawRect(ox, oy, core_w, inner_h)
            
        if mod_w > 0:
            painter.setBrush(QBrush(mod_color))
            painter.drawRect(ox + core_w, oy, mod_w, inner_h)
            
        # Im Dark- und Light-Mode mit BORDER_INPUT einfassen; im Mixed Mode randlos
        if has_border:
            border_color = get_theme_color("BORDER_INPUT", fallback="#30363D")
            painter.setPen(QPen(border_color, 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(0, 0, w - 1, h - 1)

class DropIndicatorStyle(QProxyStyle):
    def drawPrimitive(self, element, option, painter, widget=None):
        if element == QStyle.PrimitiveElement.PE_IndicatorItemViewItemDrop and not option.rect.isNull():
            painter.save()
            # Verwende Starfield-Gelb (#D7A64B) für maximale Sichtbarkeit
            color = QColor("#D7A64B")
            pen = QPen(color)
            pen.setWidth(3)
            painter.setPen(pen)
            
            # Zeichne eine deutliche Linie über die gesamte Breite des Viewports
            y = option.rect.center().y()
            width = widget.viewport().width() if widget else option.rect.width()
            painter.drawLine(0, y, width, y)
            
            # Zeichne einen kleinen Indikator-Kreis am Anfang der Linie für einen super premium Look
            painter.setBrush(color)
            painter.drawEllipse(2, y - 4, 8, 8)
            
            painter.restore()
        else:
            super().drawPrimitive(element, option, painter, widget)

class DragDropStandardItemModel(QStandardItemModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.dragged_mod_id = None

    def flags(self, index):
        default_flags = super().flags(index)
        if index.isValid():
            # Remove ItemIsDropEnabled to prevent dropping ON top of existing items/rows
            # and ensure ItemIsDragEnabled is set
            return (default_flags & ~Qt.ItemFlag.ItemIsDropEnabled) | Qt.ItemFlag.ItemIsDragEnabled
        return default_flags

    def mimeData(self, indexes):
        self.dragged_mod_id = None
        if indexes:
            drag_row = indexes[0].row()
            item = self.item(drag_row, 0)
            if item:
                data = item.data(Qt.ItemDataRole.UserRole)
                if data:
                    try:
                        import json
                        row_data = json.loads(data) if isinstance(data, str) else data
                        self.dragged_mod_id = row_data.get("Mod_ID")
                    except Exception:
                        pass
            # Wichtig: Immer ALLE Spalten der Zeile serialisieren.
            # QTableView selektiert nur sichtbare Spalten. Wenn Spalten (z. B. Spalte 0 'Neu')
            # ausgeblendet sind, würde dropMimeData die sichtbaren Spalten sonst um eine Position
            # nach links verschieben und die Zellinhalte korrumpieren!
            full_row_indexes = [self.index(drag_row, c) for c in range(self.columnCount())]
            return super().mimeData(full_row_indexes)
        return super().mimeData(indexes)

    def dropMimeData(self, data, action, row, column, parent):
        # Erzwinge Spalte 0 beim Drop, um das Verschieben von Spalteninhalten zu verhindern
        return super().dropMimeData(data, action, row, 0, parent)


class SorterNewPositionDelegate(QStyledItemDelegate):
    """
    Spezifischer Delegate für Spalte 'Neu' (COL_NEW):
    - Neu < Pos: Starfield Grün (ROW_HIGHLIGHT_DEP_BG) mit Textfarbe (ROW_HIGHLIGHT_DEP_FG).
    - Neu > Pos: Starfield Rot (ROW_HIGHLIGHT_REQ_BG) mit Textfarbe (ROW_HIGHLIGHT_REQ_FG).
    - Neu == Pos oder kein Sorter-Wert: Neutraler Tabellenhintergrund synchron zur Tabelle
      (Zeile 0 = SURFACE_PRIMARY, Zeile 1 = SURFACE_SECONDARY), Textfarbe TEXT_ON_SURFACE, Gitter BORDER_TABLE.
    - Entkoppelt vom Zeilenmarker: Unterdrückt State_Selected, sodass die Zelle bei Selektion niemals blau übermalt wird.
    """
    def __init__(self, col_pos: int = 1, parent=None):
        super().__init__(parent)
        self.col_pos = col_pos

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)

        # Zeilenmarker (Selection Highlight) für Spalte 'Neu' unterbinden
        opt.state &= ~QStyle.StateFlag.State_Selected

        text = index.data(Qt.ItemDataRole.DisplayRole)
        sorter_pos = None
        profile_pos = None

        if text:
            try:
                sorter_pos = int(text)
            except (ValueError, TypeError):
                sorter_pos = None

        pos_index = index.sibling(index.row(), self.col_pos)
        pos_text = pos_index.data(Qt.ItemDataRole.DisplayRole)
        if pos_text:
            try:
                profile_pos = int(pos_text)
            except (ValueError, TypeError):
                profile_pos = None

        bg_color = None
        fg_color = None

        if sorter_pos is not None and profile_pos is not None:
            if sorter_pos < profile_pos:
                bg_color = get_theme_color("ROW_HIGHLIGHT_DEP_BG", "#1F7343")
                fg_color = get_theme_color("ROW_HIGHLIGHT_DEP_FG", "#FFFFFF")
            elif sorter_pos > profile_pos:
                bg_color = get_theme_color("ROW_HIGHLIGHT_REQ_BG", "#C72138")
                fg_color = get_theme_color("ROW_HIGHLIGHT_REQ_FG", "#FFFFFF")

        if bg_color is None:
            # Zeile 0 (gerade) = SURFACE_PRIMARY, Zeile 1 (ungerade) = SURFACE_SECONDARY (exakt synchron zu QTableView)
            if index.row() % 2 == 0:
                bg_color = get_theme_color("SURFACE_PRIMARY", "#F2F2F2")
            else:
                bg_color = get_theme_color("SURFACE_SECONDARY", "#E0E0E0")
            fg_color = get_theme_color("TEXT_ON_SURFACE", "#000000")

        grid_color = get_theme_color("BORDER_TABLE", "#D0D0D0")

        painter.save()
        painter.fillRect(opt.rect, bg_color)

        # Feine Gitterlinie unten und rechts für nahtlose Einbettung ins Tabellengitter
        painter.setPen(QPen(grid_color, 1))
        painter.drawLine(opt.rect.bottomLeft(), opt.rect.bottomRight())
        painter.drawLine(opt.rect.topRight(), opt.rect.bottomRight())

        if text:
            painter.setPen(fg_color)
            painter.setFont(opt.font)
            painter.drawText(opt.rect, Qt.AlignmentFlag.AlignCenter, str(text))
        painter.restore()

class Page_LoadOrder(QWidget):
    data_updated = Signal()
    analysis_requested = Signal(int)
    mod_selected = Signal(int)

    COL_NEW = 0
    COL_POS = 1
    COL_ACTIVE = 2
    COL_NAME = 3
    COL_MASTER = 4
    COL_CATEGORY = 5
    COL_CLASSIFIER = 6
    COL_SUBCAT = 7
    COL_DESC = 8

    def get_row_data(self, item):
        if not item:
            return None
        data = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, str):
            try:
                return json.loads(data)
            except Exception:
                pass
        return data

    def set_row_data(self, item, data):
        if item:
            item.setData(data, Qt.ItemDataRole.UserRole)

    def __init__(self):
        super().__init__()
        self._loading_data = False
        self.current_profile_id = None
        self.highlighted_rows = []
        self._current_sort_col = self.COL_POS
        self._current_sort_order = Qt.SortOrder.AscendingOrder
        self._is_sorting = False
        self.setup_ui()
        self.load_lookups()

    def showEvent(self, event):
        super().showEvent(event)
        if not hasattr(self, "_first_show_done"):
            self._first_show_done = True
            self.load_data()

    def show_message_box(self, title: str, text: str, icon=QMessageBox.Icon.Information, yes_no=False) -> bool:
        """
        Zeigt eine QMessageBox mit Theme-gesteuerter Windows-Titelleiste und deutschen Button-Texten.
        Gibt True bei 'Ja' / 'Ok' zurück, andernfalls False.
        """
        from Structure.GUI.UI_Utils import show_starfield_message_box
        return show_starfield_message_box(self, title, text, icon=icon, yes_no=yes_no)

    def setup_ui(self):
        ui_file_path = os.path.join(APP_ROOT, "Structure", "GUI", "Page_LoadOrder.ui")
        
        loader = QUiLoader()
        loader.registerCustomWidget(LimitBar)
        ui_file = QFile(ui_file_path)
        if not ui_file.open(QFile.OpenModeFlag.ReadOnly):
            logging.error(tr_fmt(1591, path=ui_file_path))  # UI-Datei nicht öffenbar
            return
            
        ui = loader.load(ui_file, self)
        ui_file.close()
        
        # Hauptlayout von Page_LoadOrder setzen und das geladene UI-Widget hinzufügen
        self.main_layout = QHBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.addWidget(ui)
        
        # Zuweisung der UI-Elemente
        self.table_view = ui.findChild(QTableView, "master_table")
        self.detail_frame = ui.findChild(QWidget, "detail_view")
        
        self.scroll_area_detail = ui.findChild(QScrollArea, "scroll_area_detail")
        vsb = self.scroll_area_detail.verticalScrollBar()
        vsb.rangeChanged.connect(self.update_scrollbar_visibility)
        self.update_scrollbar_visibility(vsb.minimum(), vsb.maximum())
        
        self.tree_profile = ui.findChild(QTreeView, "tree_profile")
        if self.tree_profile:
            self.frame_profile = LOH_Control_EmbeddedScrollTree.wrap(self.tree_profile)
        self.inp_profile_desc = ui.findChild(QTextEdit, "inp_profile_desc")
        if self.inp_profile_desc:
            self.inp_profile_desc.setReadOnly(False)
        
        self.profile_model = QStandardItemModel()
        self.tree_profile.setModel(self.profile_model)
        self.tree_profile.setIconSize(QSize(16, 16))
        self.icon_activation = QIcon(os.path.join(APP_ROOT, "Graphics", "Icon_Activation.svg"))
        self.tree_profile.selectionModel().selectionChanged.connect(self.on_profile_selected)

        # Anzeige-Bereich (Dynamik)
        self.lbl_display_section = ui.findChild(QLabel, "lbl_display_section")
        self.lbl_dynamic_label = ui.findChild(QLabel, "lbl_dynamic_label")
        self.cmb_dynamic_mode = ui.findChild(QComboBox, "cmb_dynamic_mode")
        self.display_separator = ui.findChild(QFrame, "display_separator")
        if self.cmb_dynamic_mode:
            self.cmb_dynamic_mode.setCurrentIndex(0)
            self.cmb_dynamic_mode.currentIndexChanged.connect(self.on_dynamic_mode_changed)

        self.lbl_filter = ui.findChild(QLabel, "lbl_filter")
        self.lbl_details = ui.findChild(QLabel, "lbl_details")
        self.detail_separator = ui.findChild(QFrame, "detail_separator")
        
        from Structure.GUI.UI_Utils import make_button_premium
        
        # Profil-Buttons referenzieren und verknüpfen
        self.btn_activate_profile = ui.findChild(QPushButton, "btn_activate_profile")
        self.btn_import_profile = ui.findChild(QPushButton, "btn_import_profile")
        self.btn_copy_profile = ui.findChild(QPushButton, "btn_copy_profile")
        self.btn_delete_profile = ui.findChild(QPushButton, "btn_delete_profile")
        
        if self.btn_activate_profile:
            make_button_premium(
                self.btn_activate_profile,
                os.path.join(APP_ROOT, "Graphics", "Icon_Activation.svg"),
                tr(91),
                variant="green",
                bold=True,
                icon_size=18
            )
            self.btn_activate_profile.clicked.connect(self.on_activate_profile)
        if self.btn_import_profile:
            make_button_premium(
                self.btn_import_profile,
                os.path.join(APP_ROOT, "Graphics", "Icon_Profile_Import.svg"),
                tr(92),
                bold=True,
                icon_size=18
            )
            self.btn_import_profile.clicked.connect(self.on_import_profile)
        if self.btn_copy_profile:
            make_button_premium(
                self.btn_copy_profile,
                os.path.join(APP_ROOT, "Graphics", "Icon_Profile_Add.svg"),
                tr(93),
                bold=True,
                icon_size=18
            )
            self.btn_copy_profile.clicked.connect(self.on_copy_profile)
        if self.btn_delete_profile:
            make_button_premium(
                self.btn_delete_profile,
                os.path.join(APP_ROOT, "Graphics", "Icon_Profile_Delete.svg"),
                tr(94),
                bold=True,
                icon_size=18
            )
            self.btn_delete_profile.clicked.connect(self.on_delete_profile)
        
        # Details-Felder referenzieren
        self.inp_name_online = ui.findChild(QLineEdit, "inp_name_online")
        if self.inp_name_online:
            self.inp_name_online.setReadOnly(True)
        self.inp_classifier_category = ui.findChild(QLineEdit, "inp_classifier_category")
        self.btn_apply_classifier_mod = ui.findChild(QPushButton, "btn_apply_classifier_mod")
        self.btn_apply_classifier_all = ui.findChild(QPushButton, "btn_apply_classifier_all")
        if self.btn_apply_classifier_mod:
            make_button_premium(self.btn_apply_classifier_mod, os.path.join(APP_ROOT, "Graphics", "Icon_Category_Single.svg"), tr(96), icon_size=18)
            self.btn_apply_classifier_mod.setToolTip(tr(140))
            self.btn_apply_classifier_mod.setEnabled(False)
            self.btn_apply_classifier_mod.clicked.connect(self.on_apply_classifier_mod_clicked)
        if self.btn_apply_classifier_all:
            make_button_premium(self.btn_apply_classifier_all, os.path.join(APP_ROOT, "Graphics", "Icon_Category_All.svg"), tr(97), icon_size=18)
            self.btn_apply_classifier_all.setToolTip(tr(141))
            self.btn_apply_classifier_all.setEnabled(False)
            self.btn_apply_classifier_all.clicked.connect(self.on_apply_classifier_all_clicked)
        self.update_classifier_status()
        self.cmb_category = ui.findChild(QComboBox, "cmb_category")
        self.inp_note = ui.findChild(QTextEdit, "inp_note")
        self.tree_requirements = ui.findChild(QTreeView, "tree_requirements")
        if self.tree_requirements:
            self.frame_requirements = LOH_Control_EmbeddedScrollTree.wrap(self.tree_requirements)
        self.tree_dependencies = ui.findChild(QTreeView, "tree_dependencies")
        if self.tree_dependencies:
            self.frame_dependencies = LOH_Control_EmbeddedScrollTree.wrap(self.tree_dependencies)
        
        # Position-Eingabefeld und Tasten aus der UI referenzieren und einrichten
        self.inp_position = ui.findChild(QLineEdit, "inp_position")
        if self.inp_position:
            self.inp_position.setValidator(QIntValidator(1, 99999, self))
            
        self.btn_pos_up = ui.findChild(QPushButton, "btn_pos_up")
        if self.btn_pos_up:
            self.btn_pos_up.setToolTip(tr(120))
            self.btn_pos_up.clicked.connect(self.on_pos_up_clicked)
            
        self.btn_pos_down = ui.findChild(QPushButton, "btn_pos_down")
        if self.btn_pos_down:
            self.btn_pos_down.setToolTip(tr(121))
            self.btn_pos_down.clicked.connect(self.on_pos_down_clicked)
            
        self.btn_analysis = ui.findChild(QPushButton, "btn_analysis")
        if self.btn_analysis:
            make_button_premium(self.btn_analysis, os.path.join(APP_ROOT, "Graphics", "Icon_Diagram.svg"), tr(95))
            self.btn_analysis.setToolTip(tr(122))
            self.btn_analysis.clicked.connect(self.on_analysis_clicked)
            
        self.btn_save = ui.findChild(QPushButton, "btn_save_detail")
        if self.btn_save:
            make_button_premium(self.btn_save, os.path.join(APP_ROOT, "Graphics", "Icon_Save.svg"), tr(101))
            self.btn_save.clicked.connect(lambda: self.save_detail_data())
            
        self.btn_discard = ui.findChild(QPushButton, "btn_discard_detail")
        if self.btn_discard:
            make_button_premium(self.btn_discard, os.path.join(APP_ROOT, "Graphics", "Icon_Discard.svg"), tr(100))
            self.btn_discard.clicked.connect(self.discard_detail_data)

        self.btn_add_requirement = ui.findChild(QPushButton, "btn_add_requirement")
        if self.btn_add_requirement:
            make_button_premium(self.btn_add_requirement, os.path.join(APP_ROOT, "Graphics", "Icon_Add.svg"), tr(98))
            self.btn_add_requirement.setEnabled(False)
            self.btn_add_requirement.clicked.connect(self.on_add_requirement_clicked)
            
        self.btn_remove_requirement = ui.findChild(QPushButton, "btn_remove_requirement")
        if self.btn_remove_requirement:
            make_button_premium(self.btn_remove_requirement, os.path.join(APP_ROOT, "Graphics", "Icon_Delete.svg"), tr(99))
            self.btn_remove_requirement.setEnabled(False)
            self.btn_remove_requirement.clicked.connect(self.on_remove_requirement_clicked)

        # Sorter-Bereich UI-Elemente referenzieren und einrichten
        self.lbl_sorter_section = ui.findChild(QLabel, "lbl_sorter_section")
        self.sorter_separator = ui.findChild(QFrame, "sorter_separator")
        self.inp_sorter_last_update = ui.findChild(QLineEdit, "inp_sorter_last_update")
        self.chk_sorter_show_columns = ui.findChild(QCheckBox, "chk_sorter_show_columns")
        if self.chk_sorter_show_columns:
            self.chk_sorter_show_columns.setText(tr(104))
            self.chk_sorter_show_columns.toggled.connect(self.on_toggle_sorter_columns)
            
        self.btn_apply_sorter_profile = ui.findChild(QPushButton, "btn_apply_sorter_profile")
        self.btn_apply_sorter_all = ui.findChild(QPushButton, "btn_apply_sorter_all")
        if self.btn_apply_sorter_profile:
            make_button_premium(self.btn_apply_sorter_profile, os.path.join(APP_ROOT, "Graphics", "Icon_Profile_Single.svg"), tr(102), icon_size=18)
            self.btn_apply_sorter_profile.setToolTip(tr(142))
            self.btn_apply_sorter_profile.clicked.connect(self.on_apply_sorter_profile_clicked)
        if self.btn_apply_sorter_all:
            make_button_premium(self.btn_apply_sorter_all, os.path.join(APP_ROOT, "Graphics", "Icon_Profile_All.svg"), tr(103), icon_size=18)
            self.btn_apply_sorter_all.setToolTip(tr(143))
            self.btn_apply_sorter_all.clicked.connect(self.on_apply_sorter_all_clicked)
            
        # Zuweisung einer ID zur Zeilen-Identifikation
        self.current_mod_id = ""
        self.current_mod_data = None

        # Zusätzliche Tabellen-Konfiguration
        self.table_view.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.table_view.horizontalHeader().setStretchLastSection(True)
        self.table_view.verticalHeader().setVisible(False)
        
        self.SORT_ROLE = Qt.ItemDataRole.UserRole + 1
        
        # Standard-Modellerstellung mit Drag & Drop Support
        self.model = DragDropStandardItemModel()
        self.table_view.setModel(self.model)
        self.table_view.selectionModel().selectionChanged.connect(self.on_row_selected)
        
        self.model.itemChanged.connect(self.on_item_changed)
        self.model.rowsRemoved.connect(self.on_rows_reordered)

        # Drag & Drop Einstellungen für die Tabelle
        self.table_view.setDragEnabled(True)
        self.table_view.setAcceptDrops(True)
        self.table_view.setAutoScroll(True)
        self.table_view.setAutoScrollMargin(40) # Ermöglicht automatisches Scrollen, wenn man mit dem Drag nahe an den Rand kommt
        self.table_view.setDragDropMode(QTableView.DragDropMode.InternalMove)
        self.table_view.setDragDropOverwriteMode(False)
        self.table_view.setDropIndicatorShown(True)
        self.table_view.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.table_view.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table_view.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        
        # Custom-Style für eine extrem deutliche Drag & Drop Linie
        self.table_view.setStyle(DropIndicatorStyle(self.table_view.style()))

        # Palette anpassen, damit die Markierungsfarbe auch bei Fokusverlust/ProxyStyle immer Starfield-Blau bleibt
        palette = self.table_view.palette()
        palette.setColor(QPalette.ColorGroup.All, QPalette.ColorRole.Highlight, QColor("#304C7A"))
        palette.setColor(QPalette.ColorGroup.All, QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
        self.table_view.setPalette(palette)

        # Dedizierter Delegate für Spalte 'Neu': Individuelle Farbgebung (Grün/Rot) ohne Überlagerung durch Zeilenmarker
        self.table_view.setItemDelegateForColumn(self.COL_NEW, SorterNewPositionDelegate(self.COL_POS, self.table_view))

        # Kopfzeilen-Sortierung selektiv konfigurieren (ausschließlich COL_NEW und COL_POS klickbar/sortierbar)
        header = self.table_view.horizontalHeader()
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setSortIndicator(self.COL_POS, Qt.SortOrder.AscendingOrder)
        header.sectionClicked.connect(self.on_header_section_clicked)
        self.table_view.setSortingEnabled(False)

        # Limit-Prüfbalken und Beschriftungen aus der UI referenzieren
        self.lbl_masterfiles_section = ui.findChild(QLabel, "lbl_masterfiles_section")
        self.bar_full = ui.findChild(LimitBar, "bar_full")
        self.lbl_full_val = ui.findChild(QLabel, "lbl_full_val")
        
        self.bar_medium = ui.findChild(LimitBar, "bar_medium")
        self.lbl_medium_val = ui.findChild(QLabel, "lbl_medium_val")
        
        self.bar_small = ui.findChild(LimitBar, "bar_small")
        self.lbl_small_val = ui.findChild(QLabel, "lbl_small_val")
        
        self.lbl_pointers_section = ui.findChild(QLabel, "lbl_pointers_section")
        self.bar_pointers = ui.findChild(LimitBar, "bar_pointers")
        self.lbl_pointers_val = ui.findChild(QLabel, "lbl_pointers_val")

        # Weitere Formular- und Detail-Labels für Sprachunterstützung referenzieren
        self.lbl_state_filter_label = ui.findChild(QLabel, "lbl_state_filter_label")
        self.lbl_profile_desc_label = ui.findChild(QLabel, "lbl_profile_desc_label")
        self.lbl_position_label = ui.findChild(QLabel, "lbl_position_label")
        self.lbl_name_label = ui.findChild(QLabel, "lbl_name_label")
        self.lbl_classifier_label = ui.findChild(QLabel, "lbl_classifier_label")
        self.lbl_category_label = ui.findChild(QLabel, "lbl_category_label")
        self.lbl_requirements_label = ui.findChild(QLabel, "lbl_requirements_label")
        self.lbl_dependencies_label = ui.findChild(QLabel, "lbl_dependencies_label")
        self.lbl_note_label = ui.findChild(QLabel, "lbl_note_label")
        self.lbl_sorter_update_label = ui.findChild(QLabel, "lbl_sorter_update_label")

        # Sprachwechsel-Signal verbinden & initiale Lokalisierung durchführen
        get_language_manager().language_changed.connect(self.retranslate_ui)
        self.retranslate_ui()

    def retranslate_ui(self):
        """Aktualisiert alle statischen und dynamischen UI-Texte auf Page_LoadOrder bei Sprachwechsel."""
        # 1. Abschnitts-Überschriften (Standard Length = 35)
        if hasattr(self, 'lbl_display_section') and self.lbl_display_section:
            self.lbl_display_section.setText(tr(74))
        if hasattr(self, 'lbl_filter') and self.lbl_filter:
            self.lbl_filter.setText(tr(75))
        if hasattr(self, 'lbl_details') and self.lbl_details:
            self.lbl_details.setText(tr(76))
        if hasattr(self, 'lbl_sorter_section') and self.lbl_sorter_section:
            self.lbl_sorter_section.setText(tr(77))

        # 2. Formular- und Detail-Labels (Length = 15)
        if hasattr(self, 'lbl_dynamic_label') and self.lbl_dynamic_label:
            self.lbl_dynamic_label.setText(tr(78))
        if hasattr(self, 'lbl_state_filter_label') and self.lbl_state_filter_label:
            self.lbl_state_filter_label.setText(tr(79))
        if hasattr(self, 'lbl_profile_desc_label') and self.lbl_profile_desc_label:
            self.lbl_profile_desc_label.setText(tr(80))
        if hasattr(self, 'lbl_masterfiles_section') and self.lbl_masterfiles_section:
            self.lbl_masterfiles_section.setText(tr(81))
        if hasattr(self, 'lbl_pointers_section') and self.lbl_pointers_section:
            self.lbl_pointers_section.setText(tr(82))
        if hasattr(self, 'lbl_position_label') and self.lbl_position_label:
            self.lbl_position_label.setText(tr(83))
        if hasattr(self, 'lbl_name_label') and self.lbl_name_label:
            self.lbl_name_label.setText(tr(84))
        if hasattr(self, 'lbl_classifier_label') and self.lbl_classifier_label:
            self.lbl_classifier_label.setText(tr(85))
        if hasattr(self, 'lbl_category_label') and self.lbl_category_label:
            self.lbl_category_label.setText(tr(86))
        if hasattr(self, 'lbl_requirements_label') and self.lbl_requirements_label:
            self.lbl_requirements_label.setText(tr(87))
        if hasattr(self, 'lbl_dependencies_label') and self.lbl_dependencies_label:
            self.lbl_dependencies_label.setText(tr(88))
        if hasattr(self, 'lbl_note_label') and self.lbl_note_label:
            self.lbl_note_label.setText(tr(89))
        if hasattr(self, 'lbl_sorter_update_label') and self.lbl_sorter_update_label:
            self.lbl_sorter_update_label.setText(tr(90))

        # 3. Aktions- & Funktionsbuttons (Length = 11)
        if hasattr(self, 'btn_activate_profile') and self.btn_activate_profile:
            self.btn_activate_profile.setText(tr(91))
        if hasattr(self, 'btn_import_profile') and self.btn_import_profile:
            self.btn_import_profile.setText(tr(92))
        if hasattr(self, 'btn_copy_profile') and self.btn_copy_profile:
            self.btn_copy_profile.setText(tr(93))
        if hasattr(self, 'btn_delete_profile') and self.btn_delete_profile:
            self.btn_delete_profile.setText(tr(94))
        if hasattr(self, 'btn_analysis') and self.btn_analysis:
            self.btn_analysis.setText(tr(95))
            self.btn_analysis.setToolTip(tr(122))
        if hasattr(self, 'btn_apply_classifier_mod') and self.btn_apply_classifier_mod:
            self.btn_apply_classifier_mod.setText(tr(96))
            self.btn_apply_classifier_mod.setToolTip(tr(140))
        if hasattr(self, 'btn_apply_classifier_all') and self.btn_apply_classifier_all:
            self.btn_apply_classifier_all.setText(tr(97))
            self.btn_apply_classifier_all.setToolTip(tr(141))
        if hasattr(self, 'btn_add_requirement') and self.btn_add_requirement:
            self.btn_add_requirement.setText(tr(98))
        if hasattr(self, 'btn_remove_requirement') and self.btn_remove_requirement:
            self.btn_remove_requirement.setText(tr(99))
        if hasattr(self, 'btn_discard') and self.btn_discard:
            self.btn_discard.setText(tr(100))
        if hasattr(self, 'btn_save') and self.btn_save:
            self.btn_save.setText(tr(101))
        if hasattr(self, 'btn_apply_sorter_profile') and self.btn_apply_sorter_profile:
            self.btn_apply_sorter_profile.setText(tr(102))
            self.btn_apply_sorter_profile.setToolTip(tr(142))
        if hasattr(self, 'btn_apply_sorter_all') and self.btn_apply_sorter_all:
            self.btn_apply_sorter_all.setText(tr(103))
            self.btn_apply_sorter_all.setToolTip(tr(143))

        # 4. Checkbox (Length = 30)
        if hasattr(self, 'chk_sorter_show_columns') and self.chk_sorter_show_columns:
            self.chk_sorter_show_columns.setText(tr(104))

        # 5. Combobox Dynamik (Length = 25)
        if hasattr(self, 'cmb_dynamic_mode') and self.cmb_dynamic_mode and self.cmb_dynamic_mode.count() >= 3:
            cur_idx = self.cmb_dynamic_mode.currentIndex()
            self.cmb_dynamic_mode.blockSignals(True)
            self.cmb_dynamic_mode.setItemText(0, tr(105))
            self.cmb_dynamic_mode.setItemText(1, tr(106))
            self.cmb_dynamic_mode.setItemText(2, tr(107))
            self.cmb_dynamic_mode.setCurrentIndex(cur_idx)
            self.cmb_dynamic_mode.blockSignals(False)

        # 6. Button-Tooltips
        if hasattr(self, 'btn_pos_up') and self.btn_pos_up:
            self.btn_pos_up.setToolTip(tr(120))
        if hasattr(self, 'btn_pos_down') and self.btn_pos_down:
            self.btn_pos_down.setToolTip(tr(121))

        # 7. Tabellen-Header: Profil-Tabelle
        if hasattr(self, 'profile_model') and self.profile_model and self.profile_model.columnCount() >= 3:
            self.profile_model.setHorizontalHeaderLabels(["", tr(117), tr(118)])
            if self.profile_model.horizontalHeaderItem(0):
                self.profile_model.horizontalHeaderItem(0).setToolTip(tr(126))

        # 8. Tabellen-Header: Haupttabelle (master_table)
        if hasattr(self, 'model') and self.model and self.model.columnCount() >= 9:
            self.model.setHorizontalHeaderLabels([
                tr(108), tr(109), tr(110), tr(111), tr(112), tr(113), tr(114), tr(115), tr(116)
            ])
            item_h_new = self.model.horizontalHeaderItem(self.COL_NEW)
            if item_h_new:
                item_h_new.setToolTip(tr(123))
            item_h_pos = self.model.horizontalHeaderItem(self.COL_POS)
            if item_h_pos:
                item_h_pos.setToolTip(tr(124))

        # 9. Bäume: Voraussetzungen & Abhängigkeiten
        if hasattr(self, 'tree_requirements') and self.tree_requirements and self.tree_requirements.model():
            self.tree_requirements.model().setHorizontalHeaderLabels([tr(119)])
        if hasattr(self, 'tree_dependencies') and self.tree_dependencies and self.tree_dependencies.model():
            self.tree_dependencies.model().setHorizontalHeaderLabels([tr(119)])

        # 10. Balken-Beschriftung aktualisieren
        if hasattr(self, 'lbl_pointers_val') and self.lbl_pointers_val:
            self.update_limit_bars()

        # 11. Dropdown cmb_category In-Place aktualisieren (Texte übersetzen ohne Index-Verlust)
        if hasattr(self, 'cmb_category') and self.cmb_category:
            current_cat_id = self.cmb_category.currentData()
            self.cmb_category.blockSignals(True)
            for row in get_lookup_data("Categories_LOH", order_by="Position"):
                idx = self.cmb_category.findData(row["ID"])
                if idx >= 0:
                    self.cmb_category.setItemText(idx, str(row["Name"]))
            idx_now = self.cmb_category.findData(current_cat_id)
            if idx_now >= 0:
                self.cmb_category.setCurrentIndex(idx_now)
            self.cmb_category.blockSignals(False)

        # 12. Haupttabelle neu laden (damit Kategorie- & Klassifizierer-Spalten in aktiver Sprache dargestellt werden)
        if hasattr(self, 'master_table') and hasattr(self, 'tree_profile'):
            self.load_data()

    def update_scrollbar_visibility(self, min_val, max_val):
        vsb = self.scroll_area_detail.verticalScrollBar()
        needed = min_val < max_val
        if vsb.property("needed") == needed:
            return
        vsb.setProperty("needed", needed)
        vsb.style().unpolish(vsb)
        vsb.style().polish(vsb)

    def update_limit_bars(self):
        from Structure.Paths import get_setting
        from Structure.Database import get_db_connection
        
        limit_full = get_setting("Limit_Full_Master", 254)
        limit_medium = get_setting("Limit_Medium_Master", 1024)
        limit_small = get_setting("Limit_Small_Master", 4096)
        
        pointer_core = get_setting("Projection_PointerHandles_Core", 1200000)
        pointer_mods_factor = get_setting("Projection_PointerHandles_Mods", 23)
        pointer_limit = get_setting("Limit_PointerHandles", 2097152)
        
        core_full = 0
        core_medium = 0
        core_small = 0
        
        mod_full = 0
        mod_medium = 0
        mod_small = 0
        mod_pointers_sum = 0
        
        def _slot_deltas(is_mf_val, is_bp_val):
            mf = is_mf_val or 0
            bp = is_bp_val or 0
            if mf == 1 or (bp == 1 and mf == 0):
                return 1, 0, 0
            if mf == 2:
                return 0, 1, 0
            if mf == 3:
                return 0, 0, 1
            return 0, 0, 0

        if self.current_profile_id is not None:
            try:
                conn = get_db_connection()
                cursor = conn.cursor()
                
                # Zähle offizielle Systemkomponenten differenziert nach Master-Typ (inkl. Blueprints als Full-Slot)
                cursor.execute("SELECT Is_Masterfile, Is_Blueprint FROM Components_System")
                for sys_row in cursor.fetchall():
                    df, dm, ds = _slot_deltas(sys_row["Is_Masterfile"], sys_row["Is_Blueprint"])
                    core_full += df
                    core_medium += dm
                    core_small += ds
                
                # Zähle aktive Mod-Masterfiles (inkl. Blueprints als Full-Slot) und summiere Pointer
                query = """
                    SELECT c.Is_Masterfile, c.Is_Blueprint, em.REFR, em.ACHR, em.PKIN
                    FROM LoadOrder lo
                    JOIN Components c ON lo.ID_Component = c.ID
                    LEFT JOIN Components_ESM_References em ON c.ID = em.Component_ID
                    WHERE lo.ID_Profile = ? AND lo.Is_Active = 1
                """
                cursor.execute(query, (self.current_profile_id,))
                rows = cursor.fetchall()
                conn.close()
                
                for row in rows:
                    df, dm, ds = _slot_deltas(row["Is_Masterfile"], row["Is_Blueprint"])
                    mod_full += df
                    mod_medium += dm
                    mod_small += ds
                        
                    refr = row["REFR"] or 0
                    achr = row["ACHR"] or 0
                    pkin = row["PKIN"] or 0
                    mod_pointers_sum += (refr + achr + pkin)
            except Exception as e:
                logging.error(tr_fmt(1592, func="update_limit_bars", err=e))  # Fehler bei update_limit_bars

        mod_pointers_calculated = int(mod_pointers_sum * pointer_mods_factor / 100)
        total_pointers = pointer_core + mod_pointers_calculated
        
        self.bar_full.set_values(core_full, mod_full, limit_full)
        self.lbl_full_val.setText(f"Full: {core_full + mod_full} / {limit_full}")
        
        self.bar_medium.set_values(core_medium, mod_medium, limit_medium)
        self.lbl_medium_val.setText(f"Medium: {core_medium + mod_medium} / {limit_medium}")
        
        self.bar_small.set_values(core_small, mod_small, limit_small)
        self.lbl_small_val.setText(f"Small: {core_small + mod_small} / {limit_small}")
        
        self.bar_pointers.set_values(pointer_core, mod_pointers_calculated, pointer_limit)
        
        def format_p(val):
            if val >= 1000000:
                return f"{val / 1000000:.1f}M".replace('.', ',')
            elif val >= 1000:
                return f"{val / 1000:.1f}k".replace('.', ',')
            return str(val)
            
        formatted_total = format_p(total_pointers)
        formatted_limit = format_p(pointer_limit)
        self.lbl_pointers_val.setText(tr_fmt(125, current=formatted_total, limit=formatted_limit))

    def on_profile_selected(self, selected, deselected):
        if getattr(self, '_loading_lookups', False):
            return
        indexes = self.tree_profile.selectionModel().selectedRows()
        has_sel = len(indexes) > 0
        if hasattr(self, 'btn_copy_profile') and self.btn_copy_profile:
            self.btn_copy_profile.setEnabled(has_sel)
        if hasattr(self, 'btn_delete_profile') and self.btn_delete_profile:
            self.btn_delete_profile.setEnabled(has_sel)
            
        # Erst Beschreibung des zuvor ausgewählten Profils sichern
        self.save_profile_description()
            
        if not indexes:
            self.inp_profile_desc.clear()
            self.current_profile_id = None
            self.load_data()
            self.update_activate_button_state()
            return
            
        row = indexes[0].row()
        item = self.profile_model.item(row, 0)
        if item:
            profile_data = item.data(Qt.ItemDataRole.UserRole + 2)
            if profile_data:
                self.inp_profile_desc.setPlainText(profile_data.get("Description") or "")
                self.current_profile_id = profile_data.get("ID")
        
        self.load_data()
        self.update_activate_button_state()

    def load_lookups(self, select_profile_id=None):
        # Kategorien laden
        self.cmb_category.clear()
        for row in get_lookup_data("Categories_LOH", order_by="Position"):
            self.cmb_category.addItem(str(row["Name"]), row["ID"])
        self.cmb_category.setCurrentIndex(-1)
        
        # Bisherige Profil-ID sichern
        prev_profile_id = select_profile_id if select_profile_id is not None else self.current_profile_id
        self._loading_lookups = True
        
        # Profile laden
        self.tree_profile.blockSignals(True)
        self.profile_model.clear()
        self.profile_model.setHorizontalHeaderLabels(["", tr(117), tr(118)])
        if self.profile_model.horizontalHeaderItem(0):
            self.profile_model.horizontalHeaderItem(0).setToolTip(tr(126))
        
        profiles = get_profiles()
        target_row = 0
        for r, p in enumerate(profiles):
            if prev_profile_id is not None and p["ID"] == prev_profile_id:
                target_row = r

            item_active = QStandardItem()
            item_active.setData(p["ID"], Qt.ItemDataRole.UserRole)
            item_active.setData(p, Qt.ItemDataRole.UserRole + 2)
            item_active.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            item_active.setEditable(False)

            item_id = QStandardItem(str(p["ID"]))
            item_id.setData(p["ID"], Qt.ItemDataRole.UserRole)
            item_id.setData(p, Qt.ItemDataRole.UserRole + 2) # store whole profile dict for description
            item_id.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            item_id.setEditable(False)
            
            item_name = QStandardItem(p["Name"])
            item_name.setData(p["ID"], Qt.ItemDataRole.UserRole)
            item_name.setData(p, Qt.ItemDataRole.UserRole + 2)
            item_name.setEditable(False)
            
            self.profile_model.appendRow([item_active, item_id, item_name])
            
        from PySide6.QtWidgets import QHeaderView
        p_header = self.tree_profile.header()
        p_header.setMinimumSectionSize(20)
        p_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.tree_profile.setColumnWidth(0, 28)
        p_header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        p_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        
        has_profiles = len(profiles) > 0
        if hasattr(self, 'btn_copy_profile') and self.btn_copy_profile:
            self.btn_copy_profile.setEnabled(has_profiles)
        if hasattr(self, 'btn_delete_profile') and self.btn_delete_profile:
            self.btn_delete_profile.setEnabled(has_profiles)
            
        if profiles:
            idx = self.profile_model.index(target_row, 0)
            self.tree_profile.setCurrentIndex(idx)
            self.tree_profile.selectionModel().select(
                idx,
                QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows
            )
            item = self.profile_model.item(target_row, 0)
            if item:
                profile_data = item.data(Qt.ItemDataRole.UserRole + 2)
                if profile_data:
                    self.inp_profile_desc.setPlainText(profile_data.get("Description") or "")
                    self.current_profile_id = profile_data.get("ID")
        else:
            self.inp_profile_desc.clear()
            self.current_profile_id = None
            self.load_data()
        self.tree_profile.blockSignals(False)
        self._loading_lookups = False
        self.refresh_profile_highlights()

    def refresh_profile_highlights(self):
        """Aktualisiert die grüne Kennzeichnung und das Aktivierungs-Icon des aktiven Profils in tree_profile."""
        try:
            from Structure.Starfield_LoadOrder_Check import get_active_profile_ids
            active_ids = set(get_active_profile_ids())
        except Exception as e:
            logging.warning(tr_fmt(1592, func="get_active_profile_ids", err=e))  # Fehler bei get_active_profile_ids
            active_ids = set()

        color_active_bg = get_theme_color("STATUS_SUCCESS", "#1F7343")
        color_active_fg = QColor("#FFFFFF")

        for r in range(self.profile_model.rowCount()):
            item_active = self.profile_model.item(r, 0)
            item_id = self.profile_model.item(r, 1)
            item_name = self.profile_model.item(r, 2)
            if not item_active or not item_id or not item_name:
                continue
            p_id = item_active.data(Qt.ItemDataRole.UserRole)
            if p_id in active_ids:
                item_active.setIcon(self.icon_activation)
                item_active.setData(color_active_bg, Qt.ItemDataRole.BackgroundRole)
                item_active.setData(color_active_fg, Qt.ItemDataRole.ForegroundRole)
                item_id.setData(color_active_bg, Qt.ItemDataRole.BackgroundRole)
                item_id.setData(color_active_fg, Qt.ItemDataRole.ForegroundRole)
                item_name.setData(color_active_bg, Qt.ItemDataRole.BackgroundRole)
                item_name.setData(color_active_fg, Qt.ItemDataRole.ForegroundRole)
                tooltip = tr(1593)  # Tooltip Aktives Profil
                item_active.setToolTip(tooltip)
                item_id.setToolTip(tooltip)
                item_name.setToolTip(tooltip)
            else:
                item_active.setIcon(QIcon())
                item_active.setData(None, Qt.ItemDataRole.BackgroundRole)
                item_active.setData(None, Qt.ItemDataRole.ForegroundRole)
                item_id.setData(None, Qt.ItemDataRole.BackgroundRole)
                item_id.setData(None, Qt.ItemDataRole.ForegroundRole)
                item_name.setData(None, Qt.ItemDataRole.BackgroundRole)
                item_name.setData(None, Qt.ItemDataRole.ForegroundRole)
                item_active.setToolTip(None)
                item_id.setToolTip(None)
                item_name.setToolTip(None)

        self.update_activate_button_state(active_ids)

    def update_activate_button_state(self, active_ids=None):
        """Aktualisiert den Zustand der Buttons 'Aktivieren' und 'Einlesen'."""
        from Structure.Environment_Controller import is_game_environment_ready, get_game_environment_status
        env_ready, reason = get_game_environment_status()

        if hasattr(self, 'btn_import_profile') and self.btn_import_profile:
            if not env_ready:
                self.btn_import_profile.setEnabled(False)
                self.btn_import_profile.setToolTip(reason if reason else tr(127))
            else:
                self.btn_import_profile.setEnabled(True)
                self.btn_import_profile.setToolTip("")

        if not hasattr(self, 'btn_activate_profile') or not self.btn_activate_profile:
            return

        if not env_ready:
            self.btn_activate_profile.setEnabled(False)
            self.btn_activate_profile.setToolTip(reason if reason else tr(127))
            return
        else:
            self.btn_activate_profile.setToolTip("")

        selection_model = self.tree_profile.selectionModel()
        indexes = selection_model.selectedRows() if selection_model else []
        if not indexes:
            self.btn_activate_profile.setEnabled(False)
            return

        row = indexes[0].row()
        item = self.profile_model.item(row, 0)
        if not item:
            self.btn_activate_profile.setEnabled(False)
            return

        profile_id = item.data(Qt.ItemDataRole.UserRole)
        if active_ids is None:
            try:
                from Structure.Starfield_LoadOrder_Check import get_active_profile_ids
                active_ids = set(get_active_profile_ids())
            except Exception as e:
                logging.warning(tr_fmt(1592, func="get_active_profile_ids in update_activate_button_state", err=e))  # Fehler bei get_active_profile_ids in update_activate_button_state
                active_ids = set()

        is_already_active = (profile_id in active_ids)
        self.btn_activate_profile.setEnabled(not is_already_active)

    def on_activate_profile(self):
        indexes = self.tree_profile.selectionModel().selectedRows()
        if not indexes:
            self.show_message_box(
                tr(1594),  # Titel Hinweis
                tr(1597),  # Hinweis Profil zur Aktivierung wählen
                QMessageBox.Icon.Information
            )
            return

        row = indexes[0].row()
        item = self.profile_model.item(row, 0)
        if not item:
            return

        profile_id = item.data(Qt.ItemDataRole.UserRole)
        profile_data = item.data(Qt.ItemDataRole.UserRole + 2) or {}
        profile_name = profile_data.get("Name") or tr_fmt(1598, profile_id=profile_id)  # Fallback-Profilname

        success, msg, backup_dir = activate_profile(profile_id, profile_name)
        if success:
            self.refresh_profile_highlights()
            self.show_message_box(tr(1599), msg, QMessageBox.Icon.Information)  # Titel Profil aktiviert
        else:
            self.show_message_box(tr(1600), msg, QMessageBox.Icon.Critical)  # Titel Fehler bei Aktivierung

    def on_import_profile(self):
        from Structure.Environment_Controller import is_game_environment_ready, get_game_environment_status
        if not is_game_environment_ready():
            _, reason = get_game_environment_status()
            self.show_message_box(
                tr(1601),  # Titel Import gesperrt
                tr_fmt(1602, reason=reason),  # Hinweis Import nicht möglich
                QMessageBox.Icon.Warning
            )
            return

        # 1. Vorab-Validierung durchführen, BEVOR wir irgendetwas anzeigen oder anlegen!
        success, result = validate_plugins_for_import()
        if not success:
            if result is not None:
                # Es fehlen Komponenten in der DB!
                self.show_message_box(
                    tr(1603),  # Titel Import abgebrochen
                    tr(1604),  # Hinweis Plugins.txt Abweichungen
                    QMessageBox.Icon.Warning
                )
            else:
                self.show_message_box(
                    tr(1595),  # Titel Fehler
                    tr(1605),  # Fehler beim Einlesen der Plugins.txt
                    QMessageBox.Icon.Critical
                )
            return

        # 2. Wenn alles valide ist, Dialog zur Namens-/Beschreibungs-Erfassung öffnen
        plugins_to_import = result
        dialog = ProfileDialog(self, tr(1606))  # Dialogtitel Profil einlesen
        if dialog.exec() == ProfileDialog.DialogCode.Accepted:
            name, desc = dialog.get_values()
            if not name:
                self.show_message_box(
                    tr(1595),  # Titel Fehler
                    tr(1607),  # Hinweis Profilnamen eingeben
                    QMessageBox.Icon.Warning
                )
                return
                
            new_id = create_profile(name, desc)
            if new_id > 0:
                # 3. Import durchführen (keine weitere Prüfung mehr nötig!)
                if import_plugins_to_profile(new_id, plugins_to_import):
                    self.load_lookups()
                    
                    # Finde und selektiere das neue Profil im Baum
                    for r in range(self.profile_model.rowCount()):
                        item = self.profile_model.item(r, 0)
                        if item and item.data(Qt.ItemDataRole.UserRole) == new_id:
                            self.tree_profile.setCurrentIndex(self.profile_model.index(r, 0))
                            break
                else:
                    self.show_message_box(
                        tr(1595),  # Titel Fehler
                        tr(1608),  # Fehler beim Schreiben der LoadOrder
                        QMessageBox.Icon.Critical
                    )
            else:
                self.show_message_box(
                    tr(1595),  # Titel Fehler
                    tr(1609),  # Fehler beim Erstellen des Profils
                    QMessageBox.Icon.Critical
                )

    def on_copy_profile(self):
        indexes = self.tree_profile.selectionModel().selectedRows()
        if not indexes:
            return
            
        row = indexes[0].row()
        item = self.profile_model.item(row, 0)
        if not item:
            return
            
        source_id = item.data(Qt.ItemDataRole.UserRole)
        profile_data = item.data(Qt.ItemDataRole.UserRole + 2)
        source_name = profile_data.get("Name") or ""
        source_desc = profile_data.get("Description") or ""
        
        dialog = ProfileDialog(
            self,
            tr(1610),  # Dialogtitel Profil kopieren
            tr_fmt(1611, name=source_name),  # Standardname für Profilkopie
            source_desc
        )
        if dialog.exec() == ProfileDialog.DialogCode.Accepted:
            name, desc = dialog.get_values()
            if not name:
                self.show_message_box(
                    tr(1595),  # Titel Fehler
                    tr(1607),  # Hinweis Profilnamen eingeben
                    QMessageBox.Icon.Warning
                )
                return
                
            new_id = copy_profile(source_id, name, desc)
            if new_id > 0:
                self.load_lookups()
                
                # Selektiere das kopierte Profil
                for r in range(self.profile_model.rowCount()):
                    item_r = self.profile_model.item(r, 0)
                    if item_r and item_r.data(Qt.ItemDataRole.UserRole) == new_id:
                        self.tree_profile.setCurrentIndex(self.profile_model.index(r, 0))
                        break
            else:
                self.show_message_box(
                    tr(1595),  # Titel Fehler
                    tr(1612),  # Fehler beim Kopieren des Profils
                    QMessageBox.Icon.Critical
                )

    def on_delete_profile(self):
        indexes = self.tree_profile.selectionModel().selectedRows()
        if not indexes:
            return
            
        row = indexes[0].row()
        item = self.profile_model.item(row, 0)
        if not item:
            return
            
        profile_id = item.data(Qt.ItemDataRole.UserRole)
        profile_data = item.data(Qt.ItemDataRole.UserRole + 2)
        name = profile_data.get("Name") or tr(1613)  # Fallback Unbekannt
        
        reply = self.show_message_box(
            tr(1614),  # Titel Profil löschen
            tr_fmt(1615, name=name),  # Rückfrage Profil unwiderruflich löschen
            QMessageBox.Icon.Question,
            yes_no=True
        )
        
        if reply:
            if delete_profile(profile_id):
                self.show_message_box(
                    tr(1596),  # Titel Erfolg
                    tr_fmt(1616, name=name),  # Meldung Profil gelöscht
                    QMessageBox.Icon.Information
                )
                self.current_profile_id = None
                self.load_lookups()
            else:
                self.show_message_box(
                    tr(1595),  # Titel Fehler
                    tr(1617),  # Fehler beim Löschen des Profils
                    QMessageBox.Icon.Critical
                )

    def load_data(self):
        indexes = self.tree_profile.selectionModel().selectedRows()
        if not indexes:
            profile_id = None
        else:
            row = indexes[0].row()
            item = self.profile_model.item(row, 0)
            profile_id = item.data(Qt.ItemDataRole.UserRole) if item else None
        
        self._loading_data = True
        
        # Signale VOR dem Löschen blockieren, um unendliche rowsRemoved-Rekursionsschleifen zu verhindern!
        self.model.blockSignals(True)
        try:
            self.model.clear()
            
            # UI-Felder im Detailbereich vor dem Neuladen leeren
            self.clear_detail_form()
            
            # Limit-Prüfbalken aktualisieren
            self.update_limit_bars()
            
            if profile_id is None:
                # Header trotzdem setzen, damit die Tabelle hübsch aussieht
                self.model.setHorizontalHeaderLabels([
                    tr(108), tr(109), tr(110), tr(111), tr(112), tr(113), tr(114), tr(115), tr(116)
                ])
                self.apply_column_visibility()
                self.update_sorter_status()
                return

            load_order_data = get_load_order(profile_id)
            
            # Fallback index weights since gravity cleanup
            w_qust = 10.0
            w_dial = 1.0
            w_info = 0.1
            w_cobj = 1.0
            w_furn = 1.0
            w_stat = 1.0
            
            for row_data in load_order_data:
                # Sorter-Position (Spalte 0: Neu)
                sorter_pos = row_data.get("Sorter_Position")
                sorter_pos_str = str(sorter_pos) if sorter_pos is not None else ""
                item_new = QStandardItem(sorter_pos_str)
                item_new.setData(sorter_pos if sorter_pos is not None else 99999, self.SORT_ROLE)
                self.set_row_data(item_new, row_data)
                item_new.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                item_pos = QStandardItem(str(row_data["Position"]))
                item_pos.setData(row_data["Position"], self.SORT_ROLE)
                self.set_row_data(item_pos, row_data)
                item_pos.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                
                item_active = QStandardItem()
                item_active.setCheckable(True)
                item_active.setCheckState(Qt.CheckState.Checked if row_data["Is_Active"] == 1 else Qt.CheckState.Unchecked)
                item_active.setData(row_data["Is_Active"], self.SORT_ROLE)
                
                # Verwende Name_Online, falls nicht vorhanden Name_ContentCatalog
                name = row_data["Name_Online"] or row_data["Name_ContentCatalog"] or ""
                item_name = QStandardItem(name)
                item_name.setData(name, self.SORT_ROLE)
                
                item_master = QStandardItem(row_data["Component_File"] or "")
                item_master.setData(row_data["Component_File"] or "", self.SORT_ROLE)
                
                item_cat = QStandardItem(row_data["Category_Name"] or "")
                item_cat.setData(row_data["Category_Name"] or "", self.SORT_ROLE)
                
                item_classifier = QStandardItem(row_data.get("Category_Classifier_Name") or "")
                item_classifier.setData(row_data.get("Category_Classifier_Name") or "", self.SORT_ROLE)
                
                # Subkategorie (aus Sorter-Ergebnis)
                subcat_name = row_data.get("Sorter_Sub_Category_Name") or ""
                item_subcat = QStandardItem(subcat_name)
                item_subcat.setData(subcat_name, self.SORT_ROLE)
                
                # Beschreibung (Reason aus Sorter-Ergebnis)
                sorter_reason = row_data.get("Sorter_Reason") or ""
                item_desc = QStandardItem(sorter_reason)
                item_desc.setData(sorter_reason, self.SORT_ROLE)
                if sorter_reason:
                    item_desc.setToolTip(sorter_reason)
                
                self.model.appendRow([
                    item_new, item_pos, item_active, item_name, item_master, item_cat, item_classifier, item_subcat, item_desc
                ])
        finally:
            self.model.blockSignals(False)
 
        # Header nach dem Befüllen der Zeilen setzen
        self.model.setHorizontalHeaderLabels([
            tr(108), tr(109), tr(110), tr(111), tr(112), tr(113), tr(114), tr(115), tr(116)
        ])
        
        header = self.table_view.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSortIndicatorShown(True)
        header.setSortIndicator(self._current_sort_col, self._current_sort_order)
        
        item_h_new = self.model.horizontalHeaderItem(self.COL_NEW)
        if item_h_new:
            item_h_new.setToolTip(tr(123))
        item_h_pos = self.model.horizontalHeaderItem(self.COL_POS)
        if item_h_pos:
            item_h_pos.setToolTip(tr(124))
        
        # Spaltenbreiten einrichten
        self.table_view.setColumnWidth(self.COL_NEW, 50)
        self.table_view.setColumnWidth(self.COL_POS, 50)
        self.table_view.setColumnWidth(self.COL_ACTIVE, 60)
        self.table_view.setColumnWidth(self.COL_NAME, 440)
        self.table_view.resizeColumnToContents(self.COL_MASTER)
        self.table_view.resizeColumnToContents(self.COL_CATEGORY)
        self.table_view.resizeColumnToContents(self.COL_CLASSIFIER)
        self.table_view.resizeColumnToContents(self.COL_SUBCAT)
        
        from PySide6.QtWidgets import QHeaderView
        header.setSectionResizeMode(self.COL_CATEGORY, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(self.COL_CLASSIFIER, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(self.COL_SUBCAT, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(self.COL_DESC, QHeaderView.ResizeMode.Stretch)
        
        # Sichtbarkeit der Sorter-Spalten anwenden
        self.apply_column_visibility()
        
        # Sorter- & Classifier-Status aktualisieren
        self.update_sorter_status()
        self.update_classifier_status()
        
        # Falls aktuell eine abweichende Sortierung aktiv ist, diese anwenden
        if self._current_sort_col in (self.COL_NEW, self.COL_POS):
            if self._current_sort_col != self.COL_POS or self._current_sort_order != Qt.SortOrder.AscendingOrder:
                self._is_sorting = True
                try:
                    self.model.setSortRole(self.SORT_ROLE)
                    self.model.sort(self._current_sort_col, self._current_sort_order)
                finally:
                    self._is_sorting = False

        if self.model.rowCount() > 0:
            self.table_view.selectRow(0)
            
        self._loading_data = False

    def clear_detail_form(self):
        """Leert die Eingabefelder im Detail-View."""
        self.current_mod_id = ""
        self.current_mod_data = None
        if hasattr(self, 'inp_classifier_category') and self.inp_classifier_category:
            self.inp_classifier_category.clear()
        if hasattr(self, 'btn_apply_classifier_mod') and self.btn_apply_classifier_mod:
            self.btn_apply_classifier_mod.setEnabled(False)
        self.update_classifier_status()
        self.cmb_category.setCurrentIndex(-1)
        self.inp_name_online.clear()
        self.inp_note.clear()
        if hasattr(self, 'inp_position'):
            self.inp_position.clear()
        
        if hasattr(self, 'tree_requirements') and self.tree_requirements:
            req_model = QStandardItemModel()
            req_model.setHorizontalHeaderLabels([tr(119)])
            self.tree_requirements.setModel(req_model)
            from PySide6.QtWidgets import QHeaderView
            req_header = self.tree_requirements.header()
            req_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)

        if hasattr(self, 'tree_dependencies') and self.tree_dependencies:
            dep_model = QStandardItemModel()
            dep_model.setHorizontalHeaderLabels([tr(119)])
            self.tree_dependencies.setModel(dep_model)
            from PySide6.QtWidgets import QHeaderView
            dep_header = self.tree_dependencies.header()
            dep_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            
        if hasattr(self, 'btn_add_requirement') and self.btn_add_requirement:
            self.btn_add_requirement.setEnabled(False)
        if hasattr(self, 'btn_remove_requirement') and self.btn_remove_requirement:
            self.btn_remove_requirement.setEnabled(False)
            self.btn_remove_requirement.setToolTip("")

    def on_row_selected(self, selected, deselected):
        from Structure.Paths import get_setting
        if not self._loading_data and get_setting("Auto_Save", 0) == 1 and self.current_mod_id:
            self.save_detail_data(reload_table=False)

        self.clear_table_highlights()

        indexes = self.table_view.selectionModel().selectedRows()
        if not indexes:
            self.clear_detail_form()
            return
            
        row_index = indexes[0]
        row = row_index.row()
        
        pos_item = self.model.item(row, self.COL_POS)
        if not pos_item:
            pos_item = self.model.item(row, 0)
        if not pos_item:
            self.clear_detail_form()
            return
            
        row_data = self.get_row_data(pos_item)
        if not row_data or not row_data.get("Mod_ID"):
            self.clear_detail_form()
            return

        self.current_mod_id = str(row_data["Mod_ID"])
        self.current_mod_data = row_data
        try:
            self.mod_selected.emit(int(self.current_mod_id))
        except Exception:
            pass
        self.inp_name_online.setText(row_data.get("Name_Online") or row_data.get("Name_ContentCatalog") or "")
        if hasattr(self, 'inp_position'):
            self.inp_position.setText(str(row_data.get("Position") or ""))
        
        # Classifier-Kategorie setzen
        classifier_name = row_data.get("Category_Classifier_Name") or "---"
        if hasattr(self, 'inp_classifier_category') and self.inp_classifier_category:
            self.inp_classifier_category.setText(classifier_name)
        if hasattr(self, 'btn_apply_classifier_mod') and self.btn_apply_classifier_mod:
            has_classifier = bool(row_data.get("Category_Classifier_ID"))
            self.btn_apply_classifier_mod.setEnabled(has_classifier)

        # Kategorie ComboBox auf den Wert setzen
        self.set_combo_by_data(self.cmb_category, row_data.get("Category_ID"))
        
        self.inp_note.setPlainText(row_data.get("Note") or "")

        # Voraussetzungen laden und in TreeView anzeigen
        requirements = []
        if hasattr(self, 'tree_requirements') and self.tree_requirements:
            req_model = QStandardItemModel()
            req_model.setHorizontalHeaderLabels([tr(119)])
            
            requirements = get_mod_requirements_for_ui(int(self.current_mod_id))
            for req in requirements:
                item_req = QStandardItem(req["Name_Online"])
                item_req.setData(int(req.get("Header_Detection", 0) or 0), Qt.ItemDataRole.UserRole)
                req_model.appendRow([item_req])
                
            self.tree_requirements.setModel(req_model)
            
            from PySide6.QtWidgets import QHeaderView
            req_header = self.tree_requirements.header()
            req_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            
            self.tree_requirements.selectionModel().selectionChanged.connect(self.on_requirements_selection_changed)
            
        # Abhängigkeiten laden und in TreeView anzeigen
        dependencies = []
        if hasattr(self, 'tree_dependencies') and self.tree_dependencies:
            dep_model = QStandardItemModel()
            dep_model.setHorizontalHeaderLabels([tr(119)])
            
            dependencies = get_mod_dependencies_for_ui(int(self.current_mod_id))
            for dep in dependencies:
                item_dep = QStandardItem(dep["Name_Online"])
                dep_model.appendRow([item_dep])
                
            self.tree_dependencies.setModel(dep_model)
            
            from PySide6.QtWidgets import QHeaderView
            dep_header = self.tree_dependencies.header()
            dep_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)

        # Farbliche Hervorhebung in der LoadOrder-Tabelle aktualisieren
        self.update_table_highlights()
            
        if hasattr(self, 'btn_add_requirement') and self.btn_add_requirement:
            self.btn_add_requirement.setEnabled(True)
        if hasattr(self, 'btn_remove_requirement') and self.btn_remove_requirement:
            self.btn_remove_requirement.setEnabled(False)
            self.btn_remove_requirement.setToolTip("")
            
    def set_combo_by_data(self, combo: QComboBox, data_value):
        if data_value is None:
            combo.setCurrentIndex(-1)
            return
        index = combo.findData(data_value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def on_item_changed(self, item):
        """Reagiert auf Aktiv/Inaktiv-Änderungen an der Checkbox."""
        if self._loading_data or getattr(self, "_updating_cascade", False):
            return
            
        if item.column() == self.COL_ACTIVE:
            indexes = self.tree_profile.selectionModel().selectedRows()
            if not indexes:
                return
            row_prof = indexes[0].row()
            item_prof = self.profile_model.item(row_prof, 0)
            profile_id = item_prof.data(Qt.ItemDataRole.UserRole) if item_prof else None
            if profile_id is None:
                return
                
            row = item.row()
            pos_item = self.model.item(row, self.COL_POS)
            if not pos_item or not pos_item.text().isdigit():
                return
                
            position = int(pos_item.text())
            row_data = self.get_row_data(pos_item) or {}
            mod_id = row_data.get("Mod_ID")
            if not mod_id:
                return
            mod_id = int(mod_id)

            is_active = 1 if item.checkState() == Qt.CheckState.Checked else 0
            previous_active = item.data(self.SORT_ROLE)
            if previous_active is not None and is_active == previous_active:
                return  # Reines Styling/Farbaktualisierung (kein Benutzer-Klick auf die Checkbox)
            
            if is_active == 1:
                # Aktivierungskaskade prüfen
                cascade_data = get_cascade_for_mod(mod_id, profile_id)
                if cascade_data.get("requires_dialog"):
                    dlg = Dialog_Mod_Activation_Cascade(self, profile_id=profile_id, target_mod_id=mod_id, cascade_data=cascade_data, mode="ACTIVATE")
                    if dlg.exec():
                        activated_items = dlg.get_activated_positions()
                        self._updating_cascade = True
                        try:
                            pos_to_row = {}
                            for r in range(self.model.rowCount()):
                                p_it = self.model.item(r, self.COL_POS)
                                if p_it and p_it.text().isdigit():
                                    pos_to_row[int(p_it.text())] = r

                            for p_pos, p_mid in activated_items:
                                update_load_order_active(profile_id, p_pos, 1)
                                if p_pos in pos_to_row:
                                    r_idx = pos_to_row[p_pos]
                                    act_it = self.model.item(r_idx, self.COL_ACTIVE)
                                    if act_it:
                                        act_it.setCheckState(Qt.CheckState.Checked)
                                        act_it.setData(1, self.SORT_ROLE)
                        finally:
                            self._updating_cascade = False

                        self.update_limit_bars()
                        self.refresh_profile_highlights()
                        return
                    else:
                        # Abgebrochen: Checkbox ohne DB-Änderung zurücksetzen
                        self._updating_cascade = True
                        try:
                            item.setCheckState(Qt.CheckState.Unchecked)
                        finally:
                            self._updating_cascade = False
                        return
            else:
                # Deaktivierungskaskade prüfen
                cascade_data = get_cascade_for_deactivation(mod_id, profile_id)
                if cascade_data.get("has_dependencies"):
                    dlg = Dialog_Mod_Activation_Cascade(self, profile_id=profile_id, target_mod_id=mod_id, cascade_data=cascade_data, mode="DEACTIVATE")
                    if dlg.exec():
                        deactivated_items = dlg.get_activated_positions()
                        self._updating_cascade = True
                        try:
                            pos_to_row = {}
                            for r in range(self.model.rowCount()):
                                p_it = self.model.item(r, self.COL_POS)
                                if p_it and p_it.text().isdigit():
                                    pos_to_row[int(p_it.text())] = r

                            for p_pos, p_mid in deactivated_items:
                                update_load_order_active(profile_id, p_pos, 0)
                                if p_pos in pos_to_row:
                                    r_idx = pos_to_row[p_pos]
                                    act_it = self.model.item(r_idx, self.COL_ACTIVE)
                                    if act_it:
                                        act_it.setCheckState(Qt.CheckState.Unchecked)
                                        act_it.setData(0, self.SORT_ROLE)
                        finally:
                            self._updating_cascade = False

                        self.update_limit_bars()
                        self.refresh_profile_highlights()
                        return
                    else:
                        # Abgebrochen: Checkbox ohne DB-Änderung zurücksetzen
                        self._updating_cascade = True
                        try:
                            item.setCheckState(Qt.CheckState.Checked)
                        finally:
                            self._updating_cascade = False
                        return

            # Normaler Ablauf ohne Kaskade
            update_load_order_active(profile_id, position, is_active)
            item.setData(is_active, self.SORT_ROLE)
            self.update_limit_bars()
            self.refresh_profile_highlights()

    def on_rows_reordered(self, *args, **kwargs):
        """Wird aufgerufen, wenn Zeilen per Drag'n'Drop verschoben wurden."""
        if self._loading_data or getattr(self, "_is_sorting", False):
            return
        profile_id = self.current_profile_id
        if profile_id is None:
            return

        # Scrollposition und aktuelle Selektion sichern
        v_scrollbar = self.table_view.verticalScrollBar()
        scroll_pos = v_scrollbar.value()
        
        # Verwende die beim Drag-Start im Model gesicherte Mod-ID als Ground Truth,
        # da self.current_mod_id während des internen Löschens/Verschiebens bereits überschrieben wird.
        selected_mod_id = getattr(self.model, "dragged_mod_id", None)
        if not selected_mod_id:
            selected_mod_id = self.current_mod_id

        # Neue Reihenfolge aus dem Model simulieren/aufbauen, um sie zu validieren
        proposed_load_order = []
        for r in range(self.model.rowCount()):
            item_pos = self.model.item(r, self.COL_POS)
            if item_pos:
                row_data = self.get_row_data(item_pos)
                if row_data:
                    proposed_load_order.append(row_data)

        # Validieren vor dem DB-Write
        if selected_mod_id is not None:
            success, error_msg = self.validate_proposed_positions(proposed_load_order, int(selected_mod_id))
            if not success:
                self.load_data()
                # Scrollposition und Selektion wiederherstellen
                if selected_mod_id is not None:
                    for r in range(self.model.rowCount()):
                        item_pos = self.model.item(r, self.COL_POS)
                        if item_pos:
                            row_data = self.get_row_data(item_pos)
                            if row_data and str(row_data.get("Mod_ID")) == str(selected_mod_id):
                                self.table_view.selectRow(r)
                                break
                v_scrollbar.setValue(scroll_pos)
                
                # Zeige die Fehlermeldung erst an, wenn die UI bereits zurückgesetzt wurde
                self.show_message_box(tr(1618), error_msg, QMessageBox.Icon.Warning)  # Titel Ungültige Verschiebung
                return

        self.model.blockSignals(True)
        try:
            positions_to_update = []
            for r in range(self.model.rowCount()):
                item_pos = self.model.item(r, self.COL_POS)
                if item_pos:
                    new_pos = r + 1
                    
                    # Visuelle Zahl in Spalte COL_POS aktualisieren
                    item_pos.setText(str(new_pos))
                    item_pos.setData(new_pos, self.SORT_ROLE)
                    
                    row_data = self.get_row_data(item_pos)
                    if row_data:
                        comp_id = row_data.get("Component_ID")
                        if comp_id is not None:
                            positions_to_update.append((comp_id, new_pos))
                        row_data["Position"] = new_pos
                        self.set_row_data(item_pos, row_data)
                        item_new = self.model.item(r, self.COL_NEW)
                        if item_new:
                            self.set_row_data(item_new, row_data)
            
            # DB mit neuen Positionen in einer einzigen Transaktion updaten
            if positions_to_update:
                success = update_load_order_positions(profile_id, positions_to_update)
                if not success:
                    logging.error(tr_fmt(1619, profile_id=profile_id))  # Fehler beim Aktualisieren der LoadOrder-Positionen
                    self.show_message_box(
                        tr(1620),  # Titel Fehler beim Speichern
                        tr(1621),  # Fehler beim Speichern der LoadOrder
                        QMessageBox.Icon.Critical
                    )
                    return
                
        finally:
            self.model.blockSignals(False)
            
        self._current_sort_col = self.COL_POS
        self._current_sort_order = Qt.SortOrder.AscendingOrder
        
        # UI komplett sauber neu aus der DB laden, um jegliche Glitches/Verschiebungs-Fragmente zu entfernen
        self.load_data()
        
        # Selektion wiederherstellen
        if selected_mod_id is not None:
            for r in range(self.model.rowCount()):
                item_pos = self.model.item(r, self.COL_POS)
                if item_pos:
                    row_data = self.get_row_data(item_pos)
                    if row_data and str(row_data.get("Mod_ID")) == str(selected_mod_id):
                        self.table_view.selectRow(r)
                        break
                        
        # Scrollposition wiederherstellen
        v_scrollbar.setValue(scroll_pos)
        
        self.refresh_profile_highlights()
        self.data_updated.emit()

    def discard_detail_data(self):
        """Verwirft ungespeicherte Änderungen und stellt die Originaldaten wieder her."""
        self._loading_data = True
        try:
            self.on_row_selected(None, None)
        finally:
            self._loading_data = False

    def save_profile_description(self):
        """Speichert die Profilbeschreibung ab, falls sich diese geändert hat."""
        if not hasattr(self, 'current_profile_id') or self.current_profile_id is None:
            return
            
        # Suche das Item in dem profile_model für die aktuelle ID
        target_item = None
        for r in range(self.profile_model.rowCount()):
            item = self.profile_model.item(r, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == self.current_profile_id:
                target_item = item
                break
                
        if not target_item:
            return
            
        profile_data = target_item.data(Qt.ItemDataRole.UserRole + 2)
        old_desc = (profile_data.get("Description") or "") if profile_data else ""
        new_desc = self.inp_profile_desc.toPlainText()
        
        if old_desc != new_desc:
            if update_profile_description(self.current_profile_id, new_desc):
                logging.info(tr_fmt(1622, profile_id=self.current_profile_id))  # Profil-Beschreibung aktualisiert
                if profile_data:
                    profile_data["Description"] = new_desc
                    target_item.setData(profile_data, Qt.ItemDataRole.UserRole + 2)

    def hideEvent(self, event):
        """Speichert die Profilbeschreibung, wenn das Widget ausgeblendet wird."""
        self.save_profile_description()
        super().hideEvent(event)

    def save_detail_data(self, reload_table=True):
        mod_id = self.current_mod_id
        if not mod_id:
            logging.warning(tr(1623))  # Speichern abgebrochen keine Mod-ID
            return False

        category_id = self.cmb_category.currentData()
        note = self.inp_note.toPlainText().strip()

        # Check if anything actually changed in details
        has_changes = False
        if self.current_mod_data:
            has_changes = (
                self.current_mod_data.get("Category_ID") != category_id or
                (self.current_mod_data.get("Note") or "").strip() != note
            )

        # Check if position changed
        pos_changed = False
        new_pos = None
        if self.current_mod_data and self.inp_position.text().strip().isdigit():
            new_pos = int(self.inp_position.text().strip())
            if new_pos != self.current_mod_data.get("Position"):
                pos_changed = True

        if not has_changes and not pos_changed:
            return True # No database write needed!

        success = True
        if has_changes:
            success = update_mod_category_and_note(int(mod_id), category_id, note)
            if success:
                logging.info(tr_fmt(1624, mod_id=mod_id))  # Kategorie und Notiz aktualisiert
                self.data_updated.emit()
                
                # Update cached data in the model
                target_row = -1
                for r in range(self.model.rowCount()):
                    item_col0 = self.model.item(r, 0)
                    if item_col0:
                        data = self.get_row_data(item_col0)
                        if data and str(data.get("Mod_ID")) == str(mod_id):
                            target_row = r
                            break
                            
                if target_row >= 0:
                    item = self.model.item(target_row, 0)
                    original_data = self.get_row_data(item)
                    if original_data:
                        original_data["Category_ID"] = category_id
                        original_data["Note"] = note
                        
                        # Update category name in table column COL_CATEGORY
                        cat_name = ""
                        for i in range(self.cmb_category.count()):
                            if self.cmb_category.itemData(i) == category_id:
                                cat_name = self.cmb_category.itemText(i)
                                break
                        cat_item = self.model.item(target_row, self.COL_CATEGORY)
                        if cat_item:
                            cat_item.setText(cat_name)
                            cat_item.setData(cat_name, self.SORT_ROLE)
                        
                        self.set_row_data(item, original_data)
                        
                        # If this is the currently selected row, update self.current_mod_data
                        selected_indexes = self.table_view.selectionModel().selectedRows()
                        if selected_indexes:
                            row_index = selected_indexes[0]
                            if row_index.row() == target_row:
                                self.current_mod_data = original_data

        if pos_changed and success:
            component_id = self.current_mod_data.get("Component_ID")
            old_pos = self.current_mod_data.get("Position")
            if component_id is not None and old_pos is not None and new_pos is not None:
                self.change_mod_position(component_id, old_pos, new_pos)
                return True

        if success and reload_table:
            # Scrollposition und Selektion sichern
            v_scrollbar = self.table_view.verticalScrollBar()
            scroll_pos = v_scrollbar.value()
            
            selected_indexes = self.table_view.selectionModel().selectedRows()
            if selected_indexes:
                selected_row = selected_indexes[0].row()
            else:
                selected_row = -1
            
            self.load_data()
            
            if selected_row >= 0:
                self.table_view.selectRow(selected_row)
                # Scrollposition wiederherstellen
                v_scrollbar.setValue(scroll_pos)
            return True
        elif not success:
            logging.error(tr_fmt(1625, mod_id=mod_id))  # Fehler beim Speichern der Mod in der DB
            return False

        return True

    def update_category_in_memory(self, mod_id: int, category_id: int, category_name: str):
        """Aktualisiert die Kategorie einer Mod im Speicher (Tabelle und Detail), ohne die Tabelle neu zu laden."""
        for r in range(self.model.rowCount()):
            item_pos = self.model.item(r, self.COL_POS)
            if item_pos:
                row_data = self.get_row_data(item_pos)
                if row_data and str(row_data.get("Mod_ID")) == str(mod_id):
                    row_data["Category_ID"] = category_id
                    row_data["Category_Name"] = category_name
                    self.set_row_data(item_pos, row_data)
                    item_new = self.model.item(r, self.COL_NEW)
                    if item_new:
                        self.set_row_data(item_new, row_data)
                    cat_item = self.model.item(r, self.COL_CATEGORY)
                    if cat_item:
                        cat_item.setText(category_name)
                        cat_item.setData(category_name, self.SORT_ROLE)

        # Wenn diese Mod aktuell im Detailbereich ausgewählt ist, ComboBox synchronisieren
        if self.current_mod_id and str(self.current_mod_id) == str(mod_id):
            if self.current_mod_data:
                self.current_mod_data["Category_ID"] = category_id
                self.current_mod_data["Category_Name"] = category_name
            self.set_combo_by_data(self.cmb_category, category_id)

    def on_apply_classifier_mod_clicked(self):
        """Überträgt die Kategorisierer-Kategorie der ausgewählten Mod in das LOH-Kategorie-Feld."""
        if not self.current_mod_id or not hasattr(self, 'current_mod_data') or not self.current_mod_data:
            return
        classifier_id = self.current_mod_data.get("Category_Classifier_ID")
        if not classifier_id:
            return
            
        self.set_combo_by_data(self.cmb_category, classifier_id)
        self.save_mod_details(reload_table=False)

    def on_apply_classifier_all_clicked(self):
        """Überträgt nach Bestätigung die Kategorisierer-Kategorien für alle installierten Mods."""
        text = tr(1627)  # Rückfrage Kategorisierer-Kategorien übernehmen
        confirmed = self.show_message_box(
            tr(1626),  # Titel Kategorisierer-Kategorien übernehmen
            text,
            icon=QMessageBox.Icon.Question,
            yes_no=True
        )
        if confirmed:
            count = apply_all_classifier_categories()
            if count >= 0:
                saved_mod_id = self.current_mod_id
                self.load_data()
                if saved_mod_id:
                    for r in range(self.model.rowCount()):
                        item = self.model.item(r, self.COL_POS)
                        if item:
                            data = self.get_row_data(item)
                            if data and str(data.get("Mod_ID")) == str(saved_mod_id):
                                self.table_view.selectRow(r)
                                break
                self.show_message_box(
                    tr(1596),  # Titel Erfolg
                    tr_fmt(1628, count=count),  # Bestätigung Kategorisierer-Kategorien übernommen
                    icon=QMessageBox.Icon.Information
                )
            else:
                self.show_message_box(
                    tr(1595),  # Titel Fehler
                    tr(1629),  # Datenbankfehler beim Übernehmen der Kategorien
                    icon=QMessageBox.Icon.Critical
                )

    def change_mod_position(self, component_id, old_pos, new_pos):
        profile_id = self.current_profile_id
        if profile_id is None:
            return
            
        load_order = get_load_order(profile_id)
        if not load_order:
            return
            
        new_pos = max(1, min(new_pos, len(load_order)))
        if old_pos == new_pos:
            return
            
        move_idx = -1
        for i, entry in enumerate(load_order):
            if entry.get("Component_ID") == component_id:
                move_idx = i
                break
                
        if move_idx == -1:
            return
            
        entry_to_move = load_order.pop(move_idx)
        load_order.insert(new_pos - 1, entry_to_move)
        
        # Validieren
        moved_mod_id = entry_to_move.get("Mod_ID")
        if moved_mod_id is not None:
            success, error_msg = self.validate_proposed_positions(load_order, int(moved_mod_id))
            if not success:
                saved_mod_id = self.current_mod_id
                
                # Scrollposition sichern
                v_scrollbar = self.table_view.verticalScrollBar()
                scroll_pos = v_scrollbar.value()
                
                self.load_data()
                # Versuchen, die Selektion wiederherzustellen
                if saved_mod_id:
                    for r in range(self.model.rowCount()):
                        item_pos = self.model.item(r, self.COL_POS)
                        if item_pos:
                            row_data = self.get_row_data(item_pos)
                            if row_data and str(row_data.get("Mod_ID")) == str(saved_mod_id):
                                self.table_view.selectRow(r)
                                break
                
                # Scrollposition wiederherstellen
                v_scrollbar.setValue(scroll_pos)
                
                # Zeige die Fehlermeldung erst an, wenn die UI bereits zurückgesetzt wurde
                self.show_message_box(tr(1618), error_msg, QMessageBox.Icon.Warning)  # Titel Ungültige Verschiebung
                return
        
        positions_to_update = []
        for idx, entry in enumerate(load_order):
            comp_id = entry.get("Component_ID")
            if comp_id is not None:
                positions_to_update.append((comp_id, idx + 1))
                
        if positions_to_update:
            # Scrollposition sichern
            v_scrollbar = self.table_view.verticalScrollBar()
            scroll_pos = v_scrollbar.value()
            
            # Mod-ID vor dem Laden sichern, da load_data() das Detail-Formular leert
            saved_mod_id = self.current_mod_id
            
            update_load_order_positions(profile_id, positions_to_update)
            
            self.load_data()
            self.refresh_profile_highlights()
            
            # Re-select the moved mod
            if saved_mod_id:
                for r in range(self.model.rowCount()):
                    item_pos = self.model.item(r, self.COL_POS)
                    if item_pos:
                        row_data = self.get_row_data(item_pos)
                        if row_data and str(row_data.get("Mod_ID")) == str(saved_mod_id):
                            self.table_view.selectRow(r)
                            idx = self.model.index(r, self.COL_POS)
                            if not self.table_view.rect().contains(self.table_view.visualRect(idx)):
                                self.table_view.scrollTo(idx)
                            else:
                                v_scrollbar.setValue(scroll_pos)
                            break
                        
            self.data_updated.emit()

    def on_pos_up_clicked(self):
        if not self.current_mod_data:
            return
        old_pos = self.current_mod_data.get("Position")
        component_id = self.current_mod_data.get("Component_ID")
        if old_pos is not None and component_id is not None:
            self.change_mod_position(component_id, old_pos, old_pos - 1)

    def on_pos_down_clicked(self):
        if not self.current_mod_data:
            return
        old_pos = self.current_mod_data.get("Position")
        component_id = self.current_mod_data.get("Component_ID")
        if old_pos is not None and component_id is not None:
            self.change_mod_position(component_id, old_pos, old_pos + 1)

    def on_requirements_selection_changed(self, selected, deselected):
        if hasattr(self, 'btn_remove_requirement') and self.btn_remove_requirement:
            selected_rows = self.tree_requirements.selectionModel().selectedRows()
            if not selected_rows:
                self.btn_remove_requirement.setEnabled(False)
                self.btn_remove_requirement.setToolTip("")
                return

            header_detection = selected_rows[0].data(Qt.ItemDataRole.UserRole)
            if header_detection and int(header_detection) == 1:
                self.btn_remove_requirement.setEnabled(False)
                self.btn_remove_requirement.setToolTip(tr(128))
            else:
                self.btn_remove_requirement.setEnabled(True)
                self.btn_remove_requirement.setToolTip(tr(129))

    def on_remove_requirement_clicked(self):
        if not self.current_mod_id:
            return
            
        indexes = self.tree_requirements.selectionModel().selectedRows()
        if not indexes:
            return
            
        # Get the selected requirement mod name and header detection flag
        selected_index = indexes[0]
        header_detection = selected_index.data(Qt.ItemDataRole.UserRole)
        req_name = selected_index.data(Qt.ItemDataRole.DisplayRole)
        if not req_name:
            return

        # Controller-Guard: Verhindern, dass Header-erkannte Voraussetzungen entfernt werden
        if header_detection and int(header_detection) == 1:
            self.show_message_box(
                tr(134),
                tr_fmt(137, req_name=req_name),
                QMessageBox.Icon.Information
            )
            return
            
        reply = self.show_message_box(
            tr(133),
            tr_fmt(136, req_name=req_name),
            QMessageBox.Icon.Question,
            yes_no=True
        )
        
        if reply:
            if delete_mod_requirement(int(self.current_mod_id), req_name):
                # Refresh requirements treeview
                req_model = QStandardItemModel()
                req_model.setHorizontalHeaderLabels([tr(119)])
                
                requirements = get_mod_requirements_for_ui(int(self.current_mod_id))
                for req in requirements:
                    item_req = QStandardItem(req["Name_Online"])
                    item_req.setData(int(req.get("Header_Detection", 0) or 0), Qt.ItemDataRole.UserRole)
                    req_model.appendRow([item_req])
                    
                self.tree_requirements.setModel(req_model)
                self.tree_requirements.selectionModel().selectionChanged.connect(self.on_requirements_selection_changed)
                
                if hasattr(self, 'btn_remove_requirement') and self.btn_remove_requirement:
                    self.btn_remove_requirement.setEnabled(False)
                    self.btn_remove_requirement.setToolTip("")
                    
                # Markierungen in Tabelle aktualisieren
                self.clear_table_highlights()
                dependencies = get_mod_dependencies_for_ui(int(self.current_mod_id))
                self.highlight_requirements_and_dependencies(requirements, dependencies)
            else:
                self.show_message_box(tr(135), tr(138), QMessageBox.Icon.Critical)

    def on_add_requirement_clicked(self):
        if not self.current_mod_id:
            return
            
        dialog = ModSelectionDialog(self, current_mod_id=int(self.current_mod_id), mode=ModSelectionDialog.MODE_REQUIREMENT,
                                    title=tr(58),
                                    header_text=tr(59),
                                    confirm_text=tr(60),
                                    confirm_icon="Icon_Add.svg")
        if dialog.exec() == ModSelectionDialog.DialogCode.Accepted:
            req_mod_id = dialog.get_selected_mod_id()
            if req_mod_id is not None:
                if add_mod_requirement(int(self.current_mod_id), int(req_mod_id)):
                    # Refresh requirements treeview
                    req_model = QStandardItemModel()
                    req_model.setHorizontalHeaderLabels([tr(119)])
                    
                    requirements = get_mod_requirements_for_ui(int(self.current_mod_id))
                    for req in requirements:
                        item_req = QStandardItem(req["Name_Online"])
                        item_req.setData(int(req.get("Header_Detection", 0) or 0), Qt.ItemDataRole.UserRole)
                        req_model.appendRow([item_req])
                        
                    self.tree_requirements.setModel(req_model)
                    self.tree_requirements.selectionModel().selectionChanged.connect(self.on_requirements_selection_changed)
                    
                    if hasattr(self, 'btn_remove_requirement') and self.btn_remove_requirement:
                        self.btn_remove_requirement.setEnabled(False)
                        self.btn_remove_requirement.setToolTip("")
                        
                    # Markierungen in Tabelle aktualisieren
                    self.clear_table_highlights()
                    dependencies = get_mod_dependencies_for_ui(int(self.current_mod_id))
                    self.highlight_requirements_and_dependencies(requirements, dependencies)
                else:
                    self.show_message_box(tr(135), tr(139), QMessageBox.Icon.Critical)

    def on_analysis_clicked(self):
        """Öffnet das Mod-Analyse-Dockfenster für die aktuelle Mod."""
        if self.current_mod_id:
            try:
                self.analysis_requested.emit(int(self.current_mod_id))
            except Exception:
                pass

    def clear_table_highlights(self):
        """Setzt die Hintergrund- und Textfarben aller zuvor markierten Tabellenzeilen zurück."""
        for r in range(self.model.rowCount()):
            item_check = self.model.item(r, self.COL_POS) or self.model.item(r, 0)
            if item_check and item_check.data(Qt.ItemDataRole.BackgroundRole) is not None:
                for c in range(self.model.columnCount()):
                    if c == self.COL_NEW:
                        continue
                    cell = self.model.item(r, c)
                    if cell:
                        cell.setData(None, Qt.ItemDataRole.BackgroundRole)
                        cell.setData(None, Qt.ItemDataRole.ForegroundRole)
        self.highlighted_rows.clear()

    def _apply_row_color(self, row, bg_color, fg_color):
        """Färbt alle Zellen einer Tabellenzeile ein und merkt sich die Zeile zur späteren Rücksetzung."""
        self.highlighted_rows.append(row)
        for c in range(self.model.columnCount()):
            if c == self.COL_NEW:
                continue
            item = self.model.item(row, c)
            if item:
                item.setData(bg_color, Qt.ItemDataRole.BackgroundRole)
                item.setData(fg_color, Qt.ItemDataRole.ForegroundRole)

    def on_dynamic_mode_changed(self, index):
        """Reagiert auf die Umschaltung des Dynamik-Dropdowns und aktualisiert sofort die Zeilenmarkierung."""
        self.update_table_highlights()

    def update_table_highlights(self):
        """Aktualisiert die farbliche Hervorhebung der Tabelle basierend auf dem gewählten Dynamik-Modus."""
        self.clear_table_highlights()

        if not self.current_mod_id:
            return

        mode_idx = 0
        if hasattr(self, 'cmb_dynamic_mode') and self.cmb_dynamic_mode:
            mode_idx = self.cmb_dynamic_mode.currentIndex()

        try:
            mod_id_int = int(self.current_mod_id)
        except (ValueError, TypeError):
            return

        req_list = get_mod_requirements_for_ui(mod_id_int)
        dep_list = get_mod_dependencies_for_ui(mod_id_int)
        req_ids = {int(req["ID"]) for req in req_list if "ID" in req}
        dep_ids = {int(dep["ID"]) for dep in dep_list if "ID" in dep}

        color_req_bg = get_theme_color("ROW_HIGHLIGHT_REQ_BG", "#C72138")
        color_req_fg = get_theme_color("ROW_HIGHLIGHT_REQ_FG", "#FFFFFF")
        color_dep_bg = get_theme_color("ROW_HIGHLIGHT_DEP_BG", "#1F7343")
        color_dep_fg = get_theme_color("ROW_HIGHLIGHT_DEP_FG", "#FFFFFF")

        color_conflict_type3_bg = get_theme_color("ROW_HIGHLIGHT_CONFLICT_3_BG", "#C72138")
        color_conflict_type3_fg = get_theme_color("ROW_HIGHLIGHT_CONFLICT_3_FG", "#FFFFFF")
        color_conflict_type2_bg = get_theme_color("ROW_HIGHLIGHT_CONFLICT_2_BG", "#E06236")
        color_conflict_type2_fg = get_theme_color("ROW_HIGHLIGHT_CONFLICT_2_FG", "#FFFFFF")
        color_conflict_type1_bg = get_theme_color("ROW_HIGHLIGHT_CONFLICT_1_BG", "#D7A64B")
        color_conflict_type1_fg = get_theme_color("ROW_HIGHLIGHT_CONFLICT_1_FG", "#000000")
        color_conflict_resolved_bg = get_theme_color("ROW_HIGHLIGHT_CONFLICT_RESOLVED_BG", "#1F7343")
        color_conflict_resolved_fg = get_theme_color("ROW_HIGHLIGHT_CONFLICT_RESOLVED_FG", "#FFFFFF")

        if mode_idx == 0:
            if not req_ids and not dep_ids:
                return
            for r in range(self.model.rowCount()):
                item_pos = self.model.item(r, self.COL_POS)
                if not item_pos:
                    continue
                row_data = self.get_row_data(item_pos)
                if not row_data or not row_data.get("Mod_ID"):
                    continue
                row_mod_id = int(row_data["Mod_ID"])
                bg_color = None
                fg_color = None
                if row_mod_id in req_ids:
                    bg_color = color_req_bg
                    fg_color = color_req_fg
                elif row_mod_id in dep_ids:
                    bg_color = color_dep_bg
                    fg_color = color_dep_fg
                if bg_color:
                    self._apply_row_color(r, bg_color, fg_color)

        elif mode_idx == 1:
            conflicts = get_mod_conflicts_for_ui(mod_id_int)
            if not conflicts:
                return
            for r in range(self.model.rowCount()):
                item_pos = self.model.item(r, self.COL_POS)
                if not item_pos:
                    continue
                row_data = self.get_row_data(item_pos)
                if not row_data or not row_data.get("Mod_ID"):
                    continue
                row_mod_id = int(row_data["Mod_ID"])
                if row_mod_id in conflicts:
                    severity = conflicts[row_mod_id]
                    if severity == "rot":
                        bg_color = color_conflict_type3_bg
                        fg_color = color_conflict_type3_fg
                    elif severity == "orange":
                        bg_color = color_conflict_type2_bg
                        fg_color = color_conflict_type2_fg
                    elif severity == "gelb":
                        bg_color = color_conflict_type1_bg
                        fg_color = color_conflict_type1_fg
                    elif severity == "gruen":
                        bg_color = color_conflict_resolved_bg
                        fg_color = color_conflict_resolved_fg
                    else:
                        bg_color = color_conflict_type2_bg
                        fg_color = color_conflict_type2_fg
                    self._apply_row_color(r, bg_color, fg_color)

        elif mode_idx == 2:
            req_conflicts, dep_conflicts = get_mod_conflict_avoidance_for_ui(mod_id_int)
            for r in range(self.model.rowCount()):
                item_pos = self.model.item(r, self.COL_POS)
                if not item_pos:
                    continue
                row_data = self.get_row_data(item_pos)
                if not row_data or not row_data.get("Mod_ID"):
                    continue
                row_mod_id = int(row_data["Mod_ID"])
                bg_color = None
                fg_color = None
                if row_mod_id in req_conflicts:
                    bg_color = color_req_bg
                    fg_color = color_req_fg
                elif row_mod_id in dep_conflicts:
                    bg_color = color_dep_bg
                    fg_color = color_dep_fg
                if bg_color:
                    self._apply_row_color(r, bg_color, fg_color)

    def highlight_requirements_and_dependencies(self, req_list=None, dep_list=None):
        """Aktualisiert die Tabellenmarkierungen gemäß aktuellem Dynamik-Modus."""
        self.update_table_highlights()

    def validate_proposed_positions(self, proposed_list, moved_mod_id):
        """
        Prüft, ob die vorgeschlagene Verschiebung von moved_mod_id dessen Voraussetzungen
        oder abhängige Mods verletzt.
        Gibt (True, "") zurück, wenn alles ok ist, andernfalls (False, "Fehlermeldung").
        """
        if moved_mod_id is None:
            return True, ""

        moved_id = int(moved_mod_id)
        mod_min_pos = {}
        mod_max_pos = {}
        mod_names = {}
        
        for index, entry in enumerate(proposed_list):
            m_id = entry.get("Mod_ID")
            if m_id is not None:
                m_id = int(m_id)
                pos = index + 1
                if m_id not in mod_min_pos:
                    mod_min_pos[m_id] = pos
                mod_max_pos[m_id] = pos
                if m_id not in mod_names:
                    mod_names[m_id] = entry.get("Name_Online") or entry.get("Name_ContentCatalog") or tr(1613)  # Fallback Mod-Name Unbekannt

        moved_min = mod_min_pos.get(moved_id)
        moved_max = mod_max_pos.get(moved_id)
        moved_name = mod_names.get(moved_id, tr(1613))  # Fallback verschobene Mod Unbekannt

        if moved_min is None or moved_max is None:
            return True, ""

        from Structure.Database import get_mod_requirements_for_ui, get_mod_dependencies_for_ui

        # 1. Prüfen, ob moved_mod_id vor eine benötigte Voraussetzung geschoben wurde
        reqs = get_mod_requirements_for_ui(moved_id)
        for req in reqs:
            req_id = int(req["ID"])
            if req_id in mod_max_pos:
                req_max = mod_max_pos[req_id]
                if req_max >= moved_min:
                    req_name = mod_names.get(req_id, req.get("Name_Online") or tr(1613))  # Fallback Voraussetzung Unbekannt
                    return False, tr_fmt(1630, moved_name=moved_name, req_name=req_name)  # Fehler Verschiebung vor Voraussetzung

        # 2. Prüfen, ob moved_mod_id hinter einen davon abhängigen Mod geschoben wurde
        deps = get_mod_dependencies_for_ui(moved_id)
        for dep in deps:
            dep_id = int(dep["ID"])
            if dep_id in mod_min_pos:
                dep_min = mod_min_pos[dep_id]
                if moved_max >= dep_min:
                    dep_name = mod_names.get(dep_id, dep.get("Name_Online") or tr(1613))  # Fallback Abhängigkeit Unbekannt
                    return False, tr_fmt(1631, moved_name=moved_name, dep_name=dep_name)  # Fehler Verschiebung hinter Abhängigkeit

        return True, ""

    def update_sorter_status(self):
        """Aktualisiert das Datumsfeld des letzten Sorter-Laufs und schaltet Aktions-Buttons frei."""
        exec_info = get_script_last_execution("LoadOrder_Sorter.py")
        if exec_info and exec_info.get("Time_End"):
            date_val = exec_info.get("Date") or ""
            time_val = exec_info.get("Time_End") or ""
            if "-" in date_val:
                p = date_val.split("-")
                if len(p) == 3:
                    date_val = f"{p[2]}.{p[1]}.{p[0]}"
            display_str = f"{date_val} {time_val}".strip()
        else:
            display_str = "---"
            
        if hasattr(self, 'inp_sorter_last_update') and self.inp_sorter_last_update:
            self.inp_sorter_last_update.setText(display_str)
            
        has_results = has_sorter_results()
        if hasattr(self, 'btn_apply_sorter_profile') and self.btn_apply_sorter_profile:
            self.btn_apply_sorter_profile.setEnabled(has_results and self.current_profile_id is not None)
        if hasattr(self, 'btn_apply_sorter_all') and self.btn_apply_sorter_all:
            self.btn_apply_sorter_all.setEnabled(has_results)

    def update_classifier_status(self):
        """Aktualisiert die Aktivierungssteuerung der Classifier-Aktionsbuttons."""
        has_classifier = has_classifier_categories()
        if hasattr(self, 'btn_apply_classifier_all') and self.btn_apply_classifier_all:
            self.btn_apply_classifier_all.setEnabled(has_classifier)

    def on_toggle_sorter_columns(self, checked: bool):
        """Wird ausgelöst, wenn die Checkbox 'anzeigen' im Sorter-Bereich getoggelt wird."""
        self.apply_column_visibility()
        
        # Wenn ausgeblendet wird, automatisch wieder auf Pos. aufsteigend sortieren
        if not checked:
            self._current_sort_col = self.COL_POS
            self._current_sort_order = Qt.SortOrder.AscendingOrder
            
            header = self.table_view.horizontalHeader()
            header.setSortIndicatorShown(True)
            header.setSortIndicator(self.COL_POS, Qt.SortOrder.AscendingOrder)
            
            self.clear_table_highlights()
            selected_mod_id = self.current_mod_id
            
            self._is_sorting = True
            try:
                self.model.setSortRole(self.SORT_ROLE)
                self.model.sort(self.COL_POS, Qt.SortOrder.AscendingOrder)
            finally:
                self._is_sorting = False
                
            self._restore_selection_and_highlights(selected_mod_id)

    def apply_column_visibility(self):
        """Steuert das Ein-/Ausblenden der zusätzlichen Sorter-Spalten (Neu, Subkategorie, Beschreibung)."""
        show = False
        if hasattr(self, 'chk_sorter_show_columns') and self.chk_sorter_show_columns:
            show = self.chk_sorter_show_columns.isChecked()
            
        self.table_view.setColumnHidden(self.COL_NEW, not show)
        self.table_view.setColumnHidden(self.COL_SUBCAT, not show)
        self.table_view.setColumnHidden(self.COL_DESC, not show)

    def on_apply_sorter_profile_clicked(self):
        """Überträgt die berechneten Sorter-Positionen auf das aktuell ausgewählte Profil."""
        if self.current_profile_id is None:
            self.show_message_box(
                tr(1594),  # Titel Hinweis
                tr(1632),  # Hinweis Profil auswählen
                QMessageBox.Icon.Information
            )
            return
            
        success, count, msg = apply_sorter_to_profile(self.current_profile_id)
        if success:
            self.load_data()
            self.refresh_profile_highlights()
            self.show_message_box(
                tr(1596),  # Titel Erfolg
                tr_fmt(1633, count=count),  # Bestätigung Sorter für aktuelles Profil
                QMessageBox.Icon.Information
            )
            self.data_updated.emit()
        else:
            self.show_message_box(
                tr(1595),  # Titel Fehler
                tr_fmt(1634, msg=msg),  # Fehler Sorter für aktuelles Profil
                QMessageBox.Icon.Critical
            )

    def on_apply_sorter_all_clicked(self):
        """Überträgt die berechneten Sorter-Positionen nach Bestätigung auf alle Profile."""
        prereqs = check_sorter_prerequisites()
        if prereqs.get("inactive_mods_in_load_order", 0) > 0:
            self.show_message_box(
                tr(1595),  # Titel Fehler
                tr(1635),  # Hinweis inaktive Mods in Ladereihenfolge
                QMessageBox.Icon.Critical
            )
            return

        reply = self.show_message_box(
            tr(1636),  # Titel Sortierung auf alle Profile anwenden
            tr(1637),  # Rückfrage Sortierung auf alle Profile anwenden
            QMessageBox.Icon.Question,
            yes_no=True
        )
        if not reply:
            return
            
        success, prof_count, item_count, msg = apply_sorter_to_all_profiles()
        if success:
            self.load_data()
            self.refresh_profile_highlights()
            self.show_message_box(
                tr(1596),  # Titel Erfolg
                tr_fmt(1638, prof_count=prof_count, item_count=item_count),  # Bestätigung Sorter für alle Profile
                QMessageBox.Icon.Information
            )
            self.data_updated.emit()
        else:
            self.show_message_box(
                tr(1595),  # Titel Fehler
                tr_fmt(1639, msg=msg),  # Fehler Sorter für alle Profile
                QMessageBox.Icon.Critical
            )

    def _restore_selection_and_highlights(self, selected_mod_id):
        """Stellt nach einer Sortierung die Selektion der Mod-Zeile wieder her und aktualisiert Markierungen."""
        if not selected_mod_id:
            return
            
        found_row = None
        for r in range(self.model.rowCount()):
            item_pos = self.model.item(r, self.COL_POS)
            if item_pos:
                row_data = self.get_row_data(item_pos)
                if row_data and str(row_data.get("Mod_ID")) == str(selected_mod_id):
                    found_row = r
                    break

        if found_row is not None:
            current_selected_rows = self.table_view.selectionModel().selectedRows()
            current_row = current_selected_rows[0].row() if current_selected_rows else -1
            
            if current_row == found_row:
                # Da derselbe Zeilenindex selektiert bleibt, feuert selectionChanged nicht.
                # Markierungen an den neuen Positionen daher explizit aktualisieren.
                try:
                    mod_id_int = int(selected_mod_id)
                    requirements = get_mod_requirements_for_ui(mod_id_int)
                    dependencies = get_mod_dependencies_for_ui(mod_id_int)
                    self.highlight_requirements_and_dependencies(requirements, dependencies)
                except Exception as e:
                    logging.warning(tr_fmt(1640, err=e))  # Warnung Markierungen nach Sortierung nicht aktualisierbar
            else:
                self.table_view.selectRow(found_row)

    def on_header_section_clicked(self, logical_index: int):
        """
        Ermöglicht das Sortieren der Tabelle per Klick auf die Spaltenüberschrift,
        jedoch AUSSCHLIESSLICH für die Spalten 'Neu' (COL_NEW) und 'Pos.' (COL_POS).
        Klicks auf andere Spaltenüberschriften werden ignoriert.
        """
        if logical_index not in (self.COL_NEW, self.COL_POS):
            # Sortier-Indikator auf der aktiven Spalte belassen
            header = self.table_view.horizontalHeader()
            header.setSortIndicator(self._current_sort_col, self._current_sort_order)
            return

        if self._current_sort_col == logical_index:
            # Gleiche Spalte erneut angeklickt -> Richtung umkehren
            if self._current_sort_order == Qt.SortOrder.AscendingOrder:
                self._current_sort_order = Qt.SortOrder.DescendingOrder
            else:
                self._current_sort_order = Qt.SortOrder.AscendingOrder
        else:
            # Neue Spalte angeklickt -> standardmäßig aufsteigend beginnen
            self._current_sort_col = logical_index
            self._current_sort_order = Qt.SortOrder.AscendingOrder

        header = self.table_view.horizontalHeader()
        header.setSortIndicatorShown(True)
        header.setSortIndicator(logical_index, self._current_sort_order)

        # Bei Sortierung nach Spalte Neu sicherstellen, dass unberechnete Mods am Ende bleiben
        if logical_index == self.COL_NEW:
            fallback = 999999 if self._current_sort_order == Qt.SortOrder.AscendingOrder else -1
            for r in range(self.model.rowCount()):
                it = self.model.item(r, self.COL_NEW)
                if it:
                    data = self.get_row_data(it)
                    s_pos = data.get("Sorter_Position") if data else None
                    it.setData(s_pos if s_pos is not None else fallback, self.SORT_ROLE)

        # Bestehende Markierungen vor der Umsortierung komplett zurücksetzen
        self.clear_table_highlights()

        # Aktuelle Selektion merken
        selected_mod_id = self.current_mod_id

        self._is_sorting = True
        try:
            self.model.setSortRole(self.SORT_ROLE)
            self.model.sort(logical_index, self._current_sort_order)
        finally:
            self._is_sorting = False

        # Selektion wiederherstellen und Markierungen an neuer Position frisch setzen
        self._restore_selection_and_highlights(selected_mod_id)

    def get_selected_row_viewport_offset(self) -> int:
        """Gibt den relativen Zeilenabstand der ausgewählten Zeile zur oberen Kante des sichtbaren Viewports zurück."""
        indexes = self.table_view.selectionModel().selectedRows()
        if not indexes:
            return 0
        row = indexes[0].row()
        vscroll = self.table_view.verticalScrollBar().value()
        return max(0, row - vscroll)

    def select_mod_by_id(self, mod_id: int | str, offset_from_top: int = None) -> bool:
        """Wählt eine Mod anhand ihrer Mod-ID aus und passt optional die Scrollposition an."""
        if not mod_id or not hasattr(self, 'model') or not self.model:
            return False
        target_mod_id = str(mod_id)
        found_row = None
        for r in range(self.model.rowCount()):
            item_pos = self.model.item(r, self.COL_POS)
            if item_pos:
                row_data = self.get_row_data(item_pos)
                if row_data and str(row_data.get("Mod_ID")) == target_mod_id:
                    found_row = r
                    break
        if found_row is not None:
            self.table_view.selectRow(found_row)
            if offset_from_top is not None:
                vscroll = max(0, found_row - offset_from_top)
                self.table_view.verticalScrollBar().setValue(vscroll)
            else:
                from PySide6.QtWidgets import QAbstractItemView
                self.table_view.scrollTo(self.model.index(found_row, self.COL_NAME), QAbstractItemView.ScrollHint.EnsureVisible)
            return True
        return False

