# Fachdokumentation: Datenbank-Subsystem (`Structure/Database/`)
Stand: 12.12.2026

---

## 1. Überblick & Zielsetzung

Das Datenbank-Subsystem von Starfield Load Order Helper (LOH) kapselt den gesamten Datenzugriff auf die zentrale SQLite-Anwendungsdatenbank ([`Database/Starfield_LOH.db`](file:///d:/Starfield_LOH/Database/Starfield_LOH.db)) sowie den Abgleich gegen die Vorlagedatenbank ([`Database/Starfield_LOH_Template.db`](file:///d:/Starfield_LOH/Database/Starfield_LOH_Template.db)). Es verwaltet Mod-Stammdaten, binär geparste ESM-Komponenten, berechnete Ladereihenfolgen, Laufzeit-Protokollierungen, relationale Views und das Mehrsprachigkeits-Datenmodell.

Das Subsystem ist modular im Paket [`Structure/Database/`](file:///d:/Starfield_LOH/Structure/Database/__init__.py) gegliedert. Die Fassade [`Structure/Database/Database.py`](file:///d:/Starfield_LOH/Structure/Database/Database.py) sowie [`Structure/Database/__init__.py`](file:///d:/Starfield_LOH/Structure/Database/__init__.py) re-exportieren sämtliche öffentlichen Funktionen und Konstanten abwärtskompatibel für `from Structure.Database import ...`.

---

## 2. Modul-Architektur & Zuständigkeiten

```mermaid
flowchart TD
    Init["Structure/Database/__init__.py"]
    Facade["Structure/Database/Database.py (Fassade)"]
    Core["Database_Core.py (Verbindung, Pragmas, Lazy-i18n)"]
    Exec["Database_Executions.py (LOH_Executions, Mods_Updates)"]
    Views["Database_Views.py (Konflikt- & Dimensions-Views)"]
    Prof["Database_Profiles.py (Profile, LoadOrder, Sorter)"]
    Mods["Database_Mods.py (Mods, Components, Kategorien)"]
    Reset["LOH_Database_Reset.py (Kontrollierter Tabellen-Reset)"]

    Init --> Facade
    Init --> Reset
    Facade --> Core
    Facade --> Exec
    Facade --> Views
    Facade --> Prof
    Facade --> Mods
    Exec --> Core
    Views --> Core
    Prof --> Core
    Mods --> Core
    Reset --> Core
```

### 2.1 [`Database_Core.py`](file:///d:/Starfield_LOH/Structure/Database/Database_Core.py)
Verantwortlich für grundlegende Datenbank-Infrastruktur und zirkularimport-freie Lokalisierung:
* **Verbindungsaufbau (`get_db_connection`):** Öffnet SQLite-Verbindungen mit `sqlite3.Row`-Factory, aktiviert Foreign Keys (`PRAGMA foreign_keys = ON`) und registriert die benutzerdefinierte SQL-Funktion `version_is_newer`.
* **Transaktionale Context Manager:** `db_connection(auto_commit)` und `db_cursor(auto_commit)` zur automatischen Transaktionssteuerung und garantierten Ressourcenfreigabe.
* **Pragmas & Performance:** `ensure_default_database_mode` (Standard: `WAL`, `synchronous = NORMAL`, `busy_timeout = 60000`), `enable_db_performance_mode` (während Massen-Parsing: `synchronous = OFF`, `cache_size = -64000`) und `restore_db_default_mode`.
* **Schema-Integrität:** Automatische Schemaprüfungen beim Start/Zugriff (u. a. `ensure_mods_updates_schema`, `ensure_mods_category_loot_schema`, `ensure_conflict_solution_types_schema`, `init_sorter_results_table`, `init_loh_executions_table`).
* **Bootstrap-sichere Status-Lokalisierung:** Da `Structure/Database/__init__.py` vor `Structure/Language_Manager.py` geladen wird, kapseln [`_tr_status(node_id, fallback="")`](file:///d:/Starfield_LOH/Structure/Database/Database_Core.py) und [`_tr_status_fmt(node_id, fallback="", **kwargs)`](file:///d:/Starfield_LOH/Structure/Database/Database_Core.py) verzögerte Statusübersetzungen ohne Zirkularimporte.

### 2.2 [`Database_Executions.py`](file:///d:/Starfield_LOH/Structure/Database/Database_Executions.py)
Verwaltung von Skriptausführungen und Live-Status:
* **`LOH_Executions`:** Protokollierung von Start (`record_script_start`), regulärem Ende (`record_script_end`), Abbruch (`record_script_abort`) und Statusaktualisierungen (`update_script_execution_state`, `get_script_last_execution` mit sprachabhängiger Auflösung über `LOH_Executions_States.ID_Node`).
* **`Mods_Updates`:** Verwaltung des Status offener Mod-Updates im Rahmen von `Starfield_Mod_Update.py` (`init_mods_updates`, `set_mod_update_state`, `get_incomplete_mods_updates`, `apply_completed_mod_updates` mit lokalisierter Statusauflösung über `Mods_Updates_States.ID_Node`).

### 2.3 [`Database_Views.py`](file:///d:/Starfield_LOH/Structure/Database/Database_Views.py)
Erstellung und Auswertung relationaler Views:
* **`View_Mods_Conflicts_Matrix`:** Erstellt und aktualisiert den relationalen View zur paarweisen Kollisionszählung (`Mod_ID_A < Mod_ID_B`) gruppiert nach CE2-Signaturkategorien.
* **`get_mod_conflicts_matrix` & `create_view_category_dimension_max`:** Matrixabfragen für das Frontend und Maximaldimensionen der LOH-Kategorien.

### 2.4 [`Database_Profiles.py`](file:///d:/Starfield_LOH/Structure/Database/Database_Profiles.py)
Profile und Ladereihenfolgen:
* **Profilverwaltung:** `get_profiles`, `create_profile`, `copy_profile`, `delete_profile`, `update_profile_description`.
* **LoadOrder-Operationen:** `get_load_order`, `update_load_order_active`, atomare Positionsaktualisierung `update_load_order_positions` mit 2-Phasen-Verfahren zur Vermeidung von `UNIQUE`-Verletzungen.
* **Sorter-Ergebnisse:** `apply_sorter_to_profile`, `apply_sorter_to_all_profiles` und `check_sorter_prerequisites`.

### 2.5 [`Database_Mods.py`](file:///d:/Starfield_LOH/Structure/Database/Database_Mods.py)
Mod-Katalog, Komponenten und Metadaten:
* **Mod-Abfragen:** `get_mods_by_state`, `get_mods_with_updates`, `get_mod_by_id`, `update_mod_details` (mit sprachabhängiger Auflösung von Plattformen, Zuständen, Bewertungen und Kategorien via `LOH_Languages.Language_Code`).
* **Komponenten & Masterfiles:** `check_component_exists`, `get_components_by_mod_id`, `get_masterfiles_by_mod_id`, `ensure_component_registered`.
* **Lookups & Statistik:** `get_lookup_data`, `get_mod_category_stats`, `apply_all_classifier_categories`, `has_classifier_categories`.
* **Bildverwaltung:** `get_mod_image` und `save_mod_image_file`.
* **UI-Vorbereitung:** Anforderungen (`get_mod_requirements_for_ui`), Abhängigkeiten (`get_mod_dependencies_for_ui`) und Konflikte mit Worst-Case-Farbeinstufung (`get_mod_conflicts_for_ui`).

### 2.6 [`LOH_Database_Reset.py`](file:///d:/Starfield_LOH/Structure/Database/LOH_Database_Reset.py)
* Führt den gezielten Reset aller dynamischen Benutzer- und Analysedaten durch (`reset_database_tables`).
* Schützt explizit alle Vorlage-, Katalog- und Sprachtabellen über `master_tables` beim Zurücksetzen von `sqlite_sequence` (`LOH_Languages`, `LOH_Languages_Nodes`, `LOH_Languages_Platform`, `LOH_Languages_Markers`, `Components_System_Names`, `Categories_LOH`, `Platforms`, `Assessments`, `Mods_State`, `LOH_Executions_States`, `Mods_Updates_States` usw.).

---

## 3. Transaktionales Context-Manager-System

Zur Vermeidung offener Datenbank-Handles und zur Sicherstellung von Transaktionsintegrität bei Fehlern stehen zwei Context-Manager zur Verfügung:

### 3.1 `db_connection(auto_commit: bool = True)`
```python
from Structure.Database import db_connection

with db_connection(auto_commit=True) as conn:
    cursor = conn.cursor()
    cursor.execute("UPDATE Mods SET Note = ? WHERE ID = ?", ("Notiz", 12))
    # Automatischer Commit bei regulärem Verlassen des Blocks.
    # Bei einer Exception erfolgt automatisches Rollback und Schließen der Verbindung.
```

### 3.2 `db_cursor(auto_commit: bool = True)`
```python
from Structure.Database import db_cursor

# Für lesende Operationen (kein Commit erforderlich):
with db_cursor(auto_commit=False) as cursor:
    cursor.execute("SELECT ID, ID_Node FROM Platforms")
    rows = cursor.fetchall()

# Für schreibende Operationen:
with db_cursor(auto_commit=True) as cursor:
    cursor.execute("DELETE FROM LoadOrder WHERE ID_Profile = ?", (profile_id,))
```

---

## 4. Mehrsprachigkeits-Datenmodell (`LOH_Languages*`)

Das relationale Übersetzungs- und Sprachunterstützungs-Schema besteht aus fünf verknüpften Tabellen (vollständig dokumentiert im Zusammenspiel mit [`Documentation/Language_Manager_Documentation.md`](file:///d:/Starfield_LOH/Documentation/Language_Manager_Documentation.md), Schema-Export in [`Database/schema.txt`](file:///d:/Starfield_LOH/Database/schema.txt)):

| Tabelle | Primärschlüssel / Indizes | Aufgabe & Hinweise |
| :--- | :--- | :--- |
| **`LOH_Languages`** | `ID` (`UNIQUE Language_Code`, `UNIQUE Language`) | Installierte UI-Sprachen des Starfield LOH (`1 = de`, `2 = en`). Die bestehenden Primärschlüssel `1` und `2` bleiben als feste Referenz-IDs unverändert. |
| **`LOH_Languages_Nodes`** | `ID` (`UNIQUE(Module, Node)`, Index `idx_loh_languages_nodes_lookup`) | Zentrales Master-Verzeichnis aller geforderten Übersetzungs-Nodes (`ID`, `Node`, `Module`, `Length`). Dient zusätzlich als Soll-Basis für `get_language_coverage()`. |
| **`LOH_Languages_Translations`** | `PRIMARY KEY (ID_Node, ID_Language)` (FK `ON DELETE CASCADE`, Index `idx_loh_languages_translations_lang`) | Übersetzungstexte (`Content`) pro Node und Sprache. |
| **`LOH_Languages_Platform`** | `Language_Code` (`PRIMARY KEY COLLATE NOCASE`, Indizes `idx_loh_languages_platform_creations`, `idx_loh_languages_platform_nexus`) | Steuerung der Online-Plattformunterstützung (`IS_Supports_Creations`, `IS_Supports_Nexus`) für `Bethesda_Fetch.py` und `Nexus_Fetch_API.py` unabhängig von installierten UI-Sprachen. |
| **`LOH_Languages_Markers`** | `PRIMARY KEY (Language_Code, Marker)` (`COLLATE NOCASE`, FK auf `LOH_Languages_Platform`, Index `idx_loh_languages_markers_marker`) | 1:n-Zuordnung fremdsprachiger Mod-Titelmarker (z. B. `"french"`, `"deutsch"`, `"traduction"`) für die deterministische Nexus-Mod-Identifikation. |

### Stammdatentabellen mit `ID_Node`-Fremdschlüsseln
Folgende System- und Nachschlagetabellen referenzieren `LOH_Languages_Nodes(ID)` und lösen ihre Anzeigenamen je nach aktiver Sprache dynamisch (case-insensitiv über `LOWER(l.Language_Code)`) auf:
* `Categories_LOH`
* `Platforms`
* `Assessments`
* `Mods_State`
* `LOH_Executions_States`
* `Mods_Updates_States`
* `Components_System_Names`

---

## 5. Richtlinien für Entwickler

1. **Keine manuellen `sqlite3.connect()`-Aufrufe in Fachmodulen:**  
   Im Projekt ist ausschließlich `get_db_connection()`, `db_connection()` oder `db_cursor()` zu verwenden, um WAL-Pragmas, Timeout-Regeln und Foreign-Key-Prüfungen zu garantieren (Ausnahme: `Language_Manager.py` beim frühen Bootstrap zur Vermeidung von Zirkularimporten).
2. **Import-Konventionen:**  
   Module greifen über `from Structure.Database import ...` oder gezielt über die Submodule (z. B. `from Structure.Database.Database_Profiles import get_profiles`) auf die Datenschicht zu.
3. **Synchrone Vorlagepflege & ID-Stabilität:**  
   Änderungen an Vorlage- oder Sprachtabellen (`LOH_Languages*`, Stammdaten) müssen stets **synchron** in `Database/Starfield_LOH.db` und `Database/Starfield_LOH_Template.db` gepflegt werden (mit anschließender `PRAGMA foreign_key_check`-Prüfung). String-Übersetzungen in IDs erfolgen zwingend case-insensitiv (`COLLATE NOCASE` / `LOWER()`).
4. **Schutz der `version.json`:**  
   Die Datei `version.json` wird ausschließlich durch das Build-Tool des Architekten ([`Release/Build_Release.py`](file:///d:/Starfield_LOH/Release/Build_Release.py)) verwaltet und darf niemals durch Datenbankoperationen berührt werden.
