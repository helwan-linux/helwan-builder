# -*- coding: utf-8 -*-
"""Data model shared by the analyzers and the generators."""
from __future__ import annotations
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import knowledge as K

SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "target", "build", "dist", "__pycache__",
             "venv", ".venv", "env", ".tox", ".mypy_cache", ".idea", ".vscode", "vendor",
             "third_party", "third-party", "extern", "external", "deps", "subprojects", ".cache"}


@dataclass
class DepSet:
    """pkg -> reason. Keeps *why* every dependency was added so the user can trust it."""
    items: dict = field(default_factory=dict)

    def add(self, pkg: str, reason: str = ""):
        if pkg and pkg not in self.items:
            self.items[pkg] = reason

    def update(self, other: "DepSet"):
        for p, r in other.items.items():
            self.add(p, r)

    def discard(self, pkg: str):
        self.items.pop(pkg, None)

    def __iter__(self):
        return iter(sorted(self.items))

    def __contains__(self, p):
        return p in self.items

    def __bool__(self):
        return bool(self.items)

    def __len__(self):
        return len(self.items)


@dataclass
class Analysis:
    root: Path
    subdir: str = ""                      # where the build files live (relative to root)
    name: str = ""
    version: str = ""
    description: str = ""
    url: str = ""
    licenses: list = field(default_factory=list)
    license_files: list = field(default_factory=list)
    primary: str = "unknown"              # build system id (see BUILD_SYSTEMS)
    languages: list = field(default_factory=list)
    native: bool = False                  # produces arch-specific files?
    depends: DepSet = field(default_factory=DepSet)
    makedepends: DepSet = field(default_factory=DepSet)
    checkdepends: DepSet = field(default_factory=DepSet)
    optdepends: dict = field(default_factory=dict)   # pkg -> reason
    unresolved: list = field(default_factory=list)   # things we saw but could not map
    binaries: list = field(default_factory=list)
    desktop_files: list = field(default_factory=list)
    icon_files: list = field(default_factory=list)
    git_url: str = ""
    git_tags: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    extra: dict = field(default_factory=dict)

    @property
    def base(self) -> Path:
        return self.root / self.subdir if self.subdir else self.root

    def note(self, text: str):
        if text not in self.notes:
            self.notes.append(text)


BUILD_SYSTEMS = {
    "cargo": "Rust (cargo)", "go": "Go", "python": "Python (PEP 517 / setuptools)",
    "python-script": "Python scripts (no packaging files)", "cmake": "C/C++ (CMake)",
    "meson": "C/C++ (Meson)", "autotools": "C/C++ (autotools)", "make": "C/C++ (Makefile)",
    "qmake": "C++ (Qt qmake)", "plain-c": "C/C++ (no build system)", "npm": "Node.js (npm)",
    "maven": "Java (Maven)", "gradle": "Java (Gradle)", "gem": "Ruby (gem)",
    "perl": "Perl", "zig": "Zig", "shell": "Shell script", "unknown": "Unknown",
}


# ---------------------------------------------------------------- file helpers
def read_text(p: Path, limit: int = 400_000) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="ignore")[:limit]
    except OSError:
        return ""


def walk(root: Path, max_files: int = 20000):
    """os.walk that skips junk dirs (the old tool scanned .git and node_modules!)."""
    import os
    n = 0
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in SKIP_DIRS and not d.startswith(".")]
        for f in fns:
            n += 1
            if n > max_files:
                return
            yield Path(dp) / f


def sanitize_pkgname(s: str) -> str:
    s = re.sub(r"[^a-z0-9@._+-]+", "-", s.strip().lower()).strip("-._+")
    return s or "unnamed"


def sanitize_version(v: str) -> str:
    v = (v or "").strip().lstrip("vV")
    v = re.sub(r"[\s:/-]+", "_", v)
    return v or "0.1.0"


def clean_desc(d: str) -> str:
    d = re.sub(r"\s+", " ", (d or "").strip())
    d = d.rstrip(".")
    return d[:100].rstrip() if len(d) > 100 else d


# ---------------------------------------------------------------- licenses
def normalize_license(raw: str) -> list:
    """'MIT OR Apache-2.0' -> ['MIT','Apache-2.0'];  'GPLv3+' -> ['GPL-3.0-or-later']."""
    if not raw:
        return []
    raw = raw.strip()
    parts = re.split(r"\s+(?:OR|AND|or|and)\s+|\s*/\s*|\s*;\s*|\s*,\s*", raw.strip("() "))
    out = []
    for p in parts:
        p = p.strip().strip("()")
        if not p:
            continue
        key = p.lower()
        spdx = K.SPDX.get(key) or K.CLASSIFIERS.get(key)
        if not spdx:
            # already an SPDX-looking id?  keep it as is
            spdx = p if re.fullmatch(r"[A-Za-z0-9.+-]+", p) else "custom:" + re.sub(r"\W+", "-", p)
        if spdx not in out:
            out.append(spdx)
    return out


def _gpl_variant(base: Path, family: str, ver: str) -> str:
    """The LICENSE file always contains 'any later version' in its appendix, so look at source headers."""
    later = only = 0
    n = 0
    for p in walk(base, 3000):
        if p.suffix.lower() not in {".c", ".h", ".cpp", ".cc", ".hpp", ".py", ".rs", ".go", ".js", ".sh", ".ac", ".am"}:
            continue
        head = read_text(p, 3000)
        if re.search(r"any later version|or \(at your option\) any later|or later", head, re.I):
            later += 1
        elif re.search(r"version\s+" + re.escape(ver) + r"\s+(?:of the License|only)", head, re.I):
            only += 1
        n += 1
        if n > 60:
            break
    suffix = "or-later" if later > only else "only"
    ident = f"{family}-{ver}.0" if family == "GPL" or family == "AGPL" else f"{family}-{ver}"
    return f"{ident}-{suffix}"


def sniff_license_file(path: Path, base: Path) -> str:
    t = read_text(path, 6000)
    tl = t.lower()
    if "gnu affero general public license" in tl:
        return _gpl_variant(base, "AGPL", "3")
    if "gnu lesser general public license" in tl:
        return _gpl_variant(base, "LGPL", "3" if "version 3" in tl else "2.1")
    if "gnu library general public license" in tl:
        return "LGPL-2.0-or-later"
    if "gnu general public license" in tl:
        return _gpl_variant(base, "GPL", "3" if "version 3" in tl else "2")
    if "apache license" in tl and "version 2.0" in tl:
        return "Apache-2.0"
    if "mozilla public license" in tl and "2.0" in tl:
        return "MPL-2.0"
    if "boost software license" in tl:
        return "BSL-1.0"
    if "free and unencumbered software" in tl:
        return "Unlicense"
    if "permission is hereby granted, free of charge" in tl:
        return "MIT"
    if "permission to use, copy, modify, and/or distribute" in tl or "isc license" in tl:
        return "ISC"
    if "redistribution and use in source and binary forms" in tl:
        return "BSD-3-Clause" if "neither the name" in tl or "may be used to endorse" in tl else "BSD-2-Clause"
    if "this software is provided 'as-is'" in tl or "zlib license" in tl:
        return "Zlib"
    return ""


def find_license_files(base: Path) -> list:
    pats = re.compile(r"^(licen[sc]e|copying|unlicense|copyright)(\.(txt|md|rst))?$|^licen[sc]e[-_.]", re.I)
    out = []
    try:
        for p in sorted(base.iterdir()):
            if p.is_file() and pats.match(p.name):
                out.append(p.name)
        for sub in ("LICENSES", "licenses", "LICENSE.d"):
            d = base / sub
            if d.is_dir():
                out += [f"{sub}/{p.name}" for p in sorted(d.iterdir()) if p.is_file()]
    except OSError:
        pass
    return out[:6]
