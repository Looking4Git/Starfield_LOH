import os
import shutil
import json
import logging
from datetime import datetime
from PySide6.QtWidgets import QMessageBox
from PySide6.QtCore import Qt

from Structure.Paths import (
    APP_ROOT, DATABASE_DIR, LOGS_DIR, GRAPHICS_DIR, STYLE_DIR,
    DATA_DIR, resolve_path, to_storable_path, 
    set_setting, update_runtime_data_paths
)
from Structure.Language_Manager import tr_status, tr_status_fmt


PROCESS_STATE_FILE = os.path.join(APP_ROOT, ".loh_process_state.json")


def _set_dark_title_bar(window):
    """Aktiviert die dunkle Windows-Titelleiste für Dialogfenster."""
    try:
        import ctypes
        DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        set_window_attribute = ctypes.windll.dwmapi.DwmSetWindowAttribute
        hwnd = int(window.winId())
        rendering_policy = ctypes.c_int(1)
        set_window_attribute(
            hwnd,
            DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(rendering_policy),
            ctypes.sizeof(rendering_policy)
        )
    except Exception:
        pass


def save_process_state(process_type: str, details: dict):
    """Speichert den aktuellen Prozesszustand in .loh_process_state.json."""
    try:
        data = {
            "process_type": process_type,
            "details": details,
            "timestamp": datetime.now().isoformat()
        }
        with open(PROCESS_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logging.error(tr_status_fmt(1504, err=e))  # Prozess-Statusdatei nicht schreibbar


def get_process_state() -> dict | None:
    """Liest den aktuellen Prozesszustand aus .loh_process_state.json, falls vorhanden."""
    if not os.path.exists(PROCESS_STATE_FILE):
        return None
    try:
        with open(PROCESS_STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logging.error(tr_status_fmt(1505, err=e))  # Prozess-Statusdatei nicht lesbar
        return None


def clear_process_state():
    """Entfernt die Prozess-Statusdatei nach erfolgreichem oder abgebrochenem Lauf."""
    if os.path.exists(PROCESS_STATE_FILE):
        try:
            os.remove(PROCESS_STATE_FILE)
        except Exception as e:
            logging.error(tr_status_fmt(1506, err=e))  # Prozess-Statusdatei nicht löschbar


def safe_remove_directory(target_dir: str) -> tuple[bool, str]:
    """
    Löscht ein Verzeichnis sicher mit strengen Schutzschranken.
    Verhindert das versehentliche Löschen von Systempfaden, APP_ROOT oder DATABASE_DIR.
    """
    if not target_dir or not str(target_dir).strip():
        return False, tr_status(1507)  # Pfad ist leer

    norm_target = os.path.normpath(os.path.abspath(target_dir))
    
    # Schutzschranken definieren
    forbidden_paths = [
        os.path.normpath(os.path.abspath(APP_ROOT)),
        os.path.normpath(os.path.abspath(DATABASE_DIR)),
        os.path.normpath(os.path.abspath(LOGS_DIR)),
        os.path.normpath(os.path.abspath(GRAPHICS_DIR)),
        os.path.normpath(os.path.abspath(STYLE_DIR)),
    ]

    if norm_target in forbidden_paths:
        return False, tr_status_fmt(1508, path=norm_target)  # Sicherheitsfilter geschützter Ordner

    # Laufwerkswurzeln wie C:\ oder D:\ blockieren
    drive, rest = os.path.splitdrive(norm_target)
    if not rest.strip(r"\/"):
        return False, tr_status_fmt(1509, path=norm_target)  # Sicherheitsfilter Laufwerkswurzel

    if not os.path.exists(norm_target):
        return True, tr_status(1510)  # Verzeichnis existiert nicht

    if not os.path.isdir(norm_target):
        return False, tr_status_fmt(1511, path=norm_target)  # Pfad ist kein Verzeichnis

    try:
        shutil.rmtree(norm_target)
        return True, tr_status_fmt(1512, path=norm_target)  # Verzeichnis erfolgreich bereinigt
    except Exception as e:
        return False, tr_status_fmt(1513, path=norm_target, err=e)  # Fehler beim Löschen des Verzeichnisses


def verify_directory_contents(src_dir: str, dst_dir: str) -> tuple[bool, str]:
    """
    Prüft rekursiv, ob alle Ordner und Dateien aus src_dir in dst_dir vorhanden sind,
    die Dateigrößen exakt übereinstimmen und die erforderlichen LOH-Unterordner existieren.
    """
    if not os.path.exists(src_dir):
        return False, tr_status_fmt(1514, path=src_dir)  # Quellverzeichnis existiert nicht
    if not os.path.exists(dst_dir):
        return False, tr_status_fmt(1515, path=dst_dir)  # Zielverzeichnis existiert nicht

    file_count = 0
    dir_count = 0

    for root, dirs, files in os.walk(src_dir):
        # 1. Alle Ordner abgleichen
        for d in dirs:
            src_sub = os.path.join(root, d)
            rel_dir = os.path.relpath(src_sub, src_dir)
            dst_sub = os.path.join(dst_dir, rel_dir)
            if not os.path.exists(dst_sub) or not os.path.isdir(dst_sub):
                return False, tr_status_fmt(1516, rel_dir=rel_dir)  # Verzeichnis fehlt im Ziel
            dir_count += 1

        # 2. Alle Dateien abgleichen
        for f in files:
            src_file = os.path.join(root, f)
            rel_path = os.path.relpath(src_file, src_dir)
            dst_file = os.path.join(dst_dir, rel_path)

            if not os.path.exists(dst_file):
                return False, tr_status_fmt(1517, rel_path=rel_path)  # Datei fehlt im Zielverzeichnis

            try:
                src_size = os.path.getsize(src_file)
                dst_size = os.path.getsize(dst_file)
                if src_size != dst_size:
                    return False, tr_status_fmt(1518, rel_path=rel_path, src_size=src_size, dst_size=dst_size)  # Dateigröße weicht ab
            except Exception as e:
                return False, tr_status_fmt(1519, rel_path=rel_path, err=e)  # Fehler beim Größenabgleich
            file_count += 1

    # 3. Sicherstellen, dass die erforderlichen LOH-Basisordner im Ziel existieren
    for req in ["Mod_Images", "Backups"]:
        req_path = os.path.join(dst_dir, req)
        if not os.path.exists(req_path) or not os.path.isdir(req_path):
            return False, tr_status_fmt(1520, req=req)  # Erforderliches LOH-Unterverzeichnis fehlt

    return True, tr_status_fmt(1521, files=file_count, dirs=dir_count)  # Integrität erfolgreich verifiziert


def _perform_copy(src_dir: str, dst_dir: str) -> tuple[bool, str]:
    """
    Kopiert den gesamten Inhalt aus src_dir nach dst_dir (alle Benutzerdaten und LOH-Ordner)
    und garantiert, dass die erforderlichen Standardordner im Ziel existieren.
    """
    try:
        os.makedirs(dst_dir, exist_ok=True)
        if os.path.exists(src_dir):
            for item in os.listdir(src_dir):
                s_item = os.path.join(src_dir, item)
                d_item = os.path.join(dst_dir, item)
                if os.path.isdir(s_item):
                    shutil.copytree(s_item, d_item, dirs_exist_ok=True)
                elif os.path.isfile(s_item):
                    shutil.copy2(s_item, d_item)

        # Sicherstellen, dass die erforderlichen LOH-Basisordner immer vorhanden sind
        for sub in [
            "Mod_Images",
            "Backups",
            os.path.join("Backups", "Profile_Activation"),
            os.path.join("Backups", "Starfield_Mod_Update"),
            os.path.join("Backups", "LOH_Workspace"),
            os.path.join("Backups", "LOH_Workspace", "Starfield_Get_Data"),
            os.path.join("Backups", "LOH_Workspace", "Starfield_LoadOrder_Import"),
            os.path.join("Backups", "LOH_Workspace", "Starfield_Check_Deleted"),
            os.path.join("Backups", "LOH_Workspace", "Starfield_LoadOrder_Get_Data"),
            os.path.join("Backups", "LOH_Workspace", "Starfield_LoadOrder_Check")
        ]:
            os.makedirs(os.path.join(dst_dir, sub), exist_ok=True)

        return True, tr_status(1522)  # Dateien und Verzeichnisse erfolgreich kopiert
    except Exception as e:
        return False, tr_status_fmt(1523, err=e)  # Fehler beim Kopieren




def validate_data_path(target_path: str) -> tuple[bool, str]:
    """
    Prüft, ob der angegebene Pfad als Datenverzeichnis nutzbar ist (Existenz/Erstellbarkeit & Schreibrechte).
    Gibt (True, resolved_path) oder (False, Fehlermeldung) zurück.
    """
    if not target_path or not str(target_path).strip():
        return False, tr_status(1524)  # Der Pfad darf nicht leer sein

    try:
        resolved = resolve_path(target_path, "Data")
        os.makedirs(resolved, exist_ok=True)

        test_file = os.path.join(resolved, ".loh_write_test.tmp")
        try:
            with open(test_file, "w", encoding="utf-8") as f:
                f.write("LOH_TEST")
            if os.path.exists(test_file):
                os.remove(test_file)
        except Exception as write_err:
            return False, tr_status_fmt(1525, path=resolved, err=write_err)  # Keine Schreibrechte im Verzeichnis

        return True, resolved
    except Exception as e:
        return False, tr_status_fmt(1526, path=target_path, err=e)  # Ungültiger Pfad


def change_data_path(new_path: str, copy_existing_data: bool = True) -> tuple[bool, str]:
    """
    Zieht das Datenverzeichnis (Mod_Images und Backups) transaktional und sicher um:
    1. Validiert den Zielpfad.
    2. Schreibt das Prozess-Statusprotokoll (.loh_process_state.json).
    3. Kopiert vorhandene Daten.
    4. Führt eine lückenlose Integritätsprüfung durch.
    5. Aktualisiert Starfield_LOH_Settings.json und die aktiven Laufzeitpfade.
    6. Bereinigt das alte Quellverzeichnis.
    7. Entfernt das Prozess-Statusprotokoll.
    """
    valid, res_or_msg = validate_data_path(new_path)
    if not valid:
        return False, res_or_msg

    try:
        from Structure.Workers import is_any_worker_running, get_active_worker_descriptions
        if is_any_worker_running():
            active_names = ", ".join(get_active_worker_descriptions()) or tr_status(1527)  # Hintergrundprozess
            return False, tr_status_fmt(1528, active_names=active_names)  # Umzug wegen laufendem Prozess abgewiesen
    except Exception:
        pass

    resolved_new_dir = res_or_msg

    from Structure.Paths import DATA_DIR as current_data_dir

    if os.path.normpath(resolved_new_dir) == os.path.normpath(current_data_dir):
        return True, tr_status(1529)  # Datenverzeichnis entspricht bereits diesem Pfad

    logging.info(tr_status_fmt(1530, src=current_data_dir, dst=resolved_new_dir))  # Starte Umzug des Datenverzeichnisses

    # 1. Prozess-Status für Crash-Sicherheit protokollieren
    save_process_state("DATA_MIGRATION", {
        "source_path": current_data_dir,
        "target_path": resolved_new_dir
    })

    try:
        # 2. Daten kopieren (falls Quelldaten vorhanden sind)
        if copy_existing_data and os.path.exists(current_data_dir):
            copy_ok, copy_err = _perform_copy(current_data_dir, resolved_new_dir)
            if not copy_ok:
                # Rollback bei Kopiervorgangsfehler
                safe_remove_directory(resolved_new_dir)
                clear_process_state()
                return False, tr_status_fmt(1531, err=copy_err)  # Kopiervorgang fehlgeschlagen

            # 3. Integritätsprüfung vor dem Umschalten und Löschen
            verify_ok, verify_msg = verify_directory_contents(current_data_dir, resolved_new_dir)
            if not verify_ok:
                # Rollback bei Integritätsfehler
                safe_remove_directory(resolved_new_dir)
                clear_process_state()
                return False, tr_status_fmt(1532, err=verify_msg)  # Integritätsprüfung fehlgeschlagen

        # 4. Speichern in Starfield_LOH_Settings.json
        storable_val = to_storable_path(resolved_new_dir)
        set_setting("paths", "LOH_data", storable_val)

        # 5. Laufzeitpfade aktualisieren
        update_runtime_data_paths(storable_val)

        # 6. Altes Quellverzeichnis sicher bereinigen
        cleanup_note = ""
        if copy_existing_data and os.path.exists(current_data_dir):
            rem_ok, rem_msg = safe_remove_directory(current_data_dir)
            if not rem_ok:
                logging.warning(tr_status_fmt(1533, msg=rem_msg))  # Altes Quellverzeichnis nicht vollständig löschbar
                cleanup_note = tr_status_fmt(1534, path=current_data_dir)  # Hinweis auf manuelle Bereinigung

        # 7. Prozess-Status entfernen
        clear_process_state()

        msg = tr_status_fmt(1535, resolved=resolved_new_dir, storable=storable_val, cleanup_note=cleanup_note)  # Datenverzeichnis erfolgreich umgezogen
        logging.info(msg)
        return True, msg

    except Exception as e:
        err_msg = tr_status_fmt(1536, err=e)  # Unerwarteter Fehler beim Umzug
        logging.error(err_msg)
        # Rollback im Ausnahmefall
        safe_remove_directory(resolved_new_dir)
        clear_process_state()
        return False, err_msg


def handle_interrupted_processes(parent_widget=None) -> bool:
    """
    Zentraler Startup-Handler für unterbrochene Prozesse in Starfield LOH.
    Prüft .loh_process_state.json und führt für unterbrochene Daten-Migrationen
    einen geführten Wiederherstellungsdialog ('Abschließen' vs. 'Abbrechen') aus.
    """
    state = get_process_state()
    if not state:
        return True

    process_type = state.get("process_type")
    if process_type != "DATA_MIGRATION":
        return True

    details = state.get("details", {})
    src = details.get("source_path")
    dst = details.get("target_path")

    if not src or not dst:
        clear_process_state()
        return True

    msg_box = QMessageBox(parent_widget)
    msg_box.setWindowTitle(tr_status(1537))  # Unterbrochener Vorgang erkannt
    msg_box.setText(tr_status_fmt(1538, src=src, dst=dst))  # Hinweistext für unterbrochenen Umzug
    msg_box.setIcon(QMessageBox.Icon.Warning)
    msg_box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    
    btn_complete = msg_box.button(QMessageBox.StandardButton.Yes)
    btn_cancel = msg_box.button(QMessageBox.StandardButton.No)
    if btn_complete:
        btn_complete.setText(tr_status(1539))  # Schaltfläche Abschließen
    if btn_cancel:
        btn_cancel.setText(tr_status(1540))  # Schaltfläche Abbrechen

    _set_dark_title_bar(msg_box)
    ret = msg_box.exec()

    if ret == QMessageBox.StandardButton.Yes:
        # Option Abschließen: Ziel bereinigen, komplett neu kopieren, verifizieren, Quelle löschen
        logging.info(tr_status(1541))  # Recovery-Protokoll Abschließen gewählt
        safe_remove_directory(dst)

        copy_ok, copy_err = _perform_copy(src, dst)
        if not copy_ok:
            safe_remove_directory(dst)
            clear_process_state()
            _show_alert(parent_widget, tr_status(1542),  # Titel Fehler bei Wiederherstellung
                        tr_status_fmt(1543, err=copy_err, src=src),  # Text Kopierfehler bei Wiederherstellung
                        QMessageBox.Icon.Critical)
            return False

        verify_ok, verify_err = verify_directory_contents(src, dst)
        if not verify_ok:
            safe_remove_directory(dst)
            clear_process_state()
            _show_alert(parent_widget, tr_status(1544),  # Titel Integritätsfehler
                        tr_status_fmt(1545, err=verify_err, src=src),  # Text Integritätsfehler bei Wiederherstellung
                        QMessageBox.Icon.Critical)
            return False

        # Einstellungen auf Zielpfad umschalten
        storable = to_storable_path(dst)
        set_setting("paths", "LOH_data", storable)
        update_runtime_data_paths(storable)

        # Altes Quellverzeichnis bereinigen
        safe_remove_directory(src)
        clear_process_state()

        _show_alert(parent_widget, tr_status(1546),  # Titel Wiederherstellung erfolgreich
                    tr_status_fmt(1547, dst=dst),  # Text Wiederherstellung erfolgreich
                    QMessageBox.Icon.Information)
        return True

    else:
        # Option Abbrechen: Angefangenen Zielordner löschen, Quelle unverändert aktiv lassen
        logging.info(tr_status(1548))  # Recovery-Protokoll Abbrechen gewählt
        safe_remove_directory(dst)
        clear_process_state()

        _show_alert(parent_widget, tr_status(1549),  # Titel Umzug abgebrochen
                    tr_status_fmt(1550, src=src),  # Text Umzug abgebrochen
                    QMessageBox.Icon.Information)
        return True


def _show_alert(parent, title: str, text: str, icon: QMessageBox.Icon):
    """Hilfsfunktion für modalen Dark-Mode-Dialog mit deutscher Beschriftung."""
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setText(text)
    box.setIcon(icon)
    box.setStandardButtons(QMessageBox.StandardButton.Ok)
    btn_ok = box.button(QMessageBox.StandardButton.Ok)
    if btn_ok:
        btn_ok.setText("OK")
    _set_dark_title_bar(box)
    box.exec()
