"""
Starfield LOH – Language_Manager
Zentraler Lokalisierungs- und Sprachmanager für Starfield LOH.

Verwaltet die aktiven Übersetzungen mit extrem performantem In-Memory-Caching (O(1)),
sichert relationale Fremdschlüssel-Integrität aus der SQLite-Stammdatenbank und
bietet eine mehrstufige Fallback-Kaskade sowie dynamische Platzhalter-Formatierung.
"""

import os
import sqlite3
from typing import Optional, List, Dict, Tuple, Any

from PySide6.QtCore import QObject, Signal
from Structure.Paths import DATABASE_FILE, get_setting, set_setting


class LanguageManager(QObject):
    """
    Zentraler Singleton-Sprachmanager.
    Verwaltet verfügbare Sprachen, In-Memory-Übersetzungscaches und signalisiert Sprachwechsel.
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
        self._primary_fallback_code: str = "de"  # In Phase 1–3 de, ab AP 5 en
        self._cache: Dict[Tuple[str, str], str] = {}
        self._fallback_cache: Dict[Tuple[str, str], str] = {}
        self._languages: List[Dict[str, Any]] = []

        self.reload_configuration()

    @property
    def active_code(self) -> str:
        """Gibt den ISO 639-1 Sprachcode der aktiven Sprache zurück (z. B. 'de')."""
        return self._active_code

    @property
    def primary_fallback_code(self) -> str:
        """Gibt den primären Fallback-Sprachcode zurück."""
        return self._primary_fallback_code

    def set_primary_fallback_code(self, code: str):
        """Aktualisiert den primären Fallback-Sprachcode (z. B. bei AP 5 auf 'en')."""
        self._primary_fallback_code = str(code).strip().lower()
        self._fallback_cache = self._load_translations_for_code(self._primary_fallback_code)

    def get_available_languages(self) -> List[Dict[str, Any]]:
        """Gibt eine Liste aller in LOH_Languages definierten Sprachen zurück."""
        if not self._languages:
            self._load_languages_list()
        return list(self._languages)

    def reload_configuration(self):
        """Lädt die Konfiguration aus den Settings und initialisiert die Caches frisch aus der DB."""
        saved_lang = str(get_setting("Language", "de") or "de").strip().lower()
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

        # Caches befüllen
        self._cache = self._load_translations_for_code(self._active_code)
        if self._primary_fallback_code != self._active_code:
            self._fallback_cache = self._load_translations_for_code(self._primary_fallback_code)
        else:
            self._fallback_cache = self._cache

    def set_active_language(self, lang_code: str) -> bool:
        """
        Wechselt die aktive Sprache, persistiert sie in den Einstellungen,
        aktualisiert den Cache und emittiert das language_changed Signal.
        """
        clean_code = str(lang_code).strip().lower()
        if not clean_code:
            return False

        valid_codes = {lang["code"] for lang in self.get_available_languages()}
        if clean_code not in valid_codes:
            return False

        if clean_code == self._active_code and self._cache:
            return True

        self._active_code = clean_code
        set_setting("settings", "Language", clean_code)

        # Cache neu laden
        self._cache = self._load_translations_for_code(self._active_code)
        if self._primary_fallback_code != self._active_code:
            self._fallback_cache = self._load_translations_for_code(self._primary_fallback_code)
        else:
            self._fallback_cache = self._cache

        # Signal an die GUI senden
        self.language_changed.emit(self._active_code)
        return True

    def _load_languages_list(self):
        """Liest alle verfügbaren Sprachen aus LOH_Languages."""
        self._languages = []
        if not os.path.exists(DATABASE_FILE):
            return

        try:
            conn = sqlite3.connect(DATABASE_FILE)
            cur = conn.cursor()
            cur.execute("""
                SELECT ID, Language_Code, Language, IS_Supports_Creations, IS_Supports_Nexus
                FROM LOH_Languages
                ORDER BY ID ASC;
            """)
            rows = cur.fetchall()
            conn.close()

            for row in rows:
                self._languages.append({
                    "id": row[0],
                    "code": str(row[1]).strip().lower(),
                    "name": str(row[2]).strip(),
                    "creations": bool(row[3]),
                    "nexus": bool(row[4])
                })
        except Exception as e:
            print(f"[DE] Fehler beim Laden der Sprachen aus DB: {e} / [EN] Error loading languages from DB: {e}")

    def _load_translations_for_code(self, code: str) -> Dict[Tuple[str, str], str]:
        """Lädt alle Übersetzungen für einen Sprachcode in ein In-Memory Dictionary."""
        cache: Dict[Tuple[str, str], str] = {}
        if not os.path.exists(DATABASE_FILE):
            return cache

        try:
            conn = sqlite3.connect(DATABASE_FILE)
            cur = conn.cursor()
            cur.execute("""
                SELECT n.Module, n.Node, t.Content
                FROM LOH_Languages_Translations t
                JOIN LOH_Languages_Nodes n ON t.ID_Node = n.ID
                JOIN LOH_Languages l ON t.ID_Language = l.ID
                WHERE LOWER(l.Language_Code) = LOWER(?);
            """, (code,))
            rows = cur.fetchall()
            conn.close()

            for mod, node, content in rows:
                cache[(str(mod).strip(), str(node).strip())] = str(content)
        except Exception as e:
            print(f"[DE] Fehler beim Laden der Übersetzungen für '{code}': {e} / [EN] Error loading translations for '{code}': {e}")

        return cache

    def tr(self, node: str, default: str = "", module: str = "") -> str:
        """
        Zentraler Übersetzungsabruf (O(1) im RAM):
        1. Aktive Sprache im Cache
        2. Primärer Fallback im Fallback-Cache
        3. Hardcodierter Default-Text
        """
        clean_node = str(node).strip()
        clean_mod = str(module).strip()
        key = (clean_mod, clean_node)

        # 1. Zielsprache
        val = self._cache.get(key)
        if val is not None and val != "":
            return val

        # 2. Primärer Fallback
        if self._fallback_cache:
            val_fallback = self._fallback_cache.get(key)
            if val_fallback is not None and val_fallback != "":
                return val_fallback

        # 3. Default
        return default

    def tr_fmt(self, node: str, default: str = "", module: str = "", **kwargs) -> str:
        """
        Übersetzungsabruf mit dynamischer String-Formatierung für Option A:
        Löst geschweifte Klammern {variable} mit den übergebenen kwargs auf.
        """
        raw_text = self.tr(node, default=default, module=module)
        if not kwargs:
            return raw_text
        try:
            return raw_text.format(**kwargs)
        except Exception:
            return raw_text


# --- Globale Hilfsfunktionen für schnellen Direktzugriff ---

def tr(node: str, default: str = "", module: str = "") -> str:
    """Zentraler Direktaufruf für statische Texte."""
    return LanguageManager.get_instance().tr(node=node, default=default, module=module)


def tr_fmt(node: str, default: str = "", module: str = "", **kwargs) -> str:
    """Zentraler Direktaufruf für formatierte dynamische Texte."""
    return LanguageManager.get_instance().tr_fmt(node=node, default=default, module=module, **kwargs)


def get_language_manager() -> LanguageManager:
    """Gibt die Singleton-Instanz des LanguageManagers zurück."""
    return LanguageManager.get_instance()

