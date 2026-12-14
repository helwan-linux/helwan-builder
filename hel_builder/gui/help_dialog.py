# -*- coding: utf-8 -*-
from PyQt5.QtWidgets import QDialog, QHBoxLayout, QPushButton, QTextBrowser, QVBoxLayout

HELP_HTML = """
<h2>Hel-Builder: usage</h2>
<ol>
<li><b>Open project…</b> pick the project folder (a git checkout or an unpacked release).
    Hel-Builder detects the build system (C/C++ with CMake, Meson, autotools or Makefile, Rust, Go,
    Python, Node.js, Java, Ruby, Perl, Zig, shell …) and reads the dependencies the project itself declares.</li>
<li>Review the fields. Every dependency is listed on the <b>Analysis</b> tab together with the reason it was added.</li>
<li><b>Generate</b> creates the PKGBUILD. <b>Check</b> lints it (and runs namcap if installed).</li>
<li><b>Save</b> writes <code>PKGBUILD</code> and <code>.SRCINFO</code> to a folder.</li>
</ol>
<h3>Source type</h3>
<ul>
<li><b>auto</b>: release tarball when a version tag exists, otherwise a <code>-git</code> package.</li>
<li><b>release</b>: tarball of a tag. Run <code>updpkgsums</code> afterwards.</li>
<li><b>git</b>: <code>-git</code> package with a <code>pkgver()</code> function.</li>
<li><b>local</b>: leave <code>source=()</code> for you to fill.</li>
</ul>
<h3>Important</h3>
<ul>
<li>The generated file is a strong draft, not a guarantee. Always build it in a clean chroot
    (<code>extra-x86_64-build</code>) or run <code>hel-builder fix PKGBUILD</code>, which builds, reads the errors and
    adds the missing dependencies automatically.</li>
<li>Read the “Review before publishing” notes at the top of the generated file.</li>
<li>Arch wiki: <a href="https://wiki.archlinux.org/title/PKGBUILD">PKGBUILD</a>,
    <a href="https://wiki.archlinux.org/title/Arch_package_guidelines">package guidelines</a>.</li>
</ul>
"""


class HelpDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Hel-Builder Help")
        self.resize(720, 520)
        layout = QVBoxLayout(self)
        view = QTextBrowser()
        view.setOpenExternalLinks(True)
        view.setHtml(HELP_HTML)
        layout.addWidget(view)
        row = QHBoxLayout()
        row.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        row.addStretch(1)
        layout.addLayout(row)
