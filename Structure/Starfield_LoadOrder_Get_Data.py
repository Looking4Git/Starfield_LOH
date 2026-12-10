"""
Starfield LOH – Starfield_LoadOrder_Get_Data
Auslesen und Synchronisieren der aktuellen aktiven Ladereihenfolge aus Plugins.txt in die Profildatenbank.

Dokumentation: Documentation/Starfield_LoadOrder_Modules_Documentation.md
"""

import os
import sys
import shutil
import sqlite3
import logging
import threading

if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from Structure.Paths import LOADORDER_GET_DATA_LOG_FILE, STARFIELD_PLUGINS_PATH, BACKUPS_LOADORDER_GET_DATA_DIR
from Structure.LOH_Logging import write_log_header, LOH_LOG_FORMAT, LOH_LOG_DATEFMT
from Structure.Database import get_db_connection
from Structure.Language_Manager import ScopedTranslations
from Structure.Starfield_LoadOrder_Import import import_plugins_to_profile, validate_plugins_for_import

_scoped_tr_local = threading.local()


def _tr(node_id: int) -> str:
    tr = getattr(_scoped_tr_local, "tr", None)
    return tr.tr(node_id) if tr is not None else f"*NA*({node_id})"


def _tr_fmt(node_id: int, **kwargs) -> str:
    tr = getattr(_scoped_tr_local, "tr", None)
    return tr.tr_fmt(node_id, **kwargs) if tr is not None else f"*NA*({node_id})"

def get_load_order_get_data_logger():
    os.makedirs(os.path.dirname(LOADORDER_GET_DATA_LOG_FILE), exist_ok=True)
    if not os.path.exists(LOADORDER_GET_DATA_LOG_FILE):
        open(LOADORDER_GET_DATA_LOG_FILE, 'w', encoding='utf-8').close()
        
    logger = logging.getLogger("Starfield_LoadOrder_Get_Data")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        fh = logging.FileHandler(LOADORDER_GET_DATA_LOG_FILE, encoding='utf-8')
        formatter = logging.Formatter(LOH_LOG_FORMAT, datefmt=LOH_LOG_DATEFMT)
        fh.setFormatter(formatter)
        logger.addHandler(fh)
    return logger

def write_to_log(message):
    logger = get_load_order_get_data_logger()
    logger.info(message)

def run_load_order_get_data(log_signal=None):
    """
    Synchronisiert alle bestehenden Profile in der Datenbank mit den aktuell installierten Mod-Komponenten:
    1. Erstellt einen Snapshot der aktuellen Plugins.txt im Workspace-Sicherungsordner.
    2. Entfernt inaktive/gelöschte Komponenten aus der LoadOrder aller Profile.
    3. Sequenziert Positionen neu, falls Lücken entstanden sind.
    4. Hängt neu installierte aktive Komponenten am Ende an.
    5. Legt nur im Notfall (0 Profile vorhanden) das Standard-Profil initial an.
    """
    write_log_header(LOADORDER_GET_DATA_LOG_FILE, "Starfield_LoadOrder_Get_Data")
    def log_msg(msg):
        if log_signal:
            if hasattr(log_signal, "emit"):
                log_signal.emit(msg)
            elif callable(log_signal):
                log_signal(msg)
        else:
            print(msg)
        write_to_log(msg)

    main_log = logging.getLogger("Starfield_LOH")
    with ScopedTranslations("Starfield_LoadOrder_Get_Data") as tr_lo:
        _scoped_tr_local.tr = tr_lo
        conn = None
        try:
            main_log.info(_tr_fmt(1175, log_file=LOADORDER_GET_DATA_LOG_FILE))  # Prozess 'Starfield LoadOrder Get Data' gestartet. Detailliertes Protokoll: {log_file}
            log_msg(_tr(1176))  # --- Starfield LoadOrder Get Data & Re-Sequence gestartet ---

            # 1. Snapshot der aktuellen Plugins.txt in LOH_Workspace sichern
            if os.path.exists(STARFIELD_PLUGINS_PATH):
                try:
                    os.makedirs(BACKUPS_LOADORDER_GET_DATA_DIR, exist_ok=True)
                    backup_target = os.path.join(BACKUPS_LOADORDER_GET_DATA_DIR, "Plugins.txt")
                    shutil.copy2(STARFIELD_PLUGINS_PATH, backup_target)
                    log_msg(_tr_fmt(1177, target=backup_target))  # Snapshot von Plugins.txt gesichert: {target}
                except Exception as e:
                    log_msg(_tr_fmt(1178, err=e))  # Warnung beim Erstellen des Snapshots von Plugins.txt: {err}

            # 2. Alle in der Plugins.txt mit '*' aktivierten Plugins einlesen
            active_in_plugins = set()
            if os.path.exists(STARFIELD_PLUGINS_PATH):
                try:
                    with open(STARFIELD_PLUGINS_PATH, 'r', encoding='utf-8-sig') as f:
                        for line in f:
                            line = line.strip()
                            if line.startswith('*'):
                                active_in_plugins.add(line.lstrip('*').strip().lower())
                except Exception as e:
                    log_msg(_tr_fmt(1179, err=e))  # Warnung beim Lesen von Plugins.txt für Aktivierungsstatus: {err}

            conn = get_db_connection()
            cursor = conn.cursor()

            # 1. Alle Profile abfragen
            cursor.execute("SELECT ID, Name FROM Profiles")
            profiles = cursor.fetchall()
            if not profiles:
                log_msg(_tr(1180))  # Keine Profile in der Datenbank gefunden. Erstelle Standard-Profil...
                cursor.execute("INSERT INTO Profiles (Name, Description) VALUES (?, ?)",
                               (_tr(1181), _tr(1182)))  # Standard / Automatisch erstelltes Standard-Profil
                p_id = cursor.lastrowid
                conn.commit()

                # Importieren der Plugins.txt in das neue Standard-Profil mit der gleichen Funktion wie beim "Einlesen"
                success, result = validate_plugins_for_import()
                if success and result is not None:
                    import_plugins_to_profile(p_id, result)
                    log_msg(_tr(1183))  #   -> Standard-Profil erfolgreich angelegt und initial befüllt.
                else:
                    log_msg(_tr(1184))  #   WARNUNG: Konnte Plugins.txt für das Standard-Profil nicht validieren/importieren.

                cursor.execute("SELECT ID, Name FROM Profiles")
                profiles = cursor.fetchall()

            # 2. Alle aktuell aktiven Komponenten abfragen (die zu installierten Mods gehören: State = 1)
            # (Is_Blueprint = 0 und .esm/.esp Endung)
            cursor.execute("""
                SELECT DISTINCT c.ID, c.File
                FROM Components c
                JOIN Mods_Components mc ON c.ID = mc.Component_ID
                JOIN Mods m ON mc.Mod_ID = m.ID
                WHERE m.State = 1 AND (LOWER(c.File) LIKE '%.esm' OR LOWER(c.File) LIKE '%.esp') AND c.Is_Blueprint = 0 AND c.Is_Masterfile > 0
            """)
            active_components = {row["ID"]: row["File"] for row in cursor.fetchall()}
            log_msg(_tr_fmt(1185, count=len(active_components)))  # -> Gefundene aktive Mod-Komponenten in der DB: {count}

            for profile in profiles:
                p_id = profile["ID"]
                p_name = profile["Name"]
                log_msg("\n" + _tr_fmt(1186, name=p_name, p_id=p_id))  # Überprüfe Profil '{name}' (ID {p_id})...

                # A) Entfernen von inaktiven/gelöschten Komponenten aus der LoadOrder dieses Profils
                cursor.execute("SELECT ID_Component, Position FROM LoadOrder WHERE ID_Profile = ?", (p_id,))
                current_lo = cursor.fetchall()

                removed_count = 0
                for lo_entry in current_lo:
                    comp_id = lo_entry["ID_Component"]
                    if comp_id not in active_components:
                        cursor.execute("DELETE FROM LoadOrder WHERE ID_Profile = ? AND ID_Component = ?", (p_id, comp_id))
                        removed_count += 1

                if removed_count > 0:
                    log_msg(_tr_fmt(1187, count=removed_count))  #   - {count} ungültige/inaktive Komponenten aus der LoadOrder entfernt.

                # B) Positionen neu sequenzieren, falls Lücken entstanden sind oder Einträge gelöscht wurden
                cursor.execute("SELECT ID_Component, Position FROM LoadOrder WHERE ID_Profile = ? ORDER BY Position", (p_id,))
                ordered_lo = cursor.fetchall()

                changed_positions = 0
                for index, lo_entry in enumerate(ordered_lo):
                    expected_pos = index + 1
                    if lo_entry["Position"] != expected_pos:
                        cursor.execute("UPDATE LoadOrder SET Position = ? WHERE ID_Profile = ? AND ID_Component = ?",
                                       (expected_pos, p_id, lo_entry["ID_Component"]))
                        changed_positions += 1

                if changed_positions > 0:
                    log_msg(_tr_fmt(1188, count=changed_positions))  #   - {count} Positionen im Profil neu durchnummeriert.

                # C) Neue aktive Komponenten, die noch nicht in der LoadOrder des Profils enthalten sind, am Ende anhängen
                cursor.execute("SELECT ID_Component FROM LoadOrder WHERE ID_Profile = ?", (p_id,))
                existing_lo_comp_ids = {row["ID_Component"] for row in cursor.fetchall()}

                cursor.execute("SELECT MAX(Position) FROM LoadOrder WHERE ID_Profile = ?", (p_id,))
                max_pos_row = cursor.fetchone()
                max_pos = max_pos_row[0] if max_pos_row and max_pos_row[0] is not None else 0

                added_count = 0
                for comp_id, comp_file in active_components.items():
                    if comp_id not in existing_lo_comp_ids:
                        max_pos += 1
                        # Nur aktiv setzen, wenn es in der Plugins.txt mit '*' markiert ist
                        is_act = 1 if comp_file.lower() in active_in_plugins else 0
                        cursor.execute("""
                            INSERT INTO LoadOrder (ID_Profile, Position, ID_Component, Is_Active)
                            VALUES (?, ?, ?, ?)
                        """, (p_id, max_pos, comp_id, is_act))
                        added_count += 1
                        log_msg(_tr_fmt(1189, comp_file=comp_file, pos=max_pos, is_act=is_act))  #   + Neue Komponente '{comp_file}' auf Position {pos} angehängt (Aktiv: {is_act}).

                if added_count > 0:
                    log_msg(_tr_fmt(1190, count=added_count))  #   - {count} neue Komponenten erfolgreich angehängt.

            conn.commit()
            log_msg("\n" + _tr(1191) + "\n")  # --- Starfield LoadOrder Get Data & Re-Sequence erfolgreich beendet ---
            main_log.info(_tr(1192))  # Prozess 'Starfield LoadOrder Get Data' erfolgreich abgeschlossen.
            return True

        except Exception as e:
            if conn:
                conn.rollback()
            import traceback
            log_msg(_tr_fmt(1193, err=str(e)))  # KRITISCHER FEHLER beim Load Order Get Data: {err}
            log_msg(traceback.format_exc())
            main_log.error(_tr_fmt(1194, err=str(e)))  # Prozess 'Starfield LoadOrder Get Data' mit Fehlern beendet: {err}
            return False
        finally:
            if conn:
                conn.close()
            _scoped_tr_local.tr = None

# Alias für Rückwärtskompatibilität
run_load_order_check = run_load_order_get_data

if __name__ == "__main__":
    run_load_order_get_data()
