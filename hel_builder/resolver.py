# -*- coding: utf-8 -*-
"""Map things a project asks for (pkg-config names, headers, -l flags, ...) to Arch packages.

1. Look in the built-in tables (works anywhere).
2. If we are running on Arch with pacman, ask the real repositories (pacman -F / -Si).
"""
from __future__ import annotations
import re
import shutil
import subprocess
import sys
from . import knowledge as K


def _stdlib() -> set:
    return set(getattr(sys, "stdlib_module_names", ())) | {"__future__"}


class Resolver:
    def __init__(self, use_system: bool = True):
        self.pacman = bool(use_system and shutil.which("pacman"))
        self._cache: dict = {}

    # ---------------------------------------------------------------- system
    def _run(self, *cmd) -> str:
        key = cmd
        if key in self._cache:
            return self._cache[key]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        self._cache[key] = out
        return out

    def owner(self, path: str) -> str:
        """Which repo package ships this file? (needs `pacman -Fy` once)"""
        if not self.pacman:
            return ""
        out = self._run("pacman", "-F", "--machinereadable", path)
        for line in out.splitlines():
            f = line.split("\0")
            if len(f) >= 2 and f[0] in {"core", "extra", "multilib"}:
                return f[1]
        return ""

    def exists(self, pkg: str):
        """True/False if we can tell, None if pacman is not available."""
        if not self.pacman:
            return None
        out = self._run("pacman", "-Si", pkg)
        if out.strip():
            return True
        return bool(self._run("pacman", "-Ssq", f"^{re.escape(pkg)}$").strip())

    # ---------------------------------------------------------------- mapping
    def pkgconfig(self, name: str) -> str:
        base = re.split(r"[<>=!\s]", name.strip())[0]
        if not base:
            return ""
        m = re.match(r"Qt([56])(\w+)", base)
        if m:
            return K.QT_MODULES[m.group(1)].get(m.group(2).lower(), f"qt{m.group(1)}-base")
        pkg = K.PKGCONFIG.get(base) or K.PKGCONFIG.get(base.lower())
        if pkg:
            return pkg
        for d in ("usr/lib/pkgconfig", "usr/share/pkgconfig"):
            pkg = self.owner(f"{d}/{base}.pc")
            if pkg:
                return pkg
        return ""

    def header(self, h: str) -> str:
        if h in K.HEADERS:
            return K.HEADERS[h]
        low = {k.lower(): v for k, v in K.HEADERS.items()}
        if h.lower() in low:
            return low[h.lower()]
        return self.owner(f"usr/include/{h}")

    def lib(self, name: str) -> str:
        if name in K.LINKLIBS:
            return K.LINKLIBS[name]
        return self.owner(f"usr/lib/lib{name}.so")

    def cmake(self, name: str) -> str:
        n = name.strip().lower()
        if n in K.CMAKE_FIND:
            return K.CMAKE_FIND[n]
        m = re.match(r"qt([56])$", n)
        if m:
            return f"qt{m.group(1)}-base"
        pkg = self.pkgconfig(name)
        if pkg:
            return pkg
        for d in ("usr/lib/cmake", "usr/share/cmake"):
            pkg = self.owner(f"{d}/{name}")
            if pkg:
                return pkg
        return ""

    def command(self, cmd: str) -> str:
        if cmd in K.COMMANDS:
            return K.COMMANDS[cmd]
        return self.owner(f"usr/bin/{cmd}")

    # ---------------------------------------------------------------- python
    def pypi(self, dist: str) -> str:
        d = re.sub(r"[-_.]+", "-", dist.strip().lower())
        if d in K.PYPI_TO_ARCH:
            return K.PYPI_TO_ARCH[d]
        if dist.lower() in K.PYPI_TO_ARCH:
            return K.PYPI_TO_ARCH[dist.lower()]
        return d if d.startswith("python-") else f"python-{d}"

    def py_import(self, mod: str) -> str:
        top = mod.split(".")[0]
        if top in _stdlib():
            return ""
        if top in K.IMPORT_TO_ARCH:
            return K.IMPORT_TO_ARCH[top]
        return self.pypi(top)

    def is_stdlib(self, mod: str) -> bool:
        return mod.split(".")[0] in _stdlib()
