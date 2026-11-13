"""
Starfield LOH – Starfield_Profile_Activation
Aktivierung von Mod-Profilen und transaktionssicheres Schreiben der resultierenden Plugins.txt.

Dokumentation: Documentation/Starfield_LoadOrder_Modules_Documentation.md
"""

import os
import shutil
import logging
from Structure.Paths import STARFIELD_PLUGINS_PATH, STARFIELD_LOCAL_DIR
from Structure.Database import get_load_order
from Structure.LOH_Backup_Manager import prepare_backup_directory
from Structure.Language_Manager import tr_status, tr_status_fmt

HEADER_LINES = [
    "# This file is used by Starfield to keep track of your downloaded content.\n",
    "# Please do not modify this file.\n"
]


def create_plugins_backup(backup_target_dir: str) -> tuple[bool, str]:
    """
    Unterfunktion 1: Backup erstellen.
    Sichert die aktuelle Plugins.txt aus dem Starfield-Verzeichnis als Plugins_Original.txt
    im Sicherungsordner ab.
    """
    original_target_path = os.path.join(backup_target_dir, "Plugins_Original.txt")
    
    if not os.path.exists(STARFIELD_PLUGINS_PATH):
        logging.warning(tr_status_fmt(485, path=STARFIELD_PLUGINS_PATH))  # Keine bestehende Plugins.txt gefunden; erstelle leeres Original-Backup
        try:
            with open(original_target_path, "w", encoding="utf-8") as f:
                f.write("# Keine vorherige Plugins.txt vorhanden (Neuinstallation/Erststart)\n")
            return True, tr_status(486)  # Keine vorherige Plugins.txt vorhanden
        except Exception as e:
            return False, tr_status_fmt(487, err=e)  # Konnte Fallback-Backup nicht anlegen

    try:
        shutil.copy2(STARFIELD_PLUGINS_PATH, original_target_path)
        logging.info(tr_status_fmt(488, path=original_target_path))  # Sicherheitskopie erfolgreich erstellt
        return True, original_target_path
    except Exception as e:
        err_msg = tr_status_fmt(489, err=e)  # Fehler beim Erstellen des Backups von Plugins.txt
        logging.error(err_msg)
        return False, err_msg


def build_new_plugins_file(profile_id: int, target_file_path: str) -> tuple[bool, str]:
    """
    Unterfunktion 2: Neue Plugins-Datei aufbauen.
    Liest die Ladereihenfolge des Profils für installierte Mods aus der Datenbank aus.
    Schreibt den offiziellen Bethesda-Header und die Komponenten:
    - Is_Active == 1: mit führendem Asterisk (*file.esm)
    - Is_Active == 0: ohne Asterisk (file.esm) gemäß Option A (Starfield-Standard)
    """
    try:
        load_order = get_load_order(profile_id)
        if not load_order:
            logging.warning(tr_status_fmt(490, profile_id=profile_id))  # Keine Ladereihenfolge-Einträge für Profil gefunden

        with open(target_file_path, "w", encoding="utf-8") as f:
            f.writelines(HEADER_LINES)
            
            written_count = 0
            for item in load_order:
                comp_file = item.get("Component_File")
                if not comp_file:
                    continue
                
                is_active = item.get("Is_Active", 1)
                prefix = "*" if is_active == 1 else ""
                f.write(f"{prefix}{comp_file.strip()}\n")
                written_count += 1

        logging.info(tr_status_fmt(491, path=target_file_path, count=written_count))  # Neue Plugins-Datei erfolgreich aufgebaut
        return True, tr_status_fmt(492, count=written_count)  # {count} Plugins geschrieben
    except Exception as e:
        err_msg = tr_status_fmt(493, err=e)  # Fehler beim Erstellen der neuen Plugins-Datei
        logging.error(err_msg)
        return False, err_msg


def deploy_plugins_file(new_plugins_path: str) -> tuple[bool, str]:
    """
    Unterfunktion 3: Datei einspielen.
    Kopiert die neu aufgebaute Plugins-Datei atomar/sicher als Plugins.txt
    in das Starfield-Verzeichnis und prüft die Integrität.
    """
    if not os.path.exists(new_plugins_path):
        return False, tr_status_fmt(494, path=new_plugins_path)  # Quelldatei nicht gefunden

    try:
        # Sicherstellen, dass das Starfield-Zielverzeichnis existiert
        if not os.path.exists(STARFIELD_LOCAL_DIR):
            os.makedirs(STARFIELD_LOCAL_DIR, exist_ok=True)

        shutil.copy2(new_plugins_path, STARFIELD_PLUGINS_PATH)

        # Validierung: Datei muss existieren und gleiche Größe haben
        if not os.path.exists(STARFIELD_PLUGINS_PATH):
            return False, tr_status(495)  # Zieldatei Plugins.txt nach Kopieren nicht auffindbar

        src_size = os.path.getsize(new_plugins_path)
        dst_size = os.path.getsize(STARFIELD_PLUGINS_PATH)
        if src_size != dst_size:
            return False, tr_status_fmt(496, src_size=src_size, dst_size=dst_size)  # Dateigrößen stimmen nicht überein

        logging.info(tr_status_fmt(497, path=STARFIELD_PLUGINS_PATH))  # Plugins.txt erfolgreich eingespielt
        return True, tr_status(498)  # Erfolgreich eingespielt
    except Exception as e:
        err_msg = tr_status_fmt(499, err=e)  # Fehler beim Einspielen von Plugins.txt
        logging.error(err_msg)
        return False, err_msg


def activate_profile(profile_id: int, profile_name: str) -> tuple[bool, str, str]:
    """
    Zentrale Orchestrierung zur Aktivierung eines Profils:
    1. Erstellt und rotiert das Zeitstempel-Verzeichnis unter Data/Backups/Profile_Activation/JJJJ.MM.TT_HH.MM.SS.
    2. Schritt 1: Sichert den bisherigen Zustand als Plugins_Original.txt.
    3. Schritt 2: Baut die neue Plugins_New.txt aus den Profildaten auf.
    4. Schritt 3: Kopiert die neue Datei als Plugins.txt in das Starfield-Verzeichnis.
    Gibt (Erfolg, Meldung, Sicherungsordner) zurück.
    """
    logging.info(tr_status_fmt(500, profile_name=profile_name, profile_id=profile_id))  # Starte Profilaktivierung für Profil

    # 1. Sicherungsverzeichnis vorbereiten (inkl. 10er-Rotation)
    try:
        backup_dir = prepare_backup_directory("Profile_Activation", max_keep=10)
    except Exception as e:
        err_msg = tr_status_fmt(501, err=e)  # Konnte Sicherungsverzeichnis nicht vorbereiten
        logging.error(err_msg)
        return False, err_msg, ""

    # 2. Unterfunktion 1: Backup erstellen
    ok_backup, msg_backup = create_plugins_backup(backup_dir)
    if not ok_backup:
        return False, tr_status_fmt(502, msg=msg_backup), backup_dir  # Backup fehlgeschlagen

    # 3. Unterfunktion 2: Neue Plugins-Datei aufbauen
    new_plugins_file = os.path.join(backup_dir, "Plugins_New.txt")
    ok_build, msg_build = build_new_plugins_file(profile_id, new_plugins_file)
    if not ok_build:
        return False, tr_status_fmt(503, msg=msg_build), backup_dir  # Erstellung der neuen Ladereihenfolge fehlgeschlagen

    # 4. Unterfunktion 3: Datei einspielen
    ok_deploy, msg_deploy = deploy_plugins_file(new_plugins_file)
    if not ok_deploy:
        return False, tr_status_fmt(504, msg=msg_deploy), backup_dir  # Einspielen nach Starfield fehlgeschlagen

    success_msg = tr_status_fmt(505, profile_name=profile_name, backup_dir=backup_dir)  # Profil erfolgreich in Starfield aktiviert (+ Sicherungsordner)
    logging.info(success_msg)
    return True, success_msg, backup_dir
