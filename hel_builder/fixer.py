# -*- coding: utf-8 -*-
"""Read a failed build log, work out which package is missing, and patch the PKGBUILD.

This is the "repair loop": build -> parse error -> add dependency -> build again.
Works on log text, so it can be tested without Arch.
"""
from __future__ import annotations
import re
from dataclasses import dataclass

from . import knowledge as K
from .pkgtext import add_to_array, array_items, remove_from_array
from .resolver import Resolver


@dataclass
class Fix:
    kind: str      # depends | makedepends | remove
    pkg: str
    reason: str

    def __str__(self):
        return f"{self.kind:11} {self.pkg}   ({self.reason})"


def _lib_fix(pkg, reason):
    return Fix("makedepends" if pkg in K.MAKE_ONLY else "depends", pkg, reason)


def parse_log(log: str, res: Resolver | None = None) -> list:
    res = res or Resolver()
    fixes, seen = [], set()

    def add(f: Fix):
        if f.pkg and (f.kind, f.pkg) not in seen:
            seen.add((f.kind, f.pkg))
            fixes.append(f)

    # --- C/C++ : missing header
    for h in re.findall(r"fatal error:\s*([\w./+-]+\.h(?:pp|h|xx)?):\s*No such file or directory", log):
        pkg = res.header(h)
        add(_lib_fix(pkg, f"missing header <{h}>") if pkg else Fix("note", h, f"no package known for header {h}"))
    # --- linker
    for l in re.findall(r"cannot find -l([\w.+-]+)", log):
        pkg = res.lib(l)
        add(_lib_fix(pkg, f"linker cannot find -l{l}") if pkg else Fix("note", f"-l{l}", "no package known for this library"))
    # --- pkg-config
    for n in re.findall(r"Package '?([\w.+-]+)'?,? required by [^\n]*? not found", log) + \
            re.findall(r"No package '([\w.+-]+)' found", log) + \
            re.findall(r"Package ([\w.+-]+) was not found in the pkg-config search path", log) + \
            re.findall(r"The system library `([\w.+-]+)` required by crate", log) + \
            re.findall(r"Could not find ([\w.+-]+) via pkg-config", log):
        pkg = res.pkgconfig(n)
        add(_lib_fix(pkg, f"pkg-config module '{n}' not found") if pkg else Fix("note", n, f"no package known for pkg-config module {n}"))
    # --- cmake
    for n in re.findall(r'Could not find a package configuration file provided by "([\w+.-]+)"', log) + \
            re.findall(r"Could NOT find ([\w+.-]+)", log) + \
            re.findall(r"find_package\(([\w+.-]+)\)[^\n]*not found", log):
        pkg = res.cmake(n)
        add(_lib_fix(pkg, f"CMake could not find {n}") if pkg else Fix("note", n, f"no package known for CMake package {n}"))
    # --- meson
    for n in re.findall(r"Dependency\s+([\w.+-]+)\s+found:\s+NO", log) + re.findall(r"ERROR: Dependency \"([\w.+-]+)\" not found", log):
        pkg = res.pkgconfig(n) or res.cmake(n)
        add(_lib_fix(pkg, f"Meson dependency '{n}' not found") if pkg else Fix("note", n, f"no package known for Meson dependency {n}"))
    # --- OpenSSL for Rust
    if re.search(r"Could not find directory of OpenSSL installation|openssl-sys", log) and "failed to run custom build command" in log:
        add(Fix("depends", "openssl", "openssl-sys could not find OpenSSL"))
    # --- python
    for m in re.findall(r"ModuleNotFoundError: No module named '([\w.]+)'", log):
        pkg = res.py_import(m)
        if m == "build":
            pkg = "python-build"
        add(Fix("makedepends", pkg, f"Python module '{m}' missing during build") if pkg else Fix("note", m, "stdlib or unknown module"))
    if re.search(r"No module named ['\"]?installer|python: No module named installer", log):
        add(Fix("makedepends", "python-installer", "python -m installer failed"))
    # --- commands
    for c in re.findall(r"(?:line \d+: |sh: |bash: |make: |env: ['\"]?|\n)([\w.+-]+)['\"]?: (?:command not found|No such file or directory)", log):
        if c in ("cd", "install", "cp", "mv", "rm", "mkdir", "sed", "awk", "grep"):
            continue
        pkg = res.command(c)
        if pkg:
            add(Fix("makedepends", pkg, f"command '{c}' not found"))
    for c in re.findall(r"(?:Could not find|Cannot find|No such file or directory:?|not found:?)\s+(?:program|executable|command)?\s*['\"]?([\w.+-]+)['\"]?\s*(?:in PATH)?", log):
        if c in K.COMMANDS and K.COMMANDS[c]:
            add(Fix("makedepends", K.COMMANDS[c], f"program '{c}' not found"))
    if re.search(r"error: linker `cc` not found|C compiler cannot create executables|gcc: command not found", log):
        add(Fix("makedepends", "gcc", "C compiler missing (install base-devel)"))
    if re.search(r"Cannot find the git package needed to handle git sources", log):
        add(Fix("makedepends", "git", "git sources"))
    # --- bad names we guessed
    for n in re.findall(r"error: target not found: ([\w@.+-]+)", log) + \
            re.findall(r"Failed to install missing dependencies.*?\n.*?target not found: ([\w@.+-]+)", log):
        add(Fix("remove", n, "package does not exist in the repositories (maybe AUR or a wrong name)"))
    return fixes


def apply_fixes(text: str, fixes: list):
    """Return (new_text, applied, skipped)."""
    applied, skipped = [], []
    for f in fixes:
        if f.kind == "note":
            skipped.append((f, "needs a human: " + f.reason))
            continue
        have = {k: set(array_items(text, k)) for k in ("depends", "makedepends")}
        if f.kind == "remove":
            done = False
            for k in ("depends", "makedepends", "optdepends"):
                if f.pkg in have.get(k, array_items(text, k)):
                    text = remove_from_array(text, k, f.pkg)
                    done = True
            (applied if done else skipped).append(f if done else (f, "not listed"))
            continue
        if f.pkg in have["depends"] or f.pkg in have["makedepends"]:
            skipped.append((f, "already listed, so the failure has another cause"))
            continue
        text = add_to_array(text, f.kind, [f.pkg], f"hel-builder fix: {f.reason}")
        applied.append(f)
    return text, applied, skipped
