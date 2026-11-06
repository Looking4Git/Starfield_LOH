import os
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel, QLineEdit, QFrame,
    QPushButton
)
from PySide6.QtCore import Qt, QSize, QUrl
from PySide6.QtGui import QPixmap, QIcon, QDesktopServices

from Structure.Paths import GRAPHICS_DIR, APP_ROOT
from Structure.Version import load_version_info, format_version_string
from Structure.GUI.UI_Utils import make_button_premium
from Structure.Language_Manager import get_language_manager, tr, tr_fmt


class Page_Settings_Info(QWidget):
    """
    Unterseite für Einstellungen: Info.
    Zeigt die Anwendungs- und Versionsinformationen, Entwickler-Credits
    mit Logos (Looking4, EU-KI) sowie rechtliche Hinweise im Starfield-Design.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Page_Settings_Info")
        self.setup_ui()
        get_language_manager().language_changed.connect(self.on_language_manager_changed)

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 10, 10)
        layout.setSpacing(0)

        # =============================================================
        # 1. Abschnitt: Version
        # =============================================================
        self.lbl_section_ver = QLabel(tr(342))
        self.lbl_section_ver.setObjectName("lbl_details")
        layout.addWidget(self.lbl_section_ver)
        layout.addSpacing(6)

        form_layout = QFormLayout()
        form_layout.setContentsMargins(0, 4, 0, 0)
        form_layout.setSpacing(12)
        form_layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)

        def make_field(label_text: str, value_text: str) -> tuple[QLabel, QLineEdit]:
            lbl = QLabel(label_text)
            inp = QLineEdit(value_text)
            inp.setReadOnly(True)
            inp.setFixedHeight(32)
            inp.setCursorPosition(0)
            return lbl, inp

        info = load_version_info()
        app_name = info.get("app_name", "Starfield Load Order Helper (LOH)")
        ver_text = format_version_string(info)

        self.lbl_app, self.inp_app = make_field(tr(345), app_name)
        self.lbl_version, self.inp_version = make_field(tr(346), ver_text)

        lbl_col_width = 130
        self.lbl_app.setFixedWidth(lbl_col_width)
        self.lbl_version.setFixedWidth(lbl_col_width)

        form_layout.addRow(self.lbl_app, self.inp_app)
        form_layout.addRow(self.lbl_version, self.inp_version)

        # Schaltflächen: Release Notes & Changelog (linksbündig unter Programmversion)
        row_notes_layout = QHBoxLayout()
        row_notes_layout.setContentsMargins(0, 0, 0, 0)
        row_notes_layout.setSpacing(10)

        self.btn_release_notes = QPushButton()
        self.btn_release_notes.setObjectName("btn_release_notes")
        self.btn_release_notes.setFixedSize(160, 32)
        make_button_premium(
            self.btn_release_notes,
            os.path.join(GRAPHICS_DIR, "Icon_Downstream.svg"),
            tr(347),
            variant="blue",
            icon_size=18,
            spacing=10,
            padding_left=8
        )
        self.btn_release_notes.clicked.connect(self.on_open_release_notes)
        row_notes_layout.addWidget(self.btn_release_notes)

        self.btn_changelog = QPushButton()
        self.btn_changelog.setObjectName("btn_changelog")
        self.btn_changelog.setFixedSize(160, 32)
        make_button_premium(
            self.btn_changelog,
            os.path.join(GRAPHICS_DIR, "Icon_Downstream.svg"),
            tr(348),
            variant="blue",
            icon_size=18,
            spacing=10,
            padding_left=8
        )
        self.btn_changelog.clicked.connect(self.on_open_changelog)
        row_notes_layout.addWidget(self.btn_changelog)
        row_notes_layout.addStretch()

        form_layout.addRow("", row_notes_layout)

        self.lbl_cert_status = QLabel()
        self.lbl_cert_status.setObjectName("lbl_cert_status")
        form_layout.addRow("", self.lbl_cert_status)
        self.update_certificate_status()

        layout.addLayout(form_layout)

        # =============================================================
        # 2. Abschnitt: Entwickler (Trennlinie + Logos & Beschreibungen)
        # =============================================================
        layout.addSpacing(12)
        sep1 = QFrame()
        sep1.setObjectName("detail_separator")
        sep1.setFrameShape(QFrame.Shape.HLine)
        sep1.setFrameShadow(QFrame.Shadow.Plain)
        sep1.setFixedHeight(4)
        layout.addWidget(sep1)
        layout.addSpacing(8)

        self.lbl_section_dev = QLabel(tr(343))
        self.lbl_section_dev.setObjectName("lbl_details")
        layout.addWidget(self.lbl_section_dev)
        layout.addSpacing(8)

        # -------------------------------------------------------------
        # Block 1: Looking4 (Logo links, Text rechts)
        # -------------------------------------------------------------
        block_looking4 = QHBoxLayout()
        block_looking4.setSpacing(22)
        block_looking4.setContentsMargins(0, 4, 0, 8)

        lbl_logo_looking4 = QLabel()
        lbl_logo_looking4.setFixedSize(120, 120)
        lbl_logo_looking4.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        path_looking4 = os.path.join(GRAPHICS_DIR, "Logo_Looking4.PNG")
        if os.path.exists(path_looking4):
            pm_looking4 = QPixmap(path_looking4).scaled(
                120, 120, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
            lbl_logo_looking4.setPixmap(pm_looking4)
        block_looking4.addWidget(lbl_logo_looking4)

        text_layout_looking4 = QVBoxLayout()
        text_layout_looking4.setSpacing(8)
        text_layout_looking4.setContentsMargins(0, 0, 0, 0)

        self.lbl_title_looking4 = QLabel(tr(349))
        self.lbl_title_looking4.setProperty("variant", "subheading")
        self.lbl_title_looking4.setWordWrap(True)
        text_layout_looking4.addWidget(self.lbl_title_looking4)

        self.lbl_desc_looking4 = QLabel(tr(350))
        self.lbl_desc_looking4.setProperty("variant", "description")
        self.lbl_desc_looking4.setWordWrap(True)
        text_layout_looking4.addWidget(self.lbl_desc_looking4)

        block_looking4.addLayout(text_layout_looking4, 1)
        layout.addLayout(block_looking4)

        # -------------------------------------------------------------
        # Block 2: KI-Unterstützung (Logo links, Text rechts)
        # -------------------------------------------------------------
        layout.addSpacing(8)
        block_ai = QHBoxLayout()
        block_ai.setSpacing(22)
        block_ai.setContentsMargins(0, 4, 0, 8)

        lbl_logo_ai = QLabel()
        lbl_logo_ai.setFixedSize(120, 120)
        lbl_logo_ai.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        path_ai = os.path.join(GRAPHICS_DIR, "Logo_AI.svg")
        if os.path.exists(path_ai):
            icon_ai = QIcon(path_ai)
            pm_ai = icon_ai.pixmap(QSize(120, 120))
            lbl_logo_ai.setPixmap(pm_ai)
        block_ai.addWidget(lbl_logo_ai)

        text_layout_ai = QVBoxLayout()
        text_layout_ai.setSpacing(8)
        text_layout_ai.setContentsMargins(0, 0, 0, 0)

        self.lbl_title_ai = QLabel(tr(351))
        self.lbl_title_ai.setProperty("variant", "subheading")
        self.lbl_title_ai.setWordWrap(True)
        text_layout_ai.addWidget(self.lbl_title_ai)

        self.lbl_desc_ai = QLabel(tr(352))
        self.lbl_desc_ai.setProperty("variant", "description")
        self.lbl_desc_ai.setWordWrap(True)
        text_layout_ai.addWidget(self.lbl_desc_ai)

        block_ai.addLayout(text_layout_ai, 1)
        layout.addLayout(block_ai)

        # =============================================================
        # 3. Abschnitt: Rechtliche Hinweise & Disclaimer
        # =============================================================
        layout.addSpacing(12)
        sep2 = QFrame()
        sep2.setObjectName("detail_separator")
        sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setFrameShadow(QFrame.Shadow.Plain)
        sep2.setFixedHeight(4)
        layout.addWidget(sep2)
        layout.addSpacing(8)

        self.lbl_section_legal = QLabel(tr(344))
        self.lbl_section_legal.setObjectName("lbl_details")
        layout.addWidget(self.lbl_section_legal)
        layout.addSpacing(8)

        self.lbl_legal = QLabel(tr(353))
        self.lbl_legal.setProperty("variant", "description")
        self.lbl_legal.setWordWrap(True)
        layout.addWidget(self.lbl_legal)

        # Spacer nach unten
        layout.addStretch()

    def on_language_manager_changed(self, lang_code: str):
        """Reagiert auf externe Sprachwechsel-Signale."""
        self.retranslate_ui()

    def retranslate_ui(self):
        """Aktualisiert alle übersetzbaren Texte auf Page_Settings_Info."""
        self.lbl_section_ver.setText(tr(342))
        self.lbl_section_dev.setText(tr(343))
        self.lbl_section_legal.setText(tr(344))
        self.lbl_app.setText(tr(345))
        self.lbl_version.setText(tr(346))
        make_button_premium(
            self.btn_release_notes,
            os.path.join(GRAPHICS_DIR, "Icon_Downstream.svg"),
            tr(347),
            variant="blue",
            icon_size=18,
            spacing=10,
            padding_left=8
        )
        make_button_premium(
            self.btn_changelog,
            os.path.join(GRAPHICS_DIR, "Icon_Downstream.svg"),
            tr(348),
            variant="blue",
            icon_size=18,
            spacing=10,
            padding_left=8
        )
        self.lbl_title_looking4.setText(tr(349))
        self.lbl_desc_looking4.setText(tr(350))
        self.lbl_title_ai.setText(tr(351))
        self.lbl_desc_ai.setText(tr(352))
        self.lbl_legal.setText(tr(353))
        self.update_certificate_status()

    def update_certificate_status(self):
        """
        Aktualisiert die Statusanzeige für das digitale Zertifikat / Authenticode-Signatur.
        Nach dem Prinzip 'Silent on Success' wird das Label nur eingeblendet, wenn eine
        Warnung vorliegt (unsigniert, manipuliert oder abweichender Fingerabdruck).
        """
        try:
            from Structure.Security import check_binary_signature
            _, text, color = check_binary_signature()
            if text:
                self.lbl_cert_status.setText(text)
                self.lbl_cert_status.setStyleSheet(f"color: {color}; font-size: 14px; font-weight: bold;")
                self.lbl_cert_status.setVisible(True)
            else:
                self.lbl_cert_status.setText("")
                self.lbl_cert_status.setVisible(False)
        except Exception as e:
            self.lbl_cert_status.setText(tr_fmt(354, error=e))
            self.lbl_cert_status.setStyleSheet("color: #C72138; font-size: 14px; font-weight: bold;")
            self.lbl_cert_status.setVisible(True)

    def on_open_release_notes(self):
        """Öffnet die Release Notes der aktuellen Programmversion direkt im Standard-Webbrowser."""
        html_file = os.path.join(APP_ROOT, "RELEASE_NOTES.html")
        if not os.path.exists(html_file):
            dev_html = os.path.join(APP_ROOT, "Release", "Build_Release", "RELEASE_NOTES.html")
            if os.path.exists(dev_html):
                html_file = dev_html
        if os.path.exists(html_file):
            QDesktopServices.openUrl(QUrl.fromLocalFile(html_file))

    def on_open_changelog(self):
        """Öffnet das vollständige Changelog direkt im Standard-Webbrowser."""
        target = os.path.join(APP_ROOT, "CHANGELOG.html")
        if not os.path.exists(target):
            target = os.path.join(APP_ROOT, "CHANGELOG.md")
        if not os.path.exists(target):
            dev_html = os.path.join(APP_ROOT, "Release", "Build_Release", "CHANGELOG.html")
            dev_md = os.path.join(APP_ROOT, "Release", "Build_Release", "CHANGELOG.md")
            dev_hist = os.path.join(APP_ROOT, "Release", "CHANGELOG_history.md")
            if os.path.exists(dev_html):
                target = dev_html
            elif os.path.exists(dev_md):
                target = dev_md
            elif os.path.exists(dev_hist):
                target = dev_hist
        if os.path.exists(target):
            QDesktopServices.openUrl(QUrl.fromLocalFile(target))
