"""
Starfield LOH – Bethesda_Fetch
Metadaten-Abruf für Bethesda.net Creations zur automatischen Ergänzung von Mod-Informationen via nativer REST-API.

Dokumentation: Documentation/Starfield_Get_Data_Documentation.md
"""

import os
import sqlite3
import re
import locale
import threading
from contextlib import contextmanager
from datetime import datetime
import time
import traceback
import logging
import html
import json
import ssl
import urllib.request
import urllib.error
import urllib.parse
from Structure.Database import record_script_start, record_script_end, get_db_connection
from Structure.Paths import DB_FILE, LOGS_DIR, BETHESDA_FETCH_LOG_FILE
from Structure.LOH_Logging import write_log_header
from Structure.Language_Manager import LanguageManager, ScopedTranslations

_scoped_tr_local = threading.local()


@contextmanager
def _provide_scoped_tr():
    """Stellt zentral einen ScopedTranslations-Kontext für Bethesda_Fetch bereit."""
    if getattr(_scoped_tr_local, "tr", None) is not None:
        yield _scoped_tr_local.tr
        return
    with ScopedTranslations("Bethesda_Fetch") as tr_bf:
        _scoped_tr_local.tr = tr_bf
        try:
            yield tr_bf
        finally:
            _scoped_tr_local.tr = None


def _tr(node_id: int) -> str:
    """Thread-lokaler Übersetzungshelfer für Bethesda_Fetch."""
    tr_obj = getattr(_scoped_tr_local, "tr", None)
    if tr_obj is None:
        return f"*NA*({node_id})"
    return tr_obj.tr(node_id)


def _tr_fmt(node_id: int, **kwargs) -> str:
    """Thread-lokaler Formatierungshelfer für Bethesda_Fetch."""
    tr_obj = getattr(_scoped_tr_local, "tr", None)
    if tr_obj is None:
        return f"*NA*({node_id})"
    return tr_obj.tr_fmt(node_id, **kwargs)


def _detect_os_language_code() -> str:
    """Ermittelt den zweistelligen ISO-639-1 Sprachcode des Betriebssystems (z. B. 'de' oder 'en')."""
    try:
        from PySide6.QtCore import QLocale
        q_name = QLocale.system().name()
        if q_name:
            return re.split(r"[-_]", q_name)[0].strip().lower()
    except Exception:
        pass
    try:
        loc = locale.getlocale()[0] or ""
        if loc:
            return re.split(r"[-_]", loc)[0].strip().lower()
    except Exception:
        pass
    return ""


def resolve_creations_fetch_language() -> tuple[str, str, str]:
    """
    Ermittelt die Online-Abfragesprache für Bethesda Creations gemäß LOH_Languages_Platform.IS_Supports_Creations:
    1. Aktive LOH-Sprache (falls IS_Supports_Creations == 1)
    2. Fallback auf OS-Systemsprache (falls in LOH_Languages_Platform mit IS_Supports_Creations == 1)
    3. Finaler Fallback: 'en'
    Gibt (fetch_lang, source_mode, active_code) zurück.
    """
    mgr = LanguageManager.get_instance()
    active_code = (mgr.active_code or "en").strip().lower()
    languages = mgr.get_platform_languages()
    supported_creations = {
        lang["code"]: bool(lang.get("creations"))
        for lang in languages
    }

    if supported_creations.get(active_code):
        return active_code, "active", active_code

    os_code = _detect_os_language_code()
    if os_code and supported_creations.get(os_code):
        return os_code, "os_fallback", active_code

    return "en", "en_fallback", active_code

def setup_logging():
    log_file = os.path.join(LOGS_DIR, "Bethesda_Fetch.log")
    
    # Prüfen, ob die Datei existiert, ansonsten leer anlegen
    if not os.path.exists(log_file):
        open(log_file, 'w', encoding='utf-8').close()
        
    logger = logging.getLogger("Bethesda_Fetch")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    
    # Sicherstellen, dass keine doppelten Handler angelegt werden
    if not logger.handlers:
        fh = logging.FileHandler(log_file, encoding='utf-8')
        formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s', datefmt='%d.%m.%Y %H:%M:%S')
        fh.setFormatter(formatter)
        logger.addHandler(fh)
        
    return logger

def save_mod_master_data(cursor, mod_id, title, description, author, final_url):
    """Speichert die grundlegenden Stammdaten einer Mod."""
    cursor.execute("""
        UPDATE Mods 
        SET Name_Online = ?, 
            Description = ?, 
            Author = ?, 
            URL = ?
        WHERE ID = ?
    """, (title, description, author, final_url, mod_id))

def save_mod_image(cursor, mod_id, image_data):
    """Speichert das Vorschaubild als Datei und aktualisiert den Dateipfad in der Datenbank."""
    from Structure.Database import save_mod_image_file
    filename = save_mod_image_file(mod_id, image_data)
    if filename:
        cursor.execute("""
            UPDATE Mods 
            SET Image = ?
            WHERE ID = ?
        """, (filename, mod_id))

def save_mod_version_data(cursor, mod_id, version, date_str):
    """Speichert die Versions- und Verfügbarkeitsdaten einer Mod."""
    # Date Format for Date_available is typically DD.MM.YYYY in this project
    cursor.execute("""
        UPDATE Mods 
        SET Version_available = ?, 
            Date_available = ?
        WHERE ID = ?
    """, (version, date_str, mod_id))

def save_mod_categories(cursor, mod_id, categories_data):
    """Speichert die Kategorien aus dem Fetch JSON und verknüpft sie mit der Mod."""
    if not isinstance(categories_data, list):
        return
        
    for cat in categories_data:
        cat_name = ""
        if isinstance(cat, dict):
            cat_name = cat.get("name", "")
            if not cat_name:
                cat_name = cat.get("localized_name", "") or cat.get("text", "")
        elif isinstance(cat, str):
            cat_name = cat
            
        if not isinstance(cat_name, str):
            continue
            
        cat_name = html.unescape(cat_name).strip()
        if not cat_name:
            continue
            
        # Prüfen ob Kategorie existiert
        cursor.execute("SELECT ID FROM Categories_Creations WHERE Name = ?", (cat_name,))
        row = cursor.fetchone()
        
        if row:
            cat_id = row[0]
        else:
            # Neue Kategorie anlegen
            cursor.execute("INSERT INTO Categories_Creations (Name) VALUES (?)", (cat_name,))
            cat_id = cursor.lastrowid
            
        # Verknüpfung in Kreuztabelle herstellen
        cursor.execute("""
            INSERT OR IGNORE INTO Mods_Category_Creations (ID_Mod, ID_Category_Creations) 
            VALUES (?, ?)
        """, (mod_id, cat_id))



def get_URL(catalog_id: str, lang_code: str, title: str = "") -> tuple[str, str]:
    """Ermittelt die URL und UUID für die Mod-Detailseite auf Basis von Creation-ID, Abfragesprache und Mod-Titel."""
    if catalog_id.startswith("TM_"):
        uuid = catalog_id.replace("TM_", "")
    else:
        uuid = catalog_id

    clean_lang = lang_code.strip().lower()
    short_url_base = f"https://creations.bethesda.net/{clean_lang}/starfield/details/{uuid}"
    if title:
        slug = re.sub(r'[^a-zA-Z0-9]', '_', title)
        return f"{short_url_base}/{slug}", uuid
    return short_url_base, uuid


def fetch_bnet_session_key(timeout: int = 8, log_fn=None) -> str:
    """
    Bezieht den aktuellen Bethesda API-Schlüssel (x-bnet-key) direkt über das Bethesda CDN.
    """
    cfg_url = "https://cdn.bethesda.net/data/core?cbo=https%3A%2F%2Fcreations.bethesda.net"
    req = urllib.request.Request(
        cfg_url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "application/json, text/plain, */*",
        }
    )
    try:
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            if resp.status == 200:
                payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
                key = payload.get("ugc", {}).get("bnetKey", "")
                if key:
                    return key
    except Exception as e:
        if log_fn:
            with _provide_scoped_tr():
                log_fn(_tr_fmt(1359, err=e))  #   ⚠️ Fehler beim Abrufen des Bethesda API-Schlüssels: {err}
    return ""


def build_session_headers(bnet_key: str, lang_code: str) -> dict:
    """Erstellt die HTTP-Sitzungsheader für die Bethesda REST-API inklusive Zielsprache."""
    clean_lang = lang_code.strip().lower()
    headers = {
        "accept": "*/*",
        "authorization": "Bearer",
        "content-type": "application/json",
        "origin": "https://creations.bethesda.net",
        "referer": "https://creations.bethesda.net/",
        "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "accept-language": clean_lang,
        "x-bnet-product": "GENESIS",
    }
    if bnet_key:
        headers["x-bnet-key"] = bnet_key
    return headers


def run_fetch(log_signal=None, force_full_images: bool = False):
    db_path = DB_FILE
    logger = setup_logging()

    def log_msg(message, level=logging.INFO):
        if log_signal:
            log_signal.emit(message)
        else:
            print(message)

        # Datei-Logging
        if level == logging.WARNING:
            logger.warning(message)
        elif level == logging.ERROR:
            logger.error(message)
        else:
            logger.info(message)

    log_file = BETHESDA_FETCH_LOG_FILE
    write_log_header(log_file, "Bethesda_Fetch")
    main_log = logging.getLogger("Starfield_LOH")

    with ScopedTranslations("Bethesda_Fetch") as tr_bf:
        _scoped_tr_local.tr = tr_bf
        conn = None
        try:
            main_log.info(_tr_fmt(1348, log_file=log_file))  # Prozess 'Bethesda Fetch' gestartet. Detailliertes Protokoll: {log_file}
            log_msg(_tr(1349))  # Starte Abruf der Creation Updates und Metadaten über native Bethesda REST-API...

            fetch_lang, lang_mode, active_code = resolve_creations_fetch_language()
            if lang_mode == "active":
                log_msg(_tr_fmt(1350, lang=fetch_lang))  # -> Online-Abfragesprache: '{lang}' (aktive LOH-Sprache)
            elif lang_mode == "os_fallback":
                log_msg(_tr_fmt(1351, lang=fetch_lang, active=active_code))  # -> Online-Abfragesprache: '{lang}' (Systemsprachen-Fallback, da '{active}' nicht unterstützt wird)
            else:
                log_msg(_tr_fmt(1352, lang=fetch_lang, active=active_code))  # -> Online-Abfragesprache: '{lang}' (Standard-Fallback, da '{active}' nicht unterstützt wird)

            if force_full_images:
                log_msg(_tr(1353))  # -> [HINWEIS] Vollständige Bild-Aktualisierung erzwungen: Vorhandene Bilder werden überschrieben.

            success_count = 0
            error_count = 0
            start_time = datetime.now()
            record_script_start("Bethesda_Fetch.py", start_time)

            conn = get_db_connection()
            cursor = conn.cursor()

            cursor.execute("""
                SELECT ID, ID_ContentCatalog, COALESCE(Name_Online, Name_ContentCatalog, '')
                FROM Mods
                WHERE Platform = 1 AND ID_ContentCatalog IS NOT NULL
            """)
            mods = cursor.fetchall()

            if not mods:
                log_msg(_tr(1354))  # Keine Creations (Platform=1) in der Datenbank gefunden.
                return True

            total_mods = len(mods)
            log_msg(_tr_fmt(1355, total_mods=total_mods))  # Insgesamt {total_mods} Creations zur Überprüfung gefunden.

            # 1. Sitzungs-Header initialisieren
            log_msg(_tr(1356))  # Initialisiere Bethesda API-Sitzung...
            bnet_key = fetch_bnet_session_key(timeout=8, log_fn=log_msg)
            session_headers = build_session_headers(bnet_key, fetch_lang)

            if bnet_key:
                log_msg(_tr_fmt(1357, key_prefix=bnet_key[:10]))  # -> Bethesda API-Sitzung erfolgreich initialisiert ({key_prefix}...). Starte High-Speed Datenabgleich...
            else:
                log_msg(_tr(1358))  #   ⚠️ Warnung: Session-Header konnte nicht bezogen werden. Verwende Standard-Fallback.

            ssl_ctx = ssl.create_default_context()

            for index, mod in enumerate(mods, start=1):
                mod_id = mod[0]
                catalog_id = mod[1]
                mod_name = (mod[2] or "").strip() or _tr(1380)  # Unbekannte Mod

                url, uuid = get_URL(catalog_id, fetch_lang)

                log_msg("\n" + _tr_fmt(1360, index=index, total_mods=total_mods, mod_name=mod_name, uuid=uuid))  # [{index}/{total_mods}] Prüfe Mod '{mod_name}' (Creation-ID: {uuid})...

                captured_json = None
                success = False

                for versuch in range(3):
                    if versuch == 1:
                        log_msg(_tr(1361))  #   🔄 Aufruf fehlgeschlagen. Starte automatischen 2. Versuch...
                        time.sleep(1)
                    elif versuch == 2:
                        log_msg(_tr(1362))  #   🔄 2. Aufruf fehlgeschlagen. Starte 3. Versuch mit alternativer Kennung...
                        time.sleep(1)

                    api_url = f"https://api.bethesda.net/ugcmods/v2/content/{uuid}"
                    if versuch == 2 and catalog_id.startswith("TM_") and uuid != catalog_id:
                        api_url = f"https://api.bethesda.net/ugcmods/v2/content/{catalog_id}"

                    try:
                        req = urllib.request.Request(api_url, headers=session_headers)
                        with urllib.request.urlopen(req, timeout=10, context=ssl_ctx) as resp:
                            if resp.status == 200:
                                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                                if "download" in data:
                                    captured_json = data
                                else:
                                    response_data = data.get("platform", {}).get("response", data.get("response", {}))
                                    if isinstance(response_data, dict) and "download" in response_data:
                                        captured_json = response_data
                                    elif isinstance(response_data, dict) and "title" in response_data:
                                        captured_json = response_data

                                if captured_json:
                                    success = True
                                    break
                    except urllib.error.HTTPError as he:
                        if he.code in (401, 403):
                            log_msg(_tr(1363))  #   🔄 API-Sitzung abgelaufen. Erneuere Sitzungs-Header...
                            new_key = fetch_bnet_session_key(timeout=8, log_fn=log_msg)
                            if new_key:
                                bnet_key = new_key
                                session_headers = build_session_headers(bnet_key, fetch_lang)
                        elif he.code == 404:
                            if versuch < 2 and catalog_id.startswith("TM_") and uuid != catalog_id:
                                continue
                            log_msg(_tr_fmt(1364, mod_name=mod_name, uuid=uuid))  #   ⚠️ Mod '{mod_name}' (Creation-ID: {uuid}) wurde online nicht gefunden (HTTP 404).
                            break
                        else:
                            log_msg(_tr_fmt(1365, code=he.code, mod_name=mod_name, uuid=uuid))  #   -> HTTP-Status {code} beim API-Abruf für Mod '{mod_name}' (Creation-ID: {uuid}).
                    except Exception as e:
                        log_msg(_tr_fmt(1366, mod_name=mod_name, err=e))  #   -> Hinweis beim API-Abruf für Mod '{mod_name}': {err}

                if success and captured_json:
                    # Stammdaten extrahieren
                    title = html.unescape(captured_json.get("title", ""))
                    description = html.unescape(captured_json.get("description", ""))
                    author = html.unescape(captured_json.get("author_displayname", ""))

                    # URL generieren basierend auf Title und Abfragesprache
                    final_url, _ = get_URL(catalog_id, fetch_lang, title=title)
                    save_mod_master_data(cursor, mod_id, title, description, author, final_url)

                    # Kategorien verarbeiten
                    categories_data = captured_json.get("categories", [])
                    save_mod_categories(cursor, mod_id, categories_data)

                    # Vorschaubild verarbeiten
                    preview_image = captured_json.get("preview_image", {})
                    if preview_image and isinstance(preview_image, dict) and preview_image.get("s3bucket") and preview_image.get("s3key"):
                        cursor.execute("SELECT Image FROM Mods WHERE ID = ?", (mod_id,))
                        img_row = cursor.fetchone()
                        has_img = False
                        if not force_full_images:
                            if img_row and img_row[0]:
                                img_val = img_row[0]
                                if isinstance(img_val, str) and img_val.strip():
                                    from Structure.Paths import MOD_IMAGES_DIR
                                    if os.path.exists(os.path.join(MOD_IMAGES_DIR, img_val)):
                                        has_img = True
                                else:
                                    has_img = True  # Legacy byte data

                        if has_img:
                            log_msg(_tr(1367))  #   -> Vorschaubild existiert bereits (Download übersprungen).
                        else:
                            if force_full_images and img_row and img_row[0]:
                                log_msg(_tr(1368))  #   -> Vollständige Bild-Aktualisierung erzwungen: Bild wird neu heruntergeladen...
                            s3bucket = preview_image.get("s3bucket")
                            s3key = preview_image.get("s3key")
                            s3key_encoded = urllib.parse.quote(s3key.lstrip('/'))
                            img_url = f"https://{s3bucket}/{s3key_encoded}"
                            try:
                                req = urllib.request.Request(img_url, headers={
                                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
                                    'Accept': 'image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8',
                                    'Referer': 'https://creations.bethesda.net/'
                                })
                                with urllib.request.urlopen(req, timeout=10, context=ssl_ctx) as response:
                                    if response.status == 200:
                                        img_data = response.read()
                                        save_mod_image(cursor, mod_id, img_data)
                                        log_msg(_tr(1369))  #   ✅ Vorschaubild erfolgreich geladen.
                            except Exception as e:
                                log_msg(_tr_fmt(1370, err=e))  #   ❌ Fehler beim Bild-Download: {err}
                    else:
                        log_msg(_tr(1371))  #   ❌ Kein Vorschaubild auf Bethesda.net vorhanden (Ersatzgrafik aktiv).

                    # Versionsdaten extrahieren
                    gefundene_versionen = []
                    try:
                        downloads = captured_json.get("download", [])
                        for d in downloads:
                            if d.get("hardware_platform") == "WINDOWS":
                                published = d.get("published", [])
                                for pub in published:
                                    ctime = pub.get("ctime")
                                    v_name = pub.get("version_name", "n.a.")
                                    if ctime:
                                        dt = datetime.fromtimestamp(ctime / 1000) if ctime > 1e11 else datetime.fromtimestamp(ctime)
                                        # Nur das Datum für die UI aufbereiten
                                        reines_datum = datetime(dt.year, dt.month, dt.day)
                                        gefundene_versionen.append({"datum": reines_datum, "version": v_name})
                    except Exception as e:
                        logger.debug(_tr_fmt(1379, err=e))  # Fehler bei Versionsauflösung: {err}

                    if gefundene_versionen:
                        neuestes = max(gefundene_versionen, key=lambda x: x["datum"])
                        formatted_date = neuestes["datum"].strftime("%d.%m.%Y")
                        version = neuestes["version"]

                        save_mod_version_data(cursor, mod_id, version, formatted_date)
                        log_msg(_tr_fmt(1372, title=title, version=version, date=formatted_date))  #   ✅ ERFOLG: {title} | Update v{version} vom {date}
                    else:
                        log_msg(_tr_fmt(1373, title=title))  #   ⚠️ Stammdaten für '{title}' aktualisiert, aber keine Windows-Versionsdaten gefunden.

                    success_count += 1
                else:
                    log_msg(_tr_fmt(1374, mod_name=mod_name, uuid=uuid))  #   ❌ FEHLER: Keine Daten für Mod '{mod_name}' (Creation-ID: {uuid}) gefunden.
                    error_count += 1

                # Periodischer Zwischen-Commit alle 10 Mods zur Datensicherung
                if index % 10 == 0:
                    conn.commit()

                # Kurze Pause zur Schonung der Server-Ressourcen
                time.sleep(0.05)

            # Änderungen nach dem Loop speichern
            conn.commit()

            duration = datetime.now() - start_time
            mins = int(duration.total_seconds() // 60)
            secs = int(duration.total_seconds() % 60)
            summary = "\n" + _tr_fmt(1375, mins=mins, secs=secs, success_count=success_count, error_count=error_count) + "\n"  # Zusammenfassung (Dauer: {mins} Min. {secs} Sek.)...
            log_msg(summary)

            record_script_end("Bethesda_Fetch.py", datetime.now())
            main_log.info(_tr_fmt(1376, success_count=success_count, error_count=error_count))  # Prozess 'Bethesda Fetch' erfolgreich abgeschlossen ({success_count} erfolgreich, {error_count} Fehler).
            return True

        except Exception as e:
            log_msg("\n" + _tr_fmt(1377, tb=traceback.format_exc()), level=logging.ERROR)  # ❌ KRITISCHER FEHLER:\n{tb}
            if conn:
                conn.rollback()
            main_log.error(_tr_fmt(1378, err=str(e)))  # Prozess 'Bethesda Fetch' mit Fehlern beendet: {err}
            return False
        finally:
            if conn:
                conn.close()
            _scoped_tr_local.tr = None

if __name__ == "__main__":
    run_fetch()
