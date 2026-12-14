# -*- coding: utf-8 -*-
"""Qt front-end. All the logic lives in the engine (analyze / generate / lint); this is only a thin layer."""
import sys
from pathlib import Path

# Allow running this file directly (python app.py) as well as `hel-builder gui`.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from PyQt5.QtCore import QThread, pyqtSignal
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (QAction, QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout,
                             QLabel, QLineEdit, QMainWindow, QMessageBox, QPushButton, QTabWidget, QTextEdit,
                             QVBoxLayout, QWidget)

from hel_builder import __version__, srcinfo
from hel_builder.analyze import analyze
from hel_builder.generate import Options, generate
from hel_builder.gui.about_dialog import AboutDialog
from hel_builder.gui.help_dialog import HelpDialog
from hel_builder.lint import lint
from hel_builder.model import BUILD_SYSTEMS
from hel_builder.resolver import Resolver

HERE = Path(__file__).resolve().parent


class AnalyzeWorker(QThread):
    done = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, path, force=""):
        super().__init__()
        self.path, self.force = path, force

    def run(self):
        try:
            self.done.emit(analyze(self.path, Resolver(), force=self.force))
        except Exception as e:              # shown to the user, not swallowed
            self.failed.emit(f"{e.__class__.__name__}: {e}")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"Hel-Builder {__version__}: PKGBUILD generator")
        self.resize(1100, 820)
        icon = HERE / "assets" / "pkg.png"
        if icon.exists():
            self.setWindowIcon(QIcon(str(icon)))
        self.analysis = None
        self.pkgbuild = None
        self.worker = None
        self._build_ui()
        self._menu()

    # ------------------------------------------------------------------ UI
    def _menu(self):
        m = self.menuBar().addMenu("&Help")
        for text, slot in (("Usage guide", lambda: HelpDialog(self).exec_()),
                           ("About Hel-Builder", lambda: AboutDialog(self).exec_())):
            act = QAction(text, self)
            act.triggered.connect(slot)
            m.addAction(act)

    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        lay = QVBoxLayout(root)

        self.btn_open = QPushButton("Open project folder…")
        self.btn_open.setMinimumHeight(48)
        self.btn_open.clicked.connect(self.open_project)
        lay.addWidget(self.btn_open)
        self.status = QLabel("Pick a project folder to start.")
        lay.addWidget(self.status)

        self.tabs = QTabWidget()
        lay.addWidget(self.tabs)

        info = QWidget()
        form = QFormLayout(info)
        self.le_name, self.le_ver = QLineEdit(), QLineEdit()
        self.le_desc, self.le_url, self.le_lic = QLineEdit(), QLineEdit(), QLineEdit()
        self.le_maint = QLineEdit()
        self.le_maint.setPlaceholderText("Your Name <you@example.com>")
        self.cb_system = QComboBox()
        self.cb_system.addItems(sorted(BUILD_SYSTEMS))
        self.cb_system.activated.connect(self.reanalyze)
        self.cb_mode = QComboBox()
        self.cb_mode.addItems(["auto", "release", "git", "local"])
        self.ck_explain = QCheckBox("Comment every dependency with the reason it was added")
        for label, w in (("Package name", self.le_name), ("Version", self.le_ver), ("Description", self.le_desc),
                         ("URL", self.le_url), ("License (SPDX)", self.le_lic), ("Maintainer", self.le_maint),
                         ("Build system", self.cb_system), ("Source type", self.cb_mode), ("", self.ck_explain)):
            form.addRow(QLabel(f"<b>{label}</b>") if label else QLabel(""), w)
        self.tabs.addTab(info, "Project")

        self.te_analysis = QTextEdit()
        self.te_analysis.setReadOnly(True)
        self.tabs.addTab(self.te_analysis, "Analysis")

        self.te_out = QTextEdit()
        self.te_out.setStyleSheet("font-family: monospace;")
        self.tabs.addTab(self.te_out, "PKGBUILD")

        self.te_lint = QTextEdit()
        self.te_lint.setReadOnly(True)
        self.tabs.addTab(self.te_lint, "Check")

        row = QHBoxLayout()
        for text, slot in (("Generate", self.generate), ("Check", self.check), ("Save…", self.save)):
            b = QPushButton(text)
            b.setMinimumHeight(40)
            b.clicked.connect(slot)
            row.addWidget(b)
        lay.addLayout(row)

    # ------------------------------------------------------------------ actions
    def open_project(self):
        path = QFileDialog.getExistingDirectory(self, "Select project folder")
        if path:
            self.path = path
            self._analyze(path, "")

    def reanalyze(self):
        if getattr(self, "path", None):
            self._analyze(self.path, self.cb_system.currentText())

    def _analyze(self, path, force):
        self.status.setText("Analysing…")
        self.btn_open.setEnabled(False)
        self.worker = AnalyzeWorker(path, force)
        self.worker.done.connect(self._analysed)
        self.worker.failed.connect(self._failed)
        self.worker.start()

    def _failed(self, msg):
        self.btn_open.setEnabled(True)
        self.status.setText("Analysis failed.")
        QMessageBox.critical(self, "Analysis failed", msg)

    def _analysed(self, a):
        from hel_builder.cli import _report
        self.btn_open.setEnabled(True)
        self.analysis = a
        self.le_name.setText(a.name)
        self.le_ver.setText(a.version)
        self.le_desc.setText(a.description)
        self.le_url.setText(a.url)
        self.le_lic.setText(" ".join(a.licenses))
        self.cb_system.setCurrentText(a.primary)
        self.te_analysis.setPlainText(_report(a))
        self.status.setText(f"Detected: {BUILD_SYSTEMS.get(a.primary, a.primary)}")
        self.generate()

    def _options(self):
        return Options(mode=self.cb_mode.currentText(), name=self.le_name.text().strip(),
                       version=self.le_ver.text().strip(), url=self.le_url.text().strip(),
                       desc=self.le_desc.text().strip(), license=self.le_lic.text().strip(),
                       maintainer=self.le_maint.text().strip(), explain=self.ck_explain.isChecked())

    def generate(self):
        if not self.analysis:
            QMessageBox.information(self, "Hel-Builder", "Open a project folder first.")
            return
        self.pkgbuild = generate(self.analysis, self._options())
        self.te_out.setPlainText(self.pkgbuild.render(explain=self.ck_explain.isChecked()))
        self.tabs.setCurrentWidget(self.te_out)
        self.check()

    def check(self):
        issues = lint(self.te_out.toPlainText())
        self.te_lint.setPlainText("\n".join(str(i) for i in issues) or "No problems found.")

    def save(self):
        if not self.pkgbuild:
            return
        d = QFileDialog.getExistingDirectory(self, "Save PKGBUILD in…")
        if not d:
            return
        out = Path(d)
        text = self.te_out.toPlainText()
        (out / "PKGBUILD").write_text(text, encoding="utf-8")
        info = srcinfo.via_makepkg(out) or srcinfo.from_pkgbuild_obj(self.pkgbuild)
        (out / ".SRCINFO").write_text(info, encoding="utf-8")
        self.status.setText(f"Saved PKGBUILD and .SRCINFO in {out}")


def main():
    app = QApplication(sys.argv)
    qss = HERE / "helwan_style.qss"
    if qss.exists():
        app.setStyleSheet(qss.read_text(encoding="utf-8"))
    w = MainWindow()
    w.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
