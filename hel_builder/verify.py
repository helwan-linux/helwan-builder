# -*- coding: utf-8 -*-
"""Build the package for real (clean chroot preferred) and repair it in a loop."""
from __future__ import annotations
import shutil
import subprocess
from pathlib import Path

from .fixer import apply_fixes, parse_log
from .resolver import Resolver


def pick_builder(pref: str = "auto"):
    """Return (label, argv) or (None, None)."""
    chroot = shutil.which("extra-x86_64-build")
    if pref in ("auto", "chroot") and chroot:
        return "clean chroot (devtools)", [chroot]
    if pref == "chroot":
        return None, None
    if pref in ("auto", "makepkg") and shutil.which("makepkg"):
        return "makepkg on this machine", ["makepkg", "-f", "--noconfirm", "-s", "-C"]
    return None, None


def run(argv, cwd: Path, log_path: Path, echo=print) -> tuple:
    """Run a command, tee its output into log_path. Returns (returncode, full_text)."""
    lines = []
    with subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace") as p:
        for line in p.stdout:
            lines.append(line)
            echo("   " + line.rstrip())
        rc = p.wait()
    text = "".join(lines)
    log_path.write_text(text, encoding="utf-8")
    return rc, text


def fix_loop(pkgbuild: Path, builder: str = "auto", max_iter: int = 5, echo=print, resolver: Resolver | None = None) -> bool:
    res = resolver or Resolver()
    label, argv = pick_builder(builder)
    if not argv:
        echo("No builder available (need makepkg or devtools' extra-x86_64-build). Use `hel-builder fix PKGBUILD --log build.log` on a saved log instead.")
        return False
    workdir = pkgbuild.parent
    echo(f"Builder: {label}")
    if "chroot" not in label:
        echo("  note: building on the host can hide missing dependencies that are already installed. A clean chroot is more reliable.")
    for i in range(1, max_iter + 1):
        echo(f"\n== attempt {i}/{max_iter}: {' '.join(argv)}")
        rc, log = run(argv, workdir, workdir / f"build-attempt-{i}.log", echo)
        if rc == 0:
            echo("\nBuild succeeded.")
            return True
        text = pkgbuild.read_text(encoding="utf-8")
        new, applied, skipped = apply_fixes(text, parse_log(log, res))
        for f, why in skipped:
            echo(f"  skipped {f.pkg}: {why}")
        if not applied:
            echo("\nBuild failed and I do not know how to fix it automatically. Last lines of the log:")
            echo("\n".join("   " + l for l in log.splitlines()[-25:]))
            return False
        backup = pkgbuild.with_suffix(f".bak{i}")
        shutil.copy(pkgbuild, backup)
        pkgbuild.write_text(new, encoding="utf-8")
        echo(f"  PKGBUILD updated (backup: {backup.name}):")
        for f in applied:
            echo(f"    + {f}")
    echo("\nReached the maximum number of attempts.")
    return False
