"""
Starfield LOH – Language_Manager
Zentraler Lokalisierungs- und Sprachmanager für Starfield LOH.

Architektur (Drei-Module-Trennung unter zentraler Orchestrierung):
1. LanguageManager (Orchestrator): Überwacht aktive Sprache, Fallback-Sprache und stößt Updates an.
2. GUITranslations: Permanenter Cache (O(1)) für Oberflächenelemente und Stammdaten.
3. StatusTranslations: Permanenter Cache (O(1)) für hochfrequente Status-, Profil- und Systemprüfungen.
4. ScopedTranslations: Thread-sicherer On-Demand Context-Manager für schwere Batch-Kernmodule.

Strikte Isolation: Jedes Teilmodul nutzt ausschließlich seinen eigenen Cache (kein Cross-Cache-Fallback);
innerhalb jedes Teilmoduls greift der definierte Sprach-Fallback (active_code -> primary_fallback_code).
"""

import os
import sqlite3
import logging
from typing import Optional, List, Dict, Any, Sequence, Union

from PySide6.QtCore import QObject, Signal
from Structure.Paths import DATABASE_FILE, get_setting, set_setting


# Modul-Zuordnung gemäß LOH_Languages_Nodes.Module
STATUS_MODULES: tuple[str, ...] = (
    "Starfield_Profile_Activation",
    "Starfield_LoadOrder_Check",
    "Starfield_LoadOrder_Import",
    "Environment_Controller",
    "Workers",
    "Starfield_Check_Deleted",
    "Starfield_LOH",
    "LOH_Backup_Manager",
    "Database_Core",
    "Database_Executions",
    "Database_Mods",
    "Database_Profiles",
    "Database_Views",
    "LOH_Database_Reset",
    "LOH_Reset",
    "LOH_Change_Data_Path",
    "Language_Manager",
)

SCOPED_MODULES: tuple[str, ...] = (
    "Category_LOH_Classifier",
    "LoadOrder_Sorter",
    "Mods_Conflicts_Analyzer",
    "Starfield_Mod_Update",
    "Starfield_Get_Data",
    "Starfield_LoadOrder_Get_Data",
    "Bethesda_Fetch",
    "Nexus_Fetch_API",
    "LOOT_Fetch",
)


def _fetch_translations_from_db(
    code: str,
    include_modules: Optional[Sequence[str]] = None,
    exclude_modules: Optional[Sequence[str]] = None,
) -> Dict[int, str]:
    """
    Liest Übersetzungen {ID_Node: Content} für einen Sprachcode aus SQLite,
    optional gefiltert nach ein- oder ausgeschlossenen Modulen (case-insensitiv).
    """
    cache: Dict[int, str] = {}
    if not os.path.exists(DATABASE_FILE):
        return cache

    query = """
        SELECT t.ID_Node, t.Content
        FROM LOH_Languages_Translations t
        JOIN LOH_Languages_Nodes n ON t.ID_Node = n.ID
        JOIN LOH_Languages l ON t.ID_Language = l.ID
        WHERE LOWER(l.Language_Code) = LOWER(?)
    """
    params: List[Any] = [code]

    if include_modules is not None:
        clean_inc = [str(m).strip().lower() for m in include_modules if str(m).strip()]
        if not clean_inc:
            return cache
        placeholders = ", ".join("?" for _ in clean_inc)
        query += f" AND LOWER(COALESCE(n.Module, '')) IN ({placeholders})"
        params.extend(clean_inc)

    if exclude_modules:
        clean_exc = [str(m).strip().lower() for m in exclude_modules if str(m).strip()]
        if clean_exc:
            placeholders = ", ".join("?" for _ in clean_exc)
            query += f" AND LOWER(COALESCE(n.Module, '')) NOT IN ({placeholders})"
            params.extend(clean_exc)

    conn = None
    try:
        conn = sqlite3.connect(DATABASE_FILE)
        cur = conn.cursor()
        cur.execute(query, params)
        for node_id, content in cur.fetchall():
            cache[int(node_id)] = str(content)
    except Exception as e:
        logging.getLogger("Starfield_LOH").error(
            f"Fehler beim Laden der Übersetzungen für '{code}': {e}"
        )
    finally:
        if conn:
            conn.close()

    return cache


class _BaseTranslationCache:
    """
    Gemeinsame Basisklasse für isolierte Übersetzungs-Caches.
    Stellt O(1)-Zugriff, internen Sprach-Fallback und Formatierung bereit.
    """

    def __init__(self, scope_label: str):
        self._scope_label: str = scope_label
        self._active_code: str = "de"
        self._fallback_code: str = "de"
        self._cache: Dict[int, str] = {}
        self._fallback_cache: Dict[int, str] = {}

    def _load_caches(
        self,
        active_code: str,
        fallback_code: str,
        include_modules: Optional[Sequence[str]] = None,
        exclude_modules: Optional[Sequence[str]] = None,
    ):
        """Befüllt Ziel- und Sprach-Fallback-Cache für den jeweiligen Geltungsbereich."""
        self._active_code = active_code
        self._fallback_code = fallback_code
        self._cache = _fetch_translations_from_db(
            active_code, include_modules=include_modules, exclude_modules=exclude_modules
        )
        if fallback_code != active_code:
            self._fallback_cache = _fetch_translations_from_db(
                fallback_code, include_modules=include_modules, exclude_modules=exclude_modules
            )
        else:
            self._fallback_cache = self._cache

    def clear(self):
        """Leert beide internen Dictionaries und gibt den Speicher frei."""
        self._cache.clear()
        if self._fallback_cache is not self._cache:
            self._fallback_cache.clear()
        self._fallback_cache = {}

    def size(self) -> int:
        """Gibt die Anzahl der im aktiven Ziel-Cache gehaltenen Nodes zurück."""
        return len(self._cache)

    def tr(self, node_id: int) -> str:
        """
        Übersetzungsabruf (O(1) im RAM) strikt innerhalb dieses Bereichs:
        1. Aktive Sprache im eigenen Cache
        2. Primärer Sprach-Fallback im eigenen Fallback-Cache
        3. Fehlend: Warnung im Logfile und Rückgabe "*NA*" (kein Cross-Cache-Fallback)
        """
        val = self._cache.get(node_id)
        if val is not None and val != "":
            return val

        if self._fallback_cache:
            val_fallback = self._fallback_cache.get(node_id)
            if val_fallback is not None and val_fallback != "":
                return val_fallback

        logging.getLogger("Starfield_LOH").warning(
            f"[{self._scope_label}] Fehlende Übersetzung für Node-ID {node_id} "
            f"in Sprache '{self._active_code}' und Fallback '{self._fallback_code}'."
        )
        return "*NA*"

    def tr_fmt(self, node_id: int, **kwargs) -> str:
        """
        Übersetzungsabruf mit dynamischer String-Formatierung:
        Löst geschweifte Klammern {variable} mit den übergebenen kwargs auf.
        """
        raw_text = self.tr(node_id)
        if not kwargs or raw_text == "*NA*":
            return raw_text
        try:
            return raw_text.format(**kwargs)
        except Exception as e:
            logging.getLogger("Starfield_LOH").warning(
                f"[{self._scope_label}] Fehler beim Formatieren von Node-ID {node_id}: {e}"
            )
            return raw_text


class GUITranslations(_BaseTranslationCache):
    """Permanenter In-Memory-Cache für Oberflächenelemente und Stammdaten."""

    def __init__(self):
        super().__init__("GUITranslations")

    def reload(self, active_code: str, fallback_code: str):
        """Lädt alle GUI- und Stammdaten-Nodes (Ausschluss von Status- und Scoped-Modulen)."""
        self._load_caches(
            active_code,
            fallback_code,
            exclude_modules=STATUS_MODULES + SCOPED_MODULES,
        )


class StatusTranslations(_BaseTranslationCache):
    """Permanenter In-Memory-Cache für hochfrequente Status-, Profil- und Systemprüfungen."""

    def __init__(self):
        super().__init__("StatusTranslations")

    def reload(self, active_code: str, fallback_code: str):
        """Lädt ausschließlich die definierten Status- und System-Module."""
        self._load_caches(
            active_code,
            fallback_code,
            include_modules=STATUS_MODULES,
        )


class ScopedTranslations(_BaseTranslationCache):
    """
    Thread-sicherer On-Demand Context-Manager für schwere Batch-Kernmodule.
    Hält einen eigenen lokalen Instanz-Cache für ein Modul oder eine Modulliste
    und gibt diesen beim Verlassen des with-Blocks restlos frei.
    """

    def __init__(
        self,
        modules: Union[str, Sequence[str]],
        active_code: Optional[str] = None,
        fallback_code: Optional[str] = None,
    ):
        if isinstance(modules, str):
            self._modules: tuple[str, ...] = (modules,)
        else:
            self._modules = tuple(str(m) for m in modules)

        super().__init__(f"ScopedTranslations({', '.join(self._modules)})")

        if active_code is None or fallback_code is None:
            mgr = LanguageManager.get_instance()
            self._target_active = active_code or mgr.active_code
            self._target_fallback = fallback_code or mgr.primary_fallback_code
        else:
            self._target_active = active_code
            self._target_fallback = fallback_code

    def __enter__(self) -> 'ScopedTranslations':
        self._load_caches(
            self._target_active,
            self._target_fallback,
            include_modules=self._modules,
        )
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.clear()


class LanguageManager(QObject):
    """
    Zentraler Singleton-Orchestrator für die Mehrsprachigkeit.
    Überwacht Sprachkonfiguration und Signalwechsel und steuert die
    permanenten Teilmodule GUITranslations und StatusTranslations.
    """
    language_changed = Signal(str)  # Emittiert neuen Language_Code (z. B. 'de', 'en')

    _instance: Optional['LanguageManager'] = None

    @classmethod
    def get_instance(cls) -> 'LanguageManager':
        if cls._instance is None:
            cls._instance = LanguageManager()
        return cls._instance

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._active_code: str = "de"
        self._primary_fallback_code: str = "de"  # In Phase 1–3 de, ab AP 7 en
        self._languages: List[Dict[str, Any]] = []
        self._platform_languages: List[Dict[str, Any]] = []
        self._language_markers: Dict[str, set[str]] = {}

        self.gui = GUITranslations()
        self.status = StatusTranslations()

        self.reload_configuration()

    @property
    def active_code(self) -> str:
        """Gibt den ISO 639-1 Sprachcode der aktiven Sprache zurück (z. B. 'de')."""
        return self._active_code

    @property
    def primary_fallback_code(self) -> str:
        """Gibt den primären Fallback-Sprachcode zurück."""
        return self._primary_fallback_code

    def _reload_permanent_caches(self):
        """Stößt das Neuladen der permanenten Teilmodule an."""
        self.gui.reload(self._active_code, self._primary_fallback_code)
        self.status.reload(self._active_code, self._primary_fallback_code)

    def set_primary_fallback_code(self, code: str):
        """Aktualisiert den primären Fallback-Sprachcode (z. B. bei AP 7 auf 'en')."""
        self._primary_fallback_code = str(code).strip().lower()
        self._reload_permanent_caches()

    def get_available_languages(self) -> List[Dict[str, Any]]:
        """Gibt eine Liste aller in LOH_Languages definierten Sprachen zurück."""
        if not self._languages:
            self._load_languages_list()
        return list(self._languages)

    def get_platform_languages(self) -> List[Dict[str, Any]]:
        """Gibt eine Liste aller in LOH_Languages_Platform definierten Plattform-Sprachen zurück."""
        if not self._platform_languages:
            self._load_platform_languages()
        return list(self._platform_languages)

    def get_language_markers(self) -> Dict[str, set[str]]:
        """Gibt ein Mapping {language_code: {marker, ...}} aus LOH_Languages_Markers zurück."""
        if not self._language_markers:
            self._load_language_markers()
        return {k: set(v) for k, v in self._language_markers.items()}

    def reload_configuration(self):
        """Lädt die Konfiguration aus den Settings und initialisiert die permanenten Caches."""
        saved_lang = str(get_setting("Language", "de") or "de").strip().lower()
        self._platform_languages = []
        self._language_markers = {}
        self._load_languages_list()

        # Prüfen, ob gespeicherte Sprache in den DB-Sprachen existiert
        valid_codes = {lang["code"] for lang in self._languages}
        if saved_lang in valid_codes:
            self._active_code = saved_lang
        elif "de" in valid_codes:
            self._active_code = "de"
        elif valid_codes:
            self._active_code = next(iter(valid_codes))
        else:
            self._active_code = "de"

        self._reload_permanent_caches()

    def get_language_display_name(self, lang_code: Optional[str] = None) -> str:
        """Gibt den Anzeigenamen einer Sprache aus LOH_Languages zurück (z. B. 'Deutsch')."""
        code = (lang_code or self._active_code or "de").strip().lower()
        for lang in self.get_available_languages():
            if lang["code"] == code:
                return lang["name"]
        return code

    def set_active_language(self, lang_code: str) -> bool:
        """
        Wechselt die aktive Sprache, persistiert sie in den Einstellungen,
        aktualisiert die permanenten Teilmodule und emittiert language_changed.
        """
        clean_code = str(lang_code).strip().lower()
        if not clean_code:
            return False

        main_log = logging.getLogger("Starfield_LOH")
        valid_codes = {lang["code"] for lang in self.get_available_languages()}
        if clean_code not in valid_codes:
            main_log.warning(self.tr_status_fmt(1673, code=clean_code))  # Sprachwechsel abgelehnt: unbekannter Sprachcode
            return False

        if clean_code == self._active_code and self.gui.size() > 0:
            return True

        old_code = self._active_code
        old_name = self.get_language_display_name(old_code)
        new_name = self.get_language_display_name(clean_code)

        self._active_code = clean_code
        set_setting("settings", "Language", clean_code)

        # Wechselstart noch in der bisherigen Ausgangssprache im Hauptprotokoll dokumentieren
        main_log.info(
            self.tr_status_fmt(1670, old_name=old_name, old_code=old_code, new_name=new_name, new_code=clean_code)  # Sprachwechsel gestartet
        )

        self._reload_permanent_caches()

        # Nach Cache-Reload bereits in der neuen Zielsprache protokollieren
        main_log.info(
            self.tr_status_fmt(1671, new_name=new_name, new_code=clean_code, gui_count=self.gui.size(), status_count=self.status.size())  # Permanente Übersetzungs-Caches neu geladen
        )

        # Signal an die GUI senden
        self.language_changed.emit(self._active_code)

        main_log.info(
            self.tr_status_fmt(1672, new_name=new_name, new_code=clean_code)  # Sprachwechsel nach GUI-Aktualisierung abgeschlossen
        )
        return True

    def _load_languages_list(self):
        """Liest alle verfügbaren Sprachen aus LOH_Languages."""
        self._languages = []
        if not os.path.exists(DATABASE_FILE):
            return

        conn = None
        try:
            conn = sqlite3.connect(DATABASE_FILE)
            cur = conn.cursor()
            cur.execute("""
                SELECT ID, Language_Code, Language
                FROM LOH_Languages
                ORDER BY ID ASC;
            """)
            rows = cur.fetchall()

            for row in rows:
                self._languages.append({
                    "id": row[0],
                    "code": str(row[1]).strip().lower(),
                    "name": str(row[2]).strip(),
                })
        except Exception as e:
            logging.getLogger("Starfield_LOH").error(f"Fehler beim Laden der Sprachen aus DB: {e}")
        finally:
            if conn:
                conn.close()

    def _load_platform_languages(self):
        """Liest alle Plattform-Sprachunterstützungen aus LOH_Languages_Platform."""
        self._platform_languages = []
        if not os.path.exists(DATABASE_FILE):
            return

        conn = None
        try:
            conn = sqlite3.connect(DATABASE_FILE)
            cur = conn.cursor()
            cur.execute("""
                SELECT Language_Code, IS_Supports_Creations, IS_Supports_Nexus
                FROM LOH_Languages_Platform
                ORDER BY Language_Code ASC;
            """)
            for row in cur.fetchall():
                self._platform_languages.append({
                    "code": str(row[0]).strip().lower(),
                    "creations": bool(row[1]),
                    "nexus": bool(row[2]),
                })
        except Exception as e:
            logging.getLogger("Starfield_LOH").error(f"Fehler beim Laden der Plattform-Sprachen aus DB: {e}")
        finally:
            if conn:
                conn.close()

    def _load_language_markers(self):
        """Liest alle 1:n Sprach-Marker aus LOH_Languages_Markers."""
        self._language_markers = {}
        if not os.path.exists(DATABASE_FILE):
            return

        conn = None
        try:
            conn = sqlite3.connect(DATABASE_FILE)
            cur = conn.cursor()
            cur.execute("""
                SELECT Language_Code, Marker
                FROM LOH_Languages_Markers
                ORDER BY Language_Code ASC, Marker ASC;
            """)
            for row in cur.fetchall():
                code = str(row[0]).strip().lower()
                marker = str(row[1]).strip().lower()
                if code and marker:
                    self._language_markers.setdefault(code, set()).add(marker)
        except Exception as e:
            logging.getLogger("Starfield_LOH").error(f"Fehler beim Laden der Sprach-Marker aus DB: {e}")
        finally:
            if conn:
                conn.close()

    def tr(self, node_id: int) -> str:
        """Abwärtskompatible Delegation an GUITranslations."""
        return self.gui.tr(node_id)

    def tr_fmt(self, node_id: int, **kwargs) -> str:
        """Abwärtskompatible Delegation an GUITranslations (mit Formatierung)."""
        return self.gui.tr_fmt(node_id, **kwargs)

    def tr_status(self, node_id: int) -> str:
        """Delegation an StatusTranslations für Status-, Profil- und Systemprüfungen."""
        return self.status.tr(node_id)

    def tr_status_fmt(self, node_id: int, **kwargs) -> str:
        """Delegation an StatusTranslations (mit Formatierung)."""
        return self.status.tr_fmt(node_id, **kwargs)


# --- Globale Hilfsfunktionen für schnellen Direktzugriff ---

def tr(node_id: int) -> str:
    """Zentraler Direktaufruf für GUI- und Stammdatentexte über relationale Node-ID."""
    return LanguageManager.get_instance().gui.tr(node_id=node_id)


def tr_fmt(node_id: int, **kwargs) -> str:
    """Zentraler Direktaufruf für formatierte dynamische GUI-Texte über relationale Node-ID."""
    return LanguageManager.get_instance().gui.tr_fmt(node_id=node_id, **kwargs)


def tr_status(node_id: int) -> str:
    """Zentraler Direktaufruf für Status-, Profil- und Systemtexte über relationale Node-ID."""
    return LanguageManager.get_instance().status.tr(node_id=node_id)


def tr_status_fmt(node_id: int, **kwargs) -> str:
    """Zentraler Direktaufruf für formatierte dynamische Status- und Systemtexte."""
    return LanguageManager.get_instance().status.tr_fmt(node_id=node_id, **kwargs)


def get_language_manager() -> LanguageManager:
    """Gibt die Singleton-Instanz des LanguageManagers zurück."""
    return LanguageManager.get_instance()


# Globale Modul-Instanz für bequemen Direktimport (z. B. language_manager.language_changed)
language_manager = LanguageManager.get_instance()
