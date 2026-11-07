import os
import sqlite3
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QCheckBox, 
    QTableView, QHeaderView, QStackedWidget
)
from PySide6.QtCore import Qt, QFile, QSortFilterProxyModel
from PySide6.QtGui import QStandardItemModel, QStandardItem, QColor, QFont
from PySide6.QtUiTools import QUiLoader

from Structure.Paths import APP_ROOT, DB_FILE, get_setting
from Structure.Controls.LOH_Control_HeaderView import LOH_Control_HeaderView
from Structure.Controls.LOH_Control_TileView import LOH_Control_TileView
from Structure.Controls.LOH_Control_SectionResizeGrip import LOH_Control_SectionResizeGrip
from Structure.GUI.Widget_ConflictCard import Widget_ConflictCard
from Structure.GUI.UI_Theme import get_theme_color, get_theme_color_hex
from Structure.GUI.UI_Utils import format_tooltip_text
from Structure.Language_Manager import get_language_manager, tr, tr_fmt

CONFLICT_TYPES = {
    0: "Kein",
    1: "Tolerabel",
    2: "Normal",
    3: "Kritisch",
}


class HexNumericStandardItem(QStandardItem):
    """
    Benutzerdefiniertes Tabellen-Item für FormIDs:
    Zeigt die FormID als Hexadezimal-String (0x0012ABCD) an,
    sortiert aber numerisch nach dem Roh-Integer.
    """
    def __init__(self, num_val):
        if num_val is not None:
            text = f"0x{int(num_val):08X}"
            super().__init__(text)
            self.setData(int(num_val), Qt.ItemDataRole.UserRole)
        else:
            super().__init__("-")
            self.setData(-1, Qt.ItemDataRole.UserRole)
        self.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

    def __lt__(self, other):
        val_self = self.data(Qt.ItemDataRole.UserRole)
        val_other = other.data(Qt.ItemDataRole.UserRole)
        if val_self is not None and val_other is not None:
            return val_self < val_other
        return super().__lt__(other)


class ConflictsSortProxyModel(QSortFilterProxyModel):
    """
    Benutzerdefiniertes Sortier-Proxy-Modell für die Konflikttabelle:
    - Numerische Sortierung für Typ (Spalte 0), FormID (3), Zell-FormID (5), Base-FormID (7).
    - Begründung (Spalte 9) ist von der Sortierung ausgeschlossen.
    - Alle übrigen Spalten (1, 2, 4, 6, 8) werden regulär sortiert.
    """
    def lessThan(self, left, right):
        col = left.column()
        if col in (0, 3, 5, 7):
            val_l = left.data(Qt.ItemDataRole.UserRole)
            val_r = right.data(Qt.ItemDataRole.UserRole)
            if val_l is not None and val_r is not None:
                return val_l < val_r
        return super().lessThan(left, right)

    def sort(self, column, order=Qt.SortOrder.AscendingOrder):
        if column == 9:  # Begründung nicht sortierbar
            return
        super().sort(column, order)


class Section_Mod_Statistics_Conflicts(QWidget):
    """
    Abschnitt 'Konflikte':
    Zeigt die kollidierenden Datensätze zwischen der Hauptmod und der gewählten Vergleichsmod
    (bzw. über alle Mods, falls keine Vergleichsmod gewählt ist) an:
    - Wahlweise in der etablierten Tabellenansicht mit LOH_Control_HeaderView
    - Oder in der performanten, virtualisierten Kachelansicht (LOH_Control_TileView mit Widget_ConflictCard)
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.current_main_mod_id = None
        self.current_comp_mod_id = None
        self._last_table_height = 350

        loader = QUiLoader()
        ui_file_path = os.path.join(APP_ROOT, "Structure", "GUI", "Section_Mod_Statistics_Conflicts.ui")
        ui_file = QFile(ui_file_path)
        ui_file.open(QFile.ReadOnly)
        self.ui = loader.load(ui_file, self)
        ui_file.close()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self.ui)

        # Manueller LOH_Control_SectionResizeGrip am unteren Sektionsrand
        self.resize_grip = LOH_Control_SectionResizeGrip(
            target_widget=self,
            min_height=350,
            max_height=800,
            default_height=398,
            parent=self
        )
        self.resize_grip.height_changed.connect(self._on_table_height_changed)
        layout.addWidget(self.resize_grip)
        self.setFixedHeight(398)

        # UI-Elemente referenzieren
        self.lbl_stats = self.ui.findChild(QLabel, "lbl_stats")
        self.chk_show_type_0 = self.ui.findChild(QCheckBox, "chk_show_type_0")
        self.chk_tile_view = self.ui.findChild(QCheckBox, "chk_tile_view")
        self.stacked_views = self.ui.findChild(QStackedWidget, "stacked_views")
        self.table_conflicts = self.ui.findChild(QTableView, "table_conflicts")
        self.layout_tiles_page = self.ui.findChild(QVBoxLayout, "layout_tiles_page")

        if self.chk_show_type_0:
            self.chk_show_type_0.stateChanged.connect(self.on_toggle_type_0)

        if self.chk_tile_view:
            self.chk_tile_view.stateChanged.connect(self.on_toggle_view_mode)

        # Universelle LOH_Control_TileView in Page 1 einbetten
        self.tile_view = LOH_Control_TileView(
            card_class=Widget_ConflictCard,
            tile_width=315,
            card_height=300,
            tile_spacing=8,
            buffer_count=8,
            parent=self
        )
        self.tile_view.setFixedHeight(328)
        if self.layout_tiles_page:
            self.layout_tiles_page.addWidget(self.tile_view)

        # Tabellenmodell & Proxy
        self.headers = [
            tr(399), tr(400), tr(401),
            tr(402), tr(403), tr(404),
            tr(405), tr(406), tr(407),
            tr(408)
        ]
        self.model = QStandardItemModel(self)
        self.model.setHorizontalHeaderLabels(self.headers)

        self.proxy_model = ConflictsSortProxyModel(self)
        self.proxy_model.setSourceModel(self.model)

        if self.table_conflicts:
            self.table_conflicts.setModel(self.proxy_model)
            self.table_conflicts.setMinimumHeight(240)
            self.table_conflicts.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
            self.table_conflicts.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
            self.table_conflicts.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
            self.table_conflicts.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
            self.table_conflicts.setSelectionMode(QTableView.SelectionMode.SingleSelection)
            self.table_conflicts.setAlternatingRowColors(True)
            self.table_conflicts.setSortingEnabled(True)
            self.table_conflicts.verticalHeader().setVisible(False)
            self.table_conflicts.verticalHeader().setMinimumSectionSize(20)
            self.table_conflicts.verticalHeader().setDefaultSectionSize(28)

            header = LOH_Control_HeaderView(self.table_conflicts)
            self.table_conflicts.setHorizontalHeader(header)
            header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            header.setSortIndicatorShown(True)
            header.set_column_rule(0, min_width=95, default_width=95, stretch_factor=0)                         # Typ
            header.set_column_rule(1, min_width=180, default_width=220, stretch_factor=0)                       # Prüfschritt
            header.set_column_rule(2, min_width=65, default_width=65, stretch_factor=0)                         # Signatur
            header.set_column_rule(3, min_width=105, default_width=105, stretch_factor=0)                       # FormID
            header.set_column_rule(4, min_width=160, default_width=180, stretch_factor=0)                       # Name
            header.set_column_rule(5, min_width=105, default_width=105, stretch_factor=0)                       # Zell-FormID
            header.set_column_rule(6, min_width=140, default_width=160, stretch_factor=0)                       # Zell-Name
            header.set_column_rule(7, min_width=105, default_width=105, stretch_factor=0)                       # Base-FormID
            header.set_column_rule(8, min_width=140, default_width=160, stretch_factor=0)                       # Base-Name
            header.set_column_rule(9, min_width=500, default_width=500, stretch_factor=1, cap_to_content=False) # Begründung
            header.apply_initial_widths()

        # Einstellungs-Präferenz prüfen ("Kachelanzeige in Abschnitt Konflikte bevorzugen")
        prefer_tiles = get_setting("Prefer_Conflict_Tiles", False)
        if prefer_tiles and self.chk_tile_view:
            self.chk_tile_view.setChecked(True)

        self.retranslate_ui()
        get_language_manager().language_changed.connect(self.retranslate_ui)

    def _on_table_height_changed(self, new_h: int):
        """Merkt sich die vom Benutzer gezogene Sektionshöhe für die Tabellenansicht."""
        self._last_table_height = new_h

    def set_mod(self, mod_id: int):
        """Wird aufgerufen, wenn die Hauptmod im Fenster gewechselt wird."""
        self.current_main_mod_id = int(mod_id) if mod_id is not None else None
        self.load_conflicts()

    def set_main_mod(self, mod_id: int):
        """Setzt die Hauptmod."""
        self.set_mod(mod_id)

    def set_comp_mod(self, comp_id: int):
        """Wird aufgerufen, wenn die Vergleichsmod im Vergleichsabschnitt geändert wird."""
        self.current_comp_mod_id = int(comp_id) if comp_id is not None else None
        self.load_conflicts()

    def on_toggle_type_0(self, state):
        """Aktualisiert die Tabelle beim Umschalten der Typ-0-Checkbox."""
        self.load_conflicts()

    def on_toggle_view_mode(self, state):
        """Schaltet zwischen Tabelle (Index 0) und Kachelansicht (Index 1) um."""
        if self.stacked_views:
            is_tile = self.chk_tile_view.isChecked() if self.chk_tile_view else False
            self.stacked_views.setCurrentIndex(1 if is_tile else 0)
            if is_tile:
                # Kachelansicht: Zieher ausblenden und Sektion fest auf Standardhöhe fixieren (kein Freiraum)
                if hasattr(self, "resize_grip"):
                    self.resize_grip.setVisible(False)
                self.setFixedHeight(398)
                if hasattr(self, "tile_view"):
                    self.tile_view._sync_content_height()
                    self.tile_view._update_visible_window(force=True)
            else:
                # Tabellenansicht: Zieher einblenden und gemerkte/aktuelle Höhe wiederherstellen
                if hasattr(self, "resize_grip"):
                    self.resize_grip.setVisible(True)
                self.setFixedHeight(getattr(self, "_last_table_height", 350))

    def load_conflicts(self):
        """Lädt die Konflikte aus der Datenbank und befüllt Tabelle und Kacheln."""
        if self.current_main_mod_id is None:
            self.clear()
            return

        show_zero = self.chk_show_type_0.isChecked() if self.chk_show_type_0 else False

        conn = None
        try:
            conn = sqlite3.connect(DB_FILE)
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()

            # Prüfen, ob Tabelle Mods_Conflicts existiert
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='Mods_Conflicts'")
            if not cur.fetchone():
                if self.lbl_stats:
                    self.lbl_stats.setText("Kollidierende Datensätze (Tabelle Mods_Conflicts fehlt)")
                return

            main_name = self._get_mod_name(cur, self.current_main_mod_id)
            comp_name = self._get_mod_name(cur, self.current_comp_mod_id) if self.current_comp_mod_id else None

            # SQL-Bedingung aufbauen
            if self.current_comp_mod_id is not None:
                where_pair = "((Mod_ID_A = ? AND Mod_ID_B = ?) OR (Mod_ID_A = ? AND Mod_ID_B = ?))"
                pair_params = [self.current_main_mod_id, self.current_comp_mod_id,
                               self.current_comp_mod_id, self.current_main_mod_id]
            else:
                where_pair = "(Mod_ID_A = ? OR Mod_ID_B = ?)"
                pair_params = [self.current_main_mod_id, self.current_main_mod_id]

            # 1. Zähler ermitteln
            cur.execute(f"""
                SELECT 
                    SUM(CASE WHEN Conflict_Type = 3 THEN 1 ELSE 0 END) AS cnt_3,
                    SUM(CASE WHEN Conflict_Type = 2 THEN 1 ELSE 0 END) AS cnt_2,
                    SUM(CASE WHEN Conflict_Type = 1 THEN 1 ELSE 0 END) AS cnt_1,
                    SUM(CASE WHEN Conflict_Type = 0 THEN 1 ELSE 0 END) AS cnt_0,
                    SUM(CASE WHEN Conflict_Type > 0 THEN 1 ELSE 0 END) AS active_cnt,
                    COUNT(*) AS total_cnt
                FROM Mods_Conflicts
                WHERE {where_pair};
            """, pair_params)
            stats_row = cur.fetchone()
            cnt_3 = stats_row["cnt_3"] or 0
            cnt_2 = stats_row["cnt_2"] or 0
            cnt_1 = stats_row["cnt_1"] or 0
            cnt_0 = stats_row["cnt_0"] or 0
            active_cnt = stats_row["active_cnt"] or 0
            total_cnt = stats_row["total_cnt"] or 0

            # 2. Datensätze für Tabelle und Kacheln laden
            where_table = where_pair
            table_params = list(pair_params)
            if not show_zero:
                where_table += " AND Conflict_Type > 0"

            query = f"""
                SELECT 
                    Conflict_Type, Step_Description, Sig, FormID, EDID,
                    Cell_FormID, Cell_EDID, Base_FormID, Base_EDID, Reason,
                    Mod_ID_A, Mod_Name_A, Mod_ID_B, Mod_Name_B,
                    Component_File_A, Component_File_B,
                    ID_Mod_Requirement, ID_Mod_Dependent
                FROM Mods_Conflicts
                WHERE {where_table}
                ORDER BY Conflict_Type DESC, Sig ASC, FormID ASC;
            """
            cur.execute(query, table_params)
            rows = cur.fetchall()

            if self.table_conflicts:
                self.table_conflicts.setSortingEnabled(False)
            self.model.removeRows(0, self.model.rowCount())

            tile_items = []

            for r in rows:
                ctype = r["Conflict_Type"]
                step_desc = r["Step_Description"] or ""
                sig = r["Sig"] or ""
                formid = r["FormID"]
                edid = r["EDID"] or ""
                cell_fid = r["Cell_FormID"]
                cell_edid = r["Cell_EDID"] or ""
                base_fid = r["Base_FormID"]
                base_edid = r["Base_EDID"] or ""
                reason = r["Reason"] or ""
                comp_file_a = r["Component_File_A"] or ""
                comp_file_b = r["Component_File_B"] or ""
                id_req = r["ID_Mod_Requirement"]
                id_dep = r["ID_Mod_Dependent"]

                # Partner-Mod ermitteln
                if r["Mod_ID_A"] == self.current_main_mod_id:
                    partner_name = r["Mod_Name_B"] or f"Mod {r['Mod_ID_B']}"
                    partner_file = comp_file_b
                    main_file = comp_file_a
                else:
                    partner_name = r["Mod_Name_A"] or f"Mod {r['Mod_ID_A']}"
                    partner_file = comp_file_a
                    main_file = comp_file_b

                # --- A. Tabellen-Items aufbauen ---
                ctype_names = {
                    0: tr(395),
                    1: tr(396),
                    2: tr(397),
                    3: tr(398)
                }
                ctype_name = ctype_names.get(ctype, tr(390))
                item_type = QStandardItem(f"{ctype} - {ctype_name}")
                item_type.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                item_type.setData(int(ctype) if ctype is not None else -1, Qt.ItemDataRole.UserRole)

                if ctype == 0:
                    item_type.setForeground(get_theme_color("TEXT_MUTED", "#888888"))
                elif ctype == 3:
                    item_type.setForeground(get_theme_color("STATUS_CRITICAL", "#C72138"))  # Rot
                elif ctype == 2:
                    item_type.setForeground(get_theme_color("STATUS_WARNING", "#E06236"))   # Orange
                elif ctype == 1:
                    item_type.setForeground(get_theme_color("ACCENT_BRAND", "#D7A64B"))     # Gelb

                item_step = QStandardItem(step_desc if step_desc else "-")
                tip_parts = []
                if step_desc:
                    tip_parts.append(tr_fmt(412, step=step_desc))
                tip_parts.append(tr_fmt(413, partner=partner_name, file=partner_file))
                if main_file and partner_file:
                    tip_parts.append(tr_fmt(414, main_file=main_file, partner_file=partner_file))
                if id_req and id_dep:
                    tip_parts.append(tr_fmt(415, req=id_req, dep=id_dep))
                item_step.setToolTip(format_tooltip_text("\n".join(tip_parts), max_chars=70))

                item_sig = QStandardItem(sig if sig else "-")
                item_sig.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                item_fid = HexNumericStandardItem(formid)
                item_edid = QStandardItem(edid if edid else "-")
                item_cell_fid = HexNumericStandardItem(cell_fid)
                item_cell_edid = QStandardItem(cell_edid if cell_edid else "-")
                item_base_fid = HexNumericStandardItem(base_fid)
                item_base_edid = QStandardItem(base_edid if base_edid else "-")

                item_reason = QStandardItem(reason if reason else "-")
                reason_tip = reason
                if main_file and partner_file:
                    reason_tip = f"[{partner_name} | {main_file} vs {partner_file}]\n{reason}"
                item_reason.setToolTip(format_tooltip_text(reason_tip, max_chars=70))

                if ctype == 0:
                    muted = get_theme_color("TEXT_MUTED", "#888888")
                    for itm in [item_step, item_sig, item_fid, item_edid,
                                item_cell_fid, item_cell_edid, item_base_fid, item_base_edid, item_reason]:
                        itm.setForeground(muted)

                for itm in [item_type, item_step, item_sig, item_fid, item_edid,
                            item_cell_fid, item_cell_edid, item_base_fid, item_base_edid, item_reason]:
                    itm.setEditable(False)

                self.model.appendRow([
                    item_type, item_step, item_sig, item_fid, item_edid,
                    item_cell_fid, item_cell_edid, item_base_fid, item_base_edid,
                    item_reason
                ])

                # --- B. Kachel-Daten dict sammeln ---
                card_data = {
                    "Conflict_Type": ctype,
                    "Step_Description": step_desc,
                    "Sig": sig,
                    "FormID": formid,
                    "EDID": edid,
                    "Cell_FormID": cell_fid,
                    "Cell_EDID": cell_edid,
                    "Base_FormID": base_fid,
                    "Base_EDID": base_edid,
                    "Reason": reason,
                    "Partner_Name": partner_name,
                    "Partner_File": partner_file,
                    "Main_File": main_file,
                }
                tile_items.append(card_data)

            # Virtuelle Kachelansicht füttern (erzeugt nur ~20 sichtbare Kacheln)
            if hasattr(self, "tile_view"):
                self.tile_view.set_items(tile_items)

            if self.table_conflicts:
                self.table_conflicts.setSortingEnabled(True)
                self.update_column_widths()

            # Zusammenfassungszeile aktualisieren
            if self.lbl_stats:
                if total_cnt == 0:
                    self.lbl_stats.setText(tr(410))
                else:
                    displayed_cnt = total_cnt if show_zero else active_cnt
                    self.lbl_stats.setText(
                        tr_fmt(
                            411,
                            count=displayed_cnt,
                            c3=cnt_3,
                            c2=cnt_2,
                            c1=cnt_1,
                            c0=cnt_0
                        )
                    )

        except Exception as e:
            if self.lbl_stats:
                self.lbl_stats.setText(tr_fmt(423, error=str(e)))
        finally:
            if conn:
                conn.close()

    def update_column_widths(self):
        """Passt die Spalten 0 bis 8 inhaltsbasiert an und dehnt die Begründung (Spalte 9) dynamisch aus."""
        if not self.table_conflicts:
            return
        header = self.table_conflicts.horizontalHeader()
        if self.model.rowCount() > 0:
            for col in range(9):
                self.table_conflicts.resizeColumnToContents(col)
                w = self.table_conflicts.columnWidth(col)
                rule_min = 70
                if isinstance(header, LOH_Control_HeaderView) and col in header._rules:
                    rule_min = header._rules[col]["min_width"]
                self.table_conflicts.setColumnWidth(col, max(w + 14, rule_min))
        if isinstance(header, LOH_Control_HeaderView):
            header.invalidate_cache()
            header._distribute_stretch()

    def _get_mod_name(self, cur, mod_id: int) -> str:
        """Ermittelt den Online- oder ContentCatalog-Namen einer Mod."""
        if mod_id is None:
            return ""
        cur.execute("SELECT COALESCE(Name_Online, Name_ContentCatalog) AS Name FROM Mods WHERE ID = ?", (mod_id,))
        row = cur.fetchone()
        return row["Name"] if row and row["Name"] else f"Mod {mod_id}"

    def clear(self):
        """Leert alle Anzeigen."""
        self.current_main_mod_id = None
        self.current_comp_mod_id = None
        if self.model:
            self.model.removeRows(0, self.model.rowCount())
        if hasattr(self, "tile_view"):
            self.tile_view.set_items([])
        if self.lbl_stats:
            self.lbl_stats.setText(tr(409))

    def retranslate_ui(self):
        """Aktualisiert Checkboxen, Spaltenköpfe und Zusammenfassungszeile bei Sprachwechsel."""
        if hasattr(self, "chk_show_type_0") and self.chk_show_type_0:
            self.chk_show_type_0.setText(tr(393))
        if hasattr(self, "chk_tile_view") and self.chk_tile_view:
            self.chk_tile_view.setText(tr(394))

        headers = [
            tr(399), tr(400), tr(401),
            tr(402), tr(403), tr(404),
            tr(405), tr(406), tr(407),
            tr(408)
        ]
        self.headers = headers
        if hasattr(self, "model") and self.model:
            for col_idx, h_text in enumerate(headers):
                self.model.setHeaderData(col_idx, Qt.Orientation.Horizontal, h_text)

        if self.current_main_mod_id is not None:
            self.load_conflicts()
        else:
            if hasattr(self, "lbl_stats") and self.lbl_stats:
                self.lbl_stats.setText(tr(409))
