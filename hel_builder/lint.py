# -*- coding: utf-8 -*-
"""Static PKGBUILD checks (no root, no network). namcap/makepkg are used when installed."""
from __future__ import annotations
import re
import shutil
import subprocess
from dataclasses import dataclass

from . import knowledge as K
from .pkgtext import array_items, find_array, scalar

VALID_SPDX = set(K.SPDX.values()) | {"BSD-3-Clause", "BSD-2-Clause", "BSD-1-Clause", "MIT-0", "Apache-1.1",
                                    "MPL-1.1", "OFL-1.1", "CC-BY-4.0", "CC-BY-SA-4.0", "GPL-2.0-only", "LGPL-2.0-or-later",
                                    "Python-2.0", "PostgreSQL", "X11", "NCSA", "HPND", "custom"}
COMPILED_HINTS = {"cargo", "rust", "go", "cmake", "meson", "gcc", "clang", "zig", "autoconf", "automake", "qt5-base", "qt6-base"}


@dataclass
class Issue:
    level: str   # error | warn | info
    msg: str

    def __str__(self):
        return f"[{self.level.upper():5}] {self.msg}"


def lint(text: str) -> list:
    out = []
    add = lambda lv, m: out.append(Issue(lv, m))
    # 1. bash syntax
    if shutil.which("bash"):
        r = subprocess.run(["bash", "-n"], input=text, capture_output=True, text=True)
        if r.returncode != 0:
            add("error", "bash syntax error: " + r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "bash syntax error")
    # 2. required fields
    for k in ("pkgname", "pkgver", "pkgrel"):
        if not scalar(text, k) and not find_array(text, k):
            add("error", f"missing `{k}`")
    if not find_array(text, "arch"):
        add("error", "missing `arch=()`")
    pkgname = scalar(text, "pkgname")
    pkgver = scalar(text, "pkgver")
    if re.search(r"[-:\s]", pkgver):
        add("error", f"pkgver '{pkgver}' contains a hyphen, colon or space (use '_' instead)")
    if not scalar(text, "pkgdesc") or "TODO" in scalar(text, "pkgdesc"):
        add("warn", "pkgdesc is empty or a TODO")
    elif pkgname and scalar(text, "pkgdesc").lower().startswith(pkgname.lower() + " "):
        add("warn", "pkgdesc should not repeat the package name at the start")
    elif len(scalar(text, "pkgdesc")) > 100:
        add("warn", "pkgdesc is longer than 100 characters")
    if not scalar(text, "url"):
        add("warn", "url is empty")
    # 3. license
    lic = array_items(text, "license")
    if not lic or lic == ["unknown"]:
        add("error", "license is missing/unknown: it is mandatory")
    else:
        for l in lic:
            if l not in VALID_SPDX and not l.startswith(("custom", "LicenseRef-")):
                add("warn", f"license '{l}' is not a known SPDX identifier")
    # 4. arch
    arch = array_items(text, "arch")
    deps = set(array_items(text, "makedepends")) | set(array_items(text, "depends"))
    if arch == ["any"] and deps & COMPILED_HINTS:
        add("warn", "arch=('any') but the build uses a compiler toolchain: should be arch-specific (x86_64)")
    # 5. sources / checksums
    src = array_items(text, "source")
    for sumtype in ("sha256sums", "sha512sums", "b2sums", "md5sums", "sha1sums"):
        sums = array_items(text, sumtype)
        if sums or find_array(text, sumtype):
            if len(sums) != len(src):
                add("error", f"{sumtype} has {len(sums)} entries but source has {len(src)}")
            for s, c in zip(src, sums):
                if c == "SKIP" and not s.startswith(("git+", "svn+", "hg+", "bzr+")):
                    add("warn", f"checksum for '{s[:50]}' is SKIP: run `updpkgsums`")
            break
    else:
        if src:
            add("error", "source is set but no checksum array was found")
    if pkgname.endswith("-git"):
        if not re.search(r"(?m)^pkgver\(\)", text):
            add("warn", "-git package without a pkgver() function")
        if "git" not in deps:
            add("warn", "git sources need `git` in makedepends")
    # 6. functions
    if not re.search(r"(?m)^package(_[\w+.-]+)?\(\)", text):
        add("error", "no package() function")
    # 7. bad practice
    pats = [
        (r"\bsudo\b", "error", "never use sudo inside a PKGBUILD"),
        (r"python\s+setup\.py\s+install", "warn", "`setup.py install` is deprecated: use python -m build + python -m installer"),
        (r"\bpip\s+install\b", "warn", "pip install inside a PKGBUILD bypasses pacman: package the dependencies instead"),
        (r"/usr/local", "warn", "/usr/local must not be used by packages"),
        (r"\$HOME|~/", "warn", "PKGBUILD should not touch $HOME"),
        (r"npm\s+install\s+-g(?![^\n]*--prefix)", "error", "`npm install -g` without --prefix \"$pkgdir/usr\" installs on the build machine"),
        (r"(?m)^\s*(?:install|cp|mv|ln)\b[^\n#]*\s\"?/(?:usr|etc|opt|bin)/", "error", "writes to an absolute path outside $pkgdir"),
        (r"\bcurl\b[^\n]*\|\s*(?:ba)?sh", "error", "piping downloads into a shell is not allowed"),
    ]
    for pat, lv, msg in pats:
        m = re.search(pat, text)
        if m:
            line = text[:m.start()].count("\n") + 1
            add(lv, f"line {line}: {msg}")
    n = len(re.findall(r"TODO", text))
    if n:
        add("info", f"{n} TODO marker(s) left in the file")
    return out


def run_namcap(path: str) -> list:
    if not shutil.which("namcap"):
        return [Issue("info", "namcap is not installed: skipped (pacman -S namcap)")]
    r = subprocess.run(["namcap", path], capture_output=True, text=True)
    lines = [l for l in (r.stdout + r.stderr).splitlines() if l.strip()]
    return [Issue("warn" if " W: " in l else "error" if " E: " in l else "info", f"namcap: {l}") for l in lines] or \
           [Issue("info", "namcap: no complaints")]
