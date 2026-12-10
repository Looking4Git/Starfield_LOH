"""
Starfield LOH – LOOT_Fetch
Abruf der offiziellen LOOT-Masterlist für Starfield und Abgleich aktiver Mods zur Ermittlung von LOH-Kategorien.

Dokumentation: Documentation/LOOT_Fetch_Documentation.md
"""

import os
import sys
import re
import argparse
import urllib.request
import sqlite3
import logging
import threading
from contextlib import contextmanager
from datetime import datetime
from typing import Dict, List, Optional, Tuple, Any

# Projekt-Wurzelverzeichnis zum sys.path hinzufügen
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from Structure.Database import (
    get_db_connection,
    ensure_mods_category_loot_schema,
    record_script_start,
    record_script_end,
)
from Structure.Language_Manager import ScopedTranslations

_scoped_tr_local = threading.local()


@contextmanager
def _ensure_scoped_tr():
    """Stellt bei Standalone-Aufrufen ohne run_loot_fetch einmalig einen ScopedTranslations-Kontext bereit."""
    if getattr(_scoped_tr_local, "tr", None) is not None:
        yield _scoped_tr_local.tr
        return
    with ScopedTranslations(["LOOT_Fetch", "tbl_Categories_LOH"]) as tr_loot:
        _scoped_tr_local.tr = tr_loot
        try:
            yield tr_loot
        finally:
            _scoped_tr_local.tr = None


def _tr(node_id: int) -> str:
    tr_obj = getattr(_scoped_tr_local, "tr", None)
    if tr_obj is None:
        return f"*NA*({node_id})"
    return tr_obj.tr(node_id)


def _tr_fmt(node_id: int, **kwargs) -> str:
    tr_obj = getattr(_scoped_tr_local, "tr", None)
    if tr_obj is None:
        return f"*NA*({node_id})"
    return tr_obj.tr_fmt(node_id, **kwargs)

LOOT_ONLINE_MASTERLIST_URL = "https://raw.githubusercontent.com/loot/starfield/master/masterlist.yaml"


def get_local_masterlist_paths() -> List[str]:
    """
    Gibt die möglichen Dateipfade zur lokalen LOOT-Masterlist für Starfield zurück
    (sowohl Standalone-LOOT als auch Vortex LOOT).
    """
    paths = []
    
    # 1. Standalone LOOT
    local_app_data = os.getenv('LOCALAPPDATA', '')
    if local_app_data:
        paths.append(os.path.join(local_app_data, 'LOOT', 'games', 'Starfield', 'masterlist.yaml'))
        
    # 2. Vortex LOOT Masterlist
    app_data = os.getenv('APPDATA', '')
    if app_data:
        paths.append(os.path.join(app_data, 'Vortex', 'starfield', 'masterlist', 'masterlist.yaml'))
        
    return paths


def load_masterlist_content(force_online: bool = False, log_fn=None) -> Tuple[str, str]:
    """
    Lädt den Inhalt der LOOT-Masterlist (lokal aus LOOT / Vortex oder online via GitHub).
    Gibt ein Tupel (Inhalt, Datenquelle) zurück.
    """
    def _log(msg):
        if log_fn:
            log_fn(msg)
        else:
            print(msg)

    with _ensure_scoped_tr():
        if not force_online:
            candidate_paths = [p for p in get_local_masterlist_paths() if os.path.exists(p) and os.path.getsize(p) > 0]
            if candidate_paths:
                candidate_paths.sort(key=lambda p: os.path.getmtime(p), reverse=True)
                chosen_path = candidate_paths[0]
                try:
                    with open(chosen_path, 'r', encoding='utf-8', errors='ignore') as f:
                        content = f.read()
                    return content, _tr_fmt(1195, path=chosen_path)  # Lokale Datei ({path})
                except Exception as e:
                    _log(_tr_fmt(1196, path=chosen_path, err=e))  # [WARNUNG] Lokale Datei {path} konnte nicht gelesen werden: {err}

        # Fallback / Online-Download
        _log(_tr_fmt(1197, url=LOOT_ONLINE_MASTERLIST_URL))  # [INFO] Lade aktuelle LOOT-Masterlist von GitHub ({url})...
        req = urllib.request.Request(
            LOOT_ONLINE_MASTERLIST_URL,
            headers={'User-Agent': 'Starfield-LOH-LOOT-Fetch/1.0'}
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                content = resp.read().decode('utf-8', errors='ignore')
            return content, _tr_fmt(1198, url=LOOT_ONLINE_MASTERLIST_URL)  # Online GitHub ({url})
        except Exception as e:
            raise RuntimeError(_tr_fmt(1199, err=e))  # LOOT-Masterlist konnte weder lokal noch online geladen werden: {err}


def parse_loot_masterlist(content: str) -> Dict[str, Dict[str, Any]]:
    """
    Parst die LOOT masterlist.yaml und extrahiert Plugins, Sektions-Header und Gruppen.
    """
    loot_plugins: Dict[str, Dict[str, Any]] = {}
    current_section = "Uncategorized"
    current_plugin: Optional[str] = None
    
    for line in content.splitlines():
        raw = line.strip()
        
        # 1. Sektions-Header erkennen (z. B. ###### Base Game Patches ######)
        sec_match = re.match(r'^######\s*(.*?)\s*######$', raw)
        if sec_match:
            current_section = sec_match.group(1).strip()
            continue
            
        # 2. Plugin-Eintrag erkennen (z. B. - name: 'StarfieldCommunityPatch.esm')
        if raw.startswith('- name:'):
            plugin_name = raw.replace('- name:', '').strip().strip("'\"")
            current_plugin = plugin_name
            loot_plugins[plugin_name] = {
                'name': plugin_name,
                'section': current_section,
                'group': None,
                'url_name': None,
            }
            continue
            
        # 3. Gruppen-Zugehörigkeit erkennen (z. B. group: *fixesGroup)
        if current_plugin and current_plugin in loot_plugins:
            if raw.startswith('group:'):
                group_val = raw.replace('group:', '').strip().lstrip('*')
                loot_plugins[current_plugin]['group'] = group_val
            elif raw.startswith('name:') and not loot_plugins[current_plugin]['url_name']:
                url_name_val = raw.replace('name:', '').strip().strip("'\"")
                loot_plugins[current_plugin]['url_name'] = url_name_val

    return loot_plugins


def get_loot_to_loh_mapping(cursor: sqlite3.Cursor) -> Tuple[Dict[str, int], Dict[int, str]]:
    """
    Erstellt ein relationales Mapping von LOOT-Sektionen und -Gruppen auf die IDs der Tabelle Categories_LOH.
    Anzeigenamen werden sprachabhängig über ID_Node aus ScopedTranslations aufgelöst.
    """
    with _ensure_scoped_tr():
        cursor.execute("SELECT ID, ID_Node FROM Categories_LOH")
        cat_rows = cursor.fetchall()
        id_to_name = {row[0]: _tr(row[1]) for row in cat_rows}  # Anzeigename der Kategorie aus tbl_Categories_LOH

    # Relationale Kategorie-IDs aus Categories_LOH
    bgs_id = 1
    bugfix_id = 2
    overhaul_id = 3
    quest_id = 4
    umgebung_id = 5
    staedte_id = 6
    gebaeude_id = 7
    spielerheime_id = 8
    pois_id = 9
    pflanzen_id = 10
    gameplay_id = 11
    npcs_id = 12
    texturen_id = 13
    licht_id = 14
    effekte_id = 15
    sound_id = 16
    interface_id = 17
    sortierung_id = 18
    tweaks_id = 19
    charakter_id = 20
    kleidung_id = 21
    waffen_id = 22
    crafting_id = 23
    schiffe_id = 24
    fahrzeuge_id = 25
    items_id = 26
    skins_id = 27
    remove_id = 28
    aussenposten_id = 30
    einrichtung_id = 31
    begleiter_id = 32
    kreaturen_id = 33
    
    section_mapping: Dict[str, int] = {
        # Bethesda / Offiziell
        'Official Game Files': bgs_id,
        'Official DLC': bgs_id,
        'Official BGS Creations': bgs_id,
        'Verified Creations': bgs_id,
        
        # Patches & Fixes
        'Base Game Patches': bugfix_id,
        '3RD Party Patches': bugfix_id,
        'Resources & Frameworks': bugfix_id,
        'Modding Tools - Resources': bugfix_id,
        'Modding Tools - Generated Files': tweaks_id,
        
        # Audio / Visual
        'AudioVisual': effekte_id,
        'AudioVisual - Animations & Physics': effekte_id,
        'AudioVisual - Models & Textures': texturen_id,
        'AudioVisual - Sound & Music': sound_id,
        'AudioVisual - Water': texturen_id,
        'AudioVisual - Weather & Lighting': licht_id,
        
        # Charakter & Aussehen
        'Character Appearance - Body,face & hair': charakter_id,
        'Character Appearance - Presets': charakter_id,
        'Character Appearance - Children': npcs_id,
        'Character Appearance - NPCs': npcs_id,
        
        # Akteure & Begegnungen
        'Encounters - Allies': begleiter_id,
        'Encounters - Enemies': kreaturen_id,
        'Encounters - Neutrals': npcs_id,
        
        # Welt & Umgebung
        'Environment, Landscape & Flora': umgebung_id,
        'Locations - New Lands': umgebung_id,
        'Locations - New Structures & Landmarks': pois_id,
        'Location - Overhauls': overhaul_id,
        'Locations - Player Homes': spielerheime_id,
        
        # Gameplay & Systeme
        'Gameplay': gameplay_id,
        'Gameplay - Character Classes & Races': charakter_id,
        'Gameplay - Combat': gameplay_id,
        'Gameplay - Abilities': gameplay_id,
        'Gameplay - Crafting & Harvesting': crafting_id,
        'Gameplay - Economy & Item Balance': tweaks_id,
        'Gameplay - Mount & Follower Managers': begleiter_id,
        'Gameplay - NPC Balance & Distribution': npcs_id,
        'Gameplay - NPC Behaviour & Dialogue': npcs_id,
        'Gameplay - Quests': quest_id,
        'Gameplay - Skills & Perks': tweaks_id,
        'Gameplay - User Interface': interface_id,
        'Gameplay - User Interface - Map markers': interface_id,
        'Gameplay - User Interface - Maps': interface_id,
        
        # Items & Ausrüstung
        'Items': items_id,
        
        # Gruppen-Mapping (Ergänzung / Fallback)
        'mainGroup': bgs_id,
        'bgsCreationsGroup': bgs_id,
        'bgsCreationsTrackersAllianceGroup': bgs_id,
        'bgsCreationsLateGroup': bgs_id,
        'verifiedCreationsGroup': bgs_id,
        'fixesGroup': bugfix_id,
        'earlyLoadersGroup': bugfix_id,
        'lowPriorityGroup': tweaks_id,
        'coreGroup': overhaul_id,
        'highPriorityGroup': overhaul_id,
        'lateLoadersGroup': tweaks_id,
        'dynamicPatchGroup': bugfix_id,
        'lateChangesGroup': bugfix_id,
    }
    
    return section_mapping, id_to_name


def match_plugin_in_loot(component_file: str, loot_plugins: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """
    Prüft, ob eine Masterfile-Komponente in der LOOT-Datenbank existiert (exakter Name oder Regex-Muster).
    """
    comp_file_lower = component_file.lower()
    
    # 1. Direkter exakter Match (Case-Insensitive)
    for lp_name, lp_data in loot_plugins.items():
        if lp_name.lower() == comp_file_lower:
            return lp_data
            
    # 2. Regex-basierter Match für LOOT-Muster wie .es[mp] oder (blueprintships-)?sfta0[1-6]\.esm
    for lp_name, lp_data in loot_plugins.items():
        if any(c in lp_name for c in ['[', ']', '(', ')', '?', '*']):
            try:
                pattern = '^' + lp_name.replace(r'\[mp\]', r'[mp]').replace(r'\.es', r'\.es') + '$'
                if re.match(pattern, component_file, re.IGNORECASE):
                    return lp_data
            except Exception:
                pass
                
    return None


def run_loot_fetch(log_signal=None, force_online: bool = False) -> bool:
    """
    Hauptfunktion des LOOT-Fetchers.
    Lädt die Masterlist, gleicht alle aktiven Mods ab und speichert die Ergebnisse in Mods_Category_LOOT.
    """
    def log(msg):
        if log_signal and hasattr(log_signal, "emit"):
            log_signal.emit(msg)
        elif callable(log_signal):
            log_signal(msg)
        else:
            print(msg)

    start_dt = datetime.now()
    record_script_start("LOOT_Fetch.py", start_dt)

    with ScopedTranslations(["LOOT_Fetch", "tbl_Categories_LOH"]) as tr_loot:
        _scoped_tr_local.tr = tr_loot
        conn = None
        try:
            log(_tr(1200))  # --- Starfield LOOT Fetch gestartet ---

            # 1. LOOT-Masterlist laden
            try:
                content, source_desc = load_masterlist_content(force_online=force_online, log_fn=log)
                log(_tr_fmt(1201, source=source_desc))  # [QUELLE] Masterlist geladen aus: {source}
            except Exception as e:
                log(_tr_fmt(1202, err=e))  # [FEHLER] Masterlist konnte nicht geladen werden: {err}
                record_script_end("LOOT_Fetch.py", datetime.now())
                return False

            loot_plugins = parse_loot_masterlist(content)
            log(_tr_fmt(1203, count=len(loot_plugins)))  # [INFO] LOOT-Plugins in Masterlist erfasst: {count}

            conn = get_db_connection()
            ensure_mods_category_loot_schema(conn)
            cursor = conn.cursor()

            # 2. Kategorie-Mapping aufbauen
            section_mapping, id_to_name = get_loot_to_loh_mapping(cursor)

            # 3. Alle aktiven Mods und deren Masterfile-Komponenten abfragen
            query = """
                SELECT 
                    m.ID AS Mod_ID,
                    m.Name_Online,
                    m.Name_ContentCatalog,
                    c.ID AS Component_ID,
                    c.File AS Component_File
                FROM Mods m
                JOIN Mods_Components mc ON m.ID = mc.Mod_ID
                JOIN Components c ON mc.Component_ID = c.ID
                WHERE m.State = 1 AND c.Is_Masterfile > 0
                ORDER BY m.ID, c.ID
            """
            cursor.execute(query)
            rows = cursor.fetchall()

            mods_dict: Dict[int, Dict[str, Any]] = {}
            for r in rows:
                m_id = r['Mod_ID']
                if m_id not in mods_dict:
                    mods_dict[m_id] = {
                        'Mod_ID': m_id,
                        'Name': r['Name_Online'] or r['Name_ContentCatalog'] or f"Mod {m_id}",
                        'Components': []
                    }
                mods_dict[m_id]['Components'].append({
                    'Component_ID': r['Component_ID'],
                    'File': r['Component_File']
                })

            log(_tr_fmt(1204, count=len(mods_dict)))  # [ANALYSE] Aktive installierte Mods mit Masterfiles: {count}

            stat_matched = 0
            stat_unmatched = 0
            stat_unmapped = 0

            to_save: List[Tuple[int, int]] = []

            for mod_id, mod in mods_dict.items():
                matched_loot_info = None
                matched_comp_file = ""

                for comp in mod['Components']:
                    comp_file = comp['File']
                    loot_match = match_plugin_in_loot(comp_file, loot_plugins)
                    if loot_match:
                        matched_loot_info = loot_match
                        matched_comp_file = comp_file
                        break

                if matched_loot_info:
                    sec = matched_loot_info.get('section', 'Uncategorized')
                    grp = matched_loot_info.get('group')

                    target_cat_id = section_mapping.get(sec)
                    if target_cat_id is None and grp:
                        target_cat_id = section_mapping.get(grp)

                    if target_cat_id is not None:
                        stat_matched += 1
                        target_cat_name = id_to_name.get(target_cat_id, f"ID:{target_cat_id}")
                        to_save.append((mod_id, target_cat_id))
                        log(f"  [LOOT] Mod #{mod_id} '{mod['Name'][:30]}' -> {target_cat_name} ({sec})")
                    else:
                        stat_unmapped += 1
                        log(_tr_fmt(1205, mod_id=mod_id, mod_name=mod['Name'][:30], sec=sec))  #   [HINWEIS] Mod #{mod_id} '{mod_name}' in LOOT gefunden ({sec}), aber kein LOH-Mapping hinterlegt.
                else:
                    stat_unmatched += 1

            # 4. In die Tabelle Mods_Category_LOOT schreiben
            cursor.execute("DELETE FROM Mods_Category_LOOT")
            cursor.executemany(
                "INSERT INTO Mods_Category_LOOT (ID_Mod, Category_LOH_ID) VALUES (?, ?)",
                to_save
            )
            conn.commit()

            log("\n" + _tr(1206))  # --- LOOT-Abgleich abgeschlossen ---
            log(_tr_fmt(1207, count=len(mods_dict)))  #   Analysierte aktive Mods: {count}
            log(_tr_fmt(1208, count=stat_matched))  #   In LOOT zugeordnet & gespeichert: {count}
            log(_tr_fmt(1209, count=stat_unmatched))  #   Nicht in LOOT: {count}
            if stat_unmapped > 0:
                log(_tr_fmt(1210, count=stat_unmapped))  #   Ohne LOH-Kategorie-Mapping: {count}
            log(_tr(1211))  #   Tabelle 'Mods_Category_LOOT' erfolgreich aktualisiert.

            record_script_end("LOOT_Fetch.py", datetime.now())
            return True
        except Exception as e:
            log(_tr_fmt(1212, err=e))  # [KRITISCHER FEHLER] {err}
            record_script_end("LOOT_Fetch.py", datetime.now())
            return False
        finally:
            if conn:
                conn.close()
            _scoped_tr_local.tr = None


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Starfield LOH LOOT Fetcher")
    parser.add_argument("--force-online", action="store_true", help="Erzwingt Download von GitHub anstelle lokaler Dateien")
    args = parser.parse_args()
    
    success = run_loot_fetch(force_online=args.force_online)
    sys.exit(0 if success else 1)
