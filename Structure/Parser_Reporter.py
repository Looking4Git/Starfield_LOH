"""
Zentraler Progress-Reporter für den ESM-Parser in Starfield LOH.
Überwacht Detailscans, steuert dynamische In-Place Terminal-Ausgaben
und schreibt strukturierte Blöcke in das Logfile.
"""

import os
import sys
import time

# ANSI-Escape-Unterstützung unter Windows aktivieren (ausschließlich wenn echte Konsole vorliegt, ohne Prozess-Spawn)
if os.name == 'nt' and hasattr(sys.stdout, 'isatty') and sys.stdout and sys.stdout.isatty():
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        h_out = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        if h_out and h_out != -1:
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(h_out, ctypes.byref(mode)):
                kernel32.SetConsoleMode(h_out, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except Exception:
        pass

SCAN_LABEL_NODES = {
    'FORMID': 1077,  # Detailscan FormIDs & Overrides
    'CELL': 1078,    # Detailscan CELL (Zellen & Locations)
    'WRLD': 1079,    # Detailscan WRLD (Worldspaces & Locations)
    'LCTN': 1080,    # Detailscan LCTN (Keywords & Orte)
    'NPC_': 1081,    # Detailscan NPC_ (Akteure & Dummies)
    'WEAP': 1082,    # Detailscan WEAP (Waffen & Keywords)
    'COBJ': 1083,    # Detailscan COBJ (Werkstatt-Rezepte)
    'FURN': 1084,    # Detailscan FURN (Möbel & Interaktionen)
    'CLFM': 1085,    # Detailscan CLFM (Farben & Skins)
    'GBFM': 1086,    # Detailscan GBFM (Gameplay & Fahrzeuge)
    'QUST': 1087,    # Detailscan QUST (Quests & Phasen)
    'KYWD': 1088,    # Detailscan KYWD (Dynamische Keywords)
}

_FALLBACK_DE = {
    1077: 'Detailscan FormIDs & Overrides',
    1078: 'Detailscan CELL (Zellen & Locations)',
    1079: 'Detailscan WRLD (Worldspaces & Locations)',
    1080: 'Detailscan LCTN (Keywords & Orte)',
    1081: 'Detailscan NPC_ (Akteure & Dummies)',
    1082: 'Detailscan WEAP (Waffen & Keywords)',
    1083: 'Detailscan COBJ (Werkstatt-Rezepte)',
    1084: 'Detailscan FURN (Möbel & Interaktionen)',
    1085: 'Detailscan CLFM (Farben & Skins)',
    1086: 'Detailscan GBFM (Gameplay & Fahrzeuge)',
    1087: 'Detailscan QUST (Quests & Phasen)',
    1088: 'Detailscan KYWD (Dynamische Keywords)',
    1089: 'Detailscan {scan_key}',
    1090: "- Parser Scan Systemkomponente #{comp_id} '{file_name}' gestartet.",
    1091: "- Parser Scan Komponente #{comp_id} '{file_name}' gestartet.",
    1092: "   - Die Scandaten werden in die Datenbank gespeichert...",
    1093: "   - Die Scandaten wurden in die Datenbank gespeichert.",
    1094: "Sekunde",
    1095: "Sekunden",
    1096: "   -> Scan und Speicherung nach {sec} {unit} abgeschlossen.",
}


class ParserProgressReporter:
    """
    Kapselt Konsolen- und Log-Ausgaben während des ESM-Scans.
    Unterstützt In-Place Aktualisierung im Terminal über ANSI Cursor-Moves.
    """

    def __init__(self, comp_id, file_name, is_system=False, log_signal=None, write_to_log_func=None, tr_scope=None):
        self.comp_id = comp_id
        self.file_name = file_name
        self.is_system = is_system
        self.log_signal = log_signal
        self.write_to_log_func = write_to_log_func
        self.tr_scope = tr_scope

        self.start_time = time.time()
        self.last_update_time = 0.0
        self.update_interval = 0.05  # 50 ms Drosselung für flüssige CPU-schonende Anzeige
        self.last_gui_update_time = 0.0
        self.gui_update_interval = 0.12  # 120 ms Drosselung für flüssige und ressourcenschonende GUI-Aktualisierung

        self.active_scans = {}     # key -> count
        self.rendered_counts = {}  # key -> last rendered count in terminal
        self.scan_order = []       # List of keys in order of appearance

        self.is_tty = bool(sys.stdout and hasattr(sys.stdout, 'isatty') and sys.stdout.isatty())
        self.is_saving_db = False

        # Startzeile formatieren
        if self.is_system:
            self.start_msg = self._tr_fmt(1090, comp_id=self.comp_id, file_name=self.file_name)  # - Parser Scan Systemkomponente...
        else:
            self.start_msg = self._tr_fmt(1091, comp_id=self.comp_id, file_name=self.file_name)  # - Parser Scan Komponente...

        if self.is_tty:
            print(self.start_msg, flush=True)

        if self.log_signal:
            self.log_signal.emit(f"[PROGRESS_ANCHOR]\n{self.start_msg}")

    def _tr(self, node_id: int) -> str:
        """Löst eine Übersetzung über den übergebenen Scope-Cache auf."""
        if self.tr_scope is not None:
            return self.tr_scope.tr(node_id)
        return _FALLBACK_DE.get(node_id, f"*NA*({node_id})")

    def _tr_fmt(self, node_id: int, **kwargs) -> str:
        """Formatiert eine parametrisierte Übersetzung über den übergebenen Scope-Cache."""
        if self.tr_scope is not None:
            return self.tr_scope.tr_fmt(node_id, **kwargs)
        tmpl = _FALLBACK_DE.get(node_id, f"*NA*({node_id})")
        try:
            return tmpl.format(**kwargs)
        except Exception:
            return tmpl

    def _scan_label(self, scan_key: str) -> str:
        """Ermittelt die lokalisierte Bezeichnung für einen Detailscan-Schlüssel."""
        node_id = SCAN_LABEL_NODES.get(scan_key)
        if node_id is not None:
            return self._tr(node_id)  # Detailscan-Label aus SCAN_LABEL_NODES
        return self._tr_fmt(1089, scan_key=scan_key)  # Detailscan {scan_key}

    def tick(self, scan_key):
        """Wird bei jedem Scan-Vorgang einer Unterfunktion aufgerufen."""
        is_first_scan = len(self.scan_order) == 0
        if scan_key not in self.active_scans:
            self.active_scans[scan_key] = 1
            self.rendered_counts[scan_key] = 1
            self.scan_order.append(scan_key)
            if self.is_tty:
                label = self._scan_label(scan_key)
                print(f"   - {label} [1]", flush=True)
                self.last_update_time = time.time()
        else:
            self.active_scans[scan_key] += 1

        now = time.time()

        # 1. Gedrosselte Live-Aktualisierung im Terminal für ALLE geänderten Zähler
        if self.is_tty:
            if now - self.last_update_time >= self.update_interval:
                for key in self.scan_order:
                    if self.active_scans[key] != self.rendered_counts.get(key, 0):
                        self._refresh_terminal_line(key)
                        self.rendered_counts[key] = self.active_scans[key]
                self.last_update_time = now

        # 2. Live-Aktualisierung an das GUI-Signal (Sofort bei allererstem Scan, danach gedrosselt)
        if self.log_signal:
            if is_first_scan or (now - self.last_gui_update_time >= self.gui_update_interval):
                lines = [f"   - {self._scan_label(k)} [{self.active_scans[k]}]" for k in self.scan_order]
                self.log_signal.emit("[PROGRESS_BLOCK]\n" + "\n".join(lines))
                self.last_gui_update_time = now

    def _refresh_terminal_line(self, scan_key):
        """Aktualisiert eine Zeile in-place im Terminal per ANSI-Cursor-Positionierung."""
        try:
            idx = self.scan_order.index(scan_key)
            lines_up = len(self.scan_order) - idx
            count = self.active_scans[scan_key]
            label = self._scan_label(scan_key)
            
            # Cursor nach oben bewegen, Zeile überschreiben, Cursor wieder nach unten
            sys.stdout.write(f"\033[{lines_up}A\r   - {label} [{count}]\033[K\033[{lines_up}B\r")
            sys.stdout.flush()
        except Exception:
            pass

    def mark_saving_db(self):
        """Signalisiert, dass der Bytestream-Scan beendet ist und die Daten in die DB geschrieben werden."""
        self.is_saving_db = True
        saving_msg = self._tr(1092)  #    - Die Scandaten werden in die Datenbank gespeichert...

        # Im TTY: Letzten Stand aller Zeilen ausgeben und Speicherzeile anfügen
        if self.is_tty:
            for key in self.scan_order:
                if self.active_scans[key] != self.rendered_counts.get(key, 0):
                    self._refresh_terminal_line(key)
                    self.rendered_counts[key] = self.active_scans[key]
            print(saving_msg, flush=True)

        # Im GUI: Sofortigen Update-Block mit Speicherzeile emittieren
        if self.log_signal:
            lines = [f"   - {self._scan_label(k)} [{self.active_scans[k]}]" for k in self.scan_order]
            lines.append(saving_msg)
            self.log_signal.emit("[PROGRESS_BLOCK]\n" + "\n".join(lines))

    def finish(self):
        """Schließt den Scan für diese Datei ab und schreibt in das Logfile und das GUI-Signal."""
        elapsed = time.time() - self.start_time
        sec_rounded = int(round(elapsed))
        sec_unit = self._tr(1094) if sec_rounded == 1 else self._tr(1095)  # Sekunde / Sekunden
        finish_msg = self._tr_fmt(1096, sec=sec_rounded, unit=sec_unit)  #    -> Scan und Speicherung nach {sec} {unit} abgeschlossen.
        saved_msg = self._tr(1093)  #    - Die Scandaten wurden in die Datenbank gespeichert.

        # 1. Im TTY: Abschlusszeile ausgeben
        if self.is_tty:
            for key in self.scan_order:
                if self.active_scans[key] != self.rendered_counts.get(key, 0):
                    self._refresh_terminal_line(key)
                    self.rendered_counts[key] = self.active_scans[key]
            print(finish_msg, flush=True)
        elif not self.log_signal:
            print(self.start_msg)
            for key in self.scan_order:
                label = self._scan_label(key)
                print(f"   - {label} [{self.active_scans[key]}]")
            if self.is_saving_db:
                print(saved_msg)
            print(finish_msg, flush=True)

        # 2. An GUI-Signal (Kontrollfenster) senden (sofern vorhanden)
        if self.log_signal:
            lines = [f"   - {self._scan_label(k)} [{self.active_scans[k]}]" for k in self.scan_order]
            if self.is_saving_db:
                lines.append(saved_msg)
            if lines:
                final_block = "\n".join(lines) + f"\n{finish_msg}"
            else:
                final_block = finish_msg
            self.log_signal.emit(f"[PROGRESS_FINAL]\n{final_block}")

        # 3. In das zentrale Logfile schreiben (immer als sauberer Block)
        if self.write_to_log_func:
            self.write_to_log_func(self.start_msg)
            for key in self.scan_order:
                label = self._scan_label(key)
                count = self.active_scans[key]
                self.write_to_log_func(f"   - {label} [{count}]")
            if self.is_saving_db:
                self.write_to_log_func(saved_msg)
            self.write_to_log_func(finish_msg)
