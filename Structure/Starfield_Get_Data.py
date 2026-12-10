"""
Starfield LOH – Starfield_Get_Data
Erfassung, Parsing und Synchronisation lokaler Mod-Installationen und ContentCatalog-Daten in die Datenbank.

Dokumentation: Documentation/Starfield_Get_Data_Documentation.md
"""

import os
import shutil
import datetime
import json
import html
import logging
import struct
import sys
import time
import threading
from contextlib import contextmanager

from Structure.Paths import (
    STARFIELD_PLUGINS_PATH, STARFIELD_CONTENT_CATALOG_PATH, APP_ROOT,
    BACKUPS_DIR, BACKUPS_GET_DATA_DIR, LOGS_DIR, STARFIELD_GAME_DATA_PATH, GET_DATA_LOG_FILE, CHECK_LOG_FILE
)
from Structure.LOH_Logging import write_log_header, LOH_LOG_FORMAT, LOH_LOG_DATEFMT
from Structure.Language_Manager import ScopedTranslations
from Structure.Database import (
    check_component_exists,
    get_mod_by_id,
    get_components_by_mod_id,
    get_db_connection,
    set_foreign_keys,
    enable_db_performance_mode,
    restore_db_default_mode,
    record_script_start,
    record_script_end
)

from Structure.File_ESM_Parser import (
    parse_tes4_header,
    get_num_masters,
    get_masters_list,
    get_tes4_header_info,
    scan_esm_for_handles,
    parse_esm_file,
    MOD_POINTER_COLS
)
from Structure.Parser_Reporter import ParserProgressReporter

_scoped_tr_local = threading.local()


def _tr(node_id: int) -> str:
    """Thread-lokaler Übersetzungshelfer für Starfield_Get_Data."""
    tr_obj = getattr(_scoped_tr_local, "tr", None)
    if tr_obj is None:
        return f"*NA*({node_id})"
    return tr_obj.tr(node_id)


def _tr_fmt(node_id: int, **kwargs) -> str:
    """Thread-lokaler Formatierungshelfer für Starfield_Get_Data."""
    tr_obj = getattr(_scoped_tr_local, "tr", None)
    if tr_obj is None:
        return f"*NA*({node_id})"
    return tr_obj.tr_fmt(node_id, **kwargs)


@contextmanager
def _ensure_scoped_tr():
    """Stellt bei Standalone-Aufrufen ohne run_local_check einmalig einen ScopedTranslations-Kontext bereit."""
    if getattr(_scoped_tr_local, "tr", None) is not None:
        yield _scoped_tr_local.tr
        return
    with ScopedTranslations(["Starfield_Get_Data", "tbl_Components_System_Names"]) as tr_gd:
        _scoped_tr_local.tr = tr_gd
        try:
            yield tr_gd
        finally:
            _scoped_tr_local.tr = None


def calculate_shifters(counts):
    """Berechnet die Quest-Shifter-Koeffizienten (0.0 bis 1.0) basierend auf den ESM-Referenzen."""
    qust = counts.get('QUST', 0)
    
    if qust > 0:
        # 1. Shifter_Quest_Starter (System-/Gameplay-Trigger)
        cobj = counts.get('COBJ', 0)
        npc = counts.get('NPC_', 0)
        dial = counts.get('DIAL', 0)
        info = counts.get('INFO', 0)
        refr = counts.get('REFR', 0)
        cell_override = counts.get('CELL_Override', 0)
        if cobj == 0 and npc == 0 and refr == 0 and dial == 0 and info == 0 and cell_override == 0:
            shifter_starter = 1.0
        else:
            shifter_starter = 0.0
            
        # 2. Shifter_Quest_Trader (Händler Injektor)
        weap = counts.get('WEAP', 0)
        armo = counts.get('ARMO', 0)
        ammo = counts.get('AMMO', 0)
        kywd_shop = counts.get('NPC__KYWD_Shop', 0)
        if cobj > 0 or weap > 0 or armo > 0 or ammo > 0 or kywd_shop > 0:
            shifter_trader = 1.0
        else:
            shifter_trader = 0.0
            
        # 3. Shifter_Quest_Chest (Kiste / Welt-Injektion)
        cell = counts.get('CELL', 0)
        wrld = counts.get('WRLD', 0)
        if refr > 0 and (cell > 0 or cell_override > 0 or wrld > 0):
            shifter_chest = 1.0
        else:
            shifter_chest = 0.0
            
        # 4. Shifter_Quest_Ship (Schiffskomponenten / Terminal)
        term = counts.get('TERM', 0)
        smod = counts.get('SMOD', 0)
        spac = counts.get('SPAC', 0)
        kywd_ship = counts.get('NPC__KYWD_Ship', 0)
        if term > 0 or smod > 0 or spac > 0 or kywd_ship > 0:
            shifter_ship = 1.0
        else:
            shifter_ship = 0.0
    else:
        shifter_starter = 0.0
        shifter_trader = 0.0
        shifter_chest = 0.0
        shifter_ship = 0.0

    counts['Shifter_Quest_Starter'] = shifter_starter
    counts['Shifter_Quest_Trader'] = shifter_trader
    counts['Shifter_Quest_Chest'] = shifter_chest
    counts['Shifter_Quest_Ship'] = shifter_ship


def _is_primary_system_author(author: str) -> bool:
    """Prüft, ob der TES4-Autor auf eine offizielle Bethesda-Systemdatei hinweist."""
    auth_lower = (author or "").strip().lower()
    return "bethesda" in auth_lower or auth_lower == "python"


def _header_consumes_full_slot(hdr: dict) -> bool:
    """
    Ermittelt anhand der realen binären TES4-Header-Flags, ob eine Datei einen
    eigenen Full-Master-Index-Slot belegt:
    - Full Master (`is_masterfile == 1`) -> True
    - Blueprint ohne Small- (`0x0100`) und ohne Medium-Flag (`0x0400`) -> True
    - Small Master (`0x0100`) und Medium Master (`0x0400`) -> False
    """
    flags = hdr.get("flags", 0)
    if (flags & 0x0100) != 0 or (flags & 0x0400) != 0:
        return False
    return hdr.get("is_masterfile") == 1 or hdr.get("is_blueprint") == 1


def _classify_data_esm_files(mod_components: set[str], existing_system_names: set[str] | None = None):
    """
    Zweistufige, regelbasierte Erkennung offizieller Systemkomponenten im Data-Ordner
    ohne hartcodierte Dateinamen-Listen.

    Rückgabe: (recognized_list, unrecognized_files)
      recognized_list: Liste von Dicts mit keys ('file', 'filepath', 'is_masterfile', 'is_blueprint')
      unrecognized_files: Liste nicht identifizierbarer .esm-Dateinamen außerhalb von Components
    """
    recognized = []
    known_system_names = set(existing_system_names or set())
    if not os.path.exists(STARFIELD_GAME_DATA_PATH):
        return recognized, []

    candidates = []
    for fn in sorted(os.listdir(STARFIELD_GAME_DATA_PATH)):
        if not fn.lower().endswith('.esm'):
            continue
        if fn.lower() in mod_components:
            continue
        filepath = os.path.join(STARFIELD_GAME_DATA_PATH, fn)
        hdr = get_tes4_header_info(filepath)
        candidates.append((fn, filepath, hdr))

    # Durchgang A: Primär-Systemdateien anhand Author ("bethesda" / "python")
    remaining = []
    for fn, filepath, hdr in candidates:
        if _is_primary_system_author(hdr["author"]):
            known_system_names.add(fn.lower())
            recognized.append({
                "file": fn,
                "filepath": filepath,
                "is_masterfile": hdr["is_masterfile"],
                "is_blueprint": hdr["is_blueprint"],
            })
        else:
            remaining.append((fn, filepath, hdr))

    # Durchgang B: Automatische Blueprint-Vererbung nach Engine-Konvention BlueprintShips-<ElternESM>
    unrecognized = []
    for fn, filepath, hdr in remaining:
        fn_lower = fn.lower()
        masters = hdr["masters"]
        is_blueprint = hdr["is_blueprint"] == 1 or (hdr["flags"] & 0x0800) != 0
        if is_blueprint and fn_lower.startswith("blueprintships-") and masters:
            parent_name = fn_lower[len("blueprintships-"):]
            if parent_name in known_system_names and all(m.lower() in known_system_names for m in masters):
                known_system_names.add(fn_lower)
                recognized.append({
                    "file": fn,
                    "filepath": filepath,
                    "is_masterfile": hdr["is_masterfile"],
                    "is_blueprint": hdr["is_blueprint"],
                })
                continue
        unrecognized.append(fn)

    return recognized, unrecognized


def get_num_full_masters(filepath, cursor):
    """Ermittelt die Anzahl belegter Full-Master-Slots in der Master-Liste einer ESM/ESP."""
    masters = get_masters_list(filepath)
    num_full = 0
    for m in masters:
        m_lower = m.lower()

        # 1. Primär reale binäre Header-Flags im Spieldatenpfad prüfen
        full_path = os.path.join(STARFIELD_GAME_DATA_PATH, m)
        if os.path.exists(full_path):
            hdr = get_tes4_header_info(full_path)
            if _header_consumes_full_slot(hdr):
                num_full += 1
            continue

        # 2. Einheitlicher DB-Fallback: Components_System
        cursor.execute(
            "SELECT Is_Masterfile, Is_Blueprint FROM Components_System WHERE LOWER(File) = ?",
            (m_lower,)
        )
        sys_row = cursor.fetchone()
        if sys_row:
            if sys_row[0] == 1 or (sys_row[1] == 1 and sys_row[0] == 0):
                num_full += 1
            continue

        # 3. Einheitlicher DB-Fallback: Components
        cursor.execute(
            "SELECT Is_Masterfile, Is_Blueprint FROM Components WHERE LOWER(File) = ?",
            (m_lower,)
        )
        row = cursor.fetchone()
        if row and (row[0] == 1 or (row[1] == 1 and row[0] == 0)):
            num_full += 1
    return num_full


def register_associated_ba2_files(mod_id, esm_filename, cursor, log_msg):
    """
    Sucht auf der Festplatte nach zugehörigen BA2-Dateien für eine Masterfile (.esm/.esp)
    und trägt diese als Komponenten ein und verknüpft sie mit der Mod in der Datenbank.
    Unterstützt auch nummerierte Archive (z.B. "Textures01.ba2" bis "Textures17.ba2")
    und synchronisiert die Groß-/Kleinschreibung.
    """
    if not esm_filename.lower().endswith(('.esm', '.esp')):
        return
    base_name = esm_filename[:-4]
    
    if not os.path.exists(STARFIELD_GAME_DATA_PATH):
        return
        
    import re
    # Muster für: base_name + " - (textures|main|voices|sounds)" + optionale Zahlen + ".ba2"
    pattern = re.compile(
        r"^" + re.escape(base_name.lower()) + r" - (textures|main|voices|sounds)\d*\.ba2$"
    )
    
    try:
        files = os.listdir(STARFIELD_GAME_DATA_PATH)
        for f_name in files:
            if pattern.match(f_name.lower()):
                cursor.execute("SELECT ID, File FROM Components WHERE LOWER(File) = ?", (f_name.lower(),))
                row = cursor.fetchone()
                if not row:
                    cursor.execute("INSERT INTO Components (File, Is_Masterfile, Is_Blueprint) VALUES (?, 0, 0)", (f_name,))
                    comp_id = cursor.lastrowid
                    log_msg(_tr_fmt(1097, f_name=f_name))  #     -> [AUTO DISCOVER BA2] {f_name} gefunden und als Komponente angelegt.
                else:
                    comp_id = row[0]
                    db_file = row[1]
                    if db_file != f_name:
                        cursor.execute("UPDATE Components SET File = ? WHERE ID = ?", (f_name, comp_id))
                        log_msg(_tr_fmt(1098, db_file=db_file, f_name=f_name))  #     -> [UPDATE CASING BA2] '{db_file}' auf '{f_name}' synchronisiert.
                    
                cursor.execute("SELECT 1 FROM Mods_Components WHERE Mod_ID = ? AND Component_ID = ?", (mod_id, comp_id))
                if not cursor.fetchone():
                    cursor.execute("INSERT INTO Mods_Components (Mod_ID, Component_ID) VALUES (?, ?)", (mod_id, comp_id))
                    log_msg(_tr_fmt(1099, f_name=f_name, mod_id=mod_id))  #     -> [LINK BA2] {f_name} mit Mod ID {mod_id} verknüpft.
    except Exception as e:
        log_msg(_tr_fmt(1100, esm_filename=esm_filename, err=str(e)))  #     -> [WARNUNG] Fehler bei der automatischen BA2-Suche für {esm_filename}: {err}


def scan_and_update_system_components(log_msg, log_signal=None, force_full_scan: bool = False, context: dict = None):
    """
    Scans the Starfield/Data directory for official Bethesda .esm files that are NOT mods
    (i.e. not registered in Plugins.txt / Components table), gets their modification date,
    reads their structural records (with caching), and updates Components_System.
    Crash-Resilient & Performant: Nutzt set_foreign_keys für Bulk-Inserts und Transaktions-Siegelung.
    """
    with _ensure_scoped_tr() as tr_gd:
        log_msg(_tr(1101))  # \n[System Check] Starte Single-Pass-Scan der offiziellen Spieldateien (Bethesda Masterfiles)...
        
        if not os.path.exists(STARFIELD_GAME_DATA_PATH):
            log_msg(_tr_fmt(1102, path=STARFIELD_GAME_DATA_PATH))  # WARNUNG: Starfield Data Pfad '{path}' existiert nicht. Überspringe System-Masterfiles Scan.
            return

        conn = None
        try:
            conn = get_db_connection()
            conn.execute("PRAGMA synchronous = NORMAL;")
            cursor = conn.cursor()
            
            # Hole alle Dateinamen aus Components (LOWER)
            cursor.execute("SELECT LOWER(File) FROM Components")
            mod_components = {row[0] for row in cursor.fetchall()}

            # Stammdaten-Mapping für sprechende Anzeigenamen bekannter Systemkomponenten laden
            cursor.execute("SELECT LOWER(File), ID_Node FROM Components_System_Names")
            sys_names_map = {row[0]: row[1] for row in cursor.fetchall()}

            def _format_sys_display(filename: str) -> str:
                node_id = sys_names_map.get(filename.lower())
                if node_id:
                    return f"{filename} ({_tr(node_id)})"
                return filename

            # Zweistufige, regelbasierte Erkennung ohne hartcodierte Dateinamen-Listen
            recognized_sys, unrecognized_esm = _classify_data_esm_files(mod_components)

            for sys_item in recognized_sys:
                esm = sys_item["file"]
                esm_lower = esm.lower()
                filepath = sys_item["filepath"]
                is_m = sys_item["is_masterfile"]
                is_bp = sys_item["is_blueprint"]

                # Hole Modifikationsdatum
                mtime = os.path.getmtime(filepath)
                mtime_str = datetime.datetime.fromtimestamp(mtime).isoformat()

                # Prüfe, ob wir diese System-Komponente schon in der DB haben
                cursor.execute(
                    "SELECT ID, File, Is_Masterfile, Is_Blueprint, Filedate_Last_Check FROM Components_System WHERE LOWER(File) = ?",
                    (esm_lower,)
                )
                row = cursor.fetchone()

                # Casing- und Flag-Synchronisation auf Festplatte gegen Datenbank prüfen
                if row:
                    actual_name = os.path.basename(filepath)
                    if actual_name != row['File']:
                        cursor.execute("UPDATE Components_System SET File = ? WHERE ID = ?", (actual_name, row['ID']))
                        conn.commit()
                        log_msg(_tr_fmt(1103, db_file=row['File'], actual_name=actual_name))  #     -> [UPDATE CASING SYSTEM] '{db_file}' auf Dateinamen '{actual_name}' synchronisiert.
                        esm = actual_name
                    if row['Is_Masterfile'] != is_m or row['Is_Blueprint'] != is_bp:
                        cursor.execute(
                            "UPDATE Components_System SET Is_Masterfile = ?, Is_Blueprint = ? WHERE ID = ?",
                            (is_m, is_bp, row['ID'])
                        )
                        conn.commit()

                display_name = _format_sys_display(esm)
                needs_scan = True
                if row and not force_full_scan:
                    if row['Filedate_Last_Check'] == mtime_str:
                        needs_scan = False
                        log_msg(_tr_fmt(1104, display_name=display_name))  #   -> [SYSTEM COMPONENT] '{display_name}' ist unverändert (Überspringe binären Scan).

                if needs_scan:
                    sys_comp_id = row['ID'] if row else "(neu)"
                    reporter = ParserProgressReporter(
                        comp_id=sys_comp_id,
                        file_name=display_name,
                        is_system=True,
                        log_signal=log_signal,
                        write_to_log_func=write_to_log,
                        tr_scope=tr_gd,
                    )
                    _, local_sigs, locations, cell_locations, _ = scan_esm_for_handles(
                        filepath, is_core=True, reporter=reporter
                    )
                    reporter.mark_saving_db()

                    if row:
                        sys_id = row['ID']
                        cursor.execute(
                            "UPDATE Components_System SET File = ?, Is_Masterfile = ?, Is_Blueprint = ? WHERE ID = ?",
                            (esm, is_m, is_bp, sys_id)
                        )
                    else:
                        cursor.execute(
                            "INSERT INTO Components_System (File, Is_Masterfile, Is_Blueprint) VALUES (?, ?, ?)",
                            (esm, is_m, is_bp)
                        )
                        sys_id = cursor.lastrowid
                    
                    # Teil 1: Vorab-Bereinigung & Zählung gelöschter Datensätze unter FK = ON
                    set_foreign_keys(conn, True)
                    del_count = 0
                    cursor.execute("DELETE FROM Components_System_FormIDs WHERE Component_ID = ?", (sys_id,))
                    del_count += cursor.rowcount
                    cursor.execute("DELETE FROM Components_System_LCTN WHERE Component_ID = ?", (sys_id,))
                    del_count += cursor.rowcount
                    cursor.execute("DELETE FROM Components_System_CELL_LCTN WHERE Component_ID = ?", (sys_id,))
                    del_count += cursor.rowcount
                    conn.commit()
                    if context is not None:
                        context["deleted_records_count"] = context.get("deleted_records_count", 0) + del_count

                    # Teil 2: Performante Bulk-Ingestion unter FK = OFF
                    set_foreign_keys(conn, False)

                    # FormID Signaturen speichern
                    if local_sigs:
                        masters = get_masters_list(filepath)
                        master_id_map = {}
                        for idx, master_name in enumerate(masters):
                            cursor.execute("SELECT ID FROM Components_System WHERE LOWER(File) = ?", (master_name.lower(),))
                            sys_row = cursor.fetchone()
                            if sys_row:
                                master_id_map[idx] = (sys_row[0], 1)
                            else:
                                master_id_map[idx] = (None, None)

                        insert_sigs = []
                        for (fid, is_ovr), (sig_bytes, master_idx, cell_fid, edid, base_fid) in local_sigs.items():
                            master_db_id, is_system = (None, None)
                            if is_ovr and master_idx is not None and master_idx in master_id_map:
                                master_db_id, is_system = master_id_map[master_idx]

                            insert_sigs.append((
                                sys_id,
                                fid,
                                sig_bytes.decode('ascii', errors='ignore'),
                                1 if is_ovr else 0,
                                master_db_id,
                                is_system,
                                cell_fid,
                                edid,
                                base_fid
                            ))
                        cursor.executemany("""
                            INSERT OR IGNORE INTO Components_System_FormIDs (
                                Component_ID, FormID_Local, Sig, Is_Override, Master_Component_ID, Master_Is_System, Cell_FormID, EDID, Base_FormID
                            )
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """, insert_sigs)

                    # Locations in Components_System_LCTN speichern
                    if locations:
                        insert_locs = []
                        for loc in locations:
                            insert_locs.append((sys_id, loc['form_id_local'], loc['form_id_keyword']))
                        cursor.executemany("""
                            INSERT OR IGNORE INTO Components_System_LCTN (Component_ID, FormID_Local, FormID_Keyword)
                            VALUES (?, ?, ?)
                        """, insert_locs)
                    
                    # Zell-Location-Referenzen in Components_System_CELL_LCTN speichern
                    if cell_locations:
                        insert_cells = []
                        for cl in cell_locations:
                            insert_cells.append((sys_id, cl['cell_form_id'], cl['form_id_lctn'], cl.get('is_pack_in', 0)))
                        cursor.executemany("""
                            INSERT OR IGNORE INTO Components_System_CELL_LCTN (Component_ID, Cell_FormID, FormID_LCTN, Is_PackIn)
                            VALUES (?, ?, ?, ?)
                        """, insert_cells)
                    conn.commit()

                    # Teil 3: Transaktions-Siegel & Filedate_Last_Check unter FK = ON
                    set_foreign_keys(conn, True)
                    cursor.execute("UPDATE Components_System SET Filedate_Last_Check = ? WHERE ID = ?", (mtime_str, sys_id))
                    conn.commit()
                    reporter.finish()

            # Warnhinweis für nicht identifizierbare .esm-Dateien im Data-Ordner
            for unknown_esm in unrecognized_esm:
                log_msg(_tr_fmt(1105, unknown_esm=unknown_esm))  #   ⚠ WARNUNG: Die Datei '{unknown_esm}' ist nicht in der Plugins.txt geführt und konnte auch nicht als Systemkomponente identifiziert werden!

        except Exception as e:
            log_msg(_tr_fmt(1106, err=str(e)))  # FEHLER beim Scannen der System-Masterfiles: {err}
            if conn:
                try:
                    set_foreign_keys(conn, True)
                    conn.rollback()
                except Exception:
                    pass
            raise
        finally:
            if conn:
                conn.close()


def scan_and_update_mod_components(log_msg, log_signal=None, force_full_scan: bool = False, parent_step_id: str = "4"):
    """
    Abwärtskompatible Schnittstelle für den Mod-Komponenten-Scan.
    Delegiert direkt an den semantischen Dreiphasen-Pipeline-Schritt _step_scan_mod_components.
    """
    context = {
        "log_msg": log_msg,
        "log_signal": log_signal,
        "force_full_scan": force_full_scan,
    }
    return _step_scan_mod_components(context, parent_step_id, "Dreiphasen-Scan der Mod-Komponenten")


def get_check_logger():
    os.makedirs(os.path.dirname(GET_DATA_LOG_FILE), exist_ok=True)
    if not os.path.exists(GET_DATA_LOG_FILE):
        open(GET_DATA_LOG_FILE, 'w', encoding='utf-8').close()
        
    logger = logging.getLogger("Starfield_Get_Data")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        fh = logging.FileHandler(GET_DATA_LOG_FILE, encoding='utf-8')
        formatter = logging.Formatter(LOH_LOG_FORMAT, datefmt=LOH_LOG_DATEFMT)
        fh.setFormatter(formatter)
        logger.addHandler(fh)
    return logger


def write_to_log(message):
    logger = get_check_logger()
    logger.info(message)


def parse_version_and_date(catalog_version_str, catalog_timestamp_int):
    """
    Formatiert die Catalog Version und das Timestamp (Unix Timestamp oder None).
    Gibt (formatted_version, date_from_version, date_from_timestamp) zurück.
    """
    version = str(catalog_version_str or "")
    date_from_version = None
    
    if version == "2147483647.0" or version == "2147483647":
        version = "0"
        date_from_version = None
    elif '.' in version:
        parts = version.split('.', 1)
        if parts[0].isdigit() and len(parts[0]) >= 10:
            version = parts[1]
            try:
                dt = datetime.datetime.fromtimestamp(int(parts[0]))
                date_from_version = dt.strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                pass
            
    date_from_timestamp = None
    if catalog_timestamp_int:
        try:
            dt = datetime.datetime.fromtimestamp(int(catalog_timestamp_int))
            date_from_timestamp = dt.strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            pass
            
    return version, date_from_version, date_from_timestamp


def check_plugin_flags(filepath):
    """
    Liest den TES4 Header einer .esm/.esp Datei aus und wertet die Starfield-Flags aus:
    0x0800 -> Blueprint (Is_Blueprint = 1, Is_Masterfile = 0)
    0x0100 -> Small Master / Light (Is_Masterfile = 3)
    0x0400 -> Medium Master (Is_Masterfile = 2)
    0x0001 -> Full Master (Is_Masterfile = 1)
    Rückgabe: (Is_Masterfile, Is_Blueprint)
    """
    if not os.path.exists(filepath):
        return 0, 0
    try:
        with open(filepath, 'rb') as f:
            header = f.read(12)
            if header.startswith(b'TES4'):
                flags = int.from_bytes(header[8:12], byteorder='little')
                
                if (flags & 0x0800) != 0:
                    return 0, 1  # Blueprint (Is_Blueprint = 1, kein Masterfile)
                    
                # Spezifischere Master-Flags zuerst prüfen
                if (flags & 0x0100) != 0:
                    return 3, 0  # Small Master
                elif (flags & 0x0400) != 0:
                    return 2, 0  # Medium Master
                elif (flags & 0x0001) != 0:
                    return 1, 0  # Full Master
                
    except Exception:
        pass
        
    return 0, 0


def build_catalog_mapping(catalog_path, log_msg):
    """
    Liest ContentCatalog.txt und baut ein Mapping auf:
    key: plugin_filename.lower() (z.B. 'mymod.esm')
    value: dict mit Titel, Version, Timestamp, Creation_ID, Is_Masterfile, Is_Blueprint, All_Files
    """
    mapping = {}
    if not os.path.exists(catalog_path):
        log_msg(_tr(1107))  # WARNUNG: ContentCatalog.txt nicht gefunden.
        return mapping
        
    try:
        with open(catalog_path, 'r', encoding='utf-8') as f:
            content = f.read()
            data = json.loads(content)
            
        import html
        for key, value in data.items():
            if key == "ContentCatalog" or not isinstance(value, dict) or "Files" not in value:
                continue
                
            files = value.get("Files", [])
            creation_id = value.get("contentId") or key.replace("TM_", "")
            title = html.unescape(value.get("Title", _tr(1108)))  # Unbekannt
            version = value.get("Version", "")
            timestamp = value.get("Timestamp", "")
            
            # Unix-Zeitwert aus Version extrahieren für Duplikatsprüfung
            raw_version = str(version)
            new_timestamp = 0
            if '.' in raw_version:
                parts = raw_version.split('.', 1)
                if parts[0].isdigit():
                    new_timestamp = int(parts[0])
            elif raw_version.isdigit():
                new_timestamp = int(raw_version)
            
            for filename in files:
                f_lower = filename.lower()
                if not (f_lower.endswith('.esm') or f_lower.endswith('.esp')):
                    continue
                    
                filepath = os.path.join(STARFIELD_GAME_DATA_PATH, filename)
                master_code, bp_code = check_plugin_flags(filepath)
                
                existing_entry = mapping.get(f_lower)
                if existing_entry:
                    existing_timestamp = existing_entry.get("Unix_Timestamp", 0)
                    if new_timestamp <= existing_timestamp:
                        continue
                        
                mapping[f_lower] = {
                    "Creation_ID": creation_id,
                    "Title": title,
                    "Version": version,
                    "Timestamp": timestamp,
                    "Unix_Timestamp": new_timestamp,
                    "Is_Masterfile": master_code,
                    "Is_Blueprint": bp_code,
                    "All_Files": files
                }
                
    except Exception as e:
        log_msg(_tr_fmt(1109, err=str(e)))  # FEHLER beim Parsen von ContentCatalog.txt: {err}
        
    return mapping



def assign_header_requirements(log_msg):
    """
    Gleicht die in Mods_Requirements_Masterfile_List eingelesenen Masterfiles
    mit den tatsächlich installierten Komponenten ab und trägt die gefundenen
    Mod-zu-Mod Abhängigkeiten mit Header_Detection = 1 in Mods_Requirements ein.
    """
    with _ensure_scoped_tr():
        log_msg(_tr(1110))  # \n[Requirements] Abgleich der Header-Abhängigkeiten (assign_header_requirements)...
        conn = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()
            
            # 1. Alle automatisch erkannten Abhängigkeiten löschen
            cursor.execute("DELETE FROM Mods_Requirements WHERE Header_Detection = 1")
            
            # 2. JOIN ausführen und neu einfügen (Selbst-Abhängigkeiten ausschließen)
            cursor.execute("""
                INSERT OR IGNORE INTO Mods_Requirements (ID_Mod, ID_Mod_Requirement, Header_Detection)
                SELECT ml.ID_Mod, mc.Mod_ID, 1
                FROM Mods_Requirements_Masterfile_List ml
                JOIN Components c ON LOWER(ml.Masterfile) = LOWER(c.File)
                JOIN Mods_Components mc ON c.ID = mc.Component_ID
                WHERE ml.ID_Mod != mc.Mod_ID
            """)
            inserted = cursor.rowcount
            conn.commit()
            log_msg(_tr_fmt(1111, inserted=inserted))  #   -> {inserted} automatische Abhängigkeiten erfolgreich in Mods_Requirements zugewiesen.
        except Exception as e:
            if conn:
                conn.rollback()
            log_msg(_tr_fmt(1112, err=str(e)))  # FEHLER beim Zuweisen der Header-Abhängigkeiten: {err}
        finally:
            if conn:
                conn.close()


# =========================================================================
# Semantische Pipeline-Schritte für run_local_check (Regel 7 ai-manifest.md)
# =========================================================================

def _step_backup_and_catalog(context, step_id, step_name):
    """Schritt 1: Dateisicherung von Plugins.txt & ContentCatalog.txt und Metadaten-Mapping."""
    backup_dir = context["backup_dir"]
    os.makedirs(backup_dir, exist_ok=True)
    log_msg = context["log_msg"]

    plugins_backup_path = context["plugins_backup_path"]
    if os.path.exists(STARFIELD_PLUGINS_PATH):
        shutil.copy2(STARFIELD_PLUGINS_PATH, plugins_backup_path)
        log_msg(_tr_fmt(1113, backup_dir=backup_dir))  # -> Erfolgreich kopiert: Plugins.txt (nach {backup_dir})
    else:
        log_msg(_tr(1114))  # FEHLER: Plugins.txt nicht gefunden.
        raise FileNotFoundError(_tr_fmt(1115, path=STARFIELD_PLUGINS_PATH))  # Plugins.txt unter '{path}' nicht gefunden.

    catalog_backup_path = context["catalog_backup_path"]
    if os.path.exists(STARFIELD_CONTENT_CATALOG_PATH):
        shutil.copy2(STARFIELD_CONTENT_CATALOG_PATH, catalog_backup_path)
        log_msg(_tr_fmt(1116, backup_dir=backup_dir))  # -> Erfolgreich kopiert: ContentCatalog.txt (nach {backup_dir})

    log_msg(_tr(1117))  # Lese ContentCatalog.txt und werte Binary Header (.esm) aus...
    context["catalog_mapping"] = build_catalog_mapping(catalog_backup_path, log_msg)


def _step_sync_plugins_and_mods(context, step_id, step_name):
    """Schritt 2: Synchronisation von Plugins.txt gegen Mods, Components & Mods_Components inkl. Casing-Abgleich."""
    log_msg = context["log_msg"]
    catalog_mapping = context["catalog_mapping"]
    plugins_backup_path = context["plugins_backup_path"]

    with open(plugins_backup_path, 'r', encoding='utf-8-sig') as f:
        lines = f.readlines()

    processed_count = 0
    new_mods_count = 0
    update_mods_count = 0

    dry_run_components = set()
    processed_mods_this_run = set()

    conn = get_db_connection()
    conn.execute("PRAGMA foreign_keys = ON;")
    cursor = conn.cursor()

    cursor.execute("SELECT LOWER(File) FROM Components_System")
    known_sys_files = {row[0] for row in cursor.fetchall()}
    # Falls Components_System initial noch leer ist, potenzielle Systemdateien vorab ermitteln
    if not known_sys_files:
        recognized_init, _ = _classify_data_esm_files(set(catalog_mapping.keys()))
        known_sys_files = {item["file"].lower() for item in recognized_init}

    try:
        for line in lines:
            line = line.strip()
            if not line or line.startswith('#'):
                continue

            filename = line.lstrip('*')

            # Offizielle Systemkomponenten (Grundspiel / DLCs / Updates) im Mod-Sync überspringen
            if filename.lower() in known_sys_files and filename.lower() not in catalog_mapping:
                continue

            if not (filename.lower().endswith('.esm') or filename.lower().endswith('.esp')):
                continue

            processed_count += 1
            db_comp = check_component_exists(filename)

            if not db_comp and filename.lower() in dry_run_components:
                cat_data = catalog_mapping.get(filename.lower(), {})
                db_comp = {
                    "Mod_ID": cat_data.get("Creation_ID", "DUMMY_ID"),
                    "Is_Masterfile": cat_data.get("Is_Masterfile", 0)
                }

            if db_comp:
                # FALL B: Komponente bereits vorhanden (UPDATE MOD)
                log_msg(_tr_fmt(1118, filename=filename))  # \n  [UPDATE MOD] {filename}: Mod existiert, prüfe Updates und Status...

                catalog_data = catalog_mapping.get(filename.lower())
                if catalog_data:
                    is_m = catalog_data.get("Is_Masterfile", 0)
                    is_bp = catalog_data.get("Is_Blueprint", 0)
                else:
                    is_m, is_bp = check_plugin_flags(os.path.join(STARFIELD_GAME_DATA_PATH, filename))

                cursor.execute("SELECT ID, File, Is_Masterfile, Is_Blueprint FROM Components WHERE LOWER(File) = ?", (filename.lower(),))
                comp_row = cursor.fetchone()
                if comp_row:
                    comp_id = comp_row[0]
                    db_file = comp_row[1]
                    db_is_m = comp_row[2]
                    db_is_bp = comp_row[3]

                    # Groß-/Kleinschreibung synchronisieren falls abweichend
                    if db_file != filename:
                        cursor.execute("UPDATE Components SET File = ? WHERE ID = ?", (filename, comp_id))
                        log_msg(_tr_fmt(1119, db_file=db_file, filename=filename))  #     -> [UPDATE CASING] '{db_file}' auf '{filename}' synchronisiert.

                    if db_is_m != is_m or db_is_bp != is_bp:
                        cursor.execute("UPDATE Components SET Is_Masterfile = ?, Is_Blueprint = ? WHERE ID = ?", (is_m, is_bp, comp_id))
                        log_msg(_tr_fmt(1120, filename=filename, is_m=is_m, is_bp=is_bp))  #     -> [UPDATE MASTER COMPONENT] '{filename}' Flags aktualisiert (M:{is_m}, BP:{is_bp}).

                mod_id = db_comp.get("Mod_ID")

                # Zugehörige BA2-Dateien auf Festplatte suchen und registrieren
                if mod_id:
                    register_associated_ba2_files(mod_id, filename, cursor, log_msg)

                if mod_id in processed_mods_this_run:
                    continue

                processed_mods_this_run.add(mod_id)
                update_mods_count += 1

                # Mod-Zustand aus DB holen
                cursor.execute("SELECT ID, ID_ContentCatalog, Name_ContentCatalog, State, Version_installed, Author, Description, Date_installed FROM Mods WHERE ID = ?", (mod_id,))
                db_mod_row = cursor.fetchone()

                if db_mod_row:
                    db_creation_id = db_mod_row["ID_ContentCatalog"]
                    db_name_catalog = db_mod_row["Name_ContentCatalog"]
                    db_state = db_mod_row["State"]

                    if catalog_data and "Creation_ID" in catalog_data:
                        creation_id = catalog_data["Creation_ID"]
                        if db_creation_id != creation_id:
                            cursor.execute("""
                                UPDATE Mods 
                                SET ID_ContentCatalog = ?,
                                    URL = NULL,
                                    Name_Online = NULL,
                                    Image = NULL,
                                    Date_available = NULL,
                                    Version_available = NULL
                                WHERE ID = ?
                            """, (creation_id, mod_id))
                            log_msg(_tr_fmt(1121, db_id=db_creation_id, new_id=creation_id))  #     -> [UPDATE] Creation_ID von '{db_id}' auf '{new_id}' geändert (Metadaten-Reset für Neuabruf).

                        catalog_title = catalog_data.get("Title")
                        if db_name_catalog != catalog_title:
                            cursor.execute("UPDATE Mods SET Name_ContentCatalog = ? WHERE ID = ?", (catalog_title, mod_id))
                            log_msg(_tr_fmt(1122, db_name=db_name_catalog, catalog_title=catalog_title))  #     -> [UPDATE] Name_ContentCatalog von '{db_name}' auf '{catalog_title}' geändert.

                    if db_state != 1:
                        cursor.execute("UPDATE Mods SET State = 1 WHERE ID = ?", (mod_id,))
                        log_msg(_tr(1123))  #     -> [UPDATE] Mod Status auf 'installiert' (1) geändert.

                    if catalog_data and "Version" in catalog_data:
                        parsed_version, _, _ = parse_version_and_date(catalog_data["Version"], catalog_data["Timestamp"])
                        db_version = str(db_mod_row["Version_installed"] or "")
                        if db_version != parsed_version:
                            log_msg(_tr_fmt(1124, db_ver=db_version, cat_ver=parsed_version))  #     -> [UPDATE SKIP] Version in DB ('{db_ver}') unterscheidet sich von Catalog ('{cat_ver}'). Keine automatische Versionsaktualisierung.

                    cursor.execute("""
                        SELECT c.File 
                        FROM Components c 
                        JOIN Mods_Components mc ON c.ID = mc.Component_ID 
                        WHERE mc.Mod_ID = ?
                    """, (mod_id,))
                    existing_comps = [row_comp[0] for row_comp in cursor.fetchall()] if isinstance(mod_id, int) else list(dry_run_components)
                    existing_comps_lower = [e.lower() for e in existing_comps]

                    if catalog_data:
                        all_files = catalog_data.get("All_Files", [])
                        all_files_lower = [f.lower() for f in all_files]

                        # 1. Verknüpfungen in Mods_Components entfernen für Komponenten, die nicht mehr im Catalog sind
                        for e_comp in existing_comps:
                            if e_comp.lower() not in all_files_lower:
                                cursor.execute("SELECT ID FROM Components WHERE LOWER(File) = ?", (e_comp.lower(),))
                                row = cursor.fetchone()
                                if row:
                                    comp_id_to_remove = row[0]
                                    cursor.execute("DELETE FROM Mods_Components WHERE Mod_ID = ? AND Component_ID = ?", (mod_id, comp_id_to_remove))
                                    log_msg(_tr_fmt(1125, comp=e_comp))  #     -> [REMOVE COMPONENT LINK] {comp} (nicht mehr in der aktuellen ContentCatalog.txt enthalten)

                        # 2. Schleife über alle Files im ContentCatalog
                        for f_name in all_files:
                            f_lower = f_name.lower()
                            is_m = catalog_mapping.get(f_lower, {}).get("Is_Masterfile", 0)
                            is_bp = catalog_mapping.get(f_lower, {}).get("Is_Blueprint", 0)

                            cursor.execute("SELECT ID, File, Is_Masterfile, Is_Blueprint FROM Components WHERE LOWER(File) = ?", (f_lower,))
                            row = cursor.fetchone()

                            if not row:
                                cursor.execute("INSERT INTO Components (File, Is_Masterfile, Is_Blueprint) VALUES (?, ?, ?)", (f_name, is_m, is_bp))
                                comp_id = cursor.lastrowid
                                log_msg(_tr_fmt(1126, f_name=f_name, is_m=is_m, is_bp=is_bp, bp_marker=""))  #     -> [INSERT COMPONENT] {f_name} ...
                            else:
                                comp_id = row[0]
                                db_file = row[1]
                                db_is_m = row[2]
                                db_is_bp = row[3]

                                if db_file != f_name:
                                    cursor.execute("UPDATE Components SET File = ? WHERE ID = ?", (f_name, comp_id))
                                    log_msg(_tr_fmt(1127, db_file=db_file, f_name=f_name))  #     -> [UPDATE CASING] Komponente '{db_file}' auf '{f_name}' synchronisiert.

                                if f_name.lower().endswith('.esm'):
                                    if db_is_m != is_m or db_is_bp != is_bp:
                                        cursor.execute("UPDATE Components SET Is_Masterfile = ?, Is_Blueprint = ? WHERE ID = ?", (is_m, is_bp, comp_id))
                                        log_msg(_tr_fmt(1128, f_name=f_name, is_m=is_m, is_bp=is_bp))  #     -> [UPDATE COMPONENT] '{f_name}' Masterfile/Blueprint Flags aktualisiert...

                            cursor.execute("SELECT 1 FROM Mods_Components WHERE Mod_ID = ? AND Component_ID = ?", (mod_id, comp_id))
                            if not cursor.fetchone():
                                cursor.execute("INSERT INTO Mods_Components (Mod_ID, Component_ID) VALUES (?, ?)", (mod_id, comp_id))
                                if row:
                                    log_msg(_tr_fmt(1129, f_name=f_name))  #     -> [RESTORE LINK] Verknüpfung für bestehende Komponente '{f_name}' wiederhergestellt.

                            dry_run_components.add(f_name.lower())
                    else:
                        cursor.execute("SELECT ID, File, Is_Masterfile, Is_Blueprint FROM Components WHERE LOWER(File) = ?", (filename.lower(),))
                        row = cursor.fetchone()
                        if row:
                            comp_id = row[0]
                            db_file = row[1]
                            if db_file != filename:
                                cursor.execute("UPDATE Components SET File = ? WHERE ID = ?", (filename, comp_id))
                                log_msg(_tr_fmt(1127, db_file=db_file, f_name=filename))  #     -> [UPDATE CASING] Komponente '{db_file}' auf '{f_name}' synchronisiert.
                        else:
                            cursor.execute("INSERT INTO Components (File, Is_Masterfile, Is_Blueprint) VALUES (?, ?, ?)", (filename, is_m, is_bp))
                            comp_id = cursor.lastrowid

                        cursor.execute("SELECT 1 FROM Mods_Components WHERE Mod_ID = ? AND Component_ID = ?", (mod_id, comp_id))
                        if not cursor.fetchone():
                            cursor.execute("INSERT INTO Mods_Components (Mod_ID, Component_ID) VALUES (?, ?)", (mod_id, comp_id))
                            log_msg(_tr_fmt(1130, filename=filename))  #     -> [RESTORE LINK] Verknüpfung für bestehende Nexus-Komponente '{filename}' wiederhergestellt.

                        dry_run_components.add(filename.lower())

                        filepath = os.path.join(STARFIELD_GAME_DATA_PATH, filename)
                        if os.path.exists(filepath):
                            try:
                                upd_fields = []
                                upd_params = []
                                cur_author = db_mod_row["Author"] if "Author" in db_mod_row.keys() else None
                                cur_desc = db_mod_row["Description"] if "Description" in db_mod_row.keys() else None
                                cur_date = db_mod_row["Date_installed"] if "Date_installed" in db_mod_row.keys() else None

                                hdr_author, hdr_desc = parse_tes4_header(filepath)
                                if (not cur_author or cur_author.strip().lower() == 'default') and hdr_author and hdr_author.strip() and hdr_author.strip().lower() != 'default':
                                    upd_fields.append("Author = ?")
                                    upd_params.append(hdr_author.strip())
                                if not cur_desc and hdr_desc and hdr_desc.strip():
                                    upd_fields.append("Description = ?")
                                    upd_params.append(hdr_desc.strip())
                                if not cur_date:
                                    mtime = os.path.getmtime(filepath)
                                    mtime_str = datetime.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S")
                                    upd_fields.append("Date_installed = ?")
                                    upd_params.append(mtime_str)

                                if upd_fields:
                                    upd_params.append(mod_id)
                                    cursor.execute(f"UPDATE Mods SET {', '.join(upd_fields)} WHERE ID = ?", tuple(upd_params))
                                    log_msg(_tr_fmt(1131, filename=filename))  #     -> [UPDATE HEADER] Metadaten aus TES4-Header für bestehende Mod '{filename}' nachgepflegt.
                            except Exception as e:
                                log_msg(_tr_fmt(1132, filename=filename, err=e))  #     -> WARNUNG: Fehler beim Nachpflegen des TES4-Headers für '{filename}': {err}
            else:
                # FALL A: Masterfile-Komponente noch nicht in Components (NEUER MOD)
                new_mods_count += 1
                catalog_data = catalog_mapping.get(filename.lower())

                if catalog_data and "Creation_ID" in catalog_data:
                    parsed_version, date_v, date_t = parse_version_and_date(catalog_data["Version"], catalog_data["Timestamp"])

                    creation_id = catalog_data['Creation_ID']
                    processed_mods_this_run.add(creation_id)

                    log_msg(_tr_fmt(1133, title=catalog_data['Title'], creation_id=creation_id))  # \n  [INSERT MOD] NEU: {title} (Creation: {creation_id})
                    log_msg(_tr(1134))  #     - Platform: 1 (Creations)
                    log_msg(_tr_fmt(1135, version=parsed_version, date_v=date_v, date_t=date_t))  #     - Version: {version} | Datum aus Version: {date_v} | Datum aus 'Timestamp': {date_t}

                    if parsed_version == "0" or not date_v:
                        date_installed = date_t
                    else:
                        date_installed = date_v

                    cursor.execute("""
                        INSERT INTO Mods (Platform, ID_ContentCatalog, Name_ContentCatalog, Version_installed, Date_installed, State)
                        VALUES (1, ?, ?, ?, ?, 1)
                    """, (creation_id, catalog_data['Title'], parsed_version, date_installed))
                    mod_id = cursor.lastrowid

                    all_files = catalog_data.get("All_Files", [])
                    for f_name in all_files:
                        f_lower = f_name.lower()
                        is_m = catalog_mapping.get(f_lower, {}).get("Is_Masterfile", 0)
                        is_bp = catalog_mapping.get(f_lower, {}).get("Is_Blueprint", 0)

                        cursor.execute("SELECT ID, File, Is_Masterfile, Is_Blueprint FROM Components WHERE LOWER(File) = ?", (f_lower,))
                        row = cursor.fetchone()
                        if row:
                            comp_id = row[0]
                            db_file = row[1]
                            db_is_m = row[2]
                            db_is_bp = row[3]

                            if db_file != f_name:
                                cursor.execute("UPDATE Components SET File = ? WHERE ID = ?", (f_name, comp_id))
                                log_msg(_tr_fmt(1127, db_file=db_file, f_name=f_name))  #     -> [UPDATE CASING] Komponente '{db_file}' auf '{f_name}' synchronisiert.

                            if f_name.lower().endswith('.esm'):
                                if db_is_m != is_m or db_is_bp != is_bp:
                                    cursor.execute("UPDATE Components SET Is_Masterfile = ?, Is_Blueprint = ? WHERE ID = ?", (is_m, is_bp, comp_id))
                                    log_msg(_tr_fmt(1128, f_name=f_name, is_m=is_m, is_bp=is_bp))  #     -> [UPDATE COMPONENT] '{f_name}' Masterfile/Blueprint Flags aktualisiert...
                        else:
                            cursor.execute("INSERT INTO Components (File, Is_Masterfile, Is_Blueprint) VALUES (?, ?, ?)", (f_name, is_m, is_bp))
                            comp_id = cursor.lastrowid
                            bp_marker = " [BLUEPRINT]" if is_bp else ""
                            log_msg(_tr_fmt(1126, f_name=f_name, is_m=is_m, is_bp=is_bp, bp_marker=bp_marker))  #     -> [INSERT COMPONENT] {f_name} ...

                        dry_run_components.add(f_name.lower())
                        cursor.execute("INSERT INTO Mods_Components (Mod_ID, Component_ID) VALUES (?, ?)", (mod_id, comp_id))
                else:
                    log_msg(_tr(1136))  # \n  [INSERT MOD] NEU: Unbekannter Mod (nicht im Catalog)
                    log_msg(_tr(1137))  #     - Platform: 3 (Unbekannt)
                    filepath = os.path.join(STARFIELD_GAME_DATA_PATH, filename)
                    master_code, bp_code = check_plugin_flags(filepath)
                    master_code = 1 if master_code == 0 and bp_code == 0 else master_code
                    log_msg(_tr_fmt(1126, f_name=filename, is_m=master_code, is_bp=bp_code, bp_marker=""))  #     -> [INSERT COMPONENT] {f_name} ...
                    dry_run_components.add(filename.lower())

                    author_val = None
                    desc_val = None
                    date_val = None
                    if os.path.exists(filepath):
                        try:
                            hdr_author, hdr_desc = parse_tes4_header(filepath)
                            if hdr_author and hdr_author.strip() and hdr_author.strip().lower() != 'default':
                                author_val = hdr_author.strip()
                            if hdr_desc and hdr_desc.strip():
                                desc_val = hdr_desc.strip()
                            mtime = os.path.getmtime(filepath)
                            date_val = datetime.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S")
                        except Exception as e:
                            log_msg(_tr_fmt(1138, filename=filename, err=e))  #     -> WARNUNG: Konnte TES4-Header für '{filename}' nicht lesen: {err}

                    cursor.execute("""
                        INSERT INTO Mods (Platform, Name_ContentCatalog, Author, Description, Date_installed, State)
                        VALUES (3, ?, ?, ?, ?, 1)
                    """, (filename, author_val, desc_val, date_val))
                    mod_id = cursor.lastrowid

                    cursor.execute("SELECT ID, File, Is_Masterfile, Is_Blueprint FROM Components WHERE LOWER(File) = ?", (filename.lower(),))
                    row = cursor.fetchone()
                    if row:
                        comp_id = row[0]
                        db_file = row[1]
                        db_is_m = row[2]
                        db_is_bp = row[3]

                        if db_file != filename:
                            cursor.execute("UPDATE Components SET File = ? WHERE ID = ?", (filename, comp_id))
                            log_msg(_tr_fmt(1127, db_file=db_file, f_name=filename))  #     -> [UPDATE CASING] Komponente '{db_file}' auf '{f_name}' synchronisiert.

                        if filename.lower().endswith('.esm'):
                            if db_is_m != master_code or db_is_bp != bp_code:
                                cursor.execute("UPDATE Components SET Is_Masterfile = ?, Is_Blueprint = ? WHERE ID = ?", (master_code, bp_code, comp_id))
                                log_msg(_tr_fmt(1128, f_name=filename, is_m=master_code, is_bp=bp_code))  #     -> [UPDATE COMPONENT] '{f_name}' Masterfile/Blueprint Flags aktualisiert...
                    else:
                        cursor.execute("INSERT INTO Components (File, Is_Masterfile, Is_Blueprint) VALUES (?, ?, ?)", (filename, master_code, bp_code))
                        comp_id = cursor.lastrowid

                    cursor.execute("INSERT INTO Mods_Components (Mod_ID, Component_ID) VALUES (?, ?)", (mod_id, comp_id))

            if mod_id:
                register_associated_ba2_files(mod_id, filename, cursor, log_msg)

        conn.commit()
        log_msg(_tr(1139))  # \n--> Alle Änderungen erfolgreich in der Datenbank gespeichert.
        context["processed_count"] = processed_count
        context["new_mods_count"] = new_mods_count
        context["update_mods_count"] = update_mods_count

    finally:
        conn.close()


def _step_scan_system_components(context, step_id, step_name):
    """Schritt 3: Single-Pass-Scan der offiziellen Bethesda System-Masterfiles."""
    scan_and_update_system_components(
        context["log_msg"],
        context["log_signal"],
        force_full_scan=context["force_full_scan"],
        context=context
    )


def _step_scan_mod_components(context, step_id, step_name):
    """
    Schritt 4: Dreiphasen-Scan aller aktiven Mod-Masterfiles mit kaskadierendem Fremdschlüsselschutz.
    Gesteuert über eine semantische Unter-Pipeline gemäß Regel 7 (ai-manifest.md):
      - 4.1: Integritätsprüfung & Kaskadierende Bereinigung verwaister Daten (FK = ON)
      - 4.2: Ermittlung zu aktualisierender Mod-Masterfiles & Casing-Synchronisation
      - 4.3: Performante Bulk-Ingestion (FK = OFF) & Transaktions-Siegelung (FK = ON)
    """
    log_msg = context["log_msg"]
    log_signal = context.get("log_signal")
    force_full_scan = context.get("force_full_scan", False)

    log_msg(_tr(1140))  # \n[Mod Check] Starte Dreiphasen-Scan der aktiven Mod-Dateien (Creation Engine 2 Masterfiles)...

    # -------------------------------------------------------------
    # Teilfunktionen der Unter-Pipeline
    # -------------------------------------------------------------

    def _substep_cleanup_orphans(conn, cursor, step_id_sub, step_desc):
        """Phase 1 (4.1): Kaskadierende Bereinigung verwaister Komponenten und Relikte unter Fremdschlüsselschutz."""
        set_foreign_keys(conn, True)
        del_count = 0
        cursor.execute("""
            DELETE FROM Components 
            WHERE ID NOT IN (SELECT Component_ID FROM Mods_Components)
              AND LOWER(File) NOT IN (SELECT LOWER(File) FROM Components_System);
        """)
        deleted_comps = cursor.rowcount
        del_count += deleted_comps
        if deleted_comps > 0:
            log_msg(_tr_fmt(1141, deleted_comps=deleted_comps))  #     -> [FK CLEANUP] {deleted_comps} verwaiste Komponenten kaskadierend entfernt.

        # Defensive Bereinigung für Child-Tabellen falls Relikte ohne Master existierten
        cursor.execute("DELETE FROM Components_ESM_References WHERE Component_ID NOT IN (SELECT ID FROM Components);")
        del_count += cursor.rowcount
        cursor.execute("DELETE FROM Components_ESM_FormIDs WHERE Component_ID NOT IN (SELECT ID FROM Components);")
        del_count += cursor.rowcount
        cursor.execute("DELETE FROM Components_ESM_Dummies WHERE Component_ID NOT IN (SELECT ID FROM Components);")
        del_count += cursor.rowcount
        cursor.execute("DELETE FROM Components_ESM_LCTN WHERE Component_ID NOT IN (SELECT ID FROM Components);")
        del_count += cursor.rowcount
        cursor.execute("DELETE FROM Components_ESM_CELL_LCTN WHERE Component_ID NOT IN (SELECT ID FROM Components);")
        del_count += cursor.rowcount
        conn.commit()
        if context is not None:
            context["deleted_records_count"] = context.get("deleted_records_count", 0) + del_count

    def _substep_detect_pending(conn, cursor, step_id_sub, step_desc):
        """Phase 2 (4.2): Ermittlung aller zu scannenden Masterfile-Komponenten inkl. Casing-Synchronisation."""
        cursor.execute("""
            SELECT c.ID, c.File, c.Filedate_Last_Check, em.REFR 
            FROM Components c 
            LEFT JOIN Components_ESM_References em ON c.ID = em.Component_ID 
            WHERE c.Is_Masterfile > 0 OR LOWER(c.File) LIKE '%.esm'
        """)
        components = cursor.fetchall()

        pending = []
        for comp in components:
            comp_id = comp['ID']
            file_name = comp['File']
            db_mtime = comp['Filedate_Last_Check']
            filepath = os.path.join(STARFIELD_GAME_DATA_PATH, file_name)

            if not os.path.exists(filepath):
                continue

            # Casing auf Festplatte gegen Datenbank prüfen und synchronisieren
            actual_name = os.path.basename(filepath)
            if actual_name != file_name:
                cursor.execute("UPDATE Components SET File = ? WHERE ID = ?", (actual_name, comp_id))
                conn.commit()
                log_msg(_tr_fmt(1127, db_file=file_name, f_name=actual_name))  #     -> [UPDATE CASING] Komponente '{db_file}' auf '{f_name}' synchronisiert.
                file_name = actual_name

            mtime = os.path.getmtime(filepath)
            mtime_str = datetime.datetime.fromtimestamp(mtime).isoformat()

            needs_scan = True
            if not force_full_scan and db_mtime == mtime_str:
                needs_scan = False
                log_msg(_tr_fmt(1142, file_name=file_name, refr=comp['REFR'] or 0))  #   -> [MOD COMPONENT] '{file_name}' ist unverändert...

            if needs_scan:
                pending.append({
                    "id": comp_id,
                    "file_name": file_name,
                    "filepath": filepath,
                    "mtime_str": mtime_str
                })
        return pending

    def _substep_bulk_ingest_and_seal(conn, cursor, pending_list, step_id_sub, step_desc):
        """Phase 3 (4.3): Bulk-Ingestion (FK = OFF) mit vorausgehendem Clean und abschließendem Transaktions-Siegel (FK = ON)."""
        if not pending_list:
            return

        cursor.execute("SELECT ID, LOWER(File) FROM Components_System")
        sys_file_to_id = {row[1]: row[0] for row in cursor.fetchall()}
        cursor.execute("SELECT ID, LOWER(File) FROM Components")
        mod_file_to_id = {row[1]: row[0] for row in cursor.fetchall()}

        cleared_mods = set()

        for item in pending_list:
            comp_id = item["id"]
            file_name = item["file_name"]
            filepath = item["filepath"]
            mtime_str = item["mtime_str"]

            reporter = ParserProgressReporter(
                comp_id=comp_id,
                file_name=file_name,
                is_system=False,
                log_signal=log_signal,
                write_to_log_func=write_to_log,
                tr_scope=getattr(_scoped_tr_local, "tr", None),
            )

            # Teil 1: Bereinigung der Alt-Datensätze dieser Komponente unter FK = ON
            set_foreign_keys(conn, True)
            del_count = 0
            cursor.execute("DELETE FROM Components_ESM_References WHERE Component_ID = ?", (comp_id,))
            del_count += cursor.rowcount
            cursor.execute("DELETE FROM Components_ESM_FormIDs WHERE Component_ID = ?", (comp_id,))
            del_count += cursor.rowcount
            cursor.execute("DELETE FROM Components_ESM_Dummies WHERE Component_ID = ?", (comp_id,))
            del_count += cursor.rowcount
            cursor.execute("DELETE FROM Components_ESM_LCTN WHERE Component_ID = ?", (comp_id,))
            del_count += cursor.rowcount
            cursor.execute("DELETE FROM Components_ESM_CELL_LCTN WHERE Component_ID = ?", (comp_id,))
            del_count += cursor.rowcount
            conn.commit()
            if context is not None:
                context["deleted_records_count"] = context.get("deleted_records_count", 0) + del_count

            # Teil 2: Performante Bulk-Ingestion unter FK = OFF
            set_foreign_keys(conn, False)
            num_full = get_num_full_masters(filepath, cursor)
            counts, local_sigs, locations, cell_locations, dummy_records = scan_esm_for_handles(
                filepath, is_core=False, num_full_masters=num_full, reporter=reporter
            )
            reporter.mark_saving_db()
            calculate_shifters(counts)

            pointer_values = [counts.get(col, 0) for col in MOD_POINTER_COLS]
            col_names_str = ", ".join(MOD_POINTER_COLS)
            placeholders = ", ".join(["?"] * len(MOD_POINTER_COLS))
            cursor.execute(f"""
                INSERT INTO Components_ESM_References (Component_ID, {col_names_str})
                VALUES (?, {placeholders})
            """, [comp_id] + pointer_values)

            # FormID Signaturen
            if local_sigs:
                masters = get_masters_list(filepath)
                master_id_map = {}
                for idx, master_name in enumerate(masters):
                    m_low = master_name.lower()
                    if m_low in sys_file_to_id:
                        master_id_map[idx] = (sys_file_to_id[m_low], 1)
                    elif m_low in mod_file_to_id:
                        master_id_map[idx] = (mod_file_to_id[m_low], 0)
                    else:
                        master_id_map[idx] = (None, None)

                insert_sigs = []
                for (fid, is_ovr), (sig_bytes, master_idx, cell_fid, edid, base_fid) in local_sigs.items():
                    master_db_id, is_system = (None, None)
                    if is_ovr and master_idx is not None and master_idx in master_id_map:
                        master_db_id, is_system = master_id_map[master_idx]

                    insert_sigs.append((
                        comp_id,
                        fid,
                        sig_bytes.decode('ascii', errors='ignore'),
                        1 if is_ovr else 0,
                        master_db_id,
                        is_system,
                        cell_fid,
                        edid,
                        base_fid
                    ))
                cursor.executemany("""
                    INSERT OR IGNORE INTO Components_ESM_FormIDs (
                        Component_ID, FormID_Local, Sig, Is_Override, Master_Component_ID, Master_Is_System, Cell_FormID, EDID, Base_FormID
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, insert_sigs)

            # Dummy-FormIDs
            if dummy_records:
                insert_dummies = [(comp_id, fid, sig_str, dtype) for fid, sig_str, dtype in dummy_records]
                cursor.executemany("""
                    INSERT OR IGNORE INTO Components_ESM_Dummies (Component_ID, FormID_Local, Sig, Dummy_Type)
                    VALUES (?, ?, ?, ?)
                """, insert_dummies)

            # Locations
            if locations:
                insert_locs = [(comp_id, loc['form_id_local'], loc['form_id_keyword']) for loc in locations]
                cursor.executemany("""
                    INSERT OR IGNORE INTO Components_ESM_LCTN (Component_ID, FormID_Local, FormID_Keyword)
                    VALUES (?, ?, ?)
                """, insert_locs)

            # Zell-Location-Referenzen
            if cell_locations:
                insert_cells = [(comp_id, cl['cell_form_id'], cl['form_id_lctn'], cl.get('is_pack_in', 0)) for cl in cell_locations]
                cursor.executemany("""
                    INSERT OR IGNORE INTO Components_ESM_CELL_LCTN (Component_ID, Cell_FormID, FormID_LCTN, Is_PackIn)
                    VALUES (?, ?, ?, ?)
                """, insert_cells)

            # Requirements (Masterfiles) aus dem ESM-Header
            cursor.execute("SELECT Mod_ID FROM Mods_Components WHERE Component_ID = ?", (comp_id,))
            mod_row = cursor.fetchone()
            if mod_row:
                mod_id = mod_row[0]
                if mod_id not in cleared_mods:
                    cursor.execute("DELETE FROM Mods_Requirements_Masterfile_List WHERE ID_Mod = ?", (mod_id,))
                    cleared_mods.add(mod_id)

                masters = get_masters_list(filepath)
                if masters:
                    insert_reqs = [(mod_id, m) for m in masters if m.lower() != file_name.lower()]
                    if insert_reqs:
                        cursor.executemany("""
                            INSERT OR IGNORE INTO Mods_Requirements_Masterfile_List (ID_Mod, Masterfile)
                            VALUES (?, ?)
                        """, insert_reqs)
            conn.commit()

            # Teil 3: Transaktions-Siegel & Filedate_Last_Check unter FK = ON
            set_foreign_keys(conn, True)
            cursor.execute("""
                UPDATE Components 
                SET Filedate_Last_Check = ?
                WHERE ID = ?
            """, (mtime_str, comp_id))
            conn.commit()
            reporter.finish()

    # -------------------------------------------------------------
    # Semantische Unter-Pipeline gemäß Regel 7 (ai-manifest.md)
    # -------------------------------------------------------------
    MOD_SCAN_SUBSTEPS = [
        (1, _tr(1143), _substep_cleanup_orphans),  # Integritätsprüfung & Bereinigung verwaister Daten (FK = ON)
        (2, _tr(1144), _substep_detect_pending),  # Ermittlung zu aktualisierender Mod-Masterfiles & Casing-Abgleich
        (3, _tr(1145), _substep_bulk_ingest_and_seal),  # Performante Bulk-Ingestion (FK = OFF) & Transaktions-Siegelung (FK = ON)
    ]

    conn = get_db_connection()
    conn.execute("PRAGMA synchronous = NORMAL;")
    cursor = conn.cursor()
    try:
        pending_components = []
        for sub_id, sub_name, sub_func in MOD_SCAN_SUBSTEPS:
            full_step_id = f"{step_id}.{sub_id}"
            sub_start = time.time()
            log_msg(_tr_fmt(1146, step_id=full_step_id, step_name=sub_name))  #   -> Schritt {step_id}: {step_name}...
            if sub_id == 1:
                sub_func(conn, cursor, full_step_id, sub_name)
            elif sub_id == 2:
                pending_components = sub_func(conn, cursor, full_step_id, sub_name)
            elif sub_id == 3:
                sub_func(conn, cursor, pending_components, full_step_id, sub_name)
            sub_dur = time.time() - sub_start
            log_msg(_tr_fmt(1147, step_id=full_step_id, dur=sub_dur))  #      [Schritt {step_id} abgeschlossen in {dur:.2f}s]
    except Exception as e:
        if conn:
            try:
                set_foreign_keys(conn, True)
                conn.rollback()
            except Exception:
                pass
        log_msg(_tr_fmt(1148, err=str(e)))  # FEHLER beim Scannen der Mod-Masterfiles: {err}
        raise
    finally:
        if conn:
            conn.close()


def _step_assign_header_requirements(context, step_id, step_name):
    """Schritt 5: Abgleich und Zuweisung automatischer Header-Abhängigkeiten in Mods_Requirements."""
    assign_header_requirements(context["log_msg"])


def _step_vacuum_and_optimize(context, step_id, step_name):
    """Schritt 6: Datenbank-Wartung & Reorganisation (Bedarfsgesteuertes VACUUM / Optimize)."""
    log_msg = context["log_msg"]
    deleted_count = context.get("deleted_records_count", 0)
    force_full = context.get("force_full_scan", False)
    VACUUM_THRESHOLD = 50000

    conn = context.get("conn")
    own_conn = False
    if conn is None:
        conn = get_db_connection()
        own_conn = True

    try:
        # Sicherstellen, dass keine Transaktion offen ist, damit VACUUM und PRAGMAs greifen
        if conn.in_transaction:
            conn.commit()

        if force_full or deleted_count >= VACUUM_THRESHOLD:
            reason = _tr(1149) if force_full else _tr_fmt(1150, deleted_count=deleted_count, threshold=VACUUM_THRESHOLD)  # Vollständiger Scan erzwungen / Schwellenwert überschritten (...)
            log_msg(_tr_fmt(1151, reason=reason))  #   -> [VACUUM] Führe physische Datenbankreorganisation durch ({reason})...
            v_start = time.time()
            set_foreign_keys(conn, True)
            conn.execute("VACUUM;")
            conn.execute("PRAGMA optimize;")
            dur = time.time() - v_start
            log_msg(_tr_fmt(1152, dur=dur))  #   -> [VACUUM] Reorganisation und Speicherfreigabe erfolgreich abgeschlossen in {dur:.2f}s.
        else:
            conn.execute("PRAGMA optimize;")
            log_msg(_tr_fmt(1153, deleted_count=deleted_count, threshold=VACUUM_THRESHOLD))  #   -> [OPTIMIZE] Keine signifikante Fragmentierung (...). Query-Planer optimiert.
    except Exception as e:
        log_msg(_tr_fmt(1154, err=e))  # WARNUNG bei Datenbank-Wartung (VACUUM/Optimize): {err}
    finally:
        if own_conn and conn:
            conn.close()


def run_local_check(log_signal, force_full_scan: bool = False):
    """
    Hauptsteuerungs-Pipeline für Starfield Get Data:
    Liest Spieldateien, Kataloge und Plugins ein, synchronisiert die Datenbank
    und führt binäre ESM-Scans durch.
    Gesteuert über eine semantische Funktionstabelle gemäß Regel 7 (ai-manifest.md).
    """
    write_log_header(GET_DATA_LOG_FILE, "Starfield_Get_Data")
    def log_msg(msg):
        if log_signal:
            if hasattr(log_signal, "emit"):
                log_signal.emit(msg)
            elif callable(log_signal):
                log_signal(msg)
        else:
            print(msg)
        write_to_log(msg)

    start_dt = datetime.datetime.now()
    record_script_start("Starfield_Get_Data.py", start_dt)
    main_log = logging.getLogger("Starfield_LOH")
    conn = None
    context = None
    with ScopedTranslations(["Starfield_Get_Data", "tbl_Components_System_Names"]) as tr_gd:
        _scoped_tr_local.tr = tr_gd
        try:
            main_log.info(_tr_fmt(1155, log_file=GET_DATA_LOG_FILE))  # Prozess 'Starfield Get Data' gestartet. Detailliertes Protokoll: {log_file}
            log_msg(_tr(1156))  # --- Neuer Starfield Check Prozess gestartet (Datenbank-Aktualisierung) ---
            if force_full_scan:
                log_msg(_tr(1157))  # -> [HINWEIS] Vollständiges Einlesen erzwungen: Filterung auf unveränderte Dateien deaktiviert.

            context = {
                "log_msg": log_msg,
                "log_signal": log_signal,
                "force_full_scan": force_full_scan,
                "backup_dir": BACKUPS_GET_DATA_DIR,
                "plugins_backup_path": os.path.join(BACKUPS_GET_DATA_DIR, "Plugins.txt"),
                "catalog_backup_path": os.path.join(BACKUPS_GET_DATA_DIR, "ContentCatalog.txt"),
                "catalog_mapping": {},
                "processed_count": 0,
                "new_mods_count": 0,
                "update_mods_count": 0,
                "deleted_records_count": 0,
                "conn": None,
            }

            # -------------------------------------------------------------
            # Semantische Haupt-Pipeline gemäß Regel 7 (ai-manifest.md)
            # -------------------------------------------------------------
            GET_DATA_PIPELINE_STEPS = [
                (1, _tr(1158), _step_backup_and_catalog),  # Dateisicherung & Metadaten-Mapping
                (2, _tr(1159), _step_sync_plugins_and_mods),  # Synchronisation von Plugins & Mod-Katalog
                (3, _tr(1160), _step_scan_system_components),  # Scan der offiziellen System-Masterfiles
                (4, _tr(1161), _step_scan_mod_components),  # Dreiphasen-Scan der Mod-Komponenten
                (5, _tr(1162), _step_assign_header_requirements),  # Zuweisung von Mod-Abhängigkeiten (Header Requirements)
                (6, _tr(1163), _step_vacuum_and_optimize),  # Datenbank-Wartung & Reorganisation (Bedarfsgesteuertes VACUUM / Optimize)
            ]

            # Performance-Modus für die Gesamtdatenbank aktivieren
            conn = get_db_connection()
            enable_db_performance_mode(conn)
            context["conn"] = conn

            for step_id, step_name, step_func in GET_DATA_PIPELINE_STEPS:
                step_start = datetime.datetime.now()
                log_msg("\n" + _tr_fmt(1164, step_id=step_id, step_name=step_name))  # [{step_id}] Starte Schritt {step_id}: {step_name}...
                step_func(context, step_id, step_name)
                step_dur = (datetime.datetime.now() - step_start).total_seconds()
                log_msg(_tr_fmt(1165, step_id=step_id, dur=step_dur))  #    [Schritt {step_id} abgeschlossen in {dur:.2f}s]

            log_msg("\n" + _tr(1166))  # Zusammenfassung:
            log_msg(_tr_fmt(1167, count=context['processed_count']))  # - {count} aktivierte Masterfiles (.esm) in Plugins.txt gelesen.
            log_msg(_tr_fmt(1168, count=context['new_mods_count']))  # - {count} neue Mods importiert.
            log_msg(_tr_fmt(1169, count=context['update_mods_count']))  # - {count} bestehende Mods verarbeitet.
            log_msg(_tr_fmt(1170, count=context.get('deleted_records_count', 0)))  # - {count:,} Datensätze bereinigt/aktualisiert.
            log_msg("\n" + _tr(1171) + "\n")  # Prozess erfolgreich abgeschlossen.
            record_script_end("Starfield_Get_Data.py", datetime.datetime.now())
            main_log.info(_tr_fmt(1172, processed=context['processed_count'], new_mods=context['new_mods_count'], updated_mods=context['update_mods_count'], deleted=context.get('deleted_records_count', 0)))  # Prozess 'Starfield Get Data' erfolgreich abgeschlossen (...)
            return True

        except Exception as e:
            import traceback
            log_msg(_tr_fmt(1173, err=str(e)))  # KRITISCHER FEHLER im Skript: {err}
            log_msg(traceback.format_exc())
            main_log.error(_tr_fmt(1174, err=str(e)))  # Prozess 'Starfield Get Data' mit Fehlern beendet: {err}
            return False
        finally:
            if conn:
                restore_db_default_mode(conn)
                conn.close()
            _scoped_tr_local.tr = None


if __name__ == '__main__':
    class ConsoleSignal:
        def emit(self, msg):
            print(msg)
    run_local_check(ConsoleSignal())
