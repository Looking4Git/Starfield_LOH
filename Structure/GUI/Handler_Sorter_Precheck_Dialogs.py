"""
Steuerung der Sicherheits- und Vorprüfungsdialoge vor dem Start des LoadOrder Sorters.
"""

import os
from PySide6.QtWidgets import QMessageBox, QWidget
from PySide6.QtGui import QIcon

from Structure.Database import check_sorter_prerequisites, apply_all_classifier_categories
from Structure.GUI.UI_Theme import set_dark_title_bar
from Structure.Language_Manager import tr
from Structure.Paths import GRAPHICS_DIR


def _show_custom_message_box(
    parent: QWidget | None,
    title: str,
    text: str,
    icon: QMessageBox.Icon,
    buttons: list[tuple[str, str, QMessageBox.ButtonRole]]
) -> str | None:
    """
    Zeigt eine angepasste QMessageBox mit dunkler Titelleiste und lokalisierten Schaltflächen an.
    Gibt den sprachneutralen Action-Key der geklickten Schaltfläche zurück.
    """
    msg_box = QMessageBox(parent)
    msg_box.setWindowTitle(title)
    msg_box.setText(text)
    msg_box.setIcon(icon)

    if parent and parent.windowIcon() and not parent.windowIcon().isNull():
        msg_box.setWindowIcon(parent.windowIcon())
    else:
        app_icon_path = os.path.join(GRAPHICS_DIR, "Icon_App.svg")
        if os.path.exists(app_icon_path):
            msg_box.setWindowIcon(QIcon(app_icon_path))

    set_dark_title_bar(msg_box)

    btn_map = {}
    default_btn = None
    for action_key, label, role in buttons:
        btn = msg_box.addButton(label, role)
        btn_map[btn] = action_key
        if role in (QMessageBox.ButtonRole.RejectRole, QMessageBox.ButtonRole.NoRole):
            default_btn = btn

    if default_btn:
        msg_box.setDefaultButton(default_btn)

    msg_box.exec()
    clicked = msg_box.clickedButton()
    return btn_map.get(clicked)


def check_and_confirm_sorter_start(parent: QWidget | None = None) -> bool:
    """
    Führt die vollständige Prüf- und Dialogkette für den LoadOrder Sorter aus:
    - Prüfung 0: Gibt es überhaupt installierte Mods (State = 1)?
    - Prüfung 1: Sind alle Kategorien (Category_LOH) zugeordnet?
    - Prüfung 2: Gibt es neuere Mods als den letzten Kategorisierer- oder Konflikt-Lauf?
    - Prüfung 3: Gibt es Abweichungen zwischen Category_LOH und Category_LOH_Classifier?

    Gibt True zurück, wenn der Sorter gestartet werden darf, andernfalls False.
    """
    # 1. Daten ermitteln
    prereqs = check_sorter_prerequisites()

    installed_count = prereqs.get("installed_mods_count", 0)
    unassigned_loh = prereqs.get("unassigned_loh_count", 0)
    unassigned_classifier = prereqs.get("unassigned_classifier_count", 0)
    has_newer_mods = prereqs.get("has_newer_mods", False)
    diff_count = prereqs.get("diff_categories_count", 0)

    # ---------------------------------------------------------
    # Prüfung 0: Keine aktiven Mods vorhanden
    # ---------------------------------------------------------
    if installed_count == 0:
        _show_custom_message_box(
            parent,
            tr(1551),  # Titel Keine aktiven Mods
            tr(1552),  # Hinweis keine aktiven Mods installiert
            QMessageBox.Icon.Information,
            [("ok", "OK", QMessageBox.ButtonRole.AcceptRole)]
        )
        return False

    # ---------------------------------------------------------
    # Prüfung 1: Sind nicht alle Kategorien belegt?
    # ---------------------------------------------------------
    if unassigned_loh > 0:
        # Fall 1a: Kategorisierer ist vollständig und aktuell
        if unassigned_classifier == 0 and not has_newer_mods:
            text = tr(1554)  # Rückfrage Kategorien aus Kategorisierer übernehmen
            choice = _show_custom_message_box(
                parent,
                tr(1553),  # Titel Kategorien unvollständig
                text,
                QMessageBox.Icon.Question,
                [
                    ("apply", tr(1555), QMessageBox.ButtonRole.YesRole),  # Schaltfläche Übernehmen
                    ("cancel", tr(1556), QMessageBox.ButtonRole.RejectRole)  # Schaltfläche Abbrechen
                ]
            )
            if choice == "apply":
                updated = apply_all_classifier_categories()
                if updated >= 0:
                    # Nach Übernahme ist alles synchronisiert -> Sorter darf starten
                    return True
                else:
                    _show_custom_message_box(
                        parent,
                        tr(1557),  # Titel Datenbankfehler
                        tr(1558),  # Fehler beim Übernehmen der Kategorisierer-Kategorien
                        QMessageBox.Icon.Critical,
                        [("ok", "OK", QMessageBox.ButtonRole.AcceptRole)]
                    )
                    return False
            else:
                return False

        # Fall 1b: Kategorisierer ist belegt, aber nicht aktuell
        elif unassigned_classifier == 0 and has_newer_mods:
            text = tr(1560)  # Hinweis neu installierte Mods vor Sortierung prüfen
            _show_custom_message_box(
                parent,
                tr(1559),  # Titel Neu installierte Mods
                text,
                QMessageBox.Icon.Warning,
                [("cancel", tr(1556), QMessageBox.ButtonRole.RejectRole)]  # Schaltfläche Abbrechen
            )
            return False

        # Fall 1c: Kategorisierer ist ebenfalls unvollständig
        else:
            text = tr(1561)  # Hinweis beide Kategoriequellen unvollständig
            _show_custom_message_box(
                parent,
                tr(1553),  # Titel Kategorien unvollständig
                text,
                QMessageBox.Icon.Warning,
                [("cancel", tr(1556), QMessageBox.ButtonRole.RejectRole)]  # Schaltfläche Abbrechen
            )
            return False

    # ---------------------------------------------------------
    # Prüfung 2: Alle Kategorien belegt, aber neuere Mods vorhanden
    # ---------------------------------------------------------
    if has_newer_mods:
        text = tr(1562)  # Warnung neue Mods noch nicht geprüft
        choice = _show_custom_message_box(
            parent,
            tr(1559),  # Titel Neu installierte Mods
            text,
            QMessageBox.Icon.Warning,
            [
                ("continue", tr(1563), QMessageBox.ButtonRole.AcceptRole),  # Schaltfläche Trotzdem fortfahren
                ("cancel", tr(1556), QMessageBox.ButtonRole.RejectRole)  # Schaltfläche Abbrechen
            ]
        )
        if choice != "continue":
            return False

    # ---------------------------------------------------------
    # Prüfung 3: Abweichungen zwischen Category_LOH und Kategorisierer
    # ---------------------------------------------------------
    if diff_count > 0:
        text = tr(1565)  # Rückfrage bei abweichenden Kategorien
        choice = _show_custom_message_box(
            parent,
            tr(1564),  # Titel Abweichende Kategorien
            text,
            QMessageBox.Icon.Question,
            [
                ("apply_classifier", tr(1566), QMessageBox.ButtonRole.YesRole),  # Schaltfläche Kategorisierer übernehmen
                ("keep_existing", tr(1567), QMessageBox.ButtonRole.NoRole),  # Schaltfläche Bestehende beibehalten
                ("cancel", tr(1556), QMessageBox.ButtonRole.RejectRole)  # Schaltfläche Abbrechen
            ]
        )
        if choice == "apply_classifier":
            updated = apply_all_classifier_categories()
            if updated >= 0:
                return True
            else:
                _show_custom_message_box(
                    parent,
                    tr(1557),  # Titel Datenbankfehler
                    tr(1558),  # Fehler beim Übernehmen der Kategorisierer-Kategorien
                    QMessageBox.Icon.Critical,
                    [("ok", "OK", QMessageBox.ButtonRole.AcceptRole)]
                )
                return False
        elif choice == "keep_existing":
            return True
        else:
            return False

    # ---------------------------------------------------------
    # Prüfung 4: Alles vollständig, konsistent und freigegeben
    # ---------------------------------------------------------
    return True
