# -*- coding: utf-8 -*-
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from hel_builder import __version__


class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("About Hel-Builder")
        self.setMinimumSize(420, 220)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        for text, rich in (
            ("<h1><b>Hel-Builder</b></h1>", True),
            (f"Version {__version__}", False),
            ("Developed by: Saeed Badrelden", False),
            ("Detects a project's build system, extracts its dependencies from the files it declares "
             "and generates, checks and repairs a PKGBUILD for Arch Linux.", False),
            ("<i>Built with PyQt5 and Python.</i>", True),
        ):
            lbl = QLabel(text)
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setWordWrap(True)
            layout.addWidget(lbl)
        layout.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        row.addStretch(1)
        layout.addLayout(row)
