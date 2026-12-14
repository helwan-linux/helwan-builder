# -*- coding: utf-8 -*-
"""Generate .SRCINFO. Uses `makepkg --printsrcinfo` when available, otherwise a built-in writer."""
from __future__ import annotations
import re
import shutil
import subprocess
from pathlib import Path


def _expand(s: str, env: dict) -> str:
    def sub(m):
        name, mod = m.group(1) or m.group(3), m.group(2)
        val = env.get(name, "")
        if mod and mod.startswith("#"):
            pre = mod[1:]
            val = val[len(pre):] if val.startswith(pre) else val
        elif mod and mod.startswith("//"):
            a, _, b = mod[2:].partition("/")
            val = val.replace(a, b)
        return val
    return re.sub(r"\$\{(\w+)((?:#|//)[^}]*)?\}|\$(\w+)()", sub, s)


def from_pkgbuild_obj(pb) -> str:
    env = {"pkgname": pb.pkgname, "pkgver": pb.pkgver, "pkgrel": pb.pkgrel}
    for line in pb.vars:
        m = re.match(r'^(_\w+)=(?:"([^"]*)"|\'([^\']*)\'|(\S*))', line)
        if m:
            env[m.group(1)] = _expand(next(g for g in m.groups()[1:] if g is not None), env)
    L = [f"pkgbase = {pb.pkgname}"]
    if pb.pkgdesc:
        L.append(f"\tpkgdesc = {pb.pkgdesc}")
    L += [f"\tpkgver = {pb.pkgver}", f"\tpkgrel = {pb.pkgrel}"]
    if pb.url:
        L.append(f"\turl = {pb.url}")
    for k, vals in (("arch", pb.arch), ("license", pb.license), ("makedepends", pb.makedepends),
                    ("checkdepends", pb.checkdepends), ("depends", pb.depends)):
        L += [f"\t{k} = {v}" for v in vals]
    for k, v in pb.optdepends.items():
        L.append(f"\toptdepends = {k}: {v}" if v else f"\toptdepends = {k}")
    L += [f"\tprovides = {v}" for v in pb.provides] + [f"\tconflicts = {v}" for v in pb.conflicts]
    L += [f"\toptions = {v}" for v in pb.options]
    L += [f"\tsource = {_expand(v, env)}" for v in pb.source]
    L += [f"\t{pb.sums_type} = {v}" for v in pb.checksums]
    L += ["", f"pkgname = {pb.pkgname}", ""]
    return "\n".join(L)


def via_makepkg(directory: Path) -> str:
    if not shutil.which("makepkg"):
        return ""
    try:
        r = subprocess.run(["makepkg", "--printsrcinfo"], cwd=directory, capture_output=True, text=True, timeout=60)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""
