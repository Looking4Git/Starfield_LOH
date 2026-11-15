"""
Starfield LOH – Category_LOH_Classifier
Automatisierte Klassifizierung von Starfield-Mods in LOH-Kategorien anhand technischer ESM-Merkmale und Ausschlusskriterien.

Dokumentation: Documentation/Category_LOH_Classifier_Documentation.md
"""

import os
import sys

# Sicherstellen, dass das Projektverzeichnis im Python-Suchpfad enthalten ist
_project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

import math
import re
import sqlite3
import logging
import threading
from datetime import datetime
from Structure.Database import (
    get_db_connection,
    record_script_start,
    record_script_end,
    enable_db_performance_mode,
    restore_db_default_mode,
    set_foreign_keys,
)
from Structure.Paths import CATEGORY_CLASSIFIER_LOG_FILE
from Structure.LOH_Logging import write_log_header, LOH_LOG_FORMAT, LOH_LOG_DATEFMT
from Structure.Language_Manager import ScopedTranslations

_scoped_tr_local = threading.local()


def _tr(node_id: int) -> str:
    """Liest eine Übersetzung aus dem aktiven ScopedTranslations-Kontext."""
    scoped = getattr(_scoped_tr_local, "tr", None)
    if scoped is not None:
        return scoped.tr(node_id)
    return "*NA*"


def _tr_fmt(node_id: int, **kwargs) -> str:
    """Formatiert eine Übersetzung aus dem aktiven ScopedTranslations-Kontext."""
    scoped = getattr(_scoped_tr_local, "tr", None)
    if scoped is not None:
        return scoped.tr_fmt(node_id, **kwargs)
    return "*NA*"

def get_category_classifier_logger() -> logging.Logger:
    """Initialisiert und liefert den dedizierten Logger für Category_LOH_Classifier."""
    os.makedirs(os.path.dirname(CATEGORY_CLASSIFIER_LOG_FILE), exist_ok=True)
    if not os.path.exists(CATEGORY_CLASSIFIER_LOG_FILE):
        open(CATEGORY_CLASSIFIER_LOG_FILE, 'w', encoding='utf-8').close()
    logger = logging.getLogger("Category_LOH_Classifier")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        fh = logging.FileHandler(CATEGORY_CLASSIFIER_LOG_FILE, encoding='utf-8')
        formatter = logging.Formatter(LOH_LOG_FORMAT, datefmt=LOH_LOG_DATEFMT)
        fh.setFormatter(formatter)
        logger.addHandler(fh)
    return logger


def _log_result(cursor, step_id, mod_id, component_id, looser_id, winner_id, type_id, reason, step_description=None):
    """
    Trägt eine Ausschluss- oder Duellentscheidung in die Tabelle LoadOrder_Classifier_Results ein.
    Wurde diese Kategorie für diese Mod/Komponente bereits in einem früheren Schritt ausgeschlossen,
    wird der Eintrag ignoriert (jede Kategorie scheidet pro Mod/Komponente genau einmal aus).
    """
    if looser_id is None or cursor is None:
        return
        
    if step_description is None:
        # Fallback: Aus PIPELINE_STEPS anhand der step_id ermitteln
        for sid, snode_id, _ in PIPELINE_STEPS:
            if sid == step_id:
                step_description = _tr(snode_id)
                break
        
    cursor.execute("""
        SELECT 1 FROM LoadOrder_Classifier_Results 
        WHERE Mod_ID = ? AND Component_ID = ? AND CategoryLOH_ID_Looser = ?
    """, (mod_id, component_id, looser_id))
    if cursor.fetchone():
        return
        
    cursor.execute("""
        INSERT INTO LoadOrder_Classifier_Results 
        (Step_ID, Step_Description, Mod_ID, Component_ID, CategoryLOH_ID_Looser, CategoryLOH_ID_Winner, Type_ID, Reason)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (step_id, step_description, mod_id, component_id, looser_id, winner_id, type_id, reason))


class StepContext:
    """
    Kontext-Objekt für einen einzelnen Prüfschritt in der Klassifizierungs-Pipeline.
    Kapselt Schrittnummer, Stufen-Progression, Kategorie-Mappings, optimierte
    Datenabfragen und Helper-Methoden zur Entkopplung der Fachlogik von Boilerplate.
    """
    def __init__(self, step_id, step_name, prev_level, curr_level, log_msg_fn, cat_map=None, cat_ids=None, is_sub_run=False, matrix_table="LoadOrder_Classifier_Matrix", cat_names=None):
        self.step_id = step_id
        self.name = step_name
        self.prev_level = prev_level
        self.curr_level = curr_level
        self.log_msg = log_msg_fn
        self.cat_map = cat_map or {}
        self.cat_ids = cat_ids or []
        self.id_to_name = {v: k for k, v in self.cat_map.items()}
        self.cat_names = cat_names or {}
        self.is_sub_run = is_sub_run
        self.matrix_table = matrix_table

    @property
    def unresolved_where(self):
        if not self.is_sub_run:
            return "m.Category_LOH_Classifier IS NULL"
        return "m.Category_LOH_Classifier IS NOT NULL AND m.Category_LOH_Classifier_Sub IS NULL"

    def log_result(self, cursor, mod_id, component_id, looser_id, winner_id, type_id, reason):
        """Trägt eine Entscheidung für den aktuellen Schritt ein (nur im Hauptdurchlauf)."""
        if not self.is_sub_run:
            _log_result(cursor, self.step_id, mod_id, component_id, looser_id, winner_id, type_id, reason, step_description=self.name)

    def get_cat_name(self, cat_id):
        """Liefert den festen deutschen Logik-/Spalten-Schlüssel einer Kategorie anhand ihrer ID."""
        return self.id_to_name.get(cat_id, str(cat_id))

    def get_cat_display_name(self, cat_id):
        """Liefert den lokalisierten Anzeigenamen einer Kategorie für Benutzer-Ausgaben."""
        return self.cat_names.get(cat_id, self.id_to_name.get(cat_id, str(cat_id)))

    def get_active(self, row, group_cat_ids):
        """
        Gibt die erste Kategorie-ID aus group_cat_ids zurück,
        die in row auf prev_level steht, oder None.
        (Ideal für Duell-Schritte, bei denen Binnengruppen bereits aufgelöst sind).
        """
        for cid in group_cat_ids:
            if cid is not None and (row.get(str(cid)) or 0) == self.prev_level:
                return cid
        return None

    def get_active_list(self, row, group_cat_ids):
        """
        Gibt alle Kategorie-IDs aus group_cat_ids zurück,
        die in row auf prev_level stehen.
        """
        return [cid for cid in group_cat_ids if cid is not None and (row.get(str(cid)) or 0) == self.prev_level]

    def get_active_scores(self, row, cat_tuples):
        """
        Ermittelt für Binnengruppen aus einer Liste von (name, dim_col)-Tuples
        alle aktiven Kategorien auf prev_level mit score > 0.
        Rückgabe: dict {name: score}
        """
        scores = {}
        for cname, dim_col in cat_tuples:
            cid_val = self.cat_map.get(cname)
            if cid_val is not None:
                val = row.get(str(cid_val)) or 0
                if val == self.prev_level:
                    score = row.get(dim_col) or 0
                    if score > 0:
                        scores[cname] = score
        return scores

    def get_non_duel_ids(self, *group_id_lists):
        """
        Gibt alle Kategorie-IDs zurück, die in keiner der übergebenen Gruppenlisten
        enthalten sind (für die Nachzugs-Klausel in promote_winner).
        """
        excluded = set()
        for g in group_id_lists:
            if g:
                excluded.update(g)
        return [cid for cid in self.cat_ids if cid not in excluded]

    def get_unresolved_rows(self, cursor):
        """
        Lädt alle noch unbestimmten Mods zusammen mit v.* und allen Matrix-Werten (lcm.*)
        in einer einzigen performanten SQL-Abfrage.
        """
        col_select = ", ".join([f'lcm."{c}"' for c in self.cat_ids])
        where_cond = self.unresolved_where
        cursor.execute(f"""
            SELECT 
                lcm.Mod_ID, 
                lcm.Component_ID,
                {col_select},
                v.*
            FROM {self.matrix_table} lcm
            JOIN View_Components_References_Matrix v ON lcm.Component_ID = v.Component_ID
            JOIN Mods m ON lcm.Mod_ID = m.ID
            WHERE {where_cond}
        """)
        return [dict(r) for r in cursor.fetchall()]

    def promote_winner(self, cursor, mod_id, component_id, winner_id, non_duel_ids=None):
        """
        Hebt den Gewinner auf curr_level an und zieht unbeteiligte Kategorien,
        die auf prev_level standen, ebenfalls auf curr_level nach.
        """
        if non_duel_ids is None:
            non_duel_ids = [c for c in self.cat_ids if c != winner_id]
        set_clauses = [f'"{winner_id}" = {self.curr_level}']
        for non_id in non_duel_ids:
            set_clauses.append(f'"{non_id}" = CASE WHEN "{non_id}" = {self.prev_level} THEN {self.curr_level} ELSE "{non_id}" END')
        set_sql = ", ".join(set_clauses)
        cursor.execute(f"""
            UPDATE {self.matrix_table}
            SET {set_sql}
            WHERE Mod_ID = ? AND Component_ID = ?
        """, (mod_id, component_id))

    def lift_uncollided(self, cursor, cat_ids=None, col_select_quotes=None):
        """
        Hebt alle Zeilen, deren aktiver Höchstwert auf prev_level stand
        (und die in diesem Schritt keine Kollision hatten), auf curr_level an.
        """
        active_cat_ids = cat_ids or self.cat_ids
        col_select = col_select_quotes or ", ".join([f'"{c}"' for c in active_cat_ids])
        col_cases = ", ".join([f'"{cid}" = CASE WHEN "{cid}" = {self.prev_level} THEN {self.curr_level} ELSE "{cid}" END' for cid in active_cat_ids])
        where_cond = self.unresolved_where
        cursor.execute(f"""
            SELECT lcm.Mod_ID, lcm.Component_ID, {col_select}
            FROM {self.matrix_table} lcm
            JOIN Mods m ON lcm.Mod_ID = m.ID
            WHERE {where_cond}
        """)
        rows = [dict(r) for r in cursor.fetchall()]
        for r in rows:
            mid = r['Mod_ID']
            cid = r['Component_ID']
            vals = [r[str(c)] or 0 for c in active_cat_ids]
            max_v = max(vals) if vals else 0
            if max_v == self.prev_level:
                cursor.execute(f"""
                    UPDATE {self.matrix_table}
                    SET {col_cases}
                    WHERE Mod_ID = ? AND Component_ID = ?
                """, (mid, cid))



def _exclude_non_bgs(row, cursor, cat_ids):
    """
    Prüft auf den Autor BGS. Ist dies NICHT der Fall, wird die 
    Kategorie 'BGS' (1) in der Ausschlussmatrix auf 0 gesetzt.
    """
    author = (row.get('Author') or "").strip().lower()
    mod_id = row.get('Mod_ID') or row.get('ID')
    component_id = row.get('Component_ID')
    
    bgs_id = 1  # ID 1 = BGS
    
    if not ("bethesda" in author or author == "python"):
        if bgs_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{bgs_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(615)  # Der Autor der Mod ist nicht Bethesda Game Studios.
            _log_result(cursor, 1, mod_id, component_id, bgs_id, None, 1, reason)
            return reason
    return None

def _exclude_non_skin(row, cursor, cat_ids):
    """
    Schließt die Kategorie 'Skins' aus, wenn keine kosmetischen oder gegenstandsbezogenen
    Merkmale für Ausrüstungen (TXST, CLFM_KYWD_Skin, ARMO_Override, WEAP_Override, OMOD) vorliegen.
    Isolierte LMSW (Material-Swaps) ohne Ausrüstungs-Träger gelten als statische Mesh-Shader und schließen Skins aus.
    """
    txst = row.get('TXST') or 0
    clfm_skin = row.get('CLFM_KYWD_Skin') or 0
    armo_o = row.get('ARMO_Override') or 0
    weap_o = row.get('WEAP_Override') or 0
    omod = row.get('OMOD') or 0
    
    if (txst == 0 and clfm_skin == 0 and armo_o == 0 and weap_o == 0 and omod == 0):
        mod_id = row.get('Mod_ID') or row.get('ID')
        component_id = row.get('Component_ID')
        
        skins_id = 27  # ID 27 = Skins
        
        if skins_id and skins_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{skins_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(616)  # Keine Textur-Sets (TXST), Skin-Keywords oder Farbmodifikationen (CLFM/OM...
            _log_result(cursor, 1, mod_id, component_id, skins_id, None, 1, reason)
            return reason
    return None

def _exclude_non_item(row, cursor, cat_ids):
    """
    Schließt die Kategorie 'Items' aus, wenn keine gegenstandsbezogenen
    Merkmale (MISC, LVLI, BOOK, KEYM) vorliegen (Rezepte COBJ gehören zu Crafting, ALCH zu Gameplay).
    """
    misc = row.get('MISC') or 0
    lvli = row.get('LVLI') or 0
    book = row.get('BOOK') or 0
    keym = row.get('KEYM') or 0
    
    if misc == 0 and lvli == 0 and book == 0 and keym == 0:
        mod_id = row.get('Mod_ID') or row.get('ID')
        component_id = row.get('Component_ID')
        
        items_id = 26  # ID 26 = Items
        
        if items_id and items_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{items_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(617)  # Keine eigenständigen Gegenstände wie Sammelobjekte (MISC), Beutelisten (...
            _log_result(cursor, 1, mod_id, component_id, items_id, None, 1, reason)
            return reason
    return None

def _exclude_non_weapon(row, cursor, cat_ids):
    """
    Prüft, ob Referenzen für eine Waffenmod (WEAP oder AMMO) vorliegen.
    Wenn nicht, wird die Kategorie 'Waffen' (22) in der Ausschlussmatrix auf 0 gesetzt.
    """
    weap = row.get('WEAP') or 0
    weap_vehicle = row.get('WEAP_KWDA_Vehicle') or 0
    weap_ship = row.get('WEAP_KWDA_Ship') or 0
    weap_helper = row.get('WEAP_KWDA_Helper') or 0
    ammo = row.get('AMMO') or 0
    
    # Berechne echte Handfeuerwaffen (abzüglich Fahrzeug-, Schiffs- und Hilfswaffen)
    handheld_weap = weap - weap_vehicle - weap_ship - weap_helper
    
    if handheld_weap <= 0 and ammo == 0:
        mod_id = row.get('Mod_ID') or row.get('ID')
        component_id = row.get('Component_ID')
        
        waffen_id = 22  # ID 22 = Waffen
        
        if waffen_id and waffen_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{waffen_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(618)  # Keine tragbaren Handfeuerwaffen (WEAP) oder Munitionstypen (AMMO) für de...
            _log_result(cursor, 1, mod_id, component_id, waffen_id, None, 1, reason)
            return reason
    return None

def _exclude_non_clothing(row, cursor, cat_ids):
    """
    Prüft, ob Referenzen für eine Kleidungsmod (ARMO) vorliegen.
    Wenn nicht, wird die Kategorie 'Kleidung' (21) in der Ausschlussmatrix auf 0 gesetzt.
    """
    armo = row.get('ARMO') or 0
    
    if armo == 0:
        mod_id = row.get('Mod_ID') or row.get('ID')
        component_id = row.get('Component_ID')
        
        clothing_id = 21  # ID 21 = Kleidung
        
        if clothing_id and clothing_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{clothing_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(619)  # Keine tragbaren Kleidungsstücke, Raumanzüge, Helme oder Rüstungen (ARMO)...
            _log_result(cursor, 1, mod_id, component_id, clothing_id, None, 1, reason)
            return reason
    return None

def _exclude_non_crafting(row, cursor, cat_ids):
    """
    Prüft, ob funktionale Werkbank-Referenzen für eine Craftingmod (COBJ abzüglich Außenposten- und Schiffsrezepte) vorliegen.
    Wenn nicht, wird die Kategorie 'Crafting' in der Ausschlussmatrix auf 0 gesetzt.
    """
    cobj = row.get('COBJ') or 0
    cobj_heavy = row.get('COBJ_BNAM_Outpost_Heavy') or 0
    cobj_soft = row.get('COBJ_BNAM_Outpost_Soft') or 0
    cobj_ship = row.get('COBJ_BNAM_Ship') or 0
    
    workbench_cobj = cobj - cobj_heavy - cobj_soft - cobj_ship
    
    if workbench_cobj <= 0:
        mod_id = row.get('Mod_ID') or row.get('ID')
        component_id = row.get('Component_ID')
        
        crafting_id = 23  # ID 23 = Crafting
        
        if crafting_id and crafting_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{crafting_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(620)  # Keine Herstellungsrezepte für Werkbänke oder Forschungsstationen (COBJ)...
            _log_result(cursor, 1, mod_id, component_id, crafting_id, None, 1, reason)
            return reason
    return None

def _check_has_sound(cursor, mod_id):
    """
    Ermittelt die Anzahl der zugeordneten BA2-Sound/Audio-Archive für einen Mod.
    Gibt einen Integer >= 0 zurück (0 = False, >0 = True).
    """
    cursor.execute("""
        SELECT File 
        FROM Components c 
        JOIN Mods_Components mc ON c.ID = mc.Component_ID 
        WHERE mc.Mod_ID = ? AND LOWER(c.File) LIKE '%.ba2'
    """, (mod_id,))
    ba2_files = [r[0] for r in cursor.fetchall()]
    
    count = 0
    from Structure.Paths import STARFIELD_GAME_DATA_PATH
    from Structure.File_BA2_Parser import scan_ba2_archive_for_types
    
    for ba2_file in ba2_files:
        ba2_lower = ba2_file.lower()
        if "voices" in ba2_lower or "sounds" in ba2_lower or "sound.ba2" in ba2_lower or "audio" in ba2_lower or "music" in ba2_lower:
            count += 1
            continue
            
        ba2_path = os.path.join(STARFIELD_GAME_DATA_PATH, ba2_file)
        if os.path.exists(ba2_path):
            ba2_flags = scan_ba2_archive_for_types(ba2_path)
            if ba2_flags.get("has_audio"):
                count += 1
    return count

def _exclude_non_sound(row, cursor, cat_ids):
    """
    Prüft, ob Referenzen für eine Soundmod (SOUN, MUSC oder BA2-Audio) vorliegen.
    Wenn nicht, wird die Kategorie 'Sound' (16) in der Ausschlussmatrix auf 0 gesetzt.
    """
    soun = row.get('SOUN') or 0
    musc = row.get('MUSC') or 0
    mod_id = row.get('Mod_ID') or row.get('ID')
    
    has_ba2_sound = _check_has_sound(cursor, mod_id)
    
    if soun == 0 and musc == 0 and not has_ba2_sound:
        component_id = row.get('Component_ID')
        
        sound_id = 16  # ID 16 = Sound
        
        if sound_id and sound_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{sound_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(621)  # Keine Sound-Effekte (SOUN), Musikstücke (MUSC) oder Audio-Dateien in den...
            _log_result(cursor, 1, mod_id, component_id, sound_id, None, 1, reason)
            return reason
    return None

def _exclude_non_effects(row, cursor, cat_ids):
    """
    Schließt die Kategorie 'Effekte' (15) aus, wenn keine rein visuellen
    Effekt-Merkmale (EFSH, EFSH_Remove oder IMAD) vorliegen.
    """
    efsh = row.get('EFSH') or 0
    efsh_r = row.get('EFSH_Remove') or 0
    imad = row.get('IMAD') or 0
    
    if efsh == 0 and efsh_r == 0 and imad == 0:
        mod_id = row.get('Mod_ID') or row.get('ID')
        component_id = row.get('Component_ID')
        
        effects_id = 15  # ID 15 = Effekte
        
        if effects_id and effects_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{effects_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(622)  # Keine visuellen Shader-Effekte (EFSH) oder Bildraum-Anpassungen (IMAD) v...
            _log_result(cursor, 1, mod_id, component_id, effects_id, None, 1, reason)
            return reason
    return None

def _exclude_non_light(row, cursor, cat_ids):
    """
    Prüft, ob Referenzen für eine Lichtmod (LIGH oder STDT) vorliegen.
    Wenn nicht, wird die Kategorie 'Licht' (14) in der Ausschlussmatrix auf 0 gesetzt.
    """
    ligh = row.get('LIGH') or 0
    stdt = row.get('STDT') or 0
    
    if ligh == 0 and stdt == 0:
        mod_id = row.get('Mod_ID') or row.get('ID')
        component_id = row.get('Component_ID')
        
        light_id = 14  # ID 14 = Licht
        
        if light_id and light_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{light_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(623)  # Keine Lichtquellen (LIGH) oder Licht-Vorlagendatensätze (STDT) vorhanden.
            _log_result(cursor, 1, mod_id, component_id, light_id, None, 1, reason)
            return reason
    return None

def _exclude_non_textures(row, cursor, cat_ids):
    """
    Prüft, ob Referenzen für eine Texturenmod (TXST) vorliegen.
    Wenn nicht, wird die Kategorie 'Texturen' (17) in der Ausschlussmatrix auf 0 gesetzt.
    """
    txst = row.get('TXST') or 0
    mod_id = row.get('Mod_ID') or row.get('ID')
    component_id = row.get('Component_ID')
    
    textures_id = 13  # ID 13 = Texturen
    
    has_ba2_textures = _check_has_textures(cursor, mod_id)
    
    if txst == 0 and not has_ba2_textures:
        if textures_id and textures_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{textures_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(624)  # Keine Textur-Sets (TXST) oder Textur-Dateien in den BA2-Archiven vorhanden.
            _log_result(cursor, 1, mod_id, component_id, textures_id, None, 1, reason)
            return reason
    return None

def _exclude_non_interface(row, cursor, cat_ids):
    """
    Schließt die Kategorie 'Interface' (ID 17) aus, wenn keine Interface-Kriterien erfüllt sind.
    Erkennung basiert ausschließlich auf:
    1. Interface-Dateien (.swf, .gfx, .ttf, .otf) in den zugehörigen BA2-Archiven.
    2. Dateipfaden (interface/, fonts/, textures/interface/) in den zugehörigen BA2-Archiven.
    3. Konfigurationsdateien (.json, .ini) im interface/ Ordner der BA2-Archive.
    4. Dem Dateinamenszusatz '- interface.ba2' oder '- Interface.ba2' (Zeitersparnis).
    """
    mod_id = row.get('Mod_ID') or row.get('ID')
    component_id = row.get('Component_ID')
    
    has_interface_assets = _check_is_interface(cursor, mod_id)
                
    if not has_interface_assets:
        interface_id = 17  # ID 17 = Interface
        
        if interface_id and interface_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{interface_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(625)  # Keine Menü-, HUD- oder Interface-Dateien (SWF/GFX/Fonts) in den BA2-Arch...
            _log_result(cursor, 1, mod_id, component_id, interface_id, None, 1, reason)
            return reason
            
    return None

def _exclude_non_plants(row, cursor, cat_ids):
    """
    Prüft, ob Referenzen für eine Pflanzenmod (FLOR oder FLOR_Remove) vorliegen.
    Wenn nicht, wird die Kategorie 'Pflanzen' (10) in der Ausschlussmatrix auf 0 gesetzt.
    """
    flor = row.get('FLOR') or 0
    flor_r = row.get('FLOR_Remove') or 0
    
    if flor == 0 and flor_r == 0:
        mod_id = row.get('Mod_ID') or row.get('ID')
        component_id = row.get('Component_ID')
        
        plants_id = 10  # ID 10 = Pflanzen
        
        if plants_id and plants_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{plants_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(626)  # Keine Pflanzen-, Flora- oder Ernteobjekte (FLOR) vorhanden.
            _log_result(cursor, 1, mod_id, component_id, plants_id, None, 1, reason)
            return reason
    return None


def _exclude_non_poi(row, cursor, cat_ids):
    """
    Schließt die Kategorie 'POIs' (ID 9) aus, wenn keine POI-bezogenen Merkmale
    vorliegen. Eine POI-Mod muss LCTN besitzen, einen planetaren Generierungsblock (SFBK)
    UND über den Planet Content Manager (PCBN/PCCN) dynamisch registriert sein.
    """
    lctn = row.get('LCTN') or 0
    sfbk = row.get('SFBK') or 0
    pcbn = row.get('PCBN') or 0
    pccn = row.get('PCCN') or 0
    
    is_poi = (lctn > 0) and (sfbk > 0) and (pcbn > 0 or pccn > 0)
            
    if not is_poi:
        mod_id = row.get('Mod_ID') or row.get('ID')
        component_id = row.get('Component_ID')
        
        poi_id = 9  # ID 9 = POIs
        
        if poi_id and poi_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{poi_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(627)  # Keine dynamische POI-Registrierung über Planet Content Manager (PCBN/PCC...
            _log_result(cursor, 1, mod_id, component_id, poi_id, None, 1, reason)
            return reason
    return None
    return None


def _check_is_interface(cursor, mod_id):
    """
    Ermittelt die Anzahl der zugeordneten BA2-Interface-Archive für einen Mod.
    Gibt einen Integer >= 0 zurück (0 = False, >0 = True).
    """
    cursor.execute("""
        SELECT File 
        FROM Components c 
        JOIN Mods_Components mc ON c.ID = mc.Component_ID 
        WHERE mc.Mod_ID = ? AND LOWER(c.File) LIKE '%.ba2'
    """, (mod_id,))
    ba2_files = [r[0] for r in cursor.fetchall()]
    
    count = 0
    from Structure.Paths import STARFIELD_GAME_DATA_PATH
    from Structure.File_BA2_Parser import scan_ba2_archive_for_types
    
    for ba2_file in ba2_files:
        ba2_path = os.path.join(STARFIELD_GAME_DATA_PATH, ba2_file)
        if os.path.exists(ba2_path):
            ba2_flags = scan_ba2_archive_for_types(ba2_path)
            if ba2_flags.get("has_interface"):
                count += 1
        else:
            ba2_lower = ba2_file.lower()
            if "interface" in ba2_lower or "photomode" in ba2_lower:
                count += 1
    return count


def _check_has_textures(cursor, mod_id):
    """
    Ermittelt die Anzahl der zugeordneten BA2-Texturarchive für einen Mod.
    Gibt einen Integer >= 0 zurück (0 = False, >0 = True).
    """
    cursor.execute("""
        SELECT File 
        FROM Components c 
        JOIN Mods_Components mc ON c.ID = mc.Component_ID 
        WHERE mc.Mod_ID = ? AND LOWER(c.File) LIKE '%.ba2'
    """, (mod_id,))
    ba2_files = [r[0] for r in cursor.fetchall()]
    
    count = 0
    from Structure.Paths import STARFIELD_GAME_DATA_PATH
    from Structure.File_BA2_Parser import scan_ba2_archive_for_types
    
    for ba2_file in ba2_files:
        ba2_path = os.path.join(STARFIELD_GAME_DATA_PATH, ba2_file)
        if os.path.exists(ba2_path):
            ba2_flags = scan_ba2_archive_for_types(ba2_path)
            if ba2_flags.get("has_textures"):
                count += 1
        else:
            ba2_lower = ba2_file.lower()
            if "photomode" in ba2_lower:
                continue
            if "textures" in ba2_lower or "texture.ba2" in ba2_lower:
                count += 1
    return count


def _has_city_cells(row, cursor=None, component_id=None):
    """Prüft, ob die Komponente städtische Merkmale besitzt."""
    # 1. Prüfen, ob die Mod eigene Stadt-/Siedlungs-Locations definiert
    has_own_city_lctn = (
        (row.get('LCTN_KYWD_City') or 0) > 0 or 
        (row.get('LCTN_KYWD_Settlement') or 0) > 0
    )
    if has_own_city_lctn:
        return True
        
    # 2. Prüfen, ob die Mod bauliche/strukturelle Platzierungen in Stadt-/Siedlungszellen besitzt
    city_struct_refs = row.get('calc_CELL_City_Structural_Refs') or 0
    if city_struct_refs > 0:
        return True
        
    return False


def _has_playerhome_cells(row, cursor=None, component_id=None):
    """Prüft, ob die Komponente Spielerheim-Merkmale besitzt."""
    # 1. Prüfen, ob die Mod Spielerheim-Locations definiert (in Components_ESM_LCTN oder über LCTN_KYWD_Playerhome)
    has_playerhome_lctn = (row.get('LCTN_KYWD_Playerhome') or 0) > 0
 
    # 2. Prüfen, ob die Mod Zellen besitzt/verändert, die zu einem Spielerheim gehören
    has_playerhome_cells = (row.get('qry_CELL_Playerhome') or 0) > 0
 
    # 3. Prüfen, ob die Mod überhaupt strukturelle/dekorative Objekte besitzt (STAT, FURN, PKIN)
    stat = row.get('STAT') or 0
    furn = row.get('FURN') or 0
    pkin = row.get('PKIN') or 0
    has_structural_objects = (stat > 0 or furn > 0 or pkin > 0)
    
    return has_playerhome_lctn or (has_playerhome_cells and has_structural_objects)


def _has_ship_cells(row, cursor=None, component_id=None):
    """Prüft, ob die Komponente Schiffs-Zell-Merkmale besitzt."""
    cell_packin = (row.get('qry_CELL_Ship_PackIn') or 0)
    cell_ship = (row.get('qry_CELL_Ship') or 0)
    
    if cell_packin > 0:
        return True
        
    if cell_ship > 0:
        cobj_ship = row.get('COBJ_BNAM_Ship') or 0
        stbh = row.get('STBH') or 0
        stmp = row.get('STMP') or 0
        weap_ship = row.get('WEAP_KWDA_Ship') or 0
        stat = row.get('STAT') or 0
        furn = row.get('FURN') or 0
        pkin = row.get('PKIN') or 0
        has_ship_hardware = (cobj_ship > 0 or stbh > 0 or stmp > 0 or weap_ship > 0 or (stat + furn + pkin) > 5)
        # Wenn keine Schiffshardware vorliegt und es eine reine Lichtmod ist:
        if not has_ship_hardware and (row.get('LIGH') or 0) > 0:
            return False
        return True
        
    return False


def _exclude_non_city(row, cursor, cat_ids):
    """
    Schließt die Kategorie 'Städte' (ID 6) aus, wenn keine städtischen Merkmale vorliegen
    oder wenn es sich um einen reinen Quest-Startmarker / Touchpoint handelt.
    """
    mod_id = row.get('Mod_ID') or row.get('ID')
    component_id = row.get('Component_ID')
    
    is_city = _has_city_cells(row, cursor, component_id)
    
    if not is_city:
        city_id = 6  # ID 6 = Städte
        
        if city_id and city_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{city_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(628)  # Keine Stadt-Locations, urbanen Siedlungszellen oder Passanten-Zonen (Cro...
            _log_result(cursor, 1, mod_id, component_id, city_id, None, 1, reason)
            return reason
        return None

    # Quest-Touchpoint-Regel:
    # Wenn die Mod Quest-Merkmale besitzt, in Stadtzellen nur geringfügige Startmarker/Türen deklariert (<= 10),
    # keine eigene Stadt-Location besitzt und eine dominante Außenwelt-/Dungeon-/Schiff-Masse hat:
    has_own_city_lctn = (
        (row.get('LCTN_KYWD_City') or 0) > 0 or 
        (row.get('LCTN_KYWD_Settlement') or 0) > 0
    )
    if not has_own_city_lctn:
        qust = (row.get('QUST') or 0)
        is_quest = (qust > 0) or (row.get('Category_LOH_Classifier') == 4)
        city_struct = (row.get('calc_CELL_City_Structural_Refs') or 0)
        env_struct = (row.get('calc_CELL_Environment_Structural_Refs') or 0)
        
        if is_quest and (city_struct <= 10) and (env_struct > 100):
            # Prüfen, ob die Mod ein städtisches Lokal / Restaurant / Gebäude via PackIn mitbringt (z. B. TG Galactic Harvest)
            has_city_venue_packin = False
            if cursor and component_id:
                cursor.execute("""
                    SELECT 1 FROM Components_ESM_FormIDs
                    WHERE Component_ID = ? AND (
                        (Sig IN ('PKIN', 'GPOF') AND (LOWER(EDID) LIKE '%restaurant%' OR LOWER(EDID) LIKE '%gallux%' OR LOWER(EDID) LIKE '%newatlantis%'))
                        OR (Sig = 'CELL' AND (LOWER(EDID) LIKE '%restaurant%' OR LOWER(EDID) LIKE '%gallux%'))
                    )
                """, (component_id,))
                if cursor.fetchone():
                    has_city_venue_packin = True
                    
            if not has_city_venue_packin:
                city_id = 6  # ID 6 = Städte
                
                if city_id and city_id in cat_ids:
                    cursor.execute(f"""
                        UPDATE LoadOrder_Classifier_Matrix 
                        SET "{city_id}" = 0
                        WHERE Mod_ID = ? AND Component_ID = ?
                    """, (mod_id, component_id))
                    reason = _tr(629)  # Reiner Quest-Touchpoint/Startmarker in städtischer Zelle bei dominanter...
                    _log_result(cursor, 1, mod_id, component_id, city_id, None, 1, reason)
                    return reason

    return None


def _exclude_non_building(row, cursor, cat_ids):
    """
    Schließt die Kategorie 'Gebäude' (ID 7) aus, wenn keine Anzeichen für ein statisches Gebäude oder einen statischen Dungeon vorliegen.
    Ein Gebäude liegt vor, wenn:
    - Physische strukturelle Objekte platziert/verändert werden (STAT, FURN, PKIN > 0) 
      in vorhandenen Zellen außerhalb von Städten/Spielerheimen/Schiffen (calc_CELL_Environment > 0) oder Planet-Blocks (SFBK > 0)
    - ODER ein statischer Dungeon (LCTN_KYWD_Dungeon > 0) definiert wird
    - UND die Platzierung statisch und NICHT dynamisch über POI-Nodes erfolgt (PCBN und PCCN == 0)
    """
    mod_id = row.get('Mod_ID') or row.get('ID')
    component_id = row.get('Component_ID')
    
    # 1. Ausschluss dynamischer POI-Mechaniken
    pcbn = row.get('PCBN') or 0
    pccn = row.get('PCCN') or 0
    is_dynamic_poi = (pcbn > 0 or pccn > 0)
    
    if is_dynamic_poi:
        # Dynamische POIs sind niemals statische Gebäude
        is_building = False
    else:
        # 2. Prüfen, ob sich die Anpassung in einer Stadt/Siedlung befindet, ein Spielerheim oder eine Schiffsmod ist
        is_in_city = _has_city_cells(row, cursor, component_id)
        is_playerhome = _has_playerhome_cells(row, cursor, component_id)
        is_ship = _has_ship_cells(row, cursor, component_id)
        
        # Bestimme, ob verbleibende echte Wildnis-/Gebäudezellen existieren
        cell_env = row.get('calc_CELL_Environment') or 0
        env_struct_refs = row.get('calc_CELL_Environment_Structural_Refs') or 0
        has_wilderness = (cell_env > 0 or env_struct_refs > 0)
        
        # Ein harter Ausschluss erfolgt nur, wenn es sich um eine REINE Stadt-, Spielerheim- 
        # oder Schiffsmod handelt (d.h. wenn diese Bereiche berührt werden, aber KEINE Wildniszellen existieren)
        is_pure_city = is_in_city and not has_wilderness
        is_pure_playerhome = is_playerhome and not has_wilderness
        is_pure_ship = is_ship and not has_wilderness
        
        if is_pure_city or is_pure_playerhome or is_pure_ship:
            is_building = False
        else:
            # 3. Vorhandensein von statischen/strukturellen Objekten außerhalb von Städten prüfen
            pkin = row.get('PKIN') or 0
            has_structures = (env_struct_refs > 0 or pkin > 0)
            
            # 4. Echte Zellen-Überschreibungen (abzüglich Pack-In- und Dummy-Überschreibungen) oder Planetengenerierungs-Eingriffe prüfen
            sfbk = row.get('SFBK') or 0
            has_wilderness_cell_intervention = (cell_env > 0 or sfbk > 0)
            
            # 5. Dungeon-Keyword prüfen
            lctn_dungeon = row.get('LCTN_KYWD_Dungeon') or 0
            
            # Ein Gebäude liegt vor bei statischen Strukturen mit echtem Wildnis-Eingriff ODER wenn es als statischer Dungeon deklariert ist
            is_building = (has_structures and has_wilderness_cell_intervention) or (lctn_dungeon > 0)
    
    if not is_building:
        bld_id = 7  # ID 7 = Gebäude
        
        if bld_id and bld_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{bld_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(630)  # Keine statischen Gebäude-, Außenposten- oder Dungeon-Strukturen (STAT/FU...
            _log_result(cursor, 1, mod_id, component_id, bld_id, None, 1, reason)
            return reason
            
    return None


def _exclude_non_playerhome(row, cursor, cat_ids):
    """
    Schließt die Kategorie 'Spielerheime' (ID 8) aus, wenn keine Spielerheim-Merkmale vorliegen.
    Ein Spielerheim erfordert eine Spielerheim-Location ODER Spielerheim-Zellen mit strukturellen Objekten (STAT, FURN, PKIN).
    """
    mod_id = row.get('Mod_ID') or row.get('ID')
    component_id = row.get('Component_ID')
    
    is_playerhome = _has_playerhome_cells(row, cursor, component_id)
    
    if not is_playerhome:
        ph_id = 8  # ID 8 = Spielerheime
        
        if ph_id and ph_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{ph_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(631)  # Keine Spielerheim-Locations oder bewohnbaren Domizil-Zellen mit Einricht...
            _log_result(cursor, 1, mod_id, component_id, ph_id, None, 1, reason)
            return reason
    return None



def _exclude_non_creature(row, cursor, cat_ids):
    """
    Prüft, ob Referenzen für eine Kreaturenmod (NPC__KYWD_Creature oder RACE) vorliegen.
    Wenn nicht, wird die Kategorie 'Kreaturen' (33) in der Ausschlussmatrix auf 0 gesetzt.
    """
    creature_kywd = row.get('NPC__KYWD_Creature') or 0
    race = row.get('RACE') or 0
    
    if creature_kywd == 0 and race == 0:
        mod_id = row.get('Mod_ID') or row.get('ID')
        component_id = row.get('Component_ID')
        
        creature_id = 33  # ID 33 = Kreaturen
        
        if creature_id and creature_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{creature_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(632)  # Keine Kreaturen-NPCs oder nicht-humanoiden Rassen (RACE) definiert.
            _log_result(cursor, 1, mod_id, component_id, creature_id, None, 1, reason)
            return reason
    return None

def _exclude_non_companion(row, cursor, cat_ids):
    """
    Prüft, ob Referenzen für eine Begleiter-Mod (NPC__KYWD_Companion) vorliegen.
    Wenn nicht, wird die Kategorie 'Begleiter' (32) in der Ausschlussmatrix auf 0 gesetzt.
    """
    companion_kywd = row.get('NPC__KYWD_Companion') or 0
    
    if companion_kywd == 0:
        mod_id = row.get('Mod_ID') or row.get('ID')
        component_id = row.get('Component_ID')
        
        companion_id = 32  # ID 32 = Begleiter
        
        if companion_id and companion_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{companion_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(633)  # Keine Begleiter- oder Crew-NPCs mit Begleiter-Keywords vorhanden.
            _log_result(cursor, 1, mod_id, component_id, companion_id, None, 1, reason)
            return reason
    return None

def _exclude_non_npc(row, cursor, cat_ids):
    """
    Prüft, ob Referenzen für eine allgemeine/humanoide NPC-Mod (NPC_ abzüglich 
    Begleiter und Kreaturen) vorliegen.
    Wenn nicht, wird die Kategorie 'NPCs' (12) in der Ausschlussmatrix auf 0 gesetzt.
    """
    npc = row.get('NPC_') or 0
    comp = row.get('NPC__KYWD_Companion') or 0
    creat = row.get('NPC__KYWD_Creature') or 0
    
    pure_npc = max(0, npc - comp - creat)
    
    if pure_npc == 0:
        mod_id = row.get('Mod_ID') or row.get('ID')
        component_id = row.get('Component_ID')
        
        npcs_id = 12  # ID 12 = NPCs
        
        if npcs_id and npcs_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{npcs_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(634)  # Keine eigenständigen humanoiden Nicht-Spieler-Charaktere (NPCs) außerhal...
            _log_result(cursor, 1, mod_id, component_id, npcs_id, None, 1, reason)
            return reason
    return None

def _exclude_non_character(row, cursor, cat_ids):
    """
    Prüft, ob Referenzen für eine Charaktermod (CLFM_KYWD_Character, HDPT oder RACE) vorliegen.
    Wenn nicht, wird die Kategorie 'Charakter' (20) in der Ausschlussmatrix auf 0 gesetzt.
    """
    clfm_char = row.get('CLFM_KYWD_Character') or 0
    hdpt = row.get('HDPT') or 0
    race = row.get('RACE') or 0
    
    if clfm_char == 0 and hdpt == 0 and race == 0:
        mod_id = row.get('Mod_ID') or row.get('ID')
        component_id = row.get('Component_ID')
        
        char_id = 20  # ID 20 = Charakter
        
        if char_id and char_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{char_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(635)  # Keine Charakter-Anpassungen wie Frisuren, Kopfteile (HDPT), Farbvariante...
            _log_result(cursor, 1, mod_id, component_id, char_id, None, 1, reason)
            return reason
    return None

def _exclude_non_gameplay(row, cursor, cat_ids):
    """
    Prüft, ob Referenzen für eine Gameplaymod (PERK, PERK_Remove, AVIF, SPEL, SPEL_Remove, 
    ALCH, ALCH_Remove, MGEF, MGEF_Remove, ENCH oder ENCH_Remove) vorliegen.
    Wenn nicht, wird die Kategorie 'Gameplay' (11) in der Ausschlussmatrix auf 0 gesetzt.
    """
    perk = row.get('PERK') or 0
    perk_r = row.get('PERK_Remove') or 0
    avif = row.get('AVIF') or 0
    spel = row.get('SPEL') or 0
    spel_r = row.get('SPEL_Remove') or 0
    alch = row.get('ALCH') or 0
    alch_r = row.get('ALCH_Remove') or 0
    mgef = row.get('MGEF') or 0
    mgef_r = row.get('MGEF_Remove') or 0
    ench = row.get('ENCH') or 0
    ench_r = row.get('ENCH_Remove') or 0
    
    if (perk == 0 and perk_r == 0 and
            avif == 0 and
            spel == 0 and spel_r == 0 and
            alch == 0 and alch_r == 0 and
            mgef == 0 and mgef_r == 0 and
            ench == 0 and ench_r == 0):
        mod_id = row.get('Mod_ID') or row.get('ID')
        component_id = row.get('Component_ID')
        
        gameplay_id = 11  # ID 11 = Gameplay
        
        if gameplay_id and gameplay_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{gameplay_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(636)  # Keine Gameplay-Mechaniken wie Perks, Zauber/Fähigkeiten (SPEL), Magie-Ef...
            _log_result(cursor, 1, mod_id, component_id, gameplay_id, None, 1, reason)
            return reason
    return None



def _exclude_non_tweaks(row, cursor, cat_ids):
    """
    Prüft, ob Referenzen für eine Tweaksmod (GMST, MOVT, GLOB, CAMS oder CPTH) vorliegen.
    Wenn nicht, wird die Kategorie 'Tweaks' (19) in der Ausschlussmatrix auf 0 gesetzt.
    """
    gmst = row.get('GMST') or 0
    movt = row.get('MOVT') or 0
    glob = row.get('GLOB') or 0
    cams = row.get('CAMS') or 0
    cpth = row.get('CPTH') or 0
    
    if gmst == 0 and movt == 0 and glob == 0 and cams == 0 and cpth == 0:
        mod_id = row.get('Mod_ID') or row.get('ID')
        component_id = row.get('Component_ID')
        
        tweaks_id = 19  # ID 19 = Tweaks
        
        if tweaks_id and tweaks_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{tweaks_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(637)  # Keine Spieleinstellungen (GMST), globale Variablen (GLOB), Bewegungs- (M...
            _log_result(cursor, 1, mod_id, component_id, tweaks_id, None, 1, reason)
            return reason
    return None

def _exclude_non_sorting(row, cursor, cat_ids):
    """
    Schließt die Kategorie 'Sortierung' aus, wenn keine Overrides für Gegenstände
    (WEAP_Override, ARMO_Override, AMMO_Override, ALCH_Override, COBJ_Override, 
    MISC_Override, KEYM_Override, BOOK_Override) oder INNR (Instance Naming Rules) vorliegen.
    Zudem wird die Kategorie ausgeschlossen, wenn signifikante andere Record-Typen (Strukturen, Quests, NPCs, Kleidung/Waffen-Erstellung etc.)
    vorliegen und keine INNRs vorhanden sind.
    """
    mod_id = row.get('Mod_ID') or row.get('ID')
    component_id = row.get('Component_ID')

    sorting_id = 18  # ID 18 = Sortierung

    weap_o = row.get('WEAP_Override') or 0
    armo_o = row.get('ARMO_Override') or 0
    ammo_o = row.get('AMMO_Override') or 0
    alch_o = row.get('ALCH_Override') or 0
    cobj_o = row.get('COBJ_Override') or 0
    misc_o = row.get('MISC_Override') or 0
    keym_o = row.get('KEYM_Override') or 0
    book_o = row.get('BOOK_Override') or 0
    innr = row.get('INNR') or 0
    
    # Prüfe auf reine INNR-Mod (keine anderen Pointer außer INNR/INNR_Override)
    from Structure.Starfield_Get_Data import MOD_POINTER_COLS
    has_other_pointers = False
    for col in MOD_POINTER_COLS:
        if col.endswith('_Deleted') or col.endswith('_Disabled') or col.endswith('_Buried') or col.endswith('_Remove') or col.endswith('_Override'):
            continue
        if col in ('INNR', 'INNR_Override'):
            continue
        if (row.get(col) or 0) > 0:
            has_other_pointers = True
            break

    # Ausschlusskriterien für Sortierung:
    # Wenn die Mod keine INNR hat und signifikante andere Record-Typen aufweist, ist es keine Sortierungs-Mod.
    if innr == 0:
        exclude_sorting = False
        
        # Liste von Record-Typen, die eine Sortierungs-Mod ausschließen (Strukturen, Quests, NPCs, etc.)
        for col in ['CELL', 'NPC_', 'QUST', 'LCTN', 'DIAL', 'WRLD',
                    'MGEF', 'SPEL', 'ENCH', 'AVIF', 'PERK',
                    'WEAP', 'ARMO', 'COBJ', 'AMMO', 'ALCH']:
            if (row.get(col) or 0) > 0:
                exclude_sorting = True
                break
                
        if exclude_sorting:
            if sorting_id and sorting_id in cat_ids:
                cursor.execute(f"""
                    UPDATE LoadOrder_Classifier_Matrix 
                    SET "{sorting_id}" = 0
                    WHERE Mod_ID = ? AND Component_ID = ?
                """, (mod_id, component_id))
                reason = _tr(638)  # Modifikation enthält strukturelle Inhalts-Datensätze und besitzt keine I...
                _log_result(cursor, 1, mod_id, component_id, sorting_id, None, 1, reason)
                return reason

    if (weap_o == 0 and armo_o == 0 and ammo_o == 0 and alch_o == 0 and 
        cobj_o == 0 and misc_o == 0 and keym_o == 0 and book_o == 0 and innr == 0):
        
        if sorting_id and sorting_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{sorting_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(639)  # Keine Umbenennungs-Overrides für Gegenstände oder Instanz-Benennungsrege...
            _log_result(cursor, 1, mod_id, component_id, sorting_id, None, 1, reason)
            return reason
    return None

def _get_vehicle_furniture_count(row):
    """
    Summiert alle fahrzeugspezifischen Möbel-Referenzen.
    """
    vmrt = row.get('FURN_VMRT') or 0
    vcmt = row.get('FURN_VCMT') or 0
    vwwd = row.get('FURN_VWWD') or 0
    vctt = row.get('FURN_VCTT') or 0
    return vmrt + vcmt + vwwd + vctt

def _exclude_non_furnishing(row, cursor, cat_ids):
    """
    Prüft, ob Referenzen für eine Einrichtungsmod vorliegen.
    Die Mod wird ausgeschlossen, wenn:
    - Keine passenden Möbel (ohne Fahrzeuge), STAT, MSTT, PKIN oder GBFM vorhanden sind.
    - ODER wenn Welteingriffe (reale Zellen-Overrides, REFR) existieren, aber keinerlei Herstellungsrezepte (COBJ) angeboten werden (deutet auf Orts-/Umgebungsmod hin).
    """
    furn = row.get('FURN') or 0
    vehicle_furn = _get_vehicle_furniture_count(row)
    
    # Berechne echte Möbel (ohne Fahrzeuge)
    real_furn = furn - vehicle_furn
    
    stat = row.get('STAT') or 0
    mstt = row.get('MSTT') or 0
    pkin = row.get('PKIN') or 0
    
    gbfm = row.get('GBFM') or 0
    gbfm_vehicle = row.get('GBFM_EDID_Vehicle') or 0
    gbfm_crowd = row.get('GBFM_EDID_CrowdRegion') or 0
    real_gbfm = gbfm - gbfm_vehicle - gbfm_crowd
    
    has_furnishing_assets = (
        real_furn > 0 or 
        stat > 0 or 
        mstt > 0 or 
        pkin > 0 or 
        real_gbfm > 0
    )
    
    mod_id = row.get('Mod_ID') or row.get('ID')
    component_id = row.get('Component_ID')
    
    furnishing_id = 31  # ID 31 = Einrichtung
    
    if not has_furnishing_assets:
        if furnishing_id and furnishing_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{furnishing_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(640)  # Keine platzierbaren Möbel (FURN), Dekorationsobjekte (STAT/MSTT) oder Pa...
            _log_result(cursor, 1, mod_id, component_id, furnishing_id, None, 1, reason)
            return reason
            
    # Ergänzender Ausschluss bei reinen Welteingriffen ohne Rezept
    refr = row.get('REFR') or 0
    cobj = row.get('COBJ') or 0
    
    # Nutze die fertig berechnete Spalte aus dem View für echte Zellen-Überschreibungen
    real_cell_overrides = row.get('calc_CELL_Override_real') or 0
    has_world_placements = (real_cell_overrides > 0 or refr > 0)
    has_recipes = (cobj > 0)
    
    if has_world_placements and not has_recipes:
        if furnishing_id and furnishing_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{furnishing_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(641)  # Feste Platzierungen in der Spielwelt vorhanden, jedoch keine Herstellung...
            _log_result(cursor, 1, mod_id, component_id, furnishing_id, None, 1, reason)
            return reason
            
    return None

def _exclude_non_outpost(row, cursor, cat_ids):
    """
    Prüft, ob funktionale Referenzen für Außenposten (Habs, Generatoren, Extraktoren, Deko) vorliegen.
    Wenn weder schwere noch weiche Außenposten-Rezepte vorliegen, wird Außenposten (ID 30) ausgeschlossen.
    """
    cobj_heavy = row.get('COBJ_BNAM_Outpost_Heavy') or 0
    cobj_soft = row.get('COBJ_BNAM_Outpost_Soft') or 0
    
    if cobj_heavy == 0 and cobj_soft == 0:
        mod_id = row.get('Mod_ID') or row.get('ID')
        component_id = row.get('Component_ID')
        
        outpost_id = 30  # ID 30 = Außenposten
        
        if outpost_id and outpost_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{outpost_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(642)  # Keine Herstellungsrezepte für Außenposten-Module, Generatoren, Extraktor...
            _log_result(cursor, 1, mod_id, component_id, outpost_id, None, 1, reason)
            return reason
    return None

def _exclude_non_environment(row, cursor, cat_ids):
    """
    Prüft, ob visuelle, geografische oder physische Eingriffe in die Spielwelt/Umgebung (WRLD, Wildnis-Zellen, FLOR, WTHS, CLMT, REGN, BIOM, RSPJ, STDT) vorliegen.
    Wenn nicht, wird die Kategorie 'Umgebung' (ID 5) ausgeschlossen.
    Dabei werden Zelländerungen in Städten und auf Schiffen vom Gesamt-Zellzähler abgezogen (calc_CELL_Environment).
    """
    mod_id = row.get('Mod_ID') or row.get('ID')
    component_id = row.get('Component_ID')
    
    wrld = row.get('WRLD') or 0
    flor = row.get('FLOR') or 0
    flor_r = row.get('FLOR_Remove') or 0
    wths = row.get('WTHS') or 0
    clmt = row.get('CLMT') or 0
    regn = row.get('REGN') or 0
    biom = row.get('BIOM') or 0
    rspj = row.get('RSPJ') or 0
    stdt = row.get('STDT') or 0
    
    # Nutze direkt die fertig berechnete Spalte aus der Ergebnistabelle (View)
    wilderness_cells = row.get('calc_CELL_Environment') or 0
    city_cells = row.get('qry_CELL_City') or 0
    ship_cells = row.get('qry_CELL_Ship') or 0
    
    if (wrld == 0 and wilderness_cells == 0 and
        flor == 0 and flor_r == 0 and
        wths == 0 and
        clmt == 0 and regn == 0 and
        biom == 0 and
        rspj == 0 and stdt == 0):
        
        env_id = 5  # ID 5 = Umgebung
        
        if env_id and env_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{env_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            if city_cells > 0 or ship_cells > 0:
                reason = _tr_fmt(643, city_cells=city_cells, ship_cells=ship_cells)  # Keine Wildnis-Zellen oder Landschafts-Eingriffe vorhanden (Zellen liegen...
            else:
                reason = _tr(644)  # Keine Eingriffe in Weltkarten (WRLD), Wildnis-Zellen, Wetter (WTHS), Kli...
            _log_result(cursor, 1, mod_id, component_id, env_id, None, 1, reason)
            return reason
    return None

def _exclude_non_vehicle(row, cursor, cat_ids):
    """
    Prüft, ob Referenzen für eine Fahrzeugmod (GBFM_EDID_Vehicle oder FURN Fahrzeug-Subreferenzen) vorliegen.
    Wenn nicht, wird die Kategorie 'Fahrzeuge' (25) in der Ausschlussmatrix auf 0 gesetzt.
    """
    gbfm_vehicle = row.get('GBFM_EDID_Vehicle') or 0
    vehicle_furn = _get_vehicle_furniture_count(row)
    weap_vehicle = row.get('WEAP_KWDA_Vehicle') or 0
    
    if gbfm_vehicle == 0 and vehicle_furn == 0 and weap_vehicle == 0:
        mod_id = row.get('Mod_ID') or row.get('ID')
        component_id = row.get('Component_ID')
        
        vehicle_id = 25  # ID 25 = Fahrzeuge
        
        if vehicle_id and vehicle_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{vehicle_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(645)  # Keine Bodenfahrzeug-Blaupausen (GBFM), Fahrzeugsitze oder Fahrzeugbewaff...
            _log_result(cursor, 1, mod_id, component_id, vehicle_id, None, 1, reason)
            return reason
    return None

def _exclude_non_ship(row, cursor, cat_ids):
    """
    Prüft, ob Referenzen für eine Schiffsmod (GBFM (abzüglich Crowd- und Fahrzeug-Regionen), WEAP_KWDA_Ship, CLFM_KYWD_Ship, COBJ_BNAM_Ship, STMP, STND oder STBH) vorliegen, oder Schiffs-Zellen verändert werden.
    Wenn nicht, wird die Kategorie 'Schiffe' (24) in der Ausschlussmatrix auf 0 gesetzt.
    """
    mod_id = row.get('Mod_ID') or row.get('ID')
    component_id = row.get('Component_ID')
    
    gbfm = row.get('GBFM') or 0
    gbfm_crowd = row.get('GBFM_EDID_CrowdRegion') or 0
    gbfm_vehicle = row.get('GBFM_EDID_Vehicle') or 0
    weap_ship = row.get('WEAP_KWDA_Ship') or 0
    clfm_ship = row.get('CLFM_KYWD_Ship') or 0
    cobj_ship = row.get('COBJ_BNAM_Ship') or 0
    stmp = row.get('STMP') or 0
    stnd = row.get('STND') or 0
    stbh = row.get('STBH') or 0
    ship_npc = row.get('NPC__KYWD_Ship') or 0
    
    # Echte Schiffskonfigurationen (GBFM abzüglich Crowd- und Fahrzeug-Blaupausen)
    ship_gbfm = gbfm - gbfm_crowd - gbfm_vehicle
    
    # Prüfe Schiffs-Zellen-Eingriffe
    is_ship = _has_ship_cells(row, cursor, component_id)
    
    if (ship_gbfm <= 0 and weap_ship == 0 and clfm_ship == 0 and cobj_ship == 0 and stmp == 0 and stnd == 0 and stbh == 0 and ship_npc == 0 and not is_ship):
        
        ship_id = 24  # ID 24 = Schiffe
        
        if ship_id and ship_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{ship_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(646)  # Keine Schiffsbau-Komponenten (COBJ/GBFM), Schiffsinnenräume (Habs), Schi...
            _log_result(cursor, 1, mod_id, component_id, ship_id, None, 1, reason)
            return reason
    return None

def _exclude_non_remover(row, cursor, cat_ids):
    """
    Prüft, ob die Kriterien für eine Remover-Mod vorliegen:
    - Entweder ein Clutter-Remover (nur REFR/ACHR/CELL/WRLD mit Deleted > 50, Disabled > 100 oder Buried > 100)
    - Oder ein Spell/Effect-Remover (reines Override von SPEL/MGEF/EFSH/ENCH/ALCH/PERK/GMST mit gelöschten Records)
    
    Wenn diese Kriterien NICHT erfüllt sind, wird die Kategorie 'Remove' (28) ausgeschlossen.
    Wenn sie erfüllt sind, werden alle anderen Kategorien ausgeschlossen (eindeutiger Remover).
    """
    refr_deleted = row.get('REFR_Deleted') or 0
    refr_disabled = row.get('REFR_Disabled') or 0
    refr_buried = row.get('REFR_Buried') or 0
    spel_remove = row.get('SPEL_Remove') or 0
    mgef_remove = row.get('MGEF_Remove') or 0
    efsh_remove = row.get('EFSH_Remove') or 0
    ench_remove = row.get('ENCH_Remove') or 0
    alch_remove = row.get('ALCH_Remove') or 0
    perk_remove = row.get('PERK_Remove') or 0
    flor_remove = row.get('FLOR_Remove') or 0
    
    # 1. Clutter-Remover-Prüfung
    is_clutter_remover = False
    from Structure.Starfield_Get_Data import MOD_POINTER_COLS
    
    # Prüft, ob außer REFR, ACHR, CELL, WRLD (und KYWD) andere Pointer vorhanden sind
    has_other_pointers = False
    allowed_clutter = {"REFR", "ACHR", "CELL", "WRLD", "KYWD"}
    for col in MOD_POINTER_COLS:
        if col.endswith('_Deleted') or col.endswith('_Disabled') or col.endswith('_Buried') or col.endswith('_Remove') or col.endswith('_Override'):
            continue
        if col not in allowed_clutter and (row.get(col) or 0) > 0:
            has_other_pointers = True
            break
            
    has_required_clutter = (row.get("REFR") or 0) > 0 or (row.get("ACHR") or 0) > 0
    if not has_other_pointers and has_required_clutter:
        if refr_deleted > 50 or refr_disabled > 100 or refr_buried > 100:
            is_clutter_remover = True
            
    # 2. Spell/Effect-Remover-Prüfung
    is_spell_remover = False
    allowed_spell_keys = {
        "SPEL", "SPEL_Override", "MGEF", "MGEF_Override", "EFSH", "EFSH_Override",
        "ENCH", "ENCH_Override", "ALCH", "ALCH_Override",
        "PERK", "PERK_Override", "GMST", "GMST_Override", "KYWD",
        "FLOR", "FLOR_Override"
    }
    has_other_spell_pointers = False
    for col in MOD_POINTER_COLS:
        if col.endswith('_Deleted') or col.endswith('_Disabled') or col.endswith('_Buried') or col.endswith('_Remove') or col.endswith('_Override'):
            continue
        if col not in allowed_spell_keys and (row.get(col) or 0) > 0:
            has_other_spell_pointers = True
            break
            
    required_spell_keys = {"SPEL", "MGEF", "EFSH", "ENCH", "ALCH", "PERK", "FLOR"}
    has_required_spell = any((row.get(k) or 0) > 0 for k in required_spell_keys)
    
    if not has_other_spell_pointers and has_required_spell:
        is_pure_override = True
        for key in ["SPEL", "MGEF", "EFSH", "ENCH", "ALCH", "PERK", "GMST", "FLOR"]:
            val = row.get(key) or 0
            val_override = row.get(f"{key}_Override") or 0
            if val > 0 and val != val_override:
                is_pure_override = False
                break
                
        if is_pure_override:
            has_deleted_spells = (
                spel_remove > 0 or mgef_remove > 0 or efsh_remove > 0 or
                ench_remove > 0 or alch_remove > 0 or perk_remove > 0 or
                flor_remove > 0
            )
            if has_deleted_spells:
                is_spell_remover = True
                
    is_remover = is_clutter_remover or is_spell_remover
    
    mod_id = row.get('Mod_ID') or row.get('ID')
    component_id = row.get('Component_ID')
    
    remove_id = 28  # ID 28 = Remove
    
    if not is_remover:
        # Wenn kein Remover, wird die Kategorie 'Remove' auf 0 gesetzt
        if remove_id in cat_ids:
            cursor.execute(f"""
                UPDATE LoadOrder_Classifier_Matrix 
                SET "{remove_id}" = 0
                WHERE Mod_ID = ? AND Component_ID = ?
            """, (mod_id, component_id))
            reason = _tr(647)  # Erfüllt keine Kriterien einer reinen Deaktivierungs-Mod (weder massenhaf...
            _log_result(cursor, 1, mod_id, component_id, remove_id, None, 1, reason)
            return reason
    return None

def _detect_no_pointers_by_components(row, cursor, cat_ids):
    """
    Prüft, ob überhaupt Datenbank-Pointer (Referenzen auf Datensätze) vorhanden sind.
    Falls nicht (reine Asset-Mod), werden alle Kategorien auf 0 gesetzt, außer den
    durch Scans in BA2-Archiven identifizierten Asset-Kategorien (Gameplay, Texturen, Sound, Interface).
    """
    from Structure.Starfield_Get_Data import MOD_POINTER_COLS
    
    has_pointers = False
    for col in MOD_POINTER_COLS:
        # Ignoriere rein statusbasierte Zähler für Löschungen/Overrides
        if col.endswith('_Deleted') or col.endswith('_Disabled') or col.endswith('_Buried') or col.endswith('_Remove') or col.endswith('_Override'):
            continue
        val = row.get(col) or 0
        if val > 0:
            has_pointers = True
            break
            
    if has_pointers:
        # Wenn Pointer vorhanden sind, greift diese Asset-Regel nicht
        return None
        
    mod_id = row.get('Mod_ID') or row.get('ID')
    component_id = row.get('Component_ID')
    
    # 2. BA2-Asset-Prüfung modular über Hilfsfunktionen
    has_textures = _check_has_textures(cursor, mod_id) > 0
    has_audio = _check_has_sound(cursor, mod_id) > 0
    has_interface = _check_is_interface(cursor, mod_id) > 0
    
    # Scripte in BA2-Dateien prüfen
    cursor.execute("""
        SELECT File 
        FROM Components c 
        JOIN Mods_Components mc ON c.ID = mc.Component_ID 
        WHERE mc.Mod_ID = ? AND LOWER(c.File) LIKE '%.ba2'
    """, (mod_id,))
    ba2_files = [r[0] for r in cursor.fetchall()]
    
    has_scripts = False
    from Structure.Paths import STARFIELD_GAME_DATA_PATH
    from Structure.File_BA2_Parser import scan_ba2_archive_for_types
    for ba2_file in ba2_files:
        ba2_path = os.path.join(STARFIELD_GAME_DATA_PATH, ba2_file)
        if os.path.exists(ba2_path):
            ba2_flags = scan_ba2_archive_for_types(ba2_path)
            if ba2_flags.get("has_scripts"):
                has_scripts = True
                break
                
    # 4. IDs der Asset-Kategorien (IDs 11, 13, 16, 17)
    gameplay_id = 11   # ID 11 = Gameplay
    textures_id = 13   # ID 13 = Texturen
    sound_id = 16      # ID 16 = Sound
    interface_id = 17  # ID 17 = Interface
    
    # Bestimme, welche Kategorien erhalten bleiben
    keep_ids = []
    reason = _tr(648)  # Ausschließliche Asset-Mod ohne Pointer.
    
    if has_scripts and gameplay_id:
        keep_ids.append(gameplay_id)
        reason += "Scripte in BA2 gefunden -> Gameplay-Kategorie."
    elif has_interface and interface_id:
        keep_ids.append(interface_id)
        reason += "Interface-Dateien in BA2 gefunden -> Interface-Kategorie."
    elif has_textures and textures_id:
        keep_ids.append(textures_id)
        reason += "Texturen in BA2 gefunden -> Texturen-Kategorie."
    elif has_audio and sound_id:
        keep_ids.append(sound_id)
        reason += "Audio in BA2 gefunden -> Sound-Kategorie."
    else:
        # Falls keine BA2s geladen/gescannt werden konnten, bleiben alle Asset-Kategorien als Möglichkeit im Rennen,
        # aber alle anderen Kategorien (die Pointer erfordern) werden ausgeschlossen.
        for cid in [gameplay_id, textures_id, sound_id, interface_id]:
            if cid:
                keep_ids.append(cid)
        reason += "Keine eindeutigen Assets gescannt, alle Pointer-erfordernden Kategorien ausgeschlossen."
        
    # Alle anderen Kategorien in der Ausschlussmatrix ausschließen (auf 0 setzen)
    # Und die erkannten Asset-Kategorien explizit auf 1 setzen!
    set_clauses = []
    for col in cat_ids:
        val = 1 if col in keep_ids else 0
        set_clauses.append(f'"{col}" = {val}')
        
    if set_clauses:
        set_clause = ", ".join(set_clauses)
        cursor.execute(f"""
            UPDATE LoadOrder_Classifier_Matrix 
            SET {set_clause}
            WHERE Mod_ID = ? AND Component_ID = ?
        """, (mod_id, component_id))
        for col in cat_ids:
            if col not in keep_ids:
                _log_result(cursor, 1, mod_id, component_id, col, None, 1, _tr(649))  # Reine Datei-Erweiterung (Asset-Mod in BA2) ohne Masterfile-Einträge; die...
        return reason
        
    return None

def _exclude_non_overhaul(row, cursor, cat_ids):
    """
    Prüft technisch, ob die Mod ein Overhaul ist.
    Ein Overhaul verändert die Vanilla-Spielbasis durch eine hohe Anzahl an Overrides
    über mehrere funktionale Hauptbereiche hinweg oder durch eine massive absolute Override-Menge.
    Falls nicht, wird die Kategorie 'Overhaul' ausgeschlossen.
    """
    mod_id = row.get('Mod_ID') or row.get('ID')
    component_id = row.get('Component_ID')
    
    overhaul_id = 3  # ID 3 = Overhaul
    
    is_master = row.get('Is_Masterfile') or 0
    if is_master <= 0:
        if overhaul_id in cat_ids:
            cursor.execute(f'UPDATE LoadOrder_Classifier_Matrix SET "{overhaul_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mod_id, component_id))
            reason = _tr(650)  # Kein ESM-Masterfile vorhanden (Overhauls erfordern ein vollständiges ESM...
            _log_result(cursor, 1, mod_id, component_id, overhaul_id, None, 1, reason)
            return reason
        return None
        
    # Einteilung in funktionale Hauptbereiche
    # (Wir nutzen nun die berechneten Werte aus View_Components_References_Calc)
    total_override = row.get('calc_Total_Override_Val') or 0
    total_base = row.get('calc_Total_Base_Val') or 0
    ratio = (row.get('calc_Override_Ratio') or 0.0) * 100
    active_areas = row.get('calc_Overhaul_Active_Areas') or 0
    
    # Overhaul-Pfade prüfen:
    # Pfad A: Massive absolute Anzahl an Overrides
    is_massive = (total_override >= 1000)
    
    # Pfad B: Systemischer Eingriff (mittlere Skalierung mit hoher Konzentration und Bereichsdiversität)
    is_systemic = (total_override >= 250) and (ratio >= 40.0) and (active_areas >= 2)
    
    if not (is_massive or is_systemic):
        if overhaul_id in cat_ids:
            cursor.execute(f'UPDATE LoadOrder_Classifier_Matrix SET "{overhaul_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mod_id, component_id))
            reason = _tr_fmt(651, total_override=total_override, ratio=ratio, active_areas=active_areas)  # Insgesamt {total_override} Overrides bei einem Anteil von {ratio:.1f}% ü...
            _log_result(cursor, 1, mod_id, component_id, overhaul_id, None, 1, reason)
            return reason
        return None
        
    return None

def _exclude_non_bugfix(row, cursor, cat_ids):
    """
    Prüft hart, ob die Mod ein globaler Bugfix-Mod ist.
    Dazu gehört:
    - Hohe Override-Dichte (>= 95% der veränderbaren Datensätze sind Overrides).
    - Hohe Diversität (Veränderte Datensätze in >= 4 Kategorien).
    Falls nicht, wird die Kategorie 'Bugfix' ausgeschlossen.
    """
    mod_id = row.get('Mod_ID') or row.get('ID')
    component_id = row.get('Component_ID')

    bugfix_id = 2  # ID 2 = Bugfix

    # Override-Verhältnis und Heuristik-Werte direkt aus dem View beziehen
    override_ratio = row.get('calc_Override_Ratio') or 0.0
    total_base_val = row.get('calc_Total_Base_Val') or 0
    num_override_categories = row.get('calc_Num_Override_Categories') or 0

    if total_base_val < 20:
        if bugfix_id in cat_ids:
            cursor.execute(f'UPDATE LoadOrder_Classifier_Matrix SET "{bugfix_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mod_id, component_id))
            reason = _tr_fmt(652, total_base_val=total_base_val)  # Mit nur {total_base_val} geänderten Basis-Datensätze liegt ein zu gering...
            _log_result(cursor, 1, mod_id, component_id, bugfix_id, None, 1, reason)
            return reason
        return None

    if not (override_ratio >= 0.95 and num_override_categories >= 4):
        if override_ratio < 0.95:
            reason = _tr_fmt(653, override_ratio=override_ratio, num_override_categories=num_override_categories)  # Der Anteil von {override_ratio:.1%} Overrides über {num_override_categor...
        else:
            reason = _tr_fmt(654, num_override_categories=num_override_categories)  # Die Breite der Overrides mit nur {num_override_categories} betroffenen K...
            
        if bugfix_id in cat_ids:
            cursor.execute(f'UPDATE LoadOrder_Classifier_Matrix SET "{bugfix_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mod_id, component_id))
            _log_result(cursor, 1, mod_id, component_id, bugfix_id, None, 1, reason)
            return reason
        return None
        
    return None

def _exclude_non_quest(row, cursor, cat_ids):
    """
    Prüft hart, ob die Mod eine echte Quest-Mod ist.
    Falls nicht, wird die Kategorie 'Quest' ausgeschlossen.
    """
    mod_id = row.get('Mod_ID') or row.get('ID')
    component_id = row.get('Component_ID')
            
    quest_id = 4  # ID 4 = Quest

    qust = row.get('QUST') or 0
    if qust == 0:
        if quest_id in cat_ids:
            cursor.execute(f'UPDATE LoadOrder_Classifier_Matrix SET "{quest_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mod_id, component_id))
            reason = _tr(655)  # Keine Quest-Datensätze (QUST) im Masterfile definiert.
            _log_result(cursor, 1, mod_id, component_id, quest_id, None, 1, reason)
            return reason
        return None
        
    full = row.get('QUST_FULL') or 0
    qobj = row.get('QUST_QOBJ') or 0
    if full == 0:
        # Keine Quest mit Name im Logbuch vorhanden
        if quest_id in cat_ids:
            cursor.execute(f'UPDATE LoadOrder_Classifier_Matrix SET "{quest_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mod_id, component_id))
            reason = _tr(656)  # Quests besitzen keine sichtbaren Namen (FULL) für das Missions-Tagebuch...
            _log_result(cursor, 1, mod_id, component_id, quest_id, None, 1, reason)
            return reason
        return None
        
    dial = row.get('DIAL') or 0
    # Wenn die Mod nur eine einzige Quest registriert, aber sehr viele Dialoge besitzt,
    # handelt es sich in der Regel um ein Service-/Funktionsterminal bzw. einen Service-NPC (Mechanik-Mod).
    if qust == 1 and dial >= 50:
        if quest_id in cat_ids:
            cursor.execute(f'UPDATE LoadOrder_Classifier_Matrix SET "{quest_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mod_id, component_id))
            reason = _tr(657)  # Einzelne Steuerungs-Quest dient ausschließlich als technischer Dialog- o...
            _log_result(cursor, 1, mod_id, component_id, quest_id, None, 1, reason)
            return reason
        return None
        
    qtyp_0 = row.get('QUST_QTYP_0') or 0
    qtyp_1 = row.get('QUST_QTYP_1') or 0
    qtyp_2 = row.get('QUST_QTYP_2') or 0
    qtyp_3 = row.get('QUST_QTYP_3') or 0
    qtyp_4 = row.get('QUST_QTYP_4') or 0
    qtyp_5 = row.get('QUST_QTYP_5') or 0
    dial = row.get('DIAL') or 0
    dial_override = row.get('DIAL_Override') or 0
    info = row.get('INFO') or 0
    info_override = row.get('INFO_Override') or 0
    
    # Berechne neu hinzugefügte Dialoge (Gesamt minus Overrides)
    new_dial = max(0, dial - dial_override)
    new_info = max(0, info - info_override)
    
    # Pfad A1: Klassische Story-Quest mit neuen Dialogen (neue Dialoge + mindestens 1 Ziel)
    is_story_quest_new = qobj > 0 and (
        # 1. Echte Haupt-, Fraktions- oder Nebenquest (Typ 1, 2, 4) mit Mindestmaß an neuen Dialogen
        ((qtyp_1 > 0 or qtyp_2 > 0 or qtyp_4 > 0) and new_dial >= 5 and new_info >= 10) or
        # 2. Sonstige / kleinere / Standard-Quests (Typ 0, 3, 5), aber mit einer substanziellen neuen Dialogdichte
        ((qtyp_0 > 0 or qtyp_3 > 0 or qtyp_5 > 0) and new_dial >= 15 and new_info >= 30)
    )
    
    # Pfad A2: Überschriebene/Übersetzte Story-Quest (Dialog-Overrides + mindestens 5 Ziele)
    is_story_quest_override = qobj >= 5 and (
        # 1. Echte Haupt-, Fraktions- oder Nebenquest (Typ 1, 2, 4) mit Mindestmaß an Dialogen
        ((qtyp_1 > 0 or qtyp_2 > 0 or qtyp_4 > 0) and dial >= 5 and info >= 10) or
        # 2. Sonstige / kleinere / Standard-Quests (Typ 0, 3, 5), aber mit einer substanziellen Dialogdichte
        ((qtyp_0 > 0 or qtyp_3 > 0 or qtyp_5 > 0) and dial >= 15 and info >= 30)
    )
    
    # Pfad B: Abenteuer-/Dungeon-Quest (Stumme Quest mit hoher Anzahl an Zielen, z.B. >= 30)
    is_silent_adventure = qobj >= 30
    
    is_real_quest = is_story_quest_new or is_story_quest_override or is_silent_adventure
    
    if not is_real_quest:
        if quest_id in cat_ids:
            cursor.execute(f'UPDATE LoadOrder_Classifier_Matrix SET "{quest_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mod_id, component_id))
            reason = _tr(658)  # Quest erfüllt weder die Kriterien einer Story-Quest mit neuen Dialogen n...
            _log_result(cursor, 1, mod_id, component_id, quest_id, None, 1, reason)
            return reason
        return None
    return None


def apply_exclusion_rules(row, cursor=None, log_msg=None, cat_ids=None):
    """
    Wendet nacheinander alle registrierten Ausschlussregeln auf die Matrixtabelle an.
    Gibt ein Tuple (Ergebnis_Hinweis oder None, Liste_der_Hinweise) zurück.
    """
    if cursor is None:
        return _tr(612)  # Keine Datenbank-Verbindung für Ausschlussmatrix
        
    if cat_ids is None:
        cursor.execute("SELECT ID FROM Categories_LOH ORDER BY Position")
        cat_ids = [r[0] for r in cursor.fetchall()]
        
    # Liste aller registrierten Ausschlussregeln
    rules = [
        _detect_no_pointers_by_components,
        _exclude_non_remover,
        _exclude_non_skin,
        _exclude_non_item,
        _exclude_non_vehicle,
        _exclude_non_ship,
        _exclude_non_crafting,
        _exclude_non_weapon,
        _exclude_non_clothing,
        _exclude_non_character,
        _exclude_non_tweaks,
        _exclude_non_sorting,
        _exclude_non_interface,
        _exclude_non_sound,
        _exclude_non_effects,
        _exclude_non_light,
        _exclude_non_textures,
        _exclude_non_creature,
        _exclude_non_companion,
        _exclude_non_npc,
        _exclude_non_gameplay,
        _exclude_non_plants,
        _exclude_non_poi,
        _exclude_non_furnishing,
        _exclude_non_outpost,
        _exclude_non_playerhome,
        _exclude_non_building,
        _exclude_non_city,
        _exclude_non_environment,
        _exclude_non_quest,
        _exclude_non_overhaul,
        _exclude_non_bugfix,
        _exclude_non_bgs
    ]
    
    notes = []
    for rule in rules:
        note = rule(row, cursor, cat_ids)
        if note:
            notes.append(note)
            if rule == _detect_no_pointers_by_components:
                break
            
    if notes:
        return ", ".join(notes)
    return _tr(613)  # Ausschlussmatrix angewendet (Klassifizierung ausstehend)


def _evaluate_and_assign_classifications(cursor, cat_ids, log_msg, step_name="", target_column="Category_LOH_Classifier", matrix_table="LoadOrder_Classifier_Matrix", is_sub_run=False, cat_names=None):
    """
    Prüft die Matrix für bisher unbestimmte Mods, findet die Kategorie mit dem eindeutig
    höchsten Wert (> 0) und trägt diese in 'Mods.<target_column>' ein.
    Gibt ein Tuple (erfolgreiche_zuweisungen, verbleibende_unbestimmte) zurück.
    """
    cat_names = cat_names or {}

    where_unresolved = f"m.{target_column} IS NULL"
    if is_sub_run:
        where_unresolved += " AND m.Category_LOH_Classifier IS NOT NULL"

    cursor.execute(f"""
        SELECT 
            m.ID AS Mod_ID,
            c.ID AS Component_ID,
            m.Name_Online,
            m.Name_ContentCatalog,
            c.File AS Masterfile_Name
        FROM Mods m
        JOIN Mods_Components mc ON m.ID = mc.Mod_ID
        JOIN Components c ON mc.Component_ID = c.ID
        WHERE m.State = 1 AND c.Is_Masterfile > 0
          AND {where_unresolved}
    """)
    unresolved_mods = [dict(r) for r in cursor.fetchall()]
    
    success_count = 0
    col_select = ", ".join([f'"{cat_id}"' for cat_id in cat_ids])
    
    for row in unresolved_mods:
        mod_id = row['Mod_ID']
        component_id = row['Component_ID']
        mod_name = row['Name_Online'] or row['Name_ContentCatalog'] or _tr_fmt(611, mod_id=mod_id)  # Mod ID {mod_id}
        masterfile_name = row['Masterfile_Name']
        
        cursor.execute(f'SELECT {col_select} FROM {matrix_table} WHERE Mod_ID = ? AND Component_ID = ?', (mod_id, component_id))
        matrix_row = cursor.fetchone()
        
        max_val = 0
        best_cats = []
        if matrix_row:
            for cat_id in cat_ids:
                val = matrix_row[str(cat_id)] or 0
                if val > max_val:
                    max_val = val
                    best_cats = [cat_id]
                elif val == max_val and val > 0:
                    best_cats.append(cat_id)
        
        if len(best_cats) == 1:
            final_cat_id = best_cats[0]
            cursor.execute(f"""
                UPDATE Mods 
                SET {target_column} = ?
                WHERE ID = ?
            """, (final_cat_id, mod_id))
            
            cat_name = cat_names.get(final_cat_id, str(final_cat_id))
            
            success_count += 1
            log_prefix = _tr(608) if is_sub_run else _tr(607)  # [SUBKLASSIFIZIERT / [KLASSIFIZIERT
            cat_type = _tr(610) if is_sub_run else _tr(609)  # Subkategorie / Kategorie
            log_msg(_tr_fmt(604, log_prefix=log_prefix, step_name=step_name, mod_name=mod_name, masterfile_name=masterfile_name, cat_type=cat_type, cat_name=cat_name, max_val=max_val))  # Klassifizierungsergebnis pro Mod
            
    # Zähle verbleibende unbestimmte Mods
    cursor.execute(f"""
        SELECT COUNT(DISTINCT m.ID) 
        FROM Mods m
        JOIN Mods_Components mc ON m.ID = mc.Mod_ID
        JOIN Components c ON mc.Component_ID = c.ID
        WHERE m.State = 1 AND c.Is_Masterfile > 0
          AND {where_unresolved}
    """)
    remaining_count = cursor.fetchone()[0] or 0
    
    return success_count, remaining_count



# ==============================================================================
# MODULARE PRÜFSCHRITTE DER KLASSIFIZIERUNGS-PIPELINE
# ==============================================================================

def _step_exclusions(cursor, cat_map, cat_ids, ctx):
    query = """
        SELECT 
            m.ID AS Mod_ID,
            v.Component_ID,
            m.Name_Online,
            m.Name_ContentCatalog,
            m.Author,
            v.Component_File AS Masterfile_Name,
            c.Is_Masterfile,
            v.*
        FROM View_Components_References_Matrix v
        JOIN Components c ON v.Component_ID = c.ID
        JOIN Mods_Components mc ON c.ID = mc.Component_ID
        JOIN Mods m ON mc.Mod_ID = m.ID
        WHERE m.State = 1 AND c.Is_Masterfile > 0
    """
    cursor.execute(query)
    rows = [dict(r) for r in cursor.fetchall()]

    col_names = ", ".join([f'"{cat_id}"' for cat_id in cat_ids])
    placeholders = ", ".join(["?"] * (len(cat_ids) + 2))
    insert_sql = f'INSERT INTO LoadOrder_Classifier_Matrix (Mod_ID, Component_ID, {col_names}) VALUES ({placeholders})'

    for row in rows:
        mod_id = row['Mod_ID']
        component_id = row['Component_ID']
        mod_name = row['Name_Online'] or row['Name_ContentCatalog'] or f"Mod ID {mod_id}"
        masterfile_name = row['Masterfile_Name']

        # Initialisieren der Matrix für diesen Mod/Komponente mit standardmäßig 1
        cursor.execute(insert_sql, [mod_id, component_id] + [1] * len(cat_ids))
        ctx.log_msg(_tr_fmt(603, mod_name=mod_name, masterfile_name=masterfile_name))  # [INITIALISIERT] Matrix-Zeile mit Standardwert 1 angelegt

        # Schritt 1: Ausschlussregeln anwenden
        apply_exclusion_rules(row, cursor=cursor, log_msg=ctx.log_msg, cat_ids=cat_ids)


def _step_dummy_exclusions(cursor, cat_map, cat_ids, ctx):
    """
    Schritt 2: Qualitativer Dummy- & Netto-Ausschluss.
    Prüft für alle noch aktiven Kategorien (Wert == prev_level), ob nach Abzug von Dummies, 
    Script-Helpern und abgeleiteten Modulen noch echte Netto-Inhalte (> 0) vorliegen.
    Kategorien mit Netto == 0 werden in der Matrix auf 0 gesetzt (ausgeschlossen).
    Alle verbleibenden aktiven Kategorien werden auf curr_level angehoben.
    """
    unresolved_rows = ctx.get_unresolved_rows(cursor)

    clothing_id = cat_map.get('Kleidung')
    npcs_id = cat_map.get('NPCs')
    companion_id = cat_map.get('Begleiter')
    creature_id = cat_map.get('Kreaturen')
    waffen_id = cat_map.get('Waffen')
    crafting_id = cat_map.get('Crafting')
    furn_id = cat_map.get('Einrichtung')
    bld_id = cat_map.get('Gebäude')
    ship_id = cat_map.get('Schiffe')
    outpost_id = cat_map.get('Außenposten')

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        # 1. Kleidung prüfen
        if clothing_id and (urow.get(str(clothing_id)) or 0) == ctx.prev_level:
            val_out = urow.get('dim_calc_outer_Kleidung') or 0
            val_in = urow.get('dim_calc_inner_Kleidung') or 0
            if val_out == 0 and val_in == 0:
                cursor.execute(f'UPDATE {ctx.matrix_table} SET "{clothing_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mid, cid))
                armo = urow.get('ARMO') or 0
                armo_dummy = urow.get('ARMO_Dummy') or 0
                ctx.log_result(cursor, mid, cid, clothing_id, None, 1, _tr_fmt(659, armo=armo, armo_dummy=armo_dummy))  # Alle {armo} Rüstungs-/Kleidungs-Datensätze sind interne Dummies oder Sha...

        # 2. NPCs prüfen
        if npcs_id and (urow.get(str(npcs_id)) or 0) == ctx.prev_level:
            val_out = urow.get('dim_calc_outer_NPCs') or 0
            val_in = urow.get('dim_calc_inner_NPCs') or 0
            if val_out == 0 and val_in == 0:
                cursor.execute(f'UPDATE {ctx.matrix_table} SET "{npcs_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mid, cid))
                npc = urow.get('NPC_') or 0
                npc_dummy = urow.get('NPC__Dummy') or 0
                ctx.log_result(cursor, mid, cid, npcs_id, None, 1, _tr_fmt(660, npc=npc, npc_dummy=npc_dummy))  # Alle {npc} NPC-Datensätze sind Schaufensterpuppen, Steuerungs-Dummies ('...

        # 3. Begleiter prüfen (Dummy- & Netto-Ausschluss)
        if companion_id and (urow.get(str(companion_id)) or 0) == ctx.prev_level:
            val_out = urow.get('dim_calc_outer_Begleiter') or 0
            val_in = urow.get('dim_calc_inner_Begleiter') or 0
            if val_out == 0 and val_in == 0:
                cursor.execute(f'UPDATE {ctx.matrix_table} SET "{companion_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mid, cid))
                npc = urow.get('NPC_') or 0
                npc_dummy = urow.get('NPC__Dummy') or 0
                ctx.log_result(cursor, mid, cid, companion_id, None, 1, _tr_fmt(661, npc=npc, npc_dummy=npc_dummy))  # Alle {npc} NPC-Datensätze sind Schaufensterpuppen oder Dummies ('NPC__Du...

        # 4. Kreaturen prüfen (Dummy- & Netto-Ausschluss)
        if creature_id and (urow.get(str(creature_id)) or 0) == ctx.prev_level:
            val_out = urow.get('dim_calc_outer_Kreaturen') or 0
            val_in = urow.get('dim_calc_inner_Kreaturen') or 0
            if val_out == 0 and val_in == 0:
                cursor.execute(f'UPDATE {ctx.matrix_table} SET "{creature_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mid, cid))
                npc = urow.get('NPC_') or 0
                npc_dummy = urow.get('NPC__Dummy') or 0
                ctx.log_result(cursor, mid, cid, creature_id, None, 1, _tr_fmt(662, npc_dummy=npc_dummy))  # Keine lebendigen Kreaturen-Akteure vorhanden ('NPC__KYWD_Creature': 0, '...

        # 5. Waffen prüfen
        if waffen_id and (urow.get(str(waffen_id)) or 0) == ctx.prev_level:
            val_out = urow.get('dim_calc_outer_Waffen') or 0
            val_in = urow.get('dim_calc_inner_Waffen') or 0
            if val_out == 0 and val_in == 0:
                cursor.execute(f'UPDATE {ctx.matrix_table} SET "{waffen_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mid, cid))
                weap = urow.get('WEAP') or 0
                weap_helper = urow.get('WEAP_KWDA_Helper') or 0
                weap_ship = urow.get('WEAP_KWDA_Ship') or 0
                weap_veh = urow.get('WEAP_KWDA_Vehicle') or 0
                ctx.log_result(cursor, mid, cid, waffen_id, None, 1, _tr_fmt(663, weap=weap, weap_helper=weap_helper, weap_ship=weap_ship, weap_veh=weap_veh))  # Alle {weap} Waffen-Datensätze dienen als Script-Helper ({weap_helper}),...

        # 6. Crafting prüfen
        if crafting_id and (urow.get(str(crafting_id)) or 0) == ctx.prev_level:
            val_out = urow.get('dim_calc_outer_Crafting') or 0
            val_in = urow.get('dim_calc_inner_Crafting') or 0
            if val_out == 0 and val_in == 0:
                cursor.execute(f'UPDATE {ctx.matrix_table} SET "{crafting_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mid, cid))
                cobj = urow.get('COBJ') or 0
                ctx.log_result(cursor, mid, cid, crafting_id, None, 1, _tr_fmt(664, cobj=cobj))  # Alle {cobj} Herstellungsrezepte (COBJ) sind Schiffs- oder Außenposten-Mo...
            elif (urow.get('dim_calc_outer_Skins') or 0) > 0:
                # Prüfe, ob eigenständige herstellbare Realobjekte deklariert wurden
                real_items = (
                    (urow.get('WEAP') or 0) +
                    max(0, (urow.get('ARMO') or 0) - (urow.get('ARMO_Dummy') or 0)) +
                    (urow.get('AMMO') or 0) +
                    (urow.get('ALCH') or 0) +
                    (urow.get('MISC') or 0) +
                    (urow.get('FURN') or 0)
                )
                if real_items == 0:
                    cursor.execute(f'UPDATE {ctx.matrix_table} SET "{crafting_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mid, cid))
                    cobj = urow.get('COBJ') or 0
                    ctx.log_result(cursor, mid, cid, crafting_id, None, 1, _tr_fmt(665, cobj=cobj))  # Alle {cobj} Herstellungsrezepte (COBJ) dienen als reine Werkbank-Auswahl...

        # 7. Einrichtung prüfen
        if furn_id and (urow.get(str(furn_id)) or 0) == ctx.prev_level:
            val_out = urow.get('dim_calc_outer_Einrichtung') or 0
            val_in = urow.get('dim_calc_inner_Einrichtung') or 0
            if val_out == 0 and val_in == 0:
                cursor.execute(f'UPDATE {ctx.matrix_table} SET "{furn_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mid, cid))
                furn = urow.get('FURN') or 0
                ctx.log_result(cursor, mid, cid, furn_id, None, 1, _tr_fmt(666, furn=furn))  # Alle {furn} Möbel-Datensätze (FURN) dienen als Fahrzeug-Steuersitze; kei...

        # 8. Gebäude prüfen (Dummy- & Workshop-Netto-Ausschluss)
        if bld_id and (urow.get(str(bld_id)) or 0) == ctx.prev_level:
            cobj = urow.get('COBJ') or 0
            pkin = urow.get('PKIN') or 0
            cobj_outpost = urow.get('COBJ_BNAM_Outpost_Soft') or 0
            wrld = urow.get('WRLD') or 0
            sfbk = urow.get('SFBK') or 0
            dungeon = urow.get('LCTN_KYWD_Dungeon') or 0
            
            is_workshop_decor_only = (
                dungeon == 0 and 
                wrld == 0 and 
                sfbk == 0 and 
                (cobj > 0 or pkin > 0 or cobj_outpost > 0)
            )
            if is_workshop_decor_only:
                cursor.execute(f'UPDATE {ctx.matrix_table} SET "{bld_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mid, cid))
                ctx.log_result(cursor, mid, cid, bld_id, None, 1, _tr_fmt(667, pkin=pkin, cobj=cobj))  # Vorhandene Zellen sind reine Workshop-PackIns ({pkin}) oder Testräume zu...

        # 9. Schiffe prüfen (Snap-Node-Ausschluss bei reinen Außenposten-Mods)
        if ship_id and (urow.get(str(ship_id)) or 0) == ctx.prev_level:
            cobj_ship = urow.get('COBJ_BNAM_Ship') or 0
            weap_ship = urow.get('WEAP_KWDA_Ship') or 0
            clfm_ship = urow.get('CLFM_KYWD_Ship') or 0
            cell_ship = (urow.get('qry_CELL_Ship') or 0) + (urow.get('qry_CELL_Ship_PackIn') or 0)
            cobj_op = (urow.get('COBJ_BNAM_Outpost_Heavy') or 0) + (urow.get('COBJ_BNAM_Outpost_Soft') or 0)
            outpost_active = outpost_id and (urow.get(str(outpost_id)) or 0) == ctx.prev_level

            # Echte Schiffshardware erfordert Schiffs-Rezepte (COBJ_BNAM_Ship), Schiffsbewaffnung,
            # Schiffslackierungen oder ein klares Übergewicht an Schiffs-Habs gegenüber Außenposten-Modulen.
            # Reine Snap-Nodes, Landeplatz-PackIns oder Frachtschiff-Vorlagen begründen keine Schiffsklasse.
            has_real_ship_hardware = (
                cobj_ship > 0 or 
                weap_ship > 0 or 
                clfm_ship > 0 or 
                (cell_ship > cobj_op and cell_ship >= 10)
            )

            if not has_real_ship_hardware and cobj_op > 0 and outpost_active:
                cursor.execute(f'UPDATE {ctx.matrix_table} SET "{ship_id}" = 0 WHERE Mod_ID = ? AND Component_ID = ?', (mid, cid))
                ctx.log_result(cursor, mid, cid, ship_id, None, 1, 
                    _tr(668))  # Vorhandene Snap-Nodes (STND/STMP/STBH) und Hilfsstrukturen dienen als mo...

        # Hebe alle verbleibenden aktiven Kategorien auf Stufe curr_level an
        set_clauses_2 = [f'"{c}" = CASE WHEN "{c}" = {ctx.prev_level} THEN {ctx.curr_level} ELSE "{c}" END' for c in cat_ids]
        cursor.execute(f"""
            UPDATE {ctx.matrix_table}
            SET {", ".join(set_clauses_2)}
            WHERE Mod_ID = ? AND Component_ID = ?
        """, (mid, cid))


def _step_system_priority(cursor, cat_map, cat_ids, ctx, category_id, reason_text):
    """Generische Subfunktion für die zwingenden System-Prioritäten der Phase B."""
    cat_id = category_id
    if not cat_id:
        ctx.lift_uncollided(cursor)
        return

    cursor.execute(f"""
        SELECT Mod_ID, Component_ID 
        FROM {ctx.matrix_table}
        WHERE "{cat_id}" = {ctx.prev_level} AND Mod_ID IN (
            SELECT m.ID FROM Mods m WHERE {ctx.unresolved_where}
        )
    """)
    candidates = cursor.fetchall()
    for row in candidates:
        mid, cid = row[0], row[1]
        for other_cid in cat_ids:
            if other_cid != cat_id:
                ctx.log_result(cursor, mid, cid, other_cid, cat_id, 2, reason_text)

    cursor.execute(f"""
        UPDATE {ctx.matrix_table}
        SET "{cat_id}" = {ctx.curr_level}
        WHERE "{cat_id}" = {ctx.prev_level} AND Mod_ID IN (
            SELECT m.ID FROM Mods m WHERE {ctx.unresolved_where}
        )
    """)
    ctx.lift_uncollided(cursor)


def _step_bgs(cursor, cat_map, cat_ids, ctx):
    _step_system_priority(cursor, cat_map, cat_ids, ctx, 1, _tr(669))  # ID 1 = BGS


def _step_bugfix(cursor, cat_map, cat_ids, ctx):
    _step_system_priority(cursor, cat_map, cat_ids, ctx, 2, _tr(670))  # ID 2 = Bugfix


def _step_overhaul(cursor, cat_map, cat_ids, ctx):
    _step_system_priority(cursor, cat_map, cat_ids, ctx, 3, _tr(671))  # ID 3 = Overhaul


def _step_quest(cursor, cat_map, cat_ids, ctx):
    _step_system_priority(cursor, cat_map, cat_ids, ctx, 4, _tr(672))  # ID 4 = Quest



def _step_world_cascade(cursor, cat_map, cat_ids, ctx):
    poi_id = cat_map.get('POIs') or cat_map.get('POI') or cat_map.get('Points of Interest')
    city_id = cat_map.get('Städte')
    playerhome_id = cat_map.get('Spielerheime')
    building_id = cat_map.get('Gebäude')
    outpost_id = cat_map.get('Außenposten')
    env_id = cat_map.get('Umgebung')

    cell_cat_ids = [cid for cid in [poi_id, city_id, playerhome_id, building_id, outpost_id, env_id] if cid is not None]
    non_cell_ids = ctx.get_non_duel_ids(cell_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        # Sequentielle Case-Hierarchie: Erstes aktives Weltkriterium auswählen
        # POIs > Städte > Spielerheime > Gebäude > Außenposten > Umgebung
        selected_cat = None
        if poi_id and (urow.get(str(poi_id)) or 0) == ctx.prev_level:
            selected_cat = poi_id
        elif city_id and (urow.get(str(city_id)) or 0) == ctx.prev_level:
            selected_cat = city_id
        elif playerhome_id and (urow.get(str(playerhome_id)) or 0) == ctx.prev_level:
            selected_cat = playerhome_id
        elif building_id and (urow.get(str(building_id)) or 0) == ctx.prev_level:
            selected_cat = building_id
        elif outpost_id and (urow.get(str(outpost_id)) or 0) == ctx.prev_level:
            selected_cat = outpost_id
        elif env_id and (urow.get(str(env_id)) or 0) == ctx.prev_level:
            selected_cat = env_id

        if selected_cat is not None:
            selected_name = ctx.get_cat_display_name(selected_cat)
            # Protokolliere alle anderen Welt-Kandidaten, die aktiv waren und ausgestochen wurden
            for other_w_id in cell_cat_ids:
                if other_w_id != selected_cat and (urow.get(str(other_w_id)) or 0) == ctx.prev_level:
                    other_w_name = ctx.get_cat_display_name(other_w_id)
                    ctx.log_result(cursor, mid, cid, other_w_id, selected_cat, 3, _tr_fmt(673, selected_name=selected_name, other_w_name=other_w_name))  # Kaskadierende Welt-Priorisierung: '{selected_name}' sticht '{other_w_nam...

            ctx.promote_winner(cursor, mid, cid, selected_cat, non_cell_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_objects(cursor, cat_map, cat_ids, ctx):
    # Die 7 Objekt-Kategorien mit ihren Massen-Kennzahlen (dim_calc_outer_*)
    object_cat_tuples = [
        ("Waffen", "dim_calc_outer_Waffen"),
        ("Kleidung", "dim_calc_outer_Kleidung"),
        ("Pflanzen", "dim_calc_outer_Pflanzen"),
        ("Crafting", "dim_calc_outer_Crafting"),
        ("Einrichtung", "dim_calc_outer_Einrichtung"),
        ("Items", "dim_calc_outer_Items"),
        ("Skins", "dim_calc_outer_Skins"),
    ]
    obj_cat_ids = [cat_map[name] for name, _ in object_cat_tuples if name in cat_map]
    non_obj_ids = ctx.get_non_duel_ids(obj_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        # 1. Ermittle aktive Objekt-Kategorien auf Stufe prev_level
        active_obj_scores = ctx.get_active_scores(urow, object_cat_tuples)

        if active_obj_scores:
            # 2. Harte KO-Kriterien anwenden (LLO-Hierarchie)
            # KO 1: Waffen schlägt Skins, Crafting, Items und Einrichtung (Deko-Ständer)
            if "Waffen" in active_obj_scores and active_obj_scores["Waffen"] > 0:
                w_id = cat_map["Waffen"]
                for ko_name in ["Skins", "Crafting", "Items", "Einrichtung"]:
                    if ko_name in active_obj_scores:
                        ko_id = cat_map[ko_name]
                        active_obj_scores.pop(ko_name, None)
                        ctx.log_result(cursor, mid, cid, ko_id, w_id, 3, _tr_fmt(674, ko_name=ko_name))  # Waffen sticht {ko_name} per Architektur aus (Eigene Waffen-Definitionen...

            # KO 2: Kleidung schlägt Items, Crafting, Skins und Einrichtung (Schaufensterpuppen/Deko)
            if "Kleidung" in active_obj_scores and active_obj_scores["Kleidung"] > 0:
                k_id = cat_map["Kleidung"]
                for ko_name in ["Items", "Crafting", "Skins", "Einrichtung"]:
                    if ko_name in active_obj_scores:
                        ko_id = cat_map[ko_name]
                        active_obj_scores.pop(ko_name, None)
                        ctx.log_result(cursor, mid, cid, ko_id, k_id, 3, _tr_fmt(675, ko_name=ko_name))  # Kleidung sticht {ko_name} per Architektur aus (Eigene Rüstungs-/Kleidung...

            # KO 3: Crafting schlägt Items (Rohstoffe/Materialien dienen der Werkbank)
            if "Crafting" in active_obj_scores and active_obj_scores["Crafting"] > 0:
                c_id = cat_map["Crafting"]
                if "Items" in active_obj_scores:
                    i_id = cat_map["Items"]
                    active_obj_scores.pop("Items", None)
                    ctx.log_result(cursor, mid, cid, i_id, c_id, 3, _tr(676))  # Crafting sticht Items per Architektur aus (Werkbank-Rohstoffe und Rezept...

            if active_obj_scores:
                # 3. Gewinner nach Masse ermitteln
                sorted_obj = sorted(active_obj_scores.items(), key=lambda x: x[1], reverse=True)
                winner_cname = sorted_obj[0][0]
                winner_cid = cat_map[winner_cname]
                winner_score = sorted_obj[0][1]

                for looser_cname, looser_score in sorted_obj[1:]:
                    looser_cid = cat_map[looser_cname]
                    ctx.log_result(cursor, mid, cid, looser_cid, winner_cid, 4, _tr_fmt(677, winner_cname=winner_cname, winner_score=winner_score, looser_cname=looser_cname, looser_score=looser_score))  # Massevergleich Objekt-Kandidaten: '{winner_cname}' (Wert: {winner_score:...

                ctx.promote_winner(cursor, mid, cid, winner_cid, non_obj_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_sensory(cursor, cat_map, cat_ids, ctx):
    # Die 4 Sensorik-Kategorien mit ihren Massen-Kennzahlen (dim_calc_outer_*)
    sensor_cat_tuples = [
        ("Licht", "dim_calc_outer_Licht"),
        ("Effekte", "dim_calc_outer_Effekte"),
        ("Texturen", "dim_calc_outer_Texturen"),
        ("Sound", "dim_calc_outer_Sound"),
    ]
    sensor_cat_ids = [cat_map[name] for name, _ in sensor_cat_tuples if name in cat_map]
    non_sensor_ids = ctx.get_non_duel_ids(sensor_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        # 1. Ermittle aktive Sensorik-Kategorien auf Stufe prev_level
        active_sensor_scores = ctx.get_active_scores(urow, sensor_cat_tuples)

        if active_sensor_scores:
            # 2. KO-Kriterien anwenden (LLO-Kaskade)
            # KO 1: Licht schlägt Effekte, Texturen und Sound (Beleuchtung ist empfindlichste Render-Ebene)
            if "Licht" in active_sensor_scores and active_sensor_scores["Licht"] > 0:
                l_id = cat_map["Licht"]
                for ko_name in ["Effekte", "Texturen", "Sound"]:
                    if ko_name in active_sensor_scores:
                        ko_id = cat_map[ko_name]
                        active_sensor_scores.pop(ko_name, None)
                        ctx.log_result(cursor, mid, cid, ko_id, l_id, 3, _tr_fmt(678, ko_name=ko_name))  # Licht sticht {ko_name} per Rendering-Architektur aus (Beleuchtungsquelle...

            # KO 2: Effekte schlägt Texturen und Sound (Shader/Post-Processing greift tiefer als Texturen/Audio)
            elif "Effekte" in active_sensor_scores and active_sensor_scores["Effekte"] > 0:
                e_id = cat_map["Effekte"]
                for ko_name in ["Texturen", "Sound"]:
                    if ko_name in active_sensor_scores:
                        ko_id = cat_map[ko_name]
                        active_sensor_scores.pop(ko_name, None)
                        ctx.log_result(cursor, mid, cid, ko_id, e_id, 3, _tr_fmt(679, ko_name=ko_name))  # Effekte sticht {ko_name} per Rendering-Architektur aus (Shader/Post-Proc...

            if active_sensor_scores:
                # 3. Gewinner nach Masse ermitteln (z. B. Texturen vs. Sound)
                sorted_sensor = sorted(active_sensor_scores.items(), key=lambda x: x[1], reverse=True)
                winner_cname = sorted_sensor[0][0]
                winner_cid = cat_map[winner_cname]
                winner_score = sorted_sensor[0][1]

                for looser_cname, looser_score in sorted_sensor[1:]:
                    looser_cid = cat_map[looser_cname]
                    ctx.log_result(cursor, mid, cid, looser_cid, winner_cid, 4, _tr_fmt(680, winner_cname=winner_cname, winner_score=winner_score, looser_cname=looser_cname, looser_score=looser_score))  # Massevergleich Sensorik & Atmosphäre: '{winner_cname}' (Wert: {winner_sc...

                ctx.promote_winner(cursor, mid, cid, winner_cid, non_sensor_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_actors(cursor, cat_map, cat_ids, ctx):
    """
    Schritt 10: Gewinner Gruppe Akteure.
    Akteure: 'Begleiter', 'Kreaturen', 'NPCs'
    """
    actor_cat_tuples = [
        ("Begleiter", "dim_calc_outer_Begleiter"),
        ("Kreaturen", "dim_calc_outer_Kreaturen"),
        ("NPCs", "dim_calc_outer_NPCs"),
    ]
    actor_cat_ids = [cat_map[name] for name, _ in actor_cat_tuples if name in cat_map]
    non_actor_ids = ctx.get_non_duel_ids(actor_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        # 1. Ermittle aktive Akteurs-Kategorien auf Stufe prev_level
        active_actor_scores = ctx.get_active_scores(urow, actor_cat_tuples)

        if active_actor_scores:
            npc_creature = urow.get('NPC__KYWD_Creature') or 0

            # 2. Bereinigung: Kreaturen ohne echte Kreaturen-Akteure scheiden aus
            if "Kreaturen" in active_actor_scores and npc_creature == 0:
                k_id = cat_map["Kreaturen"]
                target_name = "Begleiter" if "Begleiter" in active_actor_scores else ("NPCs" if "NPCs" in active_actor_scores else None)
                if target_name:
                    t_id = cat_map[target_name]
                    active_actor_scores.pop("Kreaturen", None)
                    ctx.log_result(cursor, mid, cid, k_id, t_id, 3, _tr_fmt(681, target_name=target_name))  # Keine eigenständigen Kreaturen-Akteure vorhanden ('NPC__KYWD_Creature':...

            # 3. KO-Kriterien anwenden (LLO-Kaskade bei echten Spezialisten)
            # Begleiter stechen allgemeine humanoide NPCs aus
            if "Begleiter" in active_actor_scores and "NPCs" in active_actor_scores:
                b_id = cat_map["Begleiter"]
                npc_id = cat_map["NPCs"]
                active_actor_scores.pop("NPCs", None)
                ctx.log_result(cursor, mid, cid, npc_id, b_id, 3, _tr(682))  # Spezialisierte Gefährten-Akteure ('Begleiter') stechen allgemeine humano...

            # Echte Kreaturen stechen allgemeine humanoide NPCs aus
            elif "Kreaturen" in active_actor_scores and npc_creature > 0 and "NPCs" in active_actor_scores:
                k_id = cat_map["Kreaturen"]
                npc_id = cat_map["NPCs"]
                active_actor_scores.pop("NPCs", None)
                ctx.log_result(cursor, mid, cid, npc_id, k_id, 3, _tr(683))  # Spezialisierte Spielwelt-Kreaturen ('Kreaturen') stechen allgemeine huma...

            if active_actor_scores:
                # 4. Gewinner nach Masse ermitteln (z. B. Begleiter vs. echte Kreaturen oder verbleibende reine NPCs)
                sorted_actors = sorted(active_actor_scores.items(), key=lambda x: x[1], reverse=True)
                winner_cname = sorted_actors[0][0]
                winner_cid = cat_map[winner_cname]
                winner_score = sorted_actors[0][1]

                for looser_cname, looser_score in sorted_actors[1:]:
                    looser_cid = cat_map[looser_cname]
                    ctx.log_result(cursor, mid, cid, looser_cid, winner_cid, 4, _tr_fmt(684, winner_cname=winner_cname, winner_score=winner_score, looser_cname=looser_cname, looser_score=looser_score))  # Massevergleich Akteure: '{winner_cname}' (Wert: {winner_score:.1f}) über...

                ctx.promote_winner(cursor, mid, cid, winner_cid, non_actor_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_systems(cursor, cat_map, cat_ids, ctx):
    # Die 4 System-/QoL-Kategorien mit ihren Massen-Kennzahlen (dim_calc_outer_*)
    sys_cat_tuples = [
        ("Gameplay", "dim_calc_outer_Gameplay"),
        ("Interface", "dim_calc_outer_Interface"),
        ("Sortierung", "dim_calc_outer_Sortierung"),
        ("Tweaks", "dim_calc_outer_Tweaks"),
    ]
    sys_cat_ids = [cat_map[name] for name, _ in sys_cat_tuples if name in cat_map]
    non_sys_ids = ctx.get_non_duel_ids(sys_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        # 1. Ermittle aktive System-/QoL-Kategorien auf Stufe prev_level
        active_sys_scores = ctx.get_active_scores(urow, sys_cat_tuples)

        if active_sys_scores:
            # 2. KO-Kriterien anwenden:
            winner_sys_name = None
            for check_name in ["Gameplay", "Sortierung", "Interface"]:
                if check_name in active_sys_scores and active_sys_scores[check_name] > 0:
                    winner_sys_name = check_name
                    break

            if winner_sys_name and "Tweaks" in active_sys_scores:
                w_id = cat_map[winner_sys_name]
                t_id = cat_map["Tweaks"]
                active_sys_scores.pop("Tweaks", None)
                ctx.log_result(cursor, mid, cid, t_id, w_id, 3, _tr_fmt(685, winner_sys_name=winner_sys_name))  # Inhaltliche Spielmechanik ({winner_sys_name}) sticht reine Einstellungs-...

            if active_sys_scores:
                # 3. Gewinner nach Masse ermitteln (z. B. Gameplay vs. Sortierung vs. Interface oder reiner Tweak)
                sorted_sys = sorted(active_sys_scores.items(), key=lambda x: x[1], reverse=True)
                winner_cname = sorted_sys[0][0]
                winner_cid = cat_map[winner_cname]
                winner_score = sorted_sys[0][1]

                for looser_cname, looser_score in sorted_sys[1:]:
                    looser_cid = cat_map[looser_cname]
                    ctx.log_result(cursor, mid, cid, looser_cid, winner_cid, 4, _tr_fmt(686, winner_cname=winner_cname, winner_score=winner_score, looser_cname=looser_cname, looser_score=looser_score))  # Massevergleich Systeme & QoL: '{winner_cname}' (Wert: {winner_score:.1f}...

                ctx.promote_winner(cursor, mid, cid, winner_cid, non_sys_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_transport(cursor, cat_map, cat_ids, ctx):
    # Die 2 Transport-Kategorien mit ihren Massen-Kennzahlen (dim_calc_outer_*)
    trans_cat_tuples = [
        ("Schiffe", "dim_calc_outer_Schiffe"),
        ("Fahrzeuge", "dim_calc_outer_Fahrzeuge"),
    ]
    trans_cat_ids = [cat_map[name] for name, _ in trans_cat_tuples if name in cat_map]
    non_trans_ids = ctx.get_non_duel_ids(trans_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        # 1. Ermittle aktive Transport-Kategorien auf Stufe prev_level
        active_trans_scores = ctx.get_active_scores(urow, trans_cat_tuples)

        if active_trans_scores:
            # 2. Gewinner nach Masse ermitteln (Schiffe vs. Fahrzeuge)
            sorted_trans = sorted(active_trans_scores.items(), key=lambda x: x[1], reverse=True)
            winner_cname = sorted_trans[0][0]
            winner_cid = cat_map[winner_cname]
            winner_score = sorted_trans[0][1]

            for looser_cname, looser_score in sorted_trans[1:]:
                looser_cid = cat_map[looser_cname]
                ctx.log_result(cursor, mid, cid, looser_cid, winner_cid, 4, _tr_fmt(687, winner_cname=winner_cname, winner_score=winner_score, looser_cname=looser_cname, looser_score=looser_score))  # Massevergleich Transport: '{winner_cname}' (Wert: {winner_score:.1f}) üb...

            ctx.promote_winner(cursor, mid, cid, winner_cid, non_trans_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_remover(cursor, cat_map, cat_ids, ctx):
    remove_id = cat_map.get('Remove') or cat_map.get('Remover') or 28
    world_cat_ids = [cat_map[n] for n in ["POIs", "Städte", "Spielerheime", "Gebäude", "Außenposten", "Umgebung"] if n in cat_map]
    content_cat_ids = [cid for cid in cat_ids if cid != remove_id and cid not in world_cat_ids]

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        # Prüfe, ob Remover auf Stufe prev_level aktiv ist
        remove_val = urow.get(str(remove_id)) or 0
        remove_score = urow.get('dim_calc_outer_Remove') or 0

        if remove_val == ctx.prev_level and remove_score > 0:
            # 1. Prüfe, ob andere Inhalts-Kandidaten auf Stufe prev_level aktiv sind
            active_content_cids = ctx.get_active_list(urow, content_cat_ids)

            # 2. Prüfe, ob Welt-Kandidaten auf Stufe prev_level aktiv sind
            active_world_cids = ctx.get_active_list(urow, world_cat_ids)

            # Prüfe, ob echte neue Strukturen deklariert wurden (STAT - STAT_Override, FURN - FURN_Override, PKIN)
            stat = urow.get('STAT') or 0
            stat_o = urow.get('STAT_Override') or 0
            new_stat = max(0, stat - stat_o)
            furn = urow.get('FURN') or 0
            furn_o = urow.get('FURN_Override') or 0
            new_furn = max(0, furn - furn_o)
            pkin = urow.get('PKIN') or 0
            has_new_structures = (new_stat > 0 or new_furn > 0 or pkin > 0)

            set_clauses = []
            if active_content_cids:
                # Inhalts-Kandidaten schlagen Remover per KO (Remover scheidet aus)
                primary_w_id = active_content_cids[0]
                primary_w_name = ctx.get_cat_display_name(primary_w_id)
                ctx.log_result(cursor, mid, cid, remove_id, primary_w_id, 3, _tr_fmt(688, primary_w_name=primary_w_name))  # Inhalts-Definitionen ('{primary_w_name}') stechen Deaktivierungs-Operati...
                for c in active_content_cids:
                    set_clauses.append(f'"{c}" = {ctx.curr_level}')
                for c in active_world_cids:
                    set_clauses.append(f'"{c}" = {ctx.curr_level}')
            elif active_world_cids:
                if has_new_structures:
                    # Welt-Mod gewinnt per KO (Löschung diente nur dem Bauplatz für neue Strukturen)
                    primary_w_id = active_world_cids[0]
                    primary_w_name = ctx.get_cat_display_name(primary_w_id)
                    ctx.log_result(cursor, mid, cid, remove_id, primary_w_id, 3, _tr_fmt(689, primary_w_name=primary_w_name))  # Echte Neubauten/Strukturen ('{primary_w_name}') stechen Deaktivierungs-O...
                    for c in active_world_cids:
                        set_clauses.append(f'"{c}" = {ctx.curr_level}')
                else:
                    # Reiner Remover gewinnt (keine neuen Strukturen, reine Deaktivierungen)
                    for w_cid in active_world_cids:
                        w_name = ctx.get_cat_display_name(w_cid)
                        ctx.log_result(cursor, mid, cid, w_cid, remove_id, 3, _tr_fmt(690, w_name=w_name))  # Reine Deaktivierungs-Operation (Remove) sticht '{w_name}' aus (keine neu...
                    set_clauses.append(f'"{remove_id}" = {ctx.curr_level}')
            else:
                # Reiner Remover ohne Konkurrenz
                set_clauses.append(f'"{remove_id}" = {ctx.curr_level}')

            if set_clauses:
                set_sql = ", ".join(set_clauses)
                cursor.execute(f"""
                    UPDATE {ctx.matrix_table}
                    SET {set_sql}
                    WHERE Mod_ID = ? AND Component_ID = ?
                """, (mid, cid))

    ctx.lift_uncollided(cursor, cat_ids)


def _step_sensory_override(cursor, cat_map, cat_ids, ctx):
    sensor_cat_ids = [cat_map[n] for n in ["Licht", "Effekte", "Texturen", "Sound"] if n in cat_map]
    passive_sensor_ids = [cat_map[n] for n in ["Texturen", "Sound"] if n in cat_map]
    active_render_ids = [cat_map[n] for n in ["Licht", "Effekte"] if n in cat_map]

    object_cat_ids = [cat_map[n] for n in ["Waffen", "Kleidung", "Pflanzen", "Crafting", "Einrichtung", "Items", "Skins"] if n in cat_map]
    actor_cat_ids = [cat_map[n] for n in ["NPCs", "Begleiter", "Kreaturen"] if n in cat_map]
    transport_cat_ids = [cat_map[n] for n in ["Schiffe", "Fahrzeuge"] if n in cat_map]
    system_cat_ids = [cat_map[n] for n in ["Gameplay", "Interface", "Sortierung", "Tweaks"] if n in cat_map]
    char_cat_ids = [cat_map['Charakter']] if 'Charakter' in cat_map else []
    world_cat_ids = [cat_map[n] for n in ["Umgebung", "Städte", "Gebäude", "Spielerheime", "POIs", "Außenposten"] if n in cat_map]

    primary_content_ids = object_cat_ids + actor_cat_ids + transport_cat_ids + system_cat_ids + char_cat_ids
    non_sensor_ids = primary_content_ids + world_cat_ids

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        # Prüfe aktive Kandidaten auf Stufe prev_level
        active_sensors = ctx.get_active_list(urow, sensor_cat_ids)
        active_non_sensors = ctx.get_active_list(urow, non_sensor_ids)

        if active_sensors and active_non_sensors:
            # Sensorik trifft auf Inhalt
            has_passive_sensor = any(c in passive_sensor_ids for c in active_sensors)
            has_active_render = any(c in active_render_ids for c in active_sensors)

            has_primary_content = any(c in primary_content_ids for c in active_non_sensors)
            active_worlds = [c for c in world_cat_ids if c in active_non_sensors]

            # Prüfe, ob echte neue Strukturen deklariert wurden (STAT - STAT_Override, FURN - FURN_Override, PKIN)
            stat = urow.get('STAT') or 0
            stat_o = urow.get('STAT_Override') or 0
            new_stat = max(0, stat - stat_o)
            furn = urow.get('FURN') or 0
            furn_o = urow.get('FURN_Override') or 0
            new_furn = max(0, furn - furn_o)
            pkin = urow.get('PKIN') or 0
            has_new_structures = (new_stat > 5 or new_furn > 5 or pkin > 5)

            set_clauses = []

            if has_active_render and not has_passive_sensor and not has_primary_content and active_worlds and not has_new_structures:
                # Reines Licht/Effekt-Overhaul ohne neue Strukturen in bestehenden Welt-Zellen (z.B. ELFX) -> Licht gewinnt!
                winner_s_id = active_sensors[0]
                winner_s_name = ctx.get_cat_display_name(winner_s_id)
                for w_cid in active_worlds:
                    w_name = ctx.get_cat_display_name(w_cid)
                    ctx.log_result(cursor, mid, cid, w_cid, winner_s_id, 3, _tr_fmt(691, winner_s_name=winner_s_name, w_name=w_name))  # Reines Beleuchtungs-/Shader-Overhaul ('{winner_s_name}') sticht '{w_name...
                for scid in active_sensors:
                    set_clauses.append(f'"{scid}" = {ctx.curr_level}')
            else:
                # In allen anderen Fällen schlägt Inhalt die Sensorik (Texturen/Sound verlieren immer; Licht/Effekte verlieren bei Objekten/Neubauten)
                primary_w_id = active_non_sensors[0]
                primary_w_name = ctx.get_cat_display_name(primary_w_id)
                for scid in active_sensors:
                    s_name = ctx.get_cat_display_name(scid)
                    ctx.log_result(cursor, mid, cid, scid, primary_w_id, 3, _tr_fmt(692, primary_w_name=primary_w_name, s_name=s_name))  # Inhalts-Trägerobjekte / Weltbauten ('{primary_w_name}') stechen passive...
                for ncid in active_non_sensors:
                    set_clauses.append(f'"{ncid}" = {ctx.curr_level}')

            if set_clauses:
                set_sql = ", ".join(set_clauses)
                cursor.execute(f"""
                    UPDATE {ctx.matrix_table}
                    SET {set_sql}
                    WHERE Mod_ID = ? AND Component_ID = ?
                """, (mid, cid))

    ctx.lift_uncollided(cursor, cat_ids)


def _step_transport_vs_objects(cursor, cat_map, cat_ids, ctx):
    transport_cat_tuples = [
        ("Schiffe", "dim_calc_outer_Schiffe"),
        ("Fahrzeuge", "dim_calc_outer_Fahrzeuge"),
    ]
    object_cat_tuples = [
        ("Waffen", "dim_calc_outer_Waffen"),
        ("Kleidung", "dim_calc_outer_Kleidung"),
        ("Crafting", "dim_calc_outer_Crafting"),
        ("Einrichtung", "dim_calc_outer_Einrichtung"),
        ("Items", "dim_calc_outer_Items"),
        ("Skins", "dim_calc_outer_Skins"),
        ("Pflanzen", "dim_calc_outer_Pflanzen"),
    ]

    trans_cat_ids = [cat_map[name] for name, _ in transport_cat_tuples if name in cat_map]
    obj_cat_ids = [cat_map[name] for name, _ in object_cat_tuples if name in cat_map]
    non_duel_ids = ctx.get_non_duel_ids(trans_cat_ids, obj_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        t_cid = ctx.get_active(urow, trans_cat_ids)
        o_cid = ctx.get_active(urow, obj_cat_ids)

        if t_cid and o_cid:
            t_name = ctx.get_cat_name(t_cid)
            o_name = ctx.get_cat_name(o_cid)

            val_t = urow.get(f'dim_calc_outer_{t_name}') or 0
            val_o = urow.get(f'dim_calc_outer_{o_name}') or 0

            cobj_ship = urow.get('COBJ_BNAM_Ship') or 0
            cobj_op_soft = urow.get('COBJ_BNAM_Outpost_Soft') or 0
            stbh = urow.get('STBH') or 0
            weap_ship = urow.get('WEAP_KWDA_Ship') or 0
            ship_packin = urow.get('qry_CELL_Ship_PackIn') or 0
            vehicle_gbfm = urow.get('GBFM_EDID_Vehicle') or 0
            gbfm = urow.get('GBFM') or 0

            # Echte Schiffs- und Fahrzeugbauteile (mit Shipbuilder-Rezepten, Schiffs-PackIns, Snap-Nodes oder Schiffs-Waffen)
            is_ship_hab_package = (
                (cobj_ship > 0 and cobj_ship >= cobj_op_soft) or
                (stbh > 0 and cobj_op_soft == 0) or
                (weap_ship > 0) or
                (vehicle_gbfm > 0) or
                (ship_packin > 0 and gbfm > 0 and cobj_ship >= cobj_op_soft) or
                (ship_packin > 0 and cobj_op_soft == 0)
            )

            winner_cid = None
            # Regel A & B: Schiffs-Habs & Fahrzeugteile schlagen abgeleitete Einrichtung und Skins
            if o_cid == cat_map.get('Skins') and is_ship_hab_package:
                winner_cid = t_cid
                ctx.log_result(cursor, mid, cid, o_cid, t_cid, 3, _tr_fmt(693, t_name=ctx.get_cat_display_name(t_cid)))  # Schiffs- und Fahrzeugbauteile ('{t_name}') stechen Skin-Zuweisungen per...
            elif o_cid == cat_map.get('Einrichtung'):
                if is_ship_hab_package:
                    winner_cid = t_cid
                    ctx.log_result(cursor, mid, cid, o_cid, t_cid, 3, _tr_fmt(694, t_name=ctx.get_cat_display_name(t_cid)))  # Schiffs- und Fahrzeugbauteile ('{t_name}') stechen abgeleitete Einrichtu...
                elif val_o >= val_t:
                    winner_cid = o_cid
                    ctx.log_result(cursor, mid, cid, t_cid, o_cid, 4, _tr_fmt(695, val_o=val_o, t_name=ctx.get_cat_display_name(t_cid), val_t=val_t))  # Massevergleich Einrichtung vs. Transport: 'Einrichtung' ({val_o:.1f}) üb...
                else:
                    winner_cid = t_cid
                    ctx.log_result(cursor, mid, cid, o_cid, t_cid, 4, _tr_fmt(696, t_name=ctx.get_cat_display_name(t_cid), val_t=val_t, val_o=val_o))  # Massevergleich Transport vs. Einrichtung: '{t_name}' ({val_t:.1f}) übert...
            else:
                # Regel C: Direkter relationaler Massenvergleich für alle unabhängigen Objekte (Waffen, Kleidung, Crafting, Items, freie Deko)
                if val_t >= val_o:
                    winner_cid = t_cid
                    ctx.log_result(cursor, mid, cid, o_cid, t_cid, 4, _tr_fmt(697, o_name=ctx.get_cat_display_name(o_cid), t_name=ctx.get_cat_display_name(t_cid), val_t=val_t, val_o=val_o))  # Massevergleich Transport vs. {o_name}: '{t_name}' ({val_t:.1f}) übertrif...
                else:
                    winner_cid = o_cid
                    ctx.log_result(cursor, mid, cid, t_cid, o_cid, 4, _tr_fmt(698, o_name=ctx.get_cat_display_name(o_cid), val_o=val_o, t_name=ctx.get_cat_display_name(t_cid), val_t=val_t))  # Massevergleich {o_name} vs. Transport: '{o_name}' ({val_o:.1f}) übertrif...

            if winner_cid is not None:
                ctx.promote_winner(cursor, mid, cid, winner_cid, non_duel_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_transport_vs_character(cursor, cat_map, cat_ids, ctx):
    transport_cat_tuples = [
        ("Schiffe", "dim_calc_outer_Schiffe"),
        ("Fahrzeuge", "dim_calc_outer_Fahrzeuge"),
    ]
    charakter_cat_tuples = [
        ("Charakter", "dim_calc_outer_Charakter"),
    ]

    trans_cat_ids = [cat_map[name] for name, _ in transport_cat_tuples if name in cat_map]
    char_cat_ids = [cat_map[name] for name, _ in charakter_cat_tuples if name in cat_map]
    non_duel_ids = ctx.get_non_duel_ids(trans_cat_ids, char_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        t_cid = ctx.get_active(urow, trans_cat_ids)
        c_cid = ctx.get_active(urow, char_cat_ids)

        if t_cid and c_cid:
            t_name = ctx.get_cat_name(t_cid)

            cobj_ship = urow.get('COBJ_BNAM_Ship') or 0
            stbh = urow.get('STBH') or 0
            weap_ship = urow.get('WEAP_KWDA_Ship') or 0
            ship_packin = urow.get('qry_CELL_Ship_PackIn') or 0
            vehicle_gbfm = urow.get('GBFM_EDID_Vehicle') or 0
            has_real_transport = (cobj_ship > 0 or stbh > 0 or ship_packin > 0 or weap_ship > 0 or vehicle_gbfm > 0)

            if has_real_transport:
                winner_cid = t_cid
                ctx.log_result(cursor, mid, cid, c_cid, t_cid, 3, _tr_fmt(699, t_name=ctx.get_cat_display_name(t_cid)))  # Schiffs- und Fahrzeugbauteile ('{t_name}') stechen Charakter-Styling per...
            else:
                winner_cid = c_cid
                ctx.log_result(cursor, mid, cid, t_cid, c_cid, 3, _tr(700))  # Charakter-Styling sticht reine Vanilla-Zellenübersteuerungen ohne Schiff...

            ctx.promote_winner(cursor, mid, cid, winner_cid, non_duel_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_transport_vs_systems(cursor, cat_map, cat_ids, ctx):
    transport_cat_tuples = [
        ("Schiffe", "dim_calc_outer_Schiffe"),
        ("Fahrzeuge", "dim_calc_outer_Fahrzeuge"),
    ]
    system_cat_tuples = [
        ("Gameplay", "dim_calc_outer_Gameplay"),
        ("Sortierung", "dim_calc_outer_Sortierung"),
        ("Interface", "dim_calc_outer_Interface"),
        ("Tweaks", "dim_calc_outer_Tweaks"),
    ]

    trans_cat_ids = [cat_map[name] for name, _ in transport_cat_tuples if name in cat_map]
    sys_cat_ids = [cat_map[name] for name, _ in system_cat_tuples if name in cat_map]
    non_duel_ids = ctx.get_non_duel_ids(trans_cat_ids, sys_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        t_cid = ctx.get_active(urow, trans_cat_ids)
        s_cid = ctx.get_active(urow, sys_cat_ids)

        if t_cid and s_cid:
            t_name = ctx.get_cat_name(t_cid)
            s_name = ctx.get_cat_name(s_cid)

            val_t = urow.get(f'dim_calc_outer_{t_name}') or 0
            val_s = urow.get(f'dim_calc_outer_{s_name}') or 0

            winner_cid = None
            # Regel A: Transport schlägt reine Hilfssysteme (Tweaks, Sortierung, Interface) per KO
            if s_name in ('Tweaks', 'Sortierung', 'Interface'):
                winner_cid = t_cid
                ctx.log_result(cursor, mid, cid, s_cid, t_cid, 3, _tr_fmt(701, t_name=ctx.get_cat_display_name(t_cid), s_name=ctx.get_cat_display_name(s_cid)))  # Schiffs- und Fahrzeugkomponenten ('{t_name}') stechen Hilfs- und Einstel...
            # Regel B: Transport vs. Gameplay
            elif s_name == 'Gameplay':
                stbh = urow.get('STBH') or 0
                weap_ship = urow.get('WEAP_KWDA_Ship') or 0
                cell_ship = urow.get('qry_CELL_Ship') or 0
                gbfm_veh = urow.get('GBFM_EDID_Vehicle') or 0

                has_hard_transport = (stbh > 0 or weap_ship > 0 or cell_ship > 0 or gbfm_veh > 0)

                if has_hard_transport:
                    winner_cid = t_cid
                    ctx.log_result(cursor, mid, cid, s_cid, t_cid, 3, _tr_fmt(702, t_name=ctx.get_cat_display_name(t_cid)))  # Echte Transport-Hardware/Snap-Nodes ('{t_name}') stechen Gameplay-Mechan...
                elif val_t >= (3 * val_s):
                    winner_cid = t_cid
                    ctx.log_result(cursor, mid, cid, s_cid, t_cid, 4, _tr_fmt(703, t_name=ctx.get_cat_display_name(t_cid), val_t=val_t, val_s=val_s, val_3=3 * val_s))  # Massevergleich Transport vs. Gameplay: Dominante Schiffs-/Fahrzeugmodule...
                else:
                    winner_cid = s_cid
                    ctx.log_result(cursor, mid, cid, t_cid, s_cid, 4, _tr_fmt(704, val_s=val_s, val_1=3 * val_s, t_name=ctx.get_cat_display_name(t_cid), val_t=val_t))  # Massevergleich Gameplay vs. Transport: Gameplay-Mechaniken (Wert: {val_s...
            else:
                if val_t >= val_s:
                    winner_cid = t_cid
                    ctx.log_result(cursor, mid, cid, s_cid, t_cid, 4, _tr_fmt(705, s_name=ctx.get_cat_display_name(s_cid), t_name=ctx.get_cat_display_name(t_cid), val_t=val_t, val_s=val_s))  # Massevergleich Transport vs. {s_name}: '{t_name}' ({val_t:.1f}) übertrif...
                else:
                    winner_cid = s_cid
                    ctx.log_result(cursor, mid, cid, t_cid, s_cid, 4, _tr_fmt(706, s_name=ctx.get_cat_display_name(s_cid), val_s=val_s, t_name=ctx.get_cat_display_name(t_cid), val_t=val_t))  # Massevergleich {s_name} vs. Transport: '{s_name}' ({val_s:.1f}) übertrif...

            if winner_cid is not None:
                ctx.promote_winner(cursor, mid, cid, winner_cid, non_duel_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_transport_vs_actors(cursor, cat_map, cat_ids, ctx):
    transport_cat_tuples = [
        ("Schiffe", "dim_calc_outer_Schiffe"),
        ("Fahrzeuge", "dim_calc_outer_Fahrzeuge"),
    ]
    actor_cat_tuples = [
        ("NPCs", "dim_calc_outer_NPCs"),
        ("Begleiter", "dim_calc_outer_Begleiter"),
        ("Kreaturen", "dim_calc_outer_Kreaturen"),
    ]

    trans_cat_ids = [cat_map[name] for name, _ in transport_cat_tuples if name in cat_map]
    actor_cat_ids = [cat_map[name] for name, _ in actor_cat_tuples if name in cat_map]
    non_duel_ids = ctx.get_non_duel_ids(trans_cat_ids, actor_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        t_cid = ctx.get_active(urow, trans_cat_ids)
        a_cid = ctx.get_active(urow, actor_cat_ids)

        if t_cid and a_cid:
            t_name = ctx.get_cat_name(t_cid)
            a_name = ctx.get_cat_name(a_cid)

            val_t = urow.get(f'dim_calc_outer_{t_name}') or 0

            winner_cid = None

            # Regel A: Transport vs. NPCs (Allgemeine humanoide NPCs / Schiffstechniker)
            if a_cid == cat_map.get('NPCs'):
                npc_total = urow.get('NPC_') or 0
                comp_val = urow.get('NPC__KYWD_Companion') or 0
                creat_val = urow.get('NPC__KYWD_Creature') or 0
                ship_npc = urow.get('NPC__KYWD_Ship') or 0

                netto_npc = max(0, npc_total - comp_val - creat_val - ship_npc)

                if netto_npc == 0:
                    # Reine Schiffstechniker / Landepad-Händler -> KO-Sieg für Transport
                    winner_cid = t_cid
                    ctx.log_result(cursor, mid, cid, a_cid, t_cid, 3, _tr_fmt(707, t_name=ctx.get_cat_display_name(t_cid)))  # Schiffskomponenten ('{t_name}') stechen reine Schiffstechniker und Crew-...
                elif netto_npc >= (2 * val_t):
                    # Nur wenn der NPC-Anteil mindestens doppelt so hoch ist wie der Transport-Anteil
                    winner_cid = a_cid
                    ctx.log_result(cursor, mid, cid, t_cid, a_cid, 4, _tr_fmt(708, netto_npc=netto_npc, val_t=val_t))  # Massevergleich: Übergroße NPC-Anzahl ({netto_npc}) übertrifft Schiffskom...
                else:
                    winner_cid = t_cid
                    ctx.log_result(cursor, mid, cid, a_cid, t_cid, 4, _tr_fmt(709, val_t=val_t, netto_npc=netto_npc))  # Massevergleich: Schiffskomponenten ({val_t:.1f}) überwiegen gegenüber Be...

            # Regel B: Transport vs. Begleiter (Companions)
            elif a_cid == cat_map.get('Begleiter'):
                cobj_ship = urow.get('COBJ_BNAM_Ship') or 0
                stbh = urow.get('STBH') or 0
                ship_packin = urow.get('qry_CELL_Ship_PackIn') or 0
                weap_ship = urow.get('WEAP_KWDA_Ship') or 0
                vehicle_gbfm = urow.get('GBFM_EDID_Vehicle') or 0
                v_furn = (urow.get('FURN_VMRT') or 0) + (urow.get('FURN_VCMT') or 0) + (urow.get('FURN_VWWD') or 0) + (urow.get('FURN_VCTT') or 0)

                has_transport_structures = (cobj_ship > 0 or stbh > 0 or ship_packin > 0 or weap_ship > 0 or vehicle_gbfm > 0 or v_furn > 0)

                if has_transport_structures:
                    # Mod bringt eigene Schiffs-/Fahrzeugbauten mit -> Transport gewinnt (Block 5)
                    winner_cid = t_cid
                    ctx.log_result(cursor, mid, cid, a_cid, t_cid, 3, _tr(710))  # Mod deklariert eigene Schiffs-/Fahrzeugstrukturen; Begleiter tritt hinte...
                else:
                    # Reiner Begleiter mit bestehendem Schiff/Fahrzeug -> Begleiter gewinnt (Block 4)
                    winner_cid = a_cid
                    ctx.log_result(cursor, mid, cid, t_cid, a_cid, 3, _tr(711))  # Begleiter mit Vanilla-Schiff/Fahrzeug: Begleiter-KI besitzt Vorrang vor...

            # Regel C: Transport vs. Kreaturen
            elif a_cid == cat_map.get('Kreaturen'):
                outer_creat = urow.get('dim_calc_outer_Kreaturen') or 0
                if outer_creat >= (2 * val_t):
                    winner_cid = a_cid
                    ctx.log_result(cursor, mid, cid, t_cid, a_cid, 4, _tr_fmt(712, outer_creat=outer_creat, val_t=val_t))  # Massevergleich: Kreaturen-Anteil ({outer_creat:.1f}) übertrifft Schiffsk...
                else:
                    winner_cid = t_cid
                    ctx.log_result(cursor, mid, cid, a_cid, t_cid, 4, _tr_fmt(713, val_t=val_t, outer_creat=outer_creat))  # Massevergleich: Schiffskomponenten ({val_t:.1f}) überwiegen gegenüber Kr...
            else:
                if (urow.get(f'dim_calc_outer_{a_name}') or 0) >= (2 * val_t):
                    winner_cid = a_cid
                    ctx.log_result(cursor, mid, cid, t_cid, a_cid, 4, _tr_fmt(714, a_name=ctx.get_cat_display_name(a_cid), val_t=val_t))  # Massevergleich: {a_name} übertrifft Schiffskomponenten ({val_t:.1f}).
                else:
                    winner_cid = t_cid
                    ctx.log_result(cursor, mid, cid, a_cid, t_cid, 4, _tr_fmt(715, val_t=val_t, a_name=ctx.get_cat_display_name(a_cid)))  # Massevergleich: Schiffskomponenten ({val_t:.1f}) überwiegen gegenüber {a...

            if winner_cid is not None:
                ctx.promote_winner(cursor, mid, cid, winner_cid, non_duel_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_transport_vs_world(cursor, cat_map, cat_ids, ctx):
    transport_cat_tuples = [
        ("Schiffe", "dim_calc_outer_Schiffe"),
        ("Fahrzeuge", "dim_calc_outer_Fahrzeuge"),
    ]
    world_cat_tuples = [
        ("Städte", "dim_calc_outer_Städte"),
        ("Gebäude", "dim_calc_outer_Gebäude"),
        ("Spielerheime", "dim_calc_outer_Spielerheime"),
        ("POIs", "dim_calc_outer_POIs"),
        ("Außenposten", "dim_calc_outer_Außenposten"),
        ("Umgebung", "dim_calc_outer_Umgebung"),
    ]

    trans_cat_ids = [cat_map[name] for name, _ in transport_cat_tuples if name in cat_map]
    world_cat_ids = [cat_map[name] for name, _ in world_cat_tuples if name in cat_map]
    non_duel_ids = ctx.get_non_duel_ids(trans_cat_ids, world_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        t_cid = ctx.get_active(urow, trans_cat_ids)
        w_cid = ctx.get_active(urow, world_cat_ids)

        if t_cid and w_cid:
            t_name = ctx.get_cat_name(t_cid)
            w_name = ctx.get_cat_name(w_cid)

            val_t = urow.get(f'dim_calc_outer_{t_name}') or 0
            val_w = urow.get(f'dim_calc_outer_{w_name}') or 0

            cobj_ship = urow.get('COBJ_BNAM_Ship') or 0
            wrld = urow.get('WRLD') or 0
            navm = urow.get('NAVM') or 0
            cell_city = (urow.get('qry_CELL_City') or 0) + (urow.get('qry_CELL_Override_City') or 0)

            winner_cid = None

            # 1. POIs: Dynamische POI-Systeme siegen per KO
            if w_cid == cat_map.get('POIs'):
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, t_cid, w_cid, 3, _tr(716))  # Dynamische POI-Systeme und Planeten-Verteilung (SFBK) stechen Transport-...
            # 2. Spielerheime: Feste Wohndomizile siegen per KO
            elif w_cid == cat_map.get('Spielerheime'):
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, t_cid, w_cid, 3, _tr(717))  # Feste Spielerheime und Residenzen stechen mobile Transportmittel per Rau...
            # 3. Städte: Direkte Städteklassifizierung (Echte Stadt-Locations oder reale Stadt-Umbauten)
            elif w_cid == cat_map.get('Städte'):
                lctn_city = urow.get('LCTN_KYWD_City') or 0
                refr = urow.get('REFR') or 0
                stbh = urow.get('STBH') or 0
                weap_ship = urow.get('WEAP_KWDA_Ship') or 0
                ship_packin = urow.get('qry_CELL_Ship_PackIn') or 0
                has_ship_builder = (cobj_ship > 0 or stbh > 0 or ship_packin > 0 or weap_ship > 0)

                if not has_ship_builder and (cell_city > 0 or wrld > 0):
                    winner_cid = w_cid
                    ctx.log_result(cursor, mid, cid, t_cid, w_cid, 3, _tr(718))  # Städtisches Nahverkehrs-/Infrastruktursystem ohne Schiffsbau-Komponenten...
                elif (lctn_city > 0) or (cell_city > 0 and refr > 500):
                    winner_cid = w_cid
                    ctx.log_result(cursor, mid, cid, t_cid, w_cid, 3, _tr(719))  # Reale Stadt-Locations / urbane Großstrukturen mit NavMesh stechen Schiff...
                else:
                    winner_cid = t_cid
                    ctx.log_result(cursor, mid, cid, w_cid, t_cid, 3, _tr(720))  # Schiffskomponenten stechen isolierte Raumhafen-Platzierungen ohne echte...
            # 4. Außenposten:
            elif w_cid == cat_map.get('Außenposten'):
                val_op = urow.get('dim_calc_outer_Außenposten') or 0
                if val_op > val_t:
                    winner_cid = w_cid
                    ctx.log_result(cursor, mid, cid, t_cid, w_cid, 4, _tr_fmt(721, val_op=val_op, t_name=ctx.get_cat_display_name(t_cid), val_t=val_t))  # Massevergleich Außenposten vs. Transport: 'Außenposten' ({val_op:.1f}) ü...
                else:
                    winner_cid = t_cid
                    ctx.log_result(cursor, mid, cid, w_cid, t_cid, 4, _tr_fmt(722, t_name=ctx.get_cat_display_name(t_cid), val_t=val_t, val_op=val_op))  # Massevergleich Transport vs. Außenposten: '{t_name}' ({val_t:.1f}) übert...
            # 5. Gebäude:
            elif w_cid == cat_map.get('Gebäude'):
                stbh = urow.get('STBH') or 0
                weap_ship = urow.get('WEAP_KWDA_Ship') or 0
                ship_packin = urow.get('qry_CELL_Ship_PackIn') or 0
                has_ship_builder = (cobj_ship > 0 or stbh > 0 or ship_packin > 0 or weap_ship > 0)

                if not has_ship_builder and (wrld > 0 or navm > 0 or (urow.get('calc_CELL_Environment') or 0) > 0 or (urow.get('LCTN_KYWD_Dungeon') or 0) > 0):
                    winner_cid = w_cid
                    ctx.log_result(cursor, mid, cid, t_cid, w_cid, 3, _tr(723))  # Echte Welt- und NavMesh-Gebäude stechen Transport per Raum-Architektur aus.
                elif has_ship_builder:
                    winner_cid = t_cid
                    ctx.log_result(cursor, mid, cid, w_cid, t_cid, 3, _tr(724))  # Schiffsinnenräume (Habs) und Schiffsbaukomponenten stechen statische Geb...
                else:
                    val_b = urow.get('dim_calc_outer_Gebäude') or 0
                    if val_b >= val_t:
                        winner_cid = w_cid
                        ctx.log_result(cursor, mid, cid, t_cid, w_cid, 4, _tr_fmt(725, val_b=val_b, t_name=ctx.get_cat_display_name(t_cid), val_t=val_t))  # Massevergleich Gebäude vs. Transport: 'Gebäude' ({val_b:.1f}) übertrifft...
                    else:
                        winner_cid = t_cid
                        ctx.log_result(cursor, mid, cid, w_cid, t_cid, 4, _tr_fmt(726, t_name=ctx.get_cat_display_name(t_cid), val_t=val_t, val_b=val_b))  # Massevergleich Transport vs. Gebäude: '{t_name}' ({val_t:.1f}) übertriff...
            # 6. Umgebung:
            elif w_cid == cat_map.get('Umgebung'):
                val_u = urow.get('dim_calc_outer_Umgebung') or 0
                if val_u >= val_t:
                    winner_cid = w_cid
                    ctx.log_result(cursor, mid, cid, t_cid, w_cid, 4, _tr_fmt(727, val_u=val_u, t_name=ctx.get_cat_display_name(t_cid), val_t=val_t))  # Massevergleich Umgebung vs. Transport: 'Umgebung' ({val_u:.1f}) übertrif...
                else:
                    winner_cid = t_cid
                    ctx.log_result(cursor, mid, cid, w_cid, t_cid, 4, _tr_fmt(728, t_name=ctx.get_cat_display_name(t_cid), val_t=val_t, val_u=val_u))  # Massevergleich Transport vs. Umgebung: '{t_name}' ({val_t:.1f}) übertrif...
            else:
                if val_t >= val_w:
                    winner_cid = t_cid
                    ctx.log_result(cursor, mid, cid, w_cid, t_cid, 4, _tr_fmt(729, w_name=ctx.get_cat_display_name(w_cid), t_name=ctx.get_cat_display_name(t_cid), val_t=val_t, val_w=val_w))  # Massevergleich Transport vs. {w_name}: '{t_name}' ({val_t:.1f}) übertrif...
                else:
                    winner_cid = w_cid
                    ctx.log_result(cursor, mid, cid, t_cid, w_cid, 4, _tr_fmt(730, w_name=ctx.get_cat_display_name(w_cid), val_w=val_w, t_name=ctx.get_cat_display_name(t_cid), val_t=val_t))  # Massevergleich {w_name} vs. Transport: '{w_name}' ({val_w:.1f}) übertrif...

            if winner_cid is not None:
                ctx.promote_winner(cursor, mid, cid, winner_cid, non_duel_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_objects_vs_character(cursor, cat_map, cat_ids, ctx):
    object_cat_tuples = [
        ("Waffen", "dim_calc_outer_Waffen"),
        ("Kleidung", "dim_calc_outer_Kleidung"),
        ("Pflanzen", "dim_calc_outer_Pflanzen"),
        ("Crafting", "dim_calc_outer_Crafting"),
        ("Einrichtung", "dim_calc_outer_Einrichtung"),
        ("Items", "dim_calc_outer_Items"),
        ("Skins", "dim_calc_outer_Skins"),
    ]
    charakter_cat_tuples = [
        ("Charakter", "dim_calc_outer_Charakter"),
    ]

    obj_cat_ids = [cat_map[name] for name, _ in object_cat_tuples if name in cat_map]
    char_cat_ids = [cat_map[name] for name, _ in charakter_cat_tuples if name in cat_map]
    non_duel_ids = ctx.get_non_duel_ids(obj_cat_ids, char_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        o_cid = ctx.get_active(urow, obj_cat_ids)
        c_cid = ctx.get_active(urow, char_cat_ids)

        if o_cid and c_cid:
            o_name = ctx.get_cat_name(o_cid)
            c_name = ctx.get_cat_name(c_cid)

            val_o = urow.get(f'dim_calc_outer_{o_name}') or 0
            val_c = urow.get(f'dim_calc_outer_{c_name}') or 0

            weap = urow.get('WEAP') or 0
            weap_kwda_helper = urow.get('WEAP_KWDA_Helper') or 0
            netto_weap = max(0, weap - (urow.get('WEAP_KWDA_Vehicle') or 0) - (urow.get('WEAP_KWDA_Ship') or 0) - weap_kwda_helper)

            armo = urow.get('ARMO') or 0
            hdpt = urow.get('HDPT') or 0

            winner_cid = None

            # 1. Duell: Waffen vs. Charakter (KO für echte Handfeuerwaffen)
            if o_name == 'Waffen':
                winner_cid = o_cid
                ctx.log_result(cursor, mid, cid, c_cid, o_cid, 3, _tr(731))  # Handfeuerwaffen und Kampfausrüstung ('Waffen') besitzen funktionale Prio...

            # 2. Duell: Skins vs. Charakter (KO für Charakter)
            elif o_name == 'Skins':
                winner_cid = c_cid
                ctx.log_result(cursor, mid, cid, o_cid, c_cid, 3, _tr(732))  # Charakter-Editor-Morphologien und Rassen ('HDPT'/'RACE') greifen tiefer...

            # 3. Duell: Kleidung vs. Charakter (Hairpack-Schutz vs. LLO-Nahtbindung / Kleidung-KO)
            elif o_name == 'Kleidung':
                if hdpt > (2 * armo):
                    # Reines Hair-Pack mit minimalem Haar-Accessoire
                    winner_cid = c_cid
                    ctx.log_result(cursor, mid, cid, o_cid, c_cid, 4, _tr_fmt(733, hdpt=hdpt, armo=armo))  # Massevergleich: Dominantes Hair-Pack ('HDPT': {hdpt}) übertrifft Beigabe...
                elif armo > 0:
                    # Echte Kleidung / Rüstung -> KO für Kleidung (LLO Ladeordnungs-Sicherheit und Nahtbindung)
                    winner_cid = o_cid
                    ctx.log_result(cursor, mid, cid, c_cid, o_cid, 3, _tr_fmt(734, armo=armo))  # Echte Kleidungs- und Rüstungssets ('ARMO': {armo}) besitzen Vorrang vor...
                else:
                    if val_o >= (3 * val_c):
                        winner_cid = o_cid
                        ctx.log_result(cursor, mid, cid, c_cid, o_cid, 4, _tr_fmt(735, val_o=val_o, val_c=val_c))  # Massevergleich Kleidung vs. Charakter: 'Kleidung' ({val_o:.1f}) übertrif...
                    else:
                        winner_cid = c_cid
                        ctx.log_result(cursor, mid, cid, o_cid, c_cid, 4, _tr_fmt(736, val_c=val_c, val_o=val_o))  # Massevergleich Charakter vs. Kleidung: 'Charakter' ({val_c:.1f}) behaupt...

            # 4. Duelle: Crafting, Einrichtung, Items, Pflanzen vs. Charakter (3x Gewichtung für Charakter)
            else:
                if val_o >= (3 * val_c):
                    winner_cid = o_cid
                    ctx.log_result(cursor, mid, cid, c_cid, o_cid, 4, _tr_fmt(737, o_name=ctx.get_cat_display_name(o_cid), val_o=val_o, val_c=val_c))  # Massevergleich {o_name} vs. Charakter: '{o_name}' ({val_o:.1f}) übertrif...
                else:
                    winner_cid = c_cid
                    ctx.log_result(cursor, mid, cid, o_cid, c_cid, 4, _tr_fmt(738, o_name=ctx.get_cat_display_name(o_cid), val_c=val_c, val_o=val_o))  # Massevergleich Charakter vs. {o_name}: 'Charakter' ({val_c:.1f}) behaupt...

            if winner_cid is not None:
                ctx.promote_winner(cursor, mid, cid, winner_cid, non_duel_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_objects_vs_systems(cursor, cat_map, cat_ids, ctx):
    object_cat_tuples = [
        ("Waffen", "dim_calc_outer_Waffen"),
        ("Kleidung", "dim_calc_outer_Kleidung"),
        ("Pflanzen", "dim_calc_outer_Pflanzen"),
        ("Crafting", "dim_calc_outer_Crafting"),
        ("Einrichtung", "dim_calc_outer_Einrichtung"),
        ("Items", "dim_calc_outer_Items"),
        ("Skins", "dim_calc_outer_Skins"),
    ]
    system_cat_tuples = [
        ("Gameplay", "dim_calc_outer_Gameplay"),
        ("Sortierung", "dim_calc_outer_Sortierung"),
        ("Interface", "dim_calc_outer_Interface"),
        ("Tweaks", "dim_calc_outer_Tweaks"),
    ]

    obj_cat_ids = [cat_map[name] for name, _ in object_cat_tuples if name in cat_map]
    sys_cat_ids = [cat_map[name] for name, _ in system_cat_tuples if name in cat_map]
    non_duel_ids = ctx.get_non_duel_ids(obj_cat_ids, sys_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        o_cid = ctx.get_active(urow, obj_cat_ids)
        s_cid = ctx.get_active(urow, sys_cat_ids)

        if o_cid and s_cid:
            o_name = ctx.get_cat_name(o_cid)
            s_name = ctx.get_cat_name(s_cid)

            val_o = urow.get(f'dim_calc_outer_{o_name}') or 0
            val_s = urow.get(f'dim_calc_outer_{s_name}') or 0

            # Ermittlung von neuen Objekten vs. reinen Overrides
            weap = urow.get('WEAP') or 0
            weap_o = urow.get('WEAP_Override') or 0
            weap_kwda_helper = urow.get('WEAP_KWDA_Helper') or 0
            netto_weap = max(0, weap - (urow.get('WEAP_KWDA_Vehicle') or 0) - (urow.get('WEAP_KWDA_Ship') or 0) - weap_kwda_helper)
            new_weap = max(0, weap - weap_o)

            armo = urow.get('ARMO') or 0
            armo_o = urow.get('ARMO_Override') or 0
            new_armo = max(0, armo - armo_o)

            misc = urow.get('MISC') or 0
            misc_o = urow.get('MISC_Override') or 0
            new_misc = max(0, misc - misc_o)

            book = urow.get('BOOK') or 0
            book_o = urow.get('BOOK_Override') or 0
            new_book = max(0, book - book_o)

            keym = urow.get('KEYM') or 0
            keym_o = urow.get('KEYM_Override') or 0
            new_keym = max(0, keym - keym_o)

            cobj = urow.get('COBJ') or 0
            cobj_o = urow.get('COBJ_Override') or 0
            new_cobj = max(0, cobj - cobj_o)

            ammo = urow.get('AMMO') or 0
            ammo_o = urow.get('AMMO_Override') or 0
            new_ammo = max(0, ammo - ammo_o)

            flor = urow.get('FLOR') or 0
            flor_o = urow.get('FLOR_Override') or 0
            new_flor = max(0, flor - flor_o)

            furn = urow.get('FURN') or 0
            furn_o = urow.get('FURN_Override') or 0
            new_furn = max(0, furn - furn_o)

            has_new_objects = (
                new_weap > 0 or new_armo > 0 or new_misc > 0 or 
                new_book > 0 or new_keym > 0 or new_cobj > 0 or 
                new_ammo > 0 or new_flor > 0 or new_furn > 0
            )

            has_new_equipment = (
                new_weap > 0 or new_armo > 0 or new_cobj > 0 or 
                new_furn > 0 or new_flor > 0
            )

            winner_cid = None

            # --- BLOCK A: DUELLE GEGEN HILFSSYSTEME & EINSTELLUNGEN (REINE ARCHITEKTUR-KOS / TYP 3) ---
            if s_name == 'Tweaks':
                # Physische Objekte stechen reine Einstellungs-Tweaks per Architektur-KO aus
                winner_cid = o_cid
                ctx.log_result(cursor, mid, cid, s_cid, o_cid, 3, _tr_fmt(739, o_name=ctx.get_cat_display_name(o_cid)))  # Physische Inhalts-Objekte ('{o_name}') besitzen funktionale Priorität vo...

            elif s_name == 'Sortierung':
                if has_new_objects:
                    # Neue eigenständige Objekte schlagen Sortierung per Architektur-KO
                    winner_cid = o_cid
                    ctx.log_result(cursor, mid, cid, s_cid, o_cid, 3, _tr_fmt(740, o_name=ctx.get_cat_display_name(o_cid)))  # Eigenständige neue Inhalts-Objekte ('{o_name}') besitzen Priorität vor r...
                else:
                    # Reine Overrides / INNR zur Sortierung
                    winner_cid = s_cid
                    ctx.log_result(cursor, mid, cid, o_cid, s_cid, 3, _tr(741))  # Modifikation deklariert keine neuen Gegenstände; Namens-Overrides und In...

            elif s_name == 'Interface':
                if has_new_equipment:
                    # Echte Ausrüstungs-/Möbel-Objekte besitzen Vorrang; UI-Datei dient als Visier/Icon
                    winner_cid = o_cid
                    ctx.log_result(cursor, mid, cid, s_cid, o_cid, 3, _tr_fmt(742, o_name=ctx.get_cat_display_name(o_cid)))  # Echte Inhalts- und Ausrüstungsobjekte ('{o_name}') besitzen Priorität; I...
                else:
                    # Reine UI-Mod mit Beigabe-Items (Notizen/Slates) oder Skins
                    winner_cid = s_cid
                    ctx.log_result(cursor, mid, cid, o_cid, s_cid, 3, _tr_fmt(743, o_name=ctx.get_cat_display_name(o_cid)))  # Benutzeroberflächen-Dateien (SWF/GFX) definieren die Hauptfunktion; Beig...

            # --- BLOCK B: DUELLE GEGEN GAMEPLAY ---
            elif s_name == 'Gameplay':
                if o_name == 'Items':
                    # Gameplay schlägt Beiwerk-Items (Bücher, Notizen, Trigger-Slates) per KO
                    if val_o >= (3 * val_s) and val_s < 5:
                        winner_cid = o_cid
                        ctx.log_result(cursor, mid, cid, s_cid, o_cid, 4, _tr_fmt(744, val_o=val_o, val_s=val_s))  # Massevergleich Items vs. Gameplay: Dominante Beute-/Item-Sammlung ('Item...
                    else:
                        winner_cid = s_cid
                        ctx.log_result(cursor, mid, cid, o_cid, s_cid, 3, _tr(745))  # Gameplay-Mechaniken (Zauber, Perks, Alchemie) besitzen funktionale Prior...

                elif o_name == 'Skins':
                    # Gameplay schlägt reine kosmetische Skins per KO
                    winner_cid = s_cid
                    ctx.log_result(cursor, mid, cid, o_cid, s_cid, 3, _tr(746))  # Spiellogik, Magie und Perks ('Gameplay') greifen tiefer in das Regelsyst...

                elif o_name == 'Crafting':
                    # Reiner Massevergleich Werkbankrezepte vs. Gameplay-Mechaniken
                    if val_o >= val_s:
                        winner_cid = o_cid
                        ctx.log_result(cursor, mid, cid, s_cid, o_cid, 4, _tr_fmt(747, val_o=val_o, val_s=val_s))  # Massevergleich Crafting vs. Gameplay: Werkbank- und Herstellungsrezepte...
                    else:
                        winner_cid = s_cid
                        ctx.log_result(cursor, mid, cid, o_cid, s_cid, 4, _tr_fmt(748, val_s=val_s, val_o=val_o))  # Massevergleich Gameplay vs. Crafting: Gameplay-Mechaniken ('Gameplay': {...

                elif o_name == 'Waffen':
                    if val_s >= (3 * val_o):
                        winner_cid = s_cid
                        ctx.log_result(cursor, mid, cid, o_cid, s_cid, 4, _tr_fmt(749, val_s=val_s, val_o=val_o, val_2=3 * val_o))  # Massevergleich Gameplay vs. Waffen: Dominantes Gameplay-System ('Gamepla...
                    else:
                        winner_cid = o_cid
                        ctx.log_result(cursor, mid, cid, s_cid, o_cid, 3, _tr(750))  # Eigenständige Handfeuerwaffen ('Waffen') besitzen Vorrang vor Gameplay-Z...

                elif o_name == 'Kleidung':
                    if val_s >= (3 * val_o):
                        winner_cid = s_cid
                        ctx.log_result(cursor, mid, cid, o_cid, s_cid, 4, _tr_fmt(751, val_s=val_s, val_o=val_o, val_2=3 * val_o))  # Massevergleich Gameplay vs. Kleidung: Dominantes Gameplay-System ('Gamep...
                    elif new_armo > 0 or armo > 0:
                        winner_cid = o_cid
                        ctx.log_result(cursor, mid, cid, s_cid, o_cid, 3, _tr(752))  # Eigenständige Kleidungs- und Rüstungssets ('Kleidung') besitzen Vorrang...
                    else:
                        winner_cid = s_cid
                        ctx.log_result(cursor, mid, cid, o_cid, s_cid, 4, _tr_fmt(753, val_s=val_s, val_o=val_o))  # Massevergleich Gameplay vs. Kleidung: 'Gameplay' ({val_s:.1f}) übertriff...

                elif o_name == 'Einrichtung':
                    if val_o >= val_s:
                        winner_cid = o_cid
                        ctx.log_result(cursor, mid, cid, s_cid, o_cid, 4, _tr_fmt(754, val_o=val_o, val_s=val_s))  # Massevergleich Einrichtung vs. Gameplay: Einrichtungs- und Möbelobjekte...
                    else:
                        winner_cid = s_cid
                        ctx.log_result(cursor, mid, cid, o_cid, s_cid, 4, _tr_fmt(755, val_s=val_s, val_o=val_o))  # Massevergleich Gameplay vs. Einrichtung: Gameplay-Mechaniken ('Gameplay'...

                elif o_name == 'Pflanzen':
                    if val_o >= val_s:
                        winner_cid = o_cid
                        ctx.log_result(cursor, mid, cid, s_cid, o_cid, 4, _tr_fmt(756, val_o=val_o, val_s=val_s))  # Massevergleich Pflanzen vs. Gameplay: Flora-Objekte ('Pflanzen': {val_o:...
                    else:
                        winner_cid = s_cid
                        ctx.log_result(cursor, mid, cid, o_cid, s_cid, 4, _tr_fmt(757, val_s=val_s, val_o=val_o))  # Massevergleich Gameplay vs. Pflanzen: Gameplay-Mechaniken ('Gameplay': {...

            if winner_cid is not None:
                ctx.promote_winner(cursor, mid, cid, winner_cid, non_duel_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_objects_vs_actors(cursor, cat_map, cat_ids, ctx):
    """
    Duell-Entscheidungen zwischen Objekt-Kategorien und Akteur-Kategorien.
    Akteure: 'NPCs', 'Begleiter', 'Kreaturen'
    Objekte: 'Waffen', 'Kleidung', 'Crafting', 'Einrichtung', 'Items', 'Skins', 'Pflanzen'
    """
    object_cat_tuples = [
        ("Waffen", "dim_calc_outer_Waffen"),
        ("Kleidung", "dim_calc_outer_Kleidung"),
        ("Pflanzen", "dim_calc_outer_Pflanzen"),
        ("Crafting", "dim_calc_outer_Crafting"),
        ("Einrichtung", "dim_calc_outer_Einrichtung"),
        ("Items", "dim_calc_outer_Items"),
        ("Skins", "dim_calc_outer_Skins"),
    ]
    actor_cat_tuples = [
        ("NPCs", "dim_calc_outer_NPCs"),
        ("Begleiter", "dim_calc_outer_Begleiter"),
        ("Kreaturen", "dim_calc_outer_Kreaturen"),
    ]

    obj_cat_ids = [cat_map[name] for name, _ in object_cat_tuples if name in cat_map]
    act_cat_ids = [cat_map[name] for name, _ in actor_cat_tuples if name in cat_map]
    non_duel_ids = ctx.get_non_duel_ids(obj_cat_ids, act_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        o_cid = ctx.get_active(urow, obj_cat_ids)
        a_cid = ctx.get_active(urow, act_cat_ids)

        if o_cid and a_cid:
            o_name = ctx.get_cat_name(o_cid)
            a_name = ctx.get_cat_name(a_cid)

            val_o = urow.get(f'dim_calc_outer_{o_name}') or 0
            val_a = urow.get(f'dim_calc_outer_{a_name}') or 0

            # Spezifische Kennzahlen
            npc_total = urow.get('NPC_') or 0
            npc_dummy = urow.get('NPC__Dummy') or 0
            comp = urow.get('NPC__KYWD_Companion') or 0
            creat = urow.get('NPC__KYWD_Creature') or 0

            armo = urow.get('ARMO') or 0
            weap = urow.get('WEAP') or 0
            cobj = urow.get('COBJ') or 0
            furn = urow.get('FURN') or 0

            # Bereinigte echte NPCs (unter Ausschluss von Dummies, Begleitern und Kreaturen)
            real_npcs = max(0, npc_total - npc_dummy - comp - creat)

            winner_cid = None

            # --- BLOCK A: BEGLEITER VS. OBJEKTE ---
            if a_name == 'Begleiter':
                if comp > 0 and armo < 10:
                    winner_cid = a_cid
                    ctx.log_result(cursor, mid, cid, o_cid, a_cid, 3, _tr_fmt(758, comp=comp, o_name=ctx.get_cat_display_name(o_cid), val_o=val_o))  # Echter Begleiter ('NPC__KYWD_Companion': {comp}) sticht Beigabe-Objekte...
                else:
                    if val_o >= (3 * val_a):
                        winner_cid = o_cid
                        ctx.log_result(cursor, mid, cid, a_cid, o_cid, 4, _tr_fmt(759, o_name=ctx.get_cat_display_name(o_cid), val_o=val_o, val_a=val_a))  # Massevergleich {o_name} vs. Begleiter: Dominante Objekt-Sammlung ('{o_na...
                    else:
                        winner_cid = a_cid
                        ctx.log_result(cursor, mid, cid, o_cid, a_cid, 4, _tr_fmt(760, o_name=ctx.get_cat_display_name(o_cid), val_a=val_a, val_o=val_o))  # Massevergleich Begleiter vs. {o_name}: 'Begleiter' ({val_a:.1f}) behaupt...

            # --- BLOCK B: NPCS (HUMANOIDEN) VS. OBJEKTE ---
            elif a_name == 'NPCs':
                # Absicherung: Reiner Dummy-Ausschluss (falls nicht bereits in Schritt 2 abgehandelt)
                if real_npcs == 0:
                    winner_cid = o_cid
                    ctx.log_result(cursor, mid, cid, a_cid, o_cid, 3, _tr_fmt(761, npc_total=npc_total, npc_dummy=npc_dummy, o_name=ctx.get_cat_display_name(o_cid)))  # Alle {npc_total} NPC-Einträge sind leblos identifizierte Schaufensterpup...
                elif (armo > 0 or weap > 0 or cobj > 0 or furn > 0) and (armo + weap + cobj + furn) >= (3 * real_npcs):
                    # Echte Kleidung / Ausrüstung / Einrichtung übertrifft echte NPCs deutlich (Shop-Mannequins / Händler-Begleitung)
                    winner_cid = o_cid
                    ctx.log_result(cursor, mid, cid, a_cid, o_cid, 3, _tr_fmt(762, o_name=ctx.get_cat_display_name(o_cid), val_o=val_o, armo=armo, cobj=cobj, furn=furn, real_npcs=real_npcs))  # Objekt-Kollektion ('{o_name}': {val_o:.1f}, ARMO: {armo}, COBJ: {cobj},...
                else:
                    if val_a >= val_o:
                        winner_cid = a_cid
                        ctx.log_result(cursor, mid, cid, o_cid, a_cid, 4, _tr_fmt(763, o_name=ctx.get_cat_display_name(o_cid), val_a=val_a, real_npcs=real_npcs, val_o=val_o))  # Massevergleich NPCs vs. {o_name}: Echte NPC-Bevölkerung ('NPCs': {val_a:...
                    else:
                        winner_cid = o_cid
                        ctx.log_result(cursor, mid, cid, a_cid, o_cid, 4, _tr_fmt(764, o_name=ctx.get_cat_display_name(o_cid), val_o=val_o, val_a=val_a))  # Massevergleich {o_name} vs. NPCs: '{o_name}' ({val_o:.1f}) übertrifft 'N...

            # --- BLOCK C: KREATUREN VS. OBJEKTE ---
            elif a_name == 'Kreaturen':
                # Absicherung: Reiner Dummy-Ausschluss (falls nicht bereits in Schritt 2 abgehandelt)
                if creat == 0 and real_npcs == 0:
                    winner_cid = o_cid
                    ctx.log_result(cursor, mid, cid, a_cid, o_cid, 3, _tr_fmt(765, npc_dummy=npc_dummy, o_name=ctx.get_cat_display_name(o_cid)))  # Keine echten Kreaturen vorhanden ('NPC__Dummy': {npc_dummy}); '{o_name}'...
                elif (furn > 0 or cobj > 10) and (furn + cobj) >= (5 * max(1, creat)):
                    winner_cid = o_cid
                    ctx.log_result(cursor, mid, cid, a_cid, o_cid, 3, _tr_fmt(766, o_name=ctx.get_cat_display_name(o_cid), val_o=val_o, furn=furn, cobj=cobj, creat=creat))  # Einrichtungs- und Werkbank-Strukturen ('{o_name}': {val_o:.1f}, FURN: {f...
                else:
                    if val_a >= val_o:
                        winner_cid = a_cid
                        ctx.log_result(cursor, mid, cid, o_cid, a_cid, 4, _tr_fmt(767, o_name=ctx.get_cat_display_name(o_cid), val_a=val_a, val_o=val_o))  # Massevergleich Kreaturen vs. {o_name}: 'Kreaturen' ({val_a:.1f}) übertri...
                    else:
                        winner_cid = o_cid
                        ctx.log_result(cursor, mid, cid, a_cid, o_cid, 4, _tr_fmt(768, o_name=ctx.get_cat_display_name(o_cid), val_o=val_o, val_a=val_a))  # Massevergleich {o_name} vs. Kreaturen: '{o_name}' ({val_o:.1f}) übertrif...

            if winner_cid is not None:
                ctx.promote_winner(cursor, mid, cid, winner_cid, non_duel_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_objects_vs_world(cursor, cat_map, cat_ids, ctx):
    """
    Duell-Entscheidungen zwischen Objekt-Kategorien und Welt-Kategorien.
    Objekte: 'Waffen', 'Kleidung', 'Crafting', 'Einrichtung', 'Items', 'Skins', 'Pflanzen'
    Welt:    'Städte', 'Gebäude', 'Spielerheime', 'POIs', 'Außenposten', 'Umgebung'
    """
    object_cat_tuples = [
        ("Waffen", "dim_calc_outer_Waffen"),
        ("Kleidung", "dim_calc_outer_Kleidung"),
        ("Pflanzen", "dim_calc_outer_Pflanzen"),
        ("Crafting", "dim_calc_outer_Crafting"),
        ("Einrichtung", "dim_calc_outer_Einrichtung"),
        ("Items", "dim_calc_outer_Items"),
        ("Skins", "dim_calc_outer_Skins"),
    ]
    world_cat_tuples = [
        ("Städte", "dim_calc_outer_Städte"),
        ("Gebäude", "dim_calc_outer_Gebäude"),
        ("Spielerheime", "dim_calc_outer_Spielerheime"),
        ("POIs", "dim_calc_outer_POIs"),
        ("Außenposten", "dim_calc_outer_Außenposten"),
        ("Umgebung", "dim_calc_outer_Umgebung"),
    ]

    obj_cat_ids = [cat_map[name] for name, _ in object_cat_tuples if name in cat_map]
    world_cat_ids = [cat_map[name] for name, _ in world_cat_tuples if name in cat_map]
    non_duel_ids = ctx.get_non_duel_ids(obj_cat_ids, world_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        o_cid = ctx.get_active(urow, obj_cat_ids)
        w_cid = ctx.get_active(urow, world_cat_ids)

        if o_cid and w_cid:
            o_name = ctx.get_cat_name(o_cid)
            w_name = ctx.get_cat_name(w_cid)

            val_o = urow.get(f'dim_calc_outer_{o_name}') or 0
            val_w = urow.get(f'dim_calc_outer_{w_name}') or 0

            helper_ratio = urow.get('calc_Helper_Objects_Ratio') or 0.0
            helpers = urow.get('calc_Helper_Objects') or 0
            refr = urow.get('REFR') or 0
            stat = urow.get('STAT') or 0
            stat_o = urow.get('STAT_Override') or 0
            new_stat = max(0, stat - stat_o)
            wrld = urow.get('WRLD') or 0
            wrld_o = urow.get('WRLD_Override') or 0
            new_wrld = max(0, wrld - wrld_o)
            navm = urow.get('NAVM') or 0
            cobj_op = (urow.get('COBJ_BNAM_Outpost_Heavy') or 0) + (urow.get('COBJ_BNAM_Outpost_Soft') or 0)

            winner_cid = None

            # --- BLOCK 1: POIs ---
            if w_cid == cat_map.get('POIs'):
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, o_cid, w_cid, 3, _tr(769))  # Dynamische POI-Systeme und Planeten-Verteilung besitzen Priorität vor Ob...

            # --- BLOCK 2: AUSSENPOSTEN ---
            elif w_cid == cat_map.get('Außenposten'):
                if cobj_op > 0 and o_name in ('Crafting', 'Einrichtung', 'Items', 'Pflanzen'):
                    winner_cid = w_cid
                    ctx.log_result(cursor, mid, cid, o_cid, w_cid, 3, _tr(770))  # Außenposten-Module und Werkbank-Strukturen besitzen Vorrang vor allgemei...
                elif val_o >= (3 * val_w):
                    winner_cid = o_cid
                    ctx.log_result(cursor, mid, cid, w_cid, o_cid, 4, _tr_fmt(771, o_name=ctx.get_cat_display_name(o_cid), val_o=val_o, val_w=val_w))  # Massevergleich {o_name} vs. Außenposten: Dominante Ausrüstung ('{o_name}...
                else:
                    winner_cid = w_cid
                    ctx.log_result(cursor, mid, cid, o_cid, w_cid, 4, _tr_fmt(772, o_name=ctx.get_cat_display_name(o_cid), val_w=val_w, val_o=val_o))  # Massevergleich Außenposten vs. {o_name}: Außenposten ({val_w:.1f}) übert...

            # --- BLOCK 3: RÄUMLICHE WELTKATEGORIEN (SPIELERHEIME, STÄDTE, GEBÄUDE, UMGEBUNG) ---
            else:
                is_pure_helper = (
                    (helper_ratio >= 0.13 or (helpers > 0 and refr < 100)) and
                    new_stat <= 2 and new_wrld == 0 and navm == 0
                )

                if is_pure_helper:
                    winner_cid = o_cid
                    ctx.log_result(cursor, mid, cid, w_cid, o_cid, 3, _tr_fmt(773, helper_ratio=helper_ratio, o_name=ctx.get_cat_display_name(o_cid), w_name=ctx.get_cat_display_name(w_cid)))  # Mod-eigene Hilfsobjekte (Kisten/Werkbänke/Dummies, Helper-Ratio: {helper...
                elif o_name in ('Waffen', 'Kleidung', 'Skins') and val_o >= val_w:
                    winner_cid = o_cid
                    ctx.log_result(cursor, mid, cid, w_cid, o_cid, 4, _tr_fmt(774, o_name=ctx.get_cat_display_name(o_cid), w_name=ctx.get_cat_display_name(w_cid), val_o=val_o, val_w=val_w))  # Massevergleich {o_name} vs. {w_name}: Dominante Ausrüstung ('{o_name}':...
                else:
                    winner_cid = w_cid
                    ctx.log_result(cursor, mid, cid, o_cid, w_cid, 3, _tr_fmt(775, w_name=ctx.get_cat_display_name(w_cid), o_name=ctx.get_cat_display_name(o_cid)))  # Echter baulicher/landschaftlicher Raumeingriff ('{w_name}') besitzt Vorr...

            if winner_cid is not None:
                ctx.promote_winner(cursor, mid, cid, winner_cid, non_duel_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_character_vs_systems(cursor, cat_map, cat_ids, ctx):
    """
    Schritt 24: Gruppenduell Charakter vs. Systeme.
    - Gameplay gewinnt per Architektur-KO (Typ 3) vor Charakter (Funktionale Spiellogik/Zauber/Tränke vor Aussehen).
    - Charakter gewinnt per Architektur-KO (Typ 3) vor Tweaks, Sortierung und Interface (Morphologien/Presets vor Einstellungen/Namen/Menüs).
    """
    charakter_cat_tuples = [
        ("Charakter", "dim_calc_outer_Charakter"),
    ]
    system_cat_tuples = [
        ("Gameplay", "dim_calc_outer_Gameplay"),
        ("Sortierung", "dim_calc_outer_Sortierung"),
        ("Interface", "dim_calc_outer_Interface"),
        ("Tweaks", "dim_calc_outer_Tweaks"),
    ]

    char_cat_ids = [cat_map[name] for name, _ in charakter_cat_tuples if name in cat_map]
    sys_cat_ids = [cat_map[name] for name, _ in system_cat_tuples if name in cat_map]
    non_duel_ids = ctx.get_non_duel_ids(char_cat_ids, sys_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        c_cid = ctx.get_active(urow, char_cat_ids)
        s_cid = ctx.get_active(urow, sys_cat_ids)

        if c_cid and s_cid:
            c_name = ctx.get_cat_name(c_cid)
            s_name = ctx.get_cat_name(s_cid)

            winner_cid = None

            # 1. Gameplay vs. Charakter -> Gameplay gewinnt per Architektur-KO (Typ 3)
            if s_cid == cat_map.get('Gameplay'):
                winner_cid = s_cid
                ctx.log_result(cursor, mid, cid, c_cid, s_cid, 3, _tr(776))  # Aktive Gameplay-Mechaniken (Fähigkeiten, Verzauberungen, Tränke/Chems od...

            # 2. Tweaks, Sortierung, Interface vs. Charakter -> Charakter gewinnt per Architektur-KO (Typ 3)
            else:
                winner_cid = c_cid
                ctx.log_result(cursor, mid, cid, s_cid, c_cid, 3, _tr_fmt(777, c_name=ctx.get_cat_display_name(c_cid), s_name=ctx.get_cat_display_name(s_cid)))  # Physische und visuelle Charakter-Morphologien ('{c_name}') besitzen Vorr...

            if winner_cid is not None:
                ctx.promote_winner(cursor, mid, cid, winner_cid, non_duel_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_character_vs_actors(cursor, cat_map, cat_ids, ctx):
    """
    Schritt 25: Gruppenduell Charakter vs. Akteure.
    Charakter: 'Charakter'
    Akteure:   'Begleiter', 'NPCs', 'Kreaturen'
    """
    charakter_cat_tuples = [
        ("Charakter", "dim_calc_outer_Charakter"),
    ]
    actor_cat_tuples = [
        ("Begleiter", "dim_calc_outer_Begleiter"),
        ("NPCs", "dim_calc_outer_NPCs"),
        ("Kreaturen", "dim_calc_outer_Kreaturen"),
    ]

    char_cat_ids = [cat_map[name] for name, _ in charakter_cat_tuples if name in cat_map]
    act_cat_ids = [cat_map[name] for name, _ in actor_cat_tuples if name in cat_map]
    non_duel_ids = ctx.get_non_duel_ids(char_cat_ids, act_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        c_cid = ctx.get_active(urow, char_cat_ids)
        a_cid = ctx.get_active(urow, act_cat_ids)

        if c_cid and a_cid:
            c_name = ctx.get_cat_name(c_cid)
            a_name = ctx.get_cat_name(a_cid)

            val_c = urow.get(f'dim_calc_outer_{c_name}') or 0.0
            val_a = urow.get(f'dim_calc_outer_{a_name}') or 0.0

            npc_creature = urow.get('NPC__KYWD_Creature') or 0

            winner_cid = None

            # --- BLOCK A: BEGLEITER VS. CHARAKTER ---
            if a_name == 'Begleiter':
                winner_cid = a_cid
                ctx.log_result(cursor, mid, cid, c_cid, a_cid, 3, _tr(778))  # Begleiter-Logik und KI besitzen funktionale Priorität vor Charakter-Styl...

            # --- BLOCK B: NPCS VS. CHARAKTER ---
            elif a_name == 'NPCs':
                if val_c >= (3 * val_a):
                    winner_cid = c_cid
                    ctx.log_result(cursor, mid, cid, a_cid, c_cid, 4, _tr_fmt(779, val_c=val_c, val_a=val_a, val_2=3 * val_a))  # Massevergleich Charakter vs. NPCs: Dominantes Charakter-Styling ('Charak...
                else:
                    winner_cid = a_cid
                    ctx.log_result(cursor, mid, cid, c_cid, a_cid, 4, _tr_fmt(780, val_a=val_a, val_c=val_c))  # Massevergleich NPCs vs. Charakter: Welt-NPCs und Bevölkerungs-Inhalte ('...

            # --- BLOCK C: KREATUREN VS. CHARAKTER ---
            elif a_name == 'Kreaturen':
                if npc_creature == 0:
                    winner_cid = c_cid
                    ctx.log_result(cursor, mid, cid, a_cid, c_cid, 3, _tr(781))  # Keine eigenständigen Kreaturen-Akteure in der Spielwelt vorhanden ('NPC_...
                elif val_c >= (3 * val_a):
                    winner_cid = c_cid
                    ctx.log_result(cursor, mid, cid, a_cid, c_cid, 4, _tr_fmt(782, val_c=val_c, val_a=val_a, val_2=3 * val_a))  # Massevergleich Charakter vs. Kreaturen: Dominantes Charakter-Styling ('C...
                else:
                    winner_cid = a_cid
                    ctx.log_result(cursor, mid, cid, c_cid, a_cid, 3, _tr_fmt(783, val_a=val_a))  # Funktionale Spielwelt-Kreaturen und Alien-Fauna ('Kreaturen': {val_a:.1f...

            if winner_cid is not None:
                ctx.promote_winner(cursor, mid, cid, winner_cid, non_duel_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_character_vs_world(cursor, cat_map, cat_ids, ctx):
    """
    Schritt 26: Gruppenduell Charakter vs. Welt.
    Charakter: 'Charakter'
    Welt:      'Städte', 'Gebäude', 'Spielerheime', 'POIs', 'Außenposten', 'Umgebung'
    """
    charakter_cat_tuples = [
        ("Charakter", "dim_calc_outer_Charakter"),
    ]
    world_cat_tuples = [
        ("Städte", "dim_calc_outer_Städte"),
        ("Gebäude", "dim_calc_outer_Gebäude"),
        ("Spielerheime", "dim_calc_outer_Spielerheime"),
        ("POIs", "dim_calc_outer_POIs"),
        ("Außenposten", "dim_calc_outer_Außenposten"),
        ("Umgebung", "dim_calc_outer_Umgebung"),
    ]

    char_cat_ids = [cat_map[name] for name, _ in charakter_cat_tuples if name in cat_map]
    world_cat_ids = [cat_map[name] for name, _ in world_cat_tuples if name in cat_map]
    non_duel_ids = ctx.get_non_duel_ids(char_cat_ids, world_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        c_cid = ctx.get_active(urow, char_cat_ids)
        w_cid = ctx.get_active(urow, world_cat_ids)

        if c_cid and w_cid:
            c_name = ctx.get_cat_name(c_cid)
            w_name = ctx.get_cat_name(w_cid)

            val_c = urow.get(f'dim_calc_outer_{c_name}') or 0.0
            val_w = urow.get(f'dim_calc_outer_{w_name}') or 0.0

            winner_cid = None

            # --- BLOCK A: FESTE RAUM-, GEOMETRIE- & WELT-KATEGORIEN (REINER ARCHITEKTUR-KO / TYP 3) ---
            if w_name == 'Städte':
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, c_cid, w_cid, 3, _tr(784))  # Städtische Zellen, PreVis-Daten und urbane Raumstrukturen ('Städte') bes...

            elif w_name == 'Gebäude':
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, c_cid, w_cid, 3, _tr(785))  # Physische Bauwerke, Dungeons und NavMeshes ('Gebäude') besitzen funktion...

            elif w_name == 'Spielerheime':
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, c_cid, w_cid, 3, _tr(786))  # Bewohnbare Domizile, Ladezonen und Domizil-Strukturen ('Spielerheime') b...

            elif w_name == 'POIs':
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, c_cid, w_cid, 3, _tr(787))  # Prozedurale Planeten-Generierungsblöcke und POI-Nodes ('POIs') besitzen...

            elif w_name == 'Umgebung':
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, c_cid, w_cid, 3, _tr(788))  # Landschafts-, Biome-, Worldspace- und Wetteranpassungen ('Umgebung') bes...

            # --- BLOCK B: WERKSTATT- & WORKSHOP-REZEPTE (AUSSENPOSTEN VS. CHARAKTER) ---
            elif w_name == 'Außenposten':
                if val_c >= (3 * val_w):
                    winner_cid = c_cid
                    ctx.log_result(cursor, mid, cid, w_cid, c_cid, 4, _tr_fmt(789, val_c=val_c, val_w=val_w, val_2=3 * val_w))  # Massevergleich Charakter vs. Außenposten: Dominantes Charakter-Styling (...
                else:
                    winner_cid = w_cid
                    ctx.log_result(cursor, mid, cid, c_cid, w_cid, 4, _tr_fmt(790, val_w=val_w, val_c=val_c))  # Massevergleich Außenposten vs. Charakter: Modulare Außenposten-Strukture...

            if winner_cid is not None:
                ctx.promote_winner(cursor, mid, cid, winner_cid, non_duel_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_actors_vs_systems(cursor, cat_map, cat_ids, ctx):
    """
    Schritt 27: Gruppenduell Akteure vs. Systeme.
    Akteure: 'Begleiter', 'NPCs', 'Kreaturen'
    Systeme: 'Gameplay', 'Sortierung', 'Interface', 'Tweaks'
    """
    actor_cat_tuples = [
        ("Begleiter", "dim_calc_outer_Begleiter"),
        ("NPCs", "dim_calc_outer_NPCs"),
        ("Kreaturen", "dim_calc_outer_Kreaturen"),
    ]
    system_cat_tuples = [
        ("Gameplay", "dim_calc_outer_Gameplay"),
        ("Sortierung", "dim_calc_outer_Sortierung"),
        ("Interface", "dim_calc_outer_Interface"),
        ("Tweaks", "dim_calc_outer_Tweaks"),
    ]

    act_cat_ids = [cat_map[name] for name, _ in actor_cat_tuples if name in cat_map]
    sys_cat_ids = [cat_map[name] for name, _ in system_cat_tuples if name in cat_map]
    non_duel_ids = ctx.get_non_duel_ids(act_cat_ids, sys_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        a_cid = ctx.get_active(urow, act_cat_ids)
        s_cid = ctx.get_active(urow, sys_cat_ids)

        if a_cid and s_cid:
            a_name = ctx.get_cat_name(a_cid)
            s_name = ctx.get_cat_name(s_cid)

            winner_cid = a_cid

            if s_name == 'Gameplay':
                if a_name == 'Begleiter':
                    ctx.log_result(cursor, mid, cid, s_cid, a_cid, 3, _tr(791))  # Begleiter-Logik, KI und Dialoge besitzen funktionale Ladeordnungs-Priori...
                elif a_name == 'NPCs':
                    ctx.log_result(cursor, mid, cid, s_cid, a_cid, 3, _tr(792))  # Humanoide Nicht-Spieler-Charaktere ('NPCs') mit KI, Sprachausgabe und Pl...
                elif a_name == 'Kreaturen':
                    ctx.log_result(cursor, mid, cid, s_cid, a_cid, 3, _tr(793))  # Spielwelt-Kreaturen, Monster und Alien-Fauna ('Kreaturen') besitzen funk...
                else:
                    ctx.log_result(cursor, mid, cid, s_cid, a_cid, 3, _tr_fmt(794, a_name=ctx.get_cat_display_name(a_cid), s_name=ctx.get_cat_display_name(s_cid)))  # Lebendige Spielwelt-Akteure ('{a_name}') besitzen funktionale Priorität...
            else:
                ctx.log_result(cursor, mid, cid, s_cid, a_cid, 3, _tr_fmt(795, a_name=ctx.get_cat_display_name(a_cid), s_name=ctx.get_cat_display_name(s_cid)))  # Lebendige Spielwelt-Akteure ('{a_name}') mit KI-Paketen und Physis besit...

            if winner_cid is not None:
                ctx.promote_winner(cursor, mid, cid, winner_cid, non_duel_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_actors_vs_world(cursor, cat_map, cat_ids, ctx):
    """
    Schritt 28: Gruppenduell Akteure vs. Welt.
    Akteure: 'Begleiter', 'NPCs', 'Kreaturen'
    Welt:    'Städte', 'Gebäude', 'Spielerheime', 'POIs', 'Außenposten', 'Umgebung'
    """
    actor_cat_tuples = [
        ("Begleiter", "dim_calc_outer_Begleiter"),
        ("NPCs", "dim_calc_outer_NPCs"),
        ("Kreaturen", "dim_calc_outer_Kreaturen"),
    ]
    world_cat_tuples = [
        ("Städte", "dim_calc_outer_Städte"),
        ("Gebäude", "dim_calc_outer_Gebäude"),
        ("Spielerheime", "dim_calc_outer_Spielerheime"),
        ("POIs", "dim_calc_outer_POIs"),
        ("Außenposten", "dim_calc_outer_Außenposten"),
        ("Umgebung", "dim_calc_outer_Umgebung"),
    ]

    act_cat_ids = [cat_map[name] for name, _ in actor_cat_tuples if name in cat_map]
    world_cat_ids = [cat_map[name] for name, _ in world_cat_tuples if name in cat_map]
    non_duel_ids = ctx.get_non_duel_ids(act_cat_ids, world_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        a_cid = ctx.get_active(urow, act_cat_ids)
        w_cid = ctx.get_active(urow, world_cat_ids)

        if a_cid and w_cid:
            a_name = ctx.get_cat_name(a_cid)
            w_name = ctx.get_cat_name(w_cid)

            val_a = urow.get(f'dim_calc_outer_{a_name}') or 0.0
            val_w = urow.get(f'dim_calc_outer_{w_name}') or 0.0

            cobj_op = (urow.get('COBJ_BNAM_Outpost_Heavy') or 0) + (urow.get('COBJ_BNAM_Outpost_Soft') or 0)

            winner_cid = None

            # --- BLOCK A: FESTE RAUM-, GEOMETRIE- & WELT-KATEGORIEN (REINER ARCHITEKTUR-KO / TYP 3) ---
            if w_name == 'Städte':
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, a_cid, w_cid, 3, _tr_fmt(796, a_name=ctx.get_cat_display_name(a_cid)))  # Städtische Zellen, PreVis-Daten und urbane Raumstrukturen ('Städte') bes...

            elif w_name == 'Gebäude':
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, a_cid, w_cid, 3, _tr_fmt(797, a_name=ctx.get_cat_display_name(a_cid)))  # Physische Bauwerke, Dungeons und NavMeshes ('Gebäude') besitzen funktion...

            elif w_name == 'Spielerheime':
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, a_cid, w_cid, 3, _tr_fmt(798, a_name=ctx.get_cat_display_name(a_cid)))  # Bewohnbare Domizile, Ladezonen und Domizil-Strukturen ('Spielerheime') b...

            elif w_name == 'POIs':
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, a_cid, w_cid, 3, _tr_fmt(799, a_name=ctx.get_cat_display_name(a_cid)))  # Prozedurale Planeten-Generierungsblöcke und POI-Nodes ('POIs') besitzen...

            elif w_name == 'Umgebung':
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, a_cid, w_cid, 3, _tr_fmt(800, a_name=ctx.get_cat_display_name(a_cid)))  # Landschafts-, Biome-, Worldspace- und Wetteranpassungen ('Umgebung') bes...

            # --- BLOCK B: WERKSTATT- & WORKSHOP-REZEPTE (AUSSENPOSTEN VS. AKTEURE) ---
            elif w_name == 'Außenposten':
                if a_name == 'Begleiter':
                    winner_cid = a_cid
                    ctx.log_result(cursor, mid, cid, w_cid, a_cid, 3, _tr(801))  # Begleiter-Logik, KI und Dialoge besitzen funktionale Ladeordnungs-Priori...
                elif val_a >= (3 * val_w):
                    winner_cid = a_cid
                    ctx.log_result(cursor, mid, cid, w_cid, a_cid, 4, _tr_fmt(802, a_name=ctx.get_cat_display_name(a_cid), val_a=val_a, val_w=val_w, val_3=3 * val_w))  # Massevergleich {a_name} vs. Außenposten: Dominante Akteur-Inhalte ('{a_n...
                elif cobj_op > 0:
                    winner_cid = w_cid
                    ctx.log_result(cursor, mid, cid, a_cid, w_cid, 3, _tr_fmt(803, a_name=ctx.get_cat_display_name(a_cid)))  # Modulare Außenposten-Bausysteme (Habs, Wohnmodule und Extraktoren, LLO P...
                else:
                    winner_cid = w_cid
                    ctx.log_result(cursor, mid, cid, a_cid, w_cid, 4, _tr_fmt(804, a_name=ctx.get_cat_display_name(a_cid), val_w=val_w, val_a=val_a))  # Massevergleich Außenposten vs. {a_name}: Außenposten-Strukturen ('Außenp...

            if winner_cid is not None:
                ctx.promote_winner(cursor, mid, cid, winner_cid, non_duel_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_systems_vs_world(cursor, cat_map, cat_ids, ctx):
    """
    Schritt 29: Gruppenduell Systeme vs. Welt.
    Systeme: 'Gameplay', 'Sortierung', 'Interface', 'Tweaks'
    Welt:    'Städte', 'Gebäude', 'Spielerheime', 'POIs', 'Außenposten', 'Umgebung'
    """
    system_cat_tuples = [
        ("Gameplay", "dim_calc_outer_Gameplay"),
        ("Sortierung", "dim_calc_outer_Sortierung"),
        ("Interface", "dim_calc_outer_Interface"),
        ("Tweaks", "dim_calc_outer_Tweaks"),
    ]
    world_cat_tuples = [
        ("Städte", "dim_calc_outer_Städte"),
        ("Gebäude", "dim_calc_outer_Gebäude"),
        ("Spielerheime", "dim_calc_outer_Spielerheime"),
        ("POIs", "dim_calc_outer_POIs"),
        ("Außenposten", "dim_calc_outer_Außenposten"),
        ("Umgebung", "dim_calc_outer_Umgebung"),
    ]

    sys_cat_ids = [cat_map[name] for name, _ in system_cat_tuples if name in cat_map]
    world_cat_ids = [cat_map[name] for name, _ in world_cat_tuples if name in cat_map]
    non_duel_ids = ctx.get_non_duel_ids(sys_cat_ids, world_cat_ids)

    unresolved_rows = ctx.get_unresolved_rows(cursor)

    for urow in unresolved_rows:
        mid = urow['Mod_ID']
        cid = urow['Component_ID']

        s_cid = ctx.get_active(urow, sys_cat_ids)
        w_cid = ctx.get_active(urow, world_cat_ids)

        if s_cid and w_cid:
            s_name = ctx.get_cat_name(s_cid)
            w_name = ctx.get_cat_name(w_cid)

            val_s = urow.get(f'dim_calc_outer_{s_name}') or 0.0
            val_w = urow.get(f'dim_calc_outer_{w_name}') or 0.0

            winner_cid = None

            # --- BLOCK A: FESTE RAUM-, GEOMETRIE- & WELT-KATEGORIEN (REINER ARCHITEKTUR-KO / TYP 3) ---
            if w_name == 'Umgebung':
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, s_cid, w_cid, 3, _tr_fmt(805, s_name=ctx.get_cat_display_name(s_cid)))  # Landschafts-, Biome-, Worldspace- und Wetteranpassungen ('Umgebung') bes...

            elif w_name == 'Städte':
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, s_cid, w_cid, 3, _tr_fmt(806, s_name=ctx.get_cat_display_name(s_cid)))  # Städtische Zellen, PreVis-Daten und urbane Raumstrukturen ('Städte') bes...

            elif w_name == 'Gebäude':
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, s_cid, w_cid, 3, _tr_fmt(807, s_name=ctx.get_cat_display_name(s_cid)))  # Physische Bauwerke, Dungeons und NavMeshes ('Gebäude') besitzen funktion...

            elif w_name == 'Spielerheime':
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, s_cid, w_cid, 3, _tr_fmt(808, s_name=ctx.get_cat_display_name(s_cid)))  # Bewohnbare Domizile, Ladezonen und Domizil-Strukturen ('Spielerheime') b...

            elif w_name == 'POIs':
                winner_cid = w_cid
                ctx.log_result(cursor, mid, cid, s_cid, w_cid, 3, _tr_fmt(809, s_name=ctx.get_cat_display_name(s_cid)))  # Prozedurale Planeten-Generierungsblöcke und POI-Nodes ('POIs') besitzen...

            # --- BLOCK B & C: AUSSENPOSTEN VS. SYSTEME ---
            elif w_name == 'Außenposten':
                # Block B: Außenposten vs. Hilfssysteme (Tweaks, Sortierung, Interface)
                if s_name in ('Tweaks', 'Sortierung', 'Interface'):
                    winner_cid = w_cid
                    ctx.log_result(cursor, mid, cid, s_cid, w_cid, 3, _tr_fmt(810, s_name=ctx.get_cat_display_name(s_cid)))  # Modulare Außenposten-Bausysteme (LLO Pos 09) bilden handfeste Inhaltskom...

                # Block C: Außenposten vs. Gameplay
                elif s_name == 'Gameplay':
                    perk = urow.get('PERK') or 0
                    spel = urow.get('SPEL') or 0
                    mgef = urow.get('MGEF') or 0
                    avif = urow.get('AVIF') or 0
                    ench = urow.get('ENCH') or 0
                    alch = urow.get('ALCH') or 0
                    glob = urow.get('GLOB') or 0
                    core_gp = perk + spel + mgef + avif + ench

                    cobj_heavy = urow.get('COBJ_BNAM_Outpost_Heavy') or 0
                    cobj_soft = urow.get('COBJ_BNAM_Outpost_Soft') or 0
                    cobj_op = cobj_heavy + cobj_soft

                    # Stufe 1: Bauliche Schnittstellen-Erkennung (Typ 3 für Gameplay)
                    if (core_gp >= 2 or (core_gp > 0 and glob >= 5)) and cobj_op <= 5:
                        winner_cid = s_cid
                        ctx.log_result(cursor, mid, cid, w_cid, s_cid, 3, _tr_fmt(811, core_gp=core_gp, glob=glob, cobj_op=cobj_op))  # Aktive Gameplay-Spiellogik (Kern-Score: {core_gp}, Globals: {glob}) domi...

                    # Stufe 2: Dominantes Werkstatt-Bausystem (Typ 3 für Außenposten)
                    elif (cobj_op > 15 or cobj_heavy >= 5) and core_gp <= 2:
                        winner_cid = w_cid
                        ctx.log_result(cursor, mid, cid, s_cid, w_cid, 3, _tr_fmt(812, cobj_op=cobj_op, cobj_heavy=cobj_heavy, core_gp=core_gp))  # Modulare Außenposten-Bausysteme (Rezepte: {cobj_op}, Heavy: {cobj_heavy}...

                    # Stufe 3: Gewichteter Massevergleich für Hybriden (Typ 4)
                    else:
                        score_gp = (core_gp * 3.0) + float(alch)
                        score_op = float(val_w)
                        if score_gp >= score_op:
                            winner_cid = s_cid
                            ctx.log_result(cursor, mid, cid, w_cid, s_cid, 4, _tr_fmt(813, score_gp=score_gp, core_gp=core_gp, alch=alch, score_op=score_op))  # Massevergleich Gameplay vs. Außenposten: Gewichtete Systemlogik ('Gamepl...
                        else:
                            winner_cid = w_cid
                            ctx.log_result(cursor, mid, cid, s_cid, w_cid, 4, _tr_fmt(814, score_op=score_op, score_gp=score_gp, core_gp=core_gp, alch=alch))  # Massevergleich Außenposten vs. Gameplay: Außenposten-Strukturen ('Außenp...

            if winner_cid is not None:
                ctx.promote_winner(cursor, mid, cid, winner_cid, non_duel_ids)

    ctx.lift_uncollided(cursor, cat_ids)


def _step_inheritance(cursor, cat_map, cat_ids, ctx):
    """
    Schritt 30: Kategorie-Vererbung (Inheritance).
    Für alle bisher noch unbestimmten Mods (Category_LOH_Classifier IS NULL):
    Wenn die Mod mindestens eine Mod-Voraussetzung in Mods_Requirements besitzt,
    erbt sie die Kategorie der Voraussetzung mit der höchsten Ladeordnungsposition.
    In der Matrixtabelle erhält die Mod in dieser Kategorie den aktuellen Schrittwert (30).
    """
    cursor.execute(f"""
        SELECT 
            m.ID AS Mod_ID,
            mc.Component_ID,
            m.Name_Online,
            m.Name_ContentCatalog
        FROM Mods m
        JOIN Mods_Components mc ON m.ID = mc.Mod_ID
        JOIN Components c ON mc.Component_ID = c.ID
        WHERE m.State = 1 AND c.Is_Masterfile > 0
          AND {ctx.unresolved_where}
    """)
    unresolved = [dict(r) for r in cursor.fetchall()]
    if not unresolved:
        return

    for mod in unresolved:
        mid = mod['Mod_ID']
        cid = mod['Component_ID']

        # Suche alle Mod-Voraussetzungen, die bereits eine Klassifizierung besitzen
        cursor.execute("""
            SELECT 
                mr.ID_Mod_Requirement,
                m_req.Name_ContentCatalog,
                m_req.Name_Online,
                m_req.Category_LOH_Classifier,
                c_req.Position,
                t_req.Content AS Category_Name
            FROM Mods_Requirements mr
            JOIN Mods m_req ON mr.ID_Mod_Requirement = m_req.ID
            JOIN Categories_LOH c_req ON m_req.Category_LOH_Classifier = c_req.ID
            LEFT JOIN LOH_Languages_Translations t_req ON c_req.ID_Node = t_req.ID_Node AND t_req.ID_Language = 1
            WHERE mr.ID_Mod = ?
              AND m_req.Category_LOH_Classifier IS NOT NULL
            ORDER BY c_req.Position DESC, c_req.ID DESC
            LIMIT 1
        """, (mid,))
        req_row = cursor.fetchone()

        if req_row:
            winner_cid = req_row[3]
            req_pos = req_row[4]
            req_cat_name = req_row[5]
            req_mod_name = req_row[1] or req_row[2] or f"Mod {req_row[0]}"

            # Trage den aktuellen Schrittwert (30) in die Matrixtabelle ein und nulle alle anderen
            for c in cat_ids:
                val = ctx.curr_level if c == winner_cid else 0
                cursor.execute(f"""
                    UPDATE {ctx.matrix_table}
                    SET "{c}" = ?
                    WHERE Mod_ID = ? AND Component_ID = ?
                """, (val, mid, cid))

            # Lösche den fälschlichen Ausschluss der Gewinner-Kategorie aus Schritt 1 (nur im Hauptlauf)
            if not ctx.is_sub_run:
                cursor.execute("""
                    DELETE FROM LoadOrder_Classifier_Results
                    WHERE Mod_ID = ? AND Component_ID = ? AND CategoryLOH_ID_Looser = ?
                """, (mid, cid, winner_cid))


# Zentrale, lückenlose Pipeline-Definition mit dynamischer Stufenverwaltung
PIPELINE_STEPS = [
    (1, 551, _step_exclusions),  # Ausschlussregeln (Rohdaten)
    (2, 552, _step_dummy_exclusions),  # Ausschlussregeln (Dummies & Hilfsobjekte)
    (3, 553, _step_bgs),  # Priorität BGS
    (4, 554, _step_bugfix),  # Priorität Bugfix
    (5, 555, _step_overhaul),  # Priorität Overhaul
    (6, 556, _step_quest),  # Priorität Quest
    (7, 557, _step_world_cascade),  # Gewinner Gruppe Welt-Mods
    (8, 558, _step_objects),  # Gewinner Gruppe Objekt-Mods
    (9, 559, _step_sensory),  # Gewinner Gruppe Sensorik
    (10, 560, _step_actors),  # Gewinner Gruppe Akteure
    (11, 561, _step_systems),  # Gewinner Gruppe Systeme
    (12, 562, _step_transport),  # Gewinner Gruppe Transport
    (13, 563, _step_remover),  # Echte Remover-Mods
    (14, 564, _step_sensory_override),  # Vorrang Inhalt vor Sensorik
    (15, 565, _step_transport_vs_objects),  # Gruppenduell Transport vs. Objekte
    (16, 566, _step_transport_vs_character),  # Gruppenduell Transport vs. Charakter
    (17, 567, _step_transport_vs_systems),  # Gruppenduell Transport vs. Systeme
    (18, 568, _step_transport_vs_actors),  # Gruppenduell Transport vs. Akteure
    (19, 569, _step_transport_vs_world),  # Gruppenduell Transport vs. Welt
    (20, 570, _step_objects_vs_character),  # Gruppenduell Objekte vs. Charakter
    (21, 571, _step_objects_vs_systems),  # Gruppenduell Objekte vs. Systeme
    (22, 572, _step_objects_vs_actors),  # Gruppenduell Objekte vs. Akteure
    (23, 573, _step_objects_vs_world),  # Gruppenduell Objekte vs. Welt
    (24, 574, _step_character_vs_systems),  # Gruppenduell Charakter vs. Systeme
    (25, 575, _step_character_vs_actors),  # Gruppenduell Charakter vs. Akteure
    (26, 576, _step_character_vs_world),  # Gruppenduell Charakter vs. Welt
    (27, 577, _step_actors_vs_systems),  # Gruppenduell Akteure vs. Systeme
    (28, 578, _step_actors_vs_world),  # Gruppenduell Akteure vs. Welt
    (29, 579, _step_systems_vs_world),  # Gruppenduell Systeme vs. Welt
    (30, 580, _step_inheritance),  # Kategorie-Vererbung (Inheritance)
]


def run_classifier(log_signal=None):
    """
    Führt die vollständige modulare Klassifizierungs-Pipeline aus.
    """
    file_logger = get_category_classifier_logger()
    write_log_header(CATEGORY_CLASSIFIER_LOG_FILE, "Starfield_LOH_Category_Classifier")

    main_log = logging.getLogger("Starfield_LOH")

    def log_msg(msg):
        file_logger.info(msg)
        if log_signal and hasattr(log_signal, "emit"):
            log_signal.emit(msg)
        elif callable(log_signal):
            log_signal(msg)
        else:
            print(msg)

    with ScopedTranslations(["Category_LOH_Classifier", "tbl_Categories_LOH"]) as tr_c:
        _scoped_tr_local.tr = tr_c
        conn = None
        start_dt = datetime.now()
        record_script_start("Category_LOH_Classifier.py", start_dt)
        try:
            main_log.info(tr_c.tr_fmt(581, log_file=CATEGORY_CLASSIFIER_LOG_FILE))  # Prozess 'Category LOH Classifier' gestartet
            log_msg(tr_c.tr(584))  # --- Category LOH Classifier Durchlauf gestartet ---
            conn = get_db_connection()
            conn.row_factory = sqlite3.Row
            enable_db_performance_mode(conn)
            set_foreign_keys(conn, False)
            cursor = conn.cursor()

            # 1. Dynamisches Laden der Categories_LOH IDs und Namen sortiert nach Position
            log_msg(tr_c.tr(585))  # Lade Kategorien aus Categories_LOH sortiert nach Position...
            cursor.execute("""
                SELECT c.ID, t.Content AS Name, c.ID_Node
                FROM Categories_LOH c
                JOIN LOH_Languages_Translations t ON c.ID_Node = t.ID_Node AND t.ID_Language = 1
                ORDER BY c.Position
            """)
            cat_rows = cursor.fetchall()
            cat_ids = [row[0] for row in cat_rows]
            cat_map = {row[1]: row[0] for row in cat_rows}
            cat_names = {row[0]: tr_c.tr(row[2]) for row in cat_rows}

            # 1b. Berechnungen in die statische Tabelle Components_References_Base einfrieren
            log_msg(tr_c.tr(586))  # Berechne Basis-Referenzen und friere diese in 'Components_References_Base' ein...
            cursor.execute("DELETE FROM Components_References_Base;")
            cursor.execute("INSERT INTO Components_References_Base SELECT * FROM View_Components_References_Base;")

            # 1c. Ergebnistabelle LoadOrder_Classifier_Results leeren
            log_msg(tr_c.tr(587))  # Leere Tabelle 'LoadOrder_Classifier_Results'...
            cursor.execute("DELETE FROM LoadOrder_Classifier_Results;")

            # 2. Löschen und Neu-Erstellen der Tabelle LoadOrder_Classifier_Matrix
            log_msg(tr_c.tr(588))  # Erstelle Tabelle LoadOrder_Classifier_Matrix neu...
            cursor.execute("DROP TABLE IF EXISTS LoadOrder_Classifier_Matrix")

            columns_sql = ", ".join([f'"{cat_id}" INTEGER DEFAULT 1' for cat_id in cat_ids])
            create_table_sql = f"""
                CREATE TABLE LoadOrder_Classifier_Matrix (
                    Mod_ID INTEGER,
                    Component_ID INTEGER,
                    {columns_sql},
                    PRIMARY KEY (Mod_ID, Component_ID),
                    FOREIGN KEY(Mod_ID) REFERENCES Mods(ID) ON DELETE CASCADE,
                    FOREIGN KEY(Component_ID) REFERENCES Components(ID) ON DELETE CASCADE
                )
            """
            cursor.execute(create_table_sql)

            # Zurücksetzen aller Klassifizierungen vor dem Durchlauf
            log_msg(tr_c.tr(589))  # Setze alte Klassifizierungen in der Datenbank (Mods) zurück...
            cursor.execute("UPDATE Mods SET Category_LOH_Classifier = NULL, Category_LOH_Classifier_Sub = NULL")
        
            # Initialer Zähler
            cursor.execute("SELECT COUNT(*) FROM Mods WHERE State = 1")
            total_installed_mods = cursor.fetchone()[0]
            unresolved_count = total_installed_mods
            success_count = 0
        
            # 3. Pipeline sequentiell über dynamische Stufen durchlaufen (Pass 1 - Gold-Turnier)
            prev_level = 1
            for step_id, step_node_id, step_func in PIPELINE_STEPS:
                if unresolved_count == 0:
                    break
                step_name = tr_c.tr(step_node_id)
                ctx = StepContext(
                    step_id=step_id,
                    step_name=step_name,
                    prev_level=prev_level,
                    curr_level=step_id,
                    log_msg_fn=log_msg,
                    cat_map=cat_map,
                    cat_ids=cat_ids,
                    cat_names=cat_names
                )
                log_msg(tr_c.tr_fmt(590, step_id=step_id, step_name=step_name, unresolved_count=unresolved_count))  # Schritt {step_id}: {step_name} ({unresolved_count})...
                step_func(cursor, cat_map, cat_ids, ctx)

                # NACH SCHRITT 2: Snapshot des unverfälschten Inhalts-Fingerabdrucks anlegen!
                if step_id == 2:
                    cursor.execute("DROP TABLE IF EXISTS LoadOrder_Classifier_Matrix_Snapshot;")
                    cursor.execute("CREATE TABLE LoadOrder_Classifier_Matrix_Snapshot AS SELECT * FROM LoadOrder_Classifier_Matrix;")
                    log_msg(tr_c.tr(591))  # [SNAPSHOT] Inhalts-Fingerabdruck nach Schritt 2 gesichert

                newly_assigned, unresolved_count = _evaluate_and_assign_classifications(
                    cursor, cat_ids, log_msg, step_name=tr_c.tr_fmt(605, step_id=step_id, step_name=step_name), cat_names=cat_names  # Schritt {step_id}: {step_name}
                )
                success_count += newly_assigned
                prev_level = step_id

            # ==============================================================================
            # 4. DURCHLAUF 2: SUBKLASSIFIZIERUNG (Category_LOH_Classifier_Sub)
            # ==============================================================================
            log_msg("\n================================================================================")
            log_msg(tr_c.tr(592))  # Starte 2. Durchlauf: Ermittlung der Subkategorie
            log_msg("================================================================================")

            cursor.execute("DROP TABLE IF EXISTS LoadOrder_Classifier_Matrix_Sub;")
            cursor.execute("CREATE TABLE LoadOrder_Classifier_Matrix_Sub AS SELECT * FROM LoadOrder_Classifier_Matrix_Snapshot;")

            # Gold-Gewinner in der Sub-Matrix für jede klassifizierte Mod auf 0 sperren
            cursor.execute("SELECT ID, Category_LOH_Classifier FROM Mods WHERE State = 1 AND Category_LOH_Classifier IS NOT NULL")
            classified_mods = cursor.fetchall()
            for m_row in classified_mods:
                mid = m_row[0]
                gold_id = m_row[1]
                cursor.execute(f'UPDATE LoadOrder_Classifier_Matrix_Sub SET "{gold_id}" = 0 WHERE Mod_ID = ?', (mid,))

            # Prüfung der verbleibenden aktiven Kategorien (> 0)
            col_select = ", ".join([f'"{cat_id}"' for cat_id in cat_ids])
            cursor.execute(f"SELECT Mod_ID, Component_ID, {col_select} FROM LoadOrder_Classifier_Matrix_Sub")
            sub_rows = [dict(r) for r in cursor.fetchall()]

            candidates_for_sub_pipeline = set()
            sub_single_assigned = 0
            mono_count = 0

            for srow in sub_rows:
                mid = srow['Mod_ID']
                cid = srow['Component_ID']
                pos_cats = [c for c in cat_ids if (srow.get(str(c)) or 0) > 0]

                if len(pos_cats) == 0:
                    # Mono-Mod: keine sekundären Inhalte vorhanden
                    cursor.execute("UPDATE Mods SET Category_LOH_Classifier_Sub = NULL WHERE ID = ?", (mid,))
                    mono_count += 1
                elif len(pos_cats) == 1:
                    # Genau eine zweite Kategorie verbleibt -> kampflose Zuweisung
                    silver_cat = pos_cats[0]
                    cursor.execute("UPDATE Mods SET Category_LOH_Classifier_Sub = ? WHERE ID = ?", (silver_cat, mid))
                    sub_single_assigned += 1
                else:
                    candidates_for_sub_pipeline.add(mid)

            log_msg(tr_c.tr(593))  # Ausgangslage für Subkategorisierung:
            log_msg(tr_c.tr_fmt(594, count=mono_count))  # Mono-Mods (keine sekundären Inhalte, Sub = NULL)
            log_msg(tr_c.tr_fmt(595, count=sub_single_assigned))  # Mods mit eindeutiger Subkategorie kampflos zugewiesen
            log_msg(tr_c.tr_fmt(596, count=len(candidates_for_sub_pipeline)))  # Hybrid-Mods starten in das Silber-Turnier

            # Falls Hybrid-Kandidaten vorliegen: Pipeline ab Schritt 3 isoliert durchlaufen
            if candidates_for_sub_pipeline:
                prev_sub_level = 2
                for step_id, step_node_id, step_func in PIPELINE_STEPS[2:]:
                    id_list_str = ", ".join(str(i) for i in candidates_for_sub_pipeline)
                    cursor.execute(f"""
                        SELECT COUNT(DISTINCT ID) FROM Mods 
                        WHERE State = 1 AND Category_LOH_Classifier IS NOT NULL 
                          AND Category_LOH_Classifier_Sub IS NULL 
                          AND ID IN ({id_list_str})
                    """)
                    rem_candidates = cursor.fetchone()[0] or 0
                    if rem_candidates == 0:
                        break

                    step_name = tr_c.tr(step_node_id)
                    ctx_sub = StepContext(
                        step_id=step_id,
                        step_name=step_name,
                        prev_level=prev_sub_level,
                        curr_level=step_id,
                        log_msg_fn=log_msg,
                        cat_map=cat_map,
                        cat_ids=cat_ids,
                        is_sub_run=True,
                        matrix_table="LoadOrder_Classifier_Matrix_Sub",
                        cat_names=cat_names
                    )
                    step_func(cursor, cat_map, cat_ids, ctx_sub)
                    _evaluate_and_assign_classifications(
                        cursor, cat_ids, log_msg,
                        step_name=tr_c.tr_fmt(606, step_id=step_id, step_name=step_name),  # Sub-Schritt {step_id}: {step_name}
                        target_column="Category_LOH_Classifier_Sub",
                        matrix_table="LoadOrder_Classifier_Matrix_Sub",
                        is_sub_run=True,
                        cat_names=cat_names
                    )
                    prev_sub_level = step_id

                # Option A: Kein Notpflaster / Fallback. Unentschiedene Hybride verbleiben mit Subkategorie NULL.
                cursor.execute("""
                    SELECT m.ID, m.Name_Online, m.Name_ContentCatalog
                    FROM Mods m
                    WHERE m.State = 1 AND m.Category_LOH_Classifier IS NOT NULL AND m.Category_LOH_Classifier_Sub IS NULL
                """)
                unresolved_remaining = cursor.fetchall()
                if unresolved_remaining:
                    log_msg(tr_c.tr_fmt(597, count=len(unresolved_remaining)))  # Mods ohne sekundäre Merkmale oder unentschieden (Sub = NULL)

            # Temporäre Tabellen und Snapshot bereinigen
            cursor.execute("DROP TABLE IF EXISTS LoadOrder_Classifier_Matrix_Snapshot;")
            cursor.execute("DROP TABLE IF EXISTS LoadOrder_Classifier_Matrix_Sub;")
            cursor.execute("DROP TABLE IF EXISTS Components_References_Matrix;")
        
            # Transaktionale Fremdschlüssel-Reaktivierung & Validierung
            set_foreign_keys(conn, True)
            fk_violations = cursor.execute("PRAGMA foreign_key_check;").fetchall()
            if fk_violations:
                raise RuntimeError(tr_c.tr_fmt(614, violations=fk_violations))  # Fremdschlüssel-Integritätsverletzung erkannt
        
            conn.commit()
            log_msg(tr_c.tr(598))  # Durchlauf abgeschlossen:
            log_msg(tr_c.tr_fmt(599, count=success_count))  # {count} Mods erfolgreich klassifiziert
            log_msg(tr_c.tr_fmt(600, count=unresolved_count))  # {count} Mods unbestimmt
            log_msg(tr_c.tr(601))  # --- Category LOH Classifier Durchlauf erfolgreich beendet ---
            record_script_end("Category_LOH_Classifier.py", datetime.now())
            main_log.info(tr_c.tr_fmt(582, success_count=success_count, unresolved_count=unresolved_count))  # Prozess erfolgreich abgeschlossen
            return True
        
        except Exception as e:
            if conn:
                try:
                    set_foreign_keys(conn, True)
                except Exception:
                    pass
                conn.rollback()
            import traceback
            log_msg(tr_c.tr_fmt(602, err=str(e)))  # KRITISCHER FEHLER beim Klassifizierungsdurchlauf
            log_msg(traceback.format_exc())
            main_log.error(tr_c.tr_fmt(583, err=str(e)))  # Prozess 'Category LOH Classifier' mit Fehlern beendet
            return False
        finally:
            _scoped_tr_local.tr = None
            if conn:
                try:
                    restore_db_default_mode(conn)
                except Exception:
                    pass
                conn.close()

if __name__ == "__main__":
    import sys
    project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
    if project_root not in sys.path:
        sys.path.insert(0, project_root)
    run_classifier()
