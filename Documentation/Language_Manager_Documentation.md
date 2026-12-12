# Fachdokumentation: Mehrsprachigkeit & Language_Manager (`Structure/Language_Manager.py`)
Stand: 12.12.2026

---

## 1. Überblick & Zielsetzung

Das Mehrsprachigkeits-Subsystem (**i18n**) kapselt sämtliche Übersetzungs-, Sprachauswahl-, Plattform-Sprachauflösungs- und Abdeckungsfunktionen von **Starfield Load Order Helper (LOH)** zentral in [`Structure/Language_Manager.py`](file:///d:/Starfield_LOH/Structure/Language_Manager.py).

Alle Texte der Benutzeroberfläche, Stammdatenbezeichnungen, Dialoge, Systemstatus-Meldungen, Log-Einträge und Pipeline-Begründungen werden relational über numerische Node-IDs (`LOH_Languages_Nodes.ID`) in SQLite vorgehalten (derzeit **1.680 Nodes** mit **3.360 Übersetzungen** in Deutsch `de` und Englisch `en`).

---

## 2. Drei-Module-Architektur unter dem `LanguageManager`

Der [`LanguageManager`](file:///d:/Starfield_LOH/Structure/Language_Manager.py) agiert als zentraler Singleton-Orchestrator (`LanguageManager.get_instance()` bzw. `get_language_manager()`). Er überwacht die aktive Sprache (`active_code`), den primären Sprach-Fallback (`primary_fallback_code = "en"`) sowie das Qt-Signal `language_changed` und steuert drei strikt getrennte Übersetzungsbereiche auf Basis der gemeinsamen Basisklasse `_BaseTranslationCache`:

```mermaid
flowchart TD
    LM["LanguageManager (Singleton-Orchestrator)"]
    GUI["GUITranslations (Permanenter RAM-Cache)"]
    STATUS["StatusTranslations (Permanenter RAM-Cache)"]
    SCOPED["ScopedTranslations (On-Demand Context-Manager)"]
    DB["SQLite LOH_Languages* (Starfield_LOH.db)"]

    LM -->|"reload bei Start & Sprachwechsel"| GUI
    LM -->|"reload bei Start & Sprachwechsel"| STATUS
    LM -.->|"active_code & primary_fallback_code"| SCOPED
    GUI -->|"Ausschluss STATUS_MODULES + SCOPED_MODULES"| DB
    STATUS -->|"Filter STATUS_MODULES"| DB
    SCOPED -->|"With-Block mit clear bei __exit__"| DB
```

### 2.1 `GUITranslations` (Permanenter Cache – Oberfläche & Stammdaten)
* Hält alle UI-Texte, Dialoge, Tooltips und Stammdaten im Arbeitsspeicher (`O(1)`-Zugriff).
* Lädt alle Nodes, deren `Module` **weder** in `STATUS_MODULES` **noch** in `SCOPED_MODULES` steht.
* Globale Direktaufrufe: [`tr(node_id)`](file:///d:/Starfield_LOH/Structure/Language_Manager.py) und [`tr_fmt(node_id, **kwargs)`](file:///d:/Starfield_LOH/Structure/Language_Manager.py).

### 2.2 `StatusTranslations` (Permanenter Cache – Status-, System- & DB-Logs)
* Isolierter permanenter RAM-Cache für hochfrequente System-, Profil-, Datenbank- und Hintergrund-Meldungen.
* Lädt ausschließlich Nodes der in [`STATUS_MODULES`](file:///d:/Starfield_LOH/Structure/Language_Manager.py) definierten Module:
  * `Starfield_Profile_Activation`, `Starfield_LoadOrder_Check`, `Starfield_LoadOrder_Import`, `Environment_Controller`, `Workers`, `Starfield_Check_Deleted`, `Starfield_LOH`, `LOH_Backup_Manager`, `Database_Core`, `Database_Executions`, `Database_Mods`, `Database_Profiles`, `Database_Views`, `LOH_Database_Reset`, `LOH_Reset`, `LOH_Change_Data_Path`, `Language_Manager`.
* Globale Direktaufrufe: [`tr_status(node_id)`](file:///d:/Starfield_LOH/Structure/Language_Manager.py) und [`tr_status_fmt(node_id, **kwargs)`](file:///d:/Starfield_LOH/Structure/Language_Manager.py).
* **Bootstrap-Schutz für Datenbank-Submodule:** Da [`Structure/Database/__init__.py`](file:///d:/Starfield_LOH/Structure/Database/__init__.py) bereits vor `Language_Manager` importiert wird (Zirkularimport-Risiko beim `Paths`-Import), verwenden die DB-Module die Lazy-Hilfsfunktionen [`_tr_status()`](file:///d:/Starfield_LOH/Structure/Database/Database_Core.py) und [`_tr_status_fmt()`](file:///d:/Starfield_LOH/Structure/Database/Database_Core.py) aus `Database_Core.py`.

### 2.3 `ScopedTranslations` (On-Demand-Cache – Schwere Batch-Kernmodule)
* Context-Manager (`with ScopedTranslations(modules) as tr_scoped:`) für speicher- und rechenintensive Batch-Module gemäß [`SCOPED_MODULES`](file:///d:/Starfield_LOH/Structure/Language_Manager.py):
  * `Category_LOH_Classifier`, `LoadOrder_Sorter`, `Mods_Conflicts_Analyzer`, `Starfield_Mod_Update`, `Starfield_Get_Data`, `Starfield_LoadOrder_Get_Data`, `Bethesda_Fetch`, `Nexus_Fetch_API`, `LOOT_Fetch`.
* Lädt ausschließlich die übergebenen Module beim Betreten (`__enter__`) und gibt beide Cache-Dictionaries beim Verlassen (`__exit__`) über `clear()` wieder vollständig frei.
* **Thread-Sicherheit in Worker-Pipelines:** Bei Modulen mit Hilfsfunktionen (z. B. `Bethesda_Fetch.py`, `Nexus_Fetch_API.py`, `Starfield_Mod_Update.py`) wird der aktive `ScopedTranslations`-Kontext über `threading.local()` und einen zentralen `@contextmanager` (`_provide_scoped_tr()`) thread-lokal bereitgestellt, sodass `TaskWorker`-Threads ihren eigenen lokalen Cache isoliert nutzen.

---

## 3. Strikte Cache-Isolation & Sprach-Fallback

1. **Kein Cross-Cache-Fallback:**
   * `_BaseTranslationCache.tr()` prüft ausschließlich den eigenen aktiven Cache (`self._cache`) und den eigenen Sprach-Fallback-Cache (`self._fallback_cache`).
   * Ein automatischer Fallback zwischen `GUITranslations`, `StatusTranslations` und `ScopedTranslations` findet **nicht** statt. Bereichsgrenzen-Verletzungen fallen sofort als `"*NA*"` mit einer `WARNING`-Meldung im Log auf (*Fail-Fast*).
2. **Globale Sprach-Fallback-Kette:**
   * `active_code` → `primary_fallback_code` (`"en"`) → `"*NA*"` (inkl. Log-Warnung).
   * Fehlende Nodes im aktiven permanenten oder Scoped-Cache gegenüber `primary_fallback_code` werden nicht pro Einzelaufruf gespammt, sondern kompakt über Node `1676` (`1` `WARNING` pro unvollständigem Cache/Scope) gemeldet.

---

## 4. Erststart-/Reset-Erkennung, OS-Sprache & Protokollierung

### 4.1 `"Language": "auto"` & `detect_os_language_code()`
* In [`Starfield_LOH_Settings.default.json`](file:///d:/Starfield_LOH/Starfield_LOH_Settings.default.json) und `DEFAULT_SETTINGS` ([`Starfield_LOH.pyw`](file:///d:/Starfield_LOH/Starfield_LOH.pyw)) ist `"Language": "auto"` als Werksstandard hinterlegt.
* Beim ersten Start (oder nach einem Reset in `Page_Settings_General.py` via `reload_configuration(emit_signal=True)`) löst `LanguageManager.reload_configuration()` den Wert `"auto"` genau einmal auf:
  1. Ermittelt den zweistelligen ISO-639-1-Code über [`detect_os_language_code()`](file:///d:/Starfield_LOH/Structure/Language_Manager.py).
  2. Prüft gegen die in `LOH_Languages` installierten Sprachcodes (`COLLATE NOCASE` / `.lower()`): Bei Treffer wird diese Sprache aktiviert (`1674`), andernfalls greift Englisch (`"en"`, `1675`).
  3. Persistiert den aufgelösten Sprachcode fest in `Starfield_LOH_Settings.json` (sobald gespeichert, bleibt die explizite Nutzerauswahl für künftige Starts erhalten).
* **Prioritätenkette in `detect_os_language_code()` (immun gegen `LANG`-Übersteuerung):**
  1. **Windows-UI-Anzeigesprache:** `ctypes.windll.kernel32.GetUserDefaultUILanguage()` aufgelöst über `locale.windows_locale` (unbeeinflusst von Umgebungsvariablen wie `LANG=en_US.UTF-8` aus IDEs sowie unabhängig vom Windows-Regionalformat).
  2. **Qt-UI-Sprachliste:** `QLocale.system().uiLanguages()` (plattformübergreifend, unter Windows ebenfalls immun gegen `LANG`).
  3. **Fallbacks:** `locale.getlocale()[0]` → `QLocale.system().name()`.
  4. Validierung über `_extract_iso_code()` (ignoriert `"C"`, `"POSIX"`, `"C.UTF-8"` und prüft auf zweistellige Buchstabencodes).

### 4.2 Chronologischer Start- & Sprachwechsel-Log (`Starfield_LOH_Main.log`)
* **Beim Programmstart ([`Starfield_LOH.pyw`](file:///d:/Starfield_LOH/Starfield_LOH.pyw)):**
  1. `545`: Programmstart protokolliert.
  2. `log_pending_auto_detect()`: Falls beim Import `"auto"` aufgelöst wurde, wird das Ergebnis (`1674`/`1675`) chronologisch **vor** der Cache-Zeile ausgegeben.
  3. `1669`: `Sprach-Caches für <Name> (<code>) geladen (GUI: <ist>/<soll>, Status: <ist>/<soll> | Gesamt: <ist>/<soll> Nodes | Fallback: en).`
  4. `log_startup_diagnostics()`: Gibt pro unvollständigem permanentem Cache ggf. genau eine kompakte Warnung (`1676`) aus.
  5. `1677` (direkt nach `window.show()`): `Benutzeroberfläche für <Name> (<code>) vollständig initialisiert.`
* **Bei aktivem Sprachwechsel ([`set_active_language()`](file:///d:/Starfield_LOH/Structure/Language_Manager.py)):**
  1. `1670`: Wechselstart (`<Alt> -> <Neu>`) noch in der bisherigen Ausgangssprache.
  2. `1671`: Caches neu geladen (mit Ist/Soll-Zahlen) bereits in der neuen Zielsprache + ggf. `1676`.
  3. `language_changed.emit(new_code)` aktualisiert alle GUI-Seiten (`retranslate_ui()`).
  4. `1672`: Abschlussmeldung in der neuen Zielsprache (oder `1673` `WARNING` bei unbekanntem Sprachcode).

---

## 5. Dynamische Sprachabdeckung & Statusanzeige in den Einstellungen

* [`get_language_coverage(lang_code=None)`](file:///d:/Starfield_LOH/Structure/Language_Manager.py) ermittelt per einzelner SQL-Abfrage gegen das Master-Verzeichnis `LOH_Languages_Nodes` (unabhängig von numerischen Sprach-IDs) die echte Ist/Soll-Abdeckung aufgeschlüsselt nach `GUI`, `Status`, `Scoped` und `Gesamt` (mit RAM-Cache `_coverage_cache`, der bei jedem `_reload_permanent_caches()` zurückgesetzt wird).
* Auf [`Structure/GUI/Page_Settings_General.py`](file:///d:/Starfield_LOH/Structure/GUI/Page_Settings_General.py) aktualisiert `update_language_status_display()` (auch bei jedem `retranslate_ui()`) das Label `lbl_language_status` rechts neben dem Sprach-Dropdown regelkonform über `set_status_label(...)` aus `UI_Utils.py` (ohne Inline-Stylesheets):
  * Vollständig (`is_complete`): `status_success` (`1678`).
  * Teilweise unvollständig (`0 < loaded < total`): `status_warning` (`1679` mit Englisch-Fallback-Hinweis bzw. `1680` bei aktiver Basissprache).
  * Komplett fehlend (`loaded == 0`): `status_critical` (`1680`).

---

## 6. Plattform-Sprachauflösung (`LOH_Languages_Platform` & `LOH_Languages_Markers`)

Für externe Mod-Plattformen verwaltet der `LanguageManager` zusätzlich die Methoden [`get_platform_languages()`](file:///d:/Starfield_LOH/Structure/Language_Manager.py) und [`get_language_markers()`](file:///d:/Starfield_LOH/Structure/Language_Manager.py):
* **[`Bethesda_Fetch.py`](file:///d:/Starfield_LOH/Structure/Bethesda_Fetch.py) (`resolve_creations_fetch_language()`):** Prüft `LOH_Languages_Platform.IS_Supports_Creations == 1` in der Priorität *Aktive LOH-Sprache → `detect_os_language_code()` → `'en'`*.
* **[`Nexus_Fetch_API.py`](file:///d:/Starfield_LOH/Structure/Nexus_Fetch_API.py) (`resolve_nexus_target_language()` & `build_foreign_language_markers()`):** Prüft `LOH_Languages_Platform.IS_Supports_Nexus == 1` (*Aktive LOH-Sprache → `detect_os_language_code()` → `'en'`*) und erstellt die Menge auszuschließender Fremdsprach-Übersetzungsmarker dynamisch aus der 1:n-Tabelle `LOH_Languages_Markers`.

---

## 7. Verbindliche Richtlinien für Entwickler

1. **Keine hardcodierten Texte:** Alle neuen UI-, Dialog-, Status-, Fehler- und Logtexte müssen über `Language_Manager` bezogen werden (`tr`, `tr_fmt`, `tr_status`, `tr_status_fmt` bzw. `ScopedTranslations`). Ausnahme sind lediglich interne Entwickler-/Release-Werkzeuge unter `Release/` bzw. `Tools/`.
2. **Option-A-Inline-Kommentare:** Jeder Übersetzungsaufruf mit literaler Node-ID muss direkt am Zeilenende einen kurzen deutschen Inline-Kommentar tragen, z. B.:
   ```python
   self.btn_save.setText(tr(42))  # Änderungen speichern
   logging.info(tr_status_fmt(544, ui_scale=ui_scale, scale_factor=scale_factor))  # UI-Skalierung aktiv
   ```
3. **Zweisprachigkeit & Platzhalter-Parität:** Jeder neue Node in `LOH_Languages_Nodes` benötigt zwingend sowohl eine deutsche (`de`) als auch eine englische (`en`) Übersetzung in `LOH_Languages_Translations` mit identischen Format-Platzhaltern (`{name}`).
4. **Synchrone Datenbank-Pflege:** Neue Nodes und Übersetzungen müssen immer **synchron** in `Database/Starfield_LOH.db` und `Database/Starfield_LOH_Template.db` gepflegt werden (anschließende Prüfung mit `PRAGMA foreign_key_check(LOH_Languages_Translations)`). Die bestehenden Sprach-IDs (`1 = de`, `2 = en`) dürfen nicht vertauscht werden.
5. **Saubere Modul-Zuordnung:** Neue Status-/System-/DB-Module gehören in `STATUS_MODULES`, neue Batch-Pipelines in `SCOPED_MODULES`; GUI-Klassen bleiben außerhalb beider Tupel und implementieren bei Bedarf `retranslate_ui()` verbunden mit `language_manager.language_changed`.
6. **Docstring-Querverweis:** Im Modul-Docstring von [`Structure/Language_Manager.py`](file:///d:/Starfield_LOH/Structure/Language_Manager.py) ist bislang noch kein eigener Verweis auf `Documentation/Language_Manager_Documentation.md` hinterlegt; dieser kann bei einer künftigen Code-Änderung an der Datei im Kopfbereich ergänzt werden.
