# -*- coding: utf-8 -*-
"""Command line interface:  hel-builder {analyze|gen|check|fix|resolve|gui}"""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .analyze import analyze
from .generate import Options, generate
from .lint import lint, run_namcap
from .model import BUILD_SYSTEMS, sanitize_pkgname
from .resolver import Resolver
from . import srcinfo


def _report(a) -> str:
    L = [f"Project      : {a.root}" + (f"  (build files in ./{a.subdir})" if a.subdir else ""),
         f"Build system : {BUILD_SYSTEMS.get(a.primary, a.primary)}",
         f"Languages    : {', '.join(a.languages) or '-'}",
         f"Name/version : {a.name or '?'} {a.version or '?'}",
         f"License      : {', '.join(a.licenses) or '?'}",
         f"URL          : {a.url or '?'}",
         f"Binaries     : {', '.join(a.binaries) or '-'}",
         f"Arch-specific: {'yes' if a.native else 'no'}"]
    for title, ds in (("depends", a.depends), ("makedepends", a.makedepends)):
        L.append(f"\n{title}:")
        for p in ds:
            L.append(f"  {p:28} <- {ds.items[p]}")
        if not ds:
            L.append("  (none)")
    if a.optdepends:
        L.append("\noptdepends:")
        L += [f"  {p:28} <- {r}" for p, r in sorted(a.optdepends.items())]
    if a.unresolved:
        L.append("\nCould not map to an Arch package:\n  " + ", ".join(a.unresolved))
    if a.extra.get("unknown_headers"):
        L.append("\nUnrecognised headers (ignored): " + ", ".join(a.extra["unknown_headers"]))
    if a.notes:
        L.append("\nNotes:")
        L += [f"  - {n}" for n in a.notes]
    return "\n".join(L)


def cmd_analyze(args):
    a = analyze(args.path, Resolver(not args.offline), force=args.build_system)
    if args.json:
        print(json.dumps({"build_system": a.primary, "subdir": a.subdir, "name": a.name, "version": a.version,
                          "licenses": a.licenses, "url": a.url, "binaries": a.binaries, "native": a.native,
                          "depends": a.depends.items, "makedepends": a.makedepends.items,
                          "optdepends": a.optdepends, "unresolved": a.unresolved, "notes": a.notes}, indent=2))
    else:
        print(_report(a))
    return 0


def _options(args) -> Options:
    return Options(mode=args.mode, name=args.name or "", version=args.version or "", url=args.url or "",
                   source_url=args.source or "", maintainer=args.maintainer or "", arch=args.arch or "",
                   explain=args.explain, fetch_checksum=args.fetch_checksum, with_check=args.check, desc=args.desc or "",
                   license=args.license or "")


def cmd_gen(args):
    a = analyze(args.path, Resolver(not args.offline), force=args.build_system)
    pb = generate(a, _options(args))
    text = pb.render(explain=args.explain)
    if args.output == "-":
        sys.stdout.write(text)
        return 0
    out = Path(args.output or f"hel-out/{pb.pkgname}")
    out.mkdir(parents=True, exist_ok=True)
    (out / "PKGBUILD").write_text(text, encoding="utf-8")
    si = srcinfo.via_makepkg(out) or srcinfo.from_pkgbuild_obj(pb)
    (out / ".SRCINFO").write_text(si, encoding="utf-8")
    print(f"Detected: {BUILD_SYSTEMS.get(a.primary)}  ->  {pb.pkgname} {pb.pkgver}")
    print(f"Wrote {out / 'PKGBUILD'} and {out / '.SRCINFO'}")
    issues = lint(text)
    for i in issues:
        print("  " + str(i))
    if pb.todo:
        print("\nReview before publishing:")
        for t in pb.todo:
            print(f"  - {t}")
    if args.fix:
        from .verify import fix_loop
        ok = fix_loop(out / "PKGBUILD", args.builder, args.max_iter)
        (out / ".SRCINFO").write_text(srcinfo.via_makepkg(out) or si, encoding="utf-8")
        return 0 if ok else 1
    return 1 if any(i.level == "error" for i in issues) else 0


def cmd_check(args):
    p = Path(args.pkgbuild)
    issues = lint(p.read_text(encoding="utf-8"))
    if args.namcap:
        issues += run_namcap(str(p))
    for i in issues:
        print(i)
    errs = sum(i.level == "error" for i in issues)
    print(f"\n{errs} error(s), {sum(i.level == 'warn' for i in issues)} warning(s)")
    return 1 if errs else 0


def cmd_fix(args):
    from .fixer import apply_fixes, parse_log
    p = Path(args.pkgbuild)
    if args.log:
        log = Path(args.log).read_text(encoding="utf-8", errors="replace")
        text = p.read_text(encoding="utf-8")
        new, applied, skipped = apply_fixes(text, parse_log(log, Resolver(not args.offline)))
        for f in applied:
            print("  + " + str(f))
        for f, why in skipped:
            print(f"  ! {f.pkg}: {why}")
        if applied and not args.dry_run:
            p.with_suffix(".bak").write_text(text, encoding="utf-8")
            p.write_text(new, encoding="utf-8")
            print(f"Updated {p} (backup: {p.with_suffix('.bak').name})")
        elif not applied:
            print("Nothing to fix automatically.")
        return 0
    from .verify import fix_loop
    return 0 if fix_loop(p, args.builder, args.max_iter) else 1


def cmd_resolve(args):
    r = Resolver(not args.offline)
    for n in args.names:
        kind, _, val = n.partition(":")
        if not val:
            kind, val = "pc", n
        fn = {"pc": r.pkgconfig, "header": r.header, "lib": r.lib, "cmake": r.cmake, "cmd": r.command,
              "py": r.py_import, "pypi": r.pypi}.get(kind)
        print(f"{n:32} -> {fn(val) or '(unknown)'}" if fn else f"{n}: unknown kind '{kind}'")
    return 0


def cmd_gui(args):
    from .gui.app import main
    return main()


def build_parser():
    p = argparse.ArgumentParser(prog="hel-builder", description="Generate, check and repair PKGBUILD files for any project.")
    p.add_argument("--version", action="version", version=f"hel-builder {__version__}")
    sp = p.add_subparsers(dest="cmd", required=True)

    def common(s):
        s.add_argument("--offline", action="store_true", help="never ask pacman (use built-in tables only)")
        s.add_argument("--build-system", default="", choices=[""] + sorted(BUILD_SYSTEMS), help="force the build system")

    a = sp.add_parser("analyze", help="show what the project is and what it needs")
    a.add_argument("path")
    a.add_argument("--json", action="store_true")
    common(a)
    a.set_defaults(fn=cmd_analyze)

    g = sp.add_parser("gen", help="generate PKGBUILD + .SRCINFO")
    g.add_argument("path")
    g.add_argument("-o", "--output", help="output directory (default hel-out/<pkgname>); '-' prints to stdout")
    g.add_argument("--mode", choices=["auto", "release", "git", "local"], default="auto",
                   help="source type: release tarball, -git package, or none (default: auto)")
    g.add_argument("--name"), g.add_argument("--version-override", dest="version"), g.add_argument("--url")
    g.add_argument("--license", help="override, e.g. MIT or 'GPL-3.0-or-later'")
    g.add_argument("--desc"), g.add_argument("--source", help="explicit source URL (repo or tarball)")
    g.add_argument("--maintainer"), g.add_argument("--arch", help="e.g. 'x86_64 aarch64'")
    g.add_argument("--explain", action="store_true", help="comment every dependency with the reason it was added")
    g.add_argument("--fetch-checksum", action="store_true", help="download the release tarball to compute sha256")
    g.add_argument("--check", action="store_true", help="add a check() function")
    g.add_argument("--fix", action="store_true", help="after generating, build and auto-repair in a loop")
    g.add_argument("--builder", default="auto", choices=["auto", "chroot", "makepkg"])
    g.add_argument("--max-iter", type=int, default=5)
    common(g)
    g.set_defaults(fn=cmd_gen)

    c = sp.add_parser("check", help="lint a PKGBUILD (and run namcap if installed)")
    c.add_argument("pkgbuild")
    c.add_argument("--namcap", action="store_true")
    c.set_defaults(fn=cmd_check)

    f = sp.add_parser("fix", help="build and repair a PKGBUILD, or repair it from a saved build log")
    f.add_argument("pkgbuild")
    f.add_argument("--log", help="parse this build log instead of building")
    f.add_argument("--dry-run", action="store_true")
    f.add_argument("--builder", default="auto", choices=["auto", "chroot", "makepkg"])
    f.add_argument("--max-iter", type=int, default=5)
    f.add_argument("--offline", action="store_true")
    f.set_defaults(fn=cmd_fix)

    r = sp.add_parser("resolve", help="look up Arch packages: pc:gtk+-3.0  header:zlib.h  lib:ssl  cmake:SDL2  cmd:ninja  py:yaml")
    r.add_argument("names", nargs="+")
    r.add_argument("--offline", action="store_true")
    r.set_defaults(fn=cmd_resolve)

    u = sp.add_parser("gui", help="open the graphical interface")
    u.set_defaults(fn=cmd_gui)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except FileNotFoundError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
