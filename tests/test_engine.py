# -*- coding: utf-8 -*-
"""Run with:  python3 -m unittest discover -s tests -v   (no Arch, no network needed)"""
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from hel_builder.analyze import analyze            # noqa: E402
from hel_builder.fixer import apply_fixes, parse_log  # noqa: E402
from hel_builder.generate import Options, generate    # noqa: E402
from hel_builder.lint import lint                      # noqa: E402
from hel_builder.pkgtext import add_to_array, array_items, remove_from_array  # noqa: E402
from hel_builder.resolver import Resolver              # noqa: E402

RES = Resolver(use_system=False)


def mk(tree: dict) -> Path:
    root = Path(tempfile.mkdtemp())
    for rel, content in tree.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(content))
    return root


def gen(tree, **kw):
    root = mk(tree)
    a = analyze(root, RES)
    return a, generate(a, Options(**kw))


class Detection(unittest.TestCase):
    def test_build_systems(self):
        cases = {
            "cargo": {"Cargo.toml": '[package]\nname="x"\nversion="1.0.0"\n', "src/main.rs": "fn main(){}"},
            "go": {"go.mod": "module example.com/x\ngo 1.22\n", "main.go": "package main\nfunc main(){}\n"},
            "cmake": {"CMakeLists.txt": "project(x VERSION 1.0)\n"},
            "meson": {"meson.build": "project('x','c',version:'1.0')\n"},
            "autotools": {"configure.ac": "AC_INIT([x],[1.0])\n"},
            "make": {"Makefile": "all:\n\techo\n"},
            "python": {"pyproject.toml": '[project]\nname="x"\nversion="1"\n'},
            "npm": {"package.json": '{"name":"x","version":"1.0.0"}'},
            "maven": {"pom.xml": "<project><artifactId>x</artifactId><version>1</version></project>"},
            "zig": {"build.zig": ""},
            "python-script": {"a.py": "print(1)\n"},
            "plain-c": {"a.c": "int main(){}\n"},
        }
        for expected, tree in cases.items():
            with self.subTest(expected):
                self.assertEqual(analyze(mk(tree), RES).primary, expected)

    def test_build_files_in_subdir(self):
        a = analyze(mk({"README.md": "x", "app/Cargo.toml": '[package]\nname="x"\nversion="1.0.0"\n'}), RES)
        self.assertEqual((a.primary, a.subdir), ("cargo", "app"))


class Dependencies(unittest.TestCase):
    def test_python_script_ignores_stdlib_and_local_modules(self):
        a, _ = gen({"main.py": "import os, sys\nimport helper\nimport yaml\nfrom PIL import Image\n"
                               "try:\n    import numpy\nexcept ImportError:\n    numpy = None\n"
                               "if __name__ == '__main__':\n    pass\n", "helper.py": "x = 1\n"})
        self.assertEqual(set(a.depends), {"python", "python-yaml", "python-pillow"})
        self.assertIn("python-numpy", a.optdepends)

    def test_pyproject_windows_only_dep_skipped(self):
        a, _ = gen({"pyproject.toml": '[build-system]\nrequires=["setuptools"]\nbuild-backend="setuptools.build_meta"\n'
                                      '[project]\nname="x"\nversion="1"\ndependencies=["PyYAML","pywin32; sys_platform==\'win32\'"]\n'})
        self.assertIn("python-yaml", a.depends)
        self.assertNotIn("python-pywin32", a.depends)

    def test_c_headers_and_pkgconfig_in_makefile(self):
        a, _ = gen({"Makefile": "LDLIBS=$(shell pkg-config --libs gtk+-3.0) -lz\nall:\n\t:\n",
                    "m.c": "#include <curl/curl.h>\n#include \"mine.h\"\n#include <stdio.h>\n"})
        self.assertTrue({"gtk3", "zlib", "curl"} <= set(a.depends))

    def test_cmake_qt_and_optional(self):
        a, _ = gen({"CMakeLists.txt": "project(x VERSION 1.2)\nfind_package(Qt6 REQUIRED COMPONENTS Core Svg)\n"
                                      "find_package(ZLIB)\ninstall(TARGETS x)\n"})
        self.assertIn("qt6-base", a.depends)
        self.assertIn("qt6-svg", a.depends)
        self.assertIn("zlib", a.optdepends)          # no REQUIRED -> optional

    def test_rust_sys_crates(self):
        a, _ = gen({"Cargo.toml": '[package]\nname="x"\nversion="1.0.0"\n[dependencies]\nopenssl="0.10"\n',
                    "src/main.rs": "fn main(){}"})
        self.assertIn("openssl", a.depends)
        self.assertIn("cargo", a.makedepends)

    def test_go_cgo(self):
        a, _ = gen({"go.mod": "module example.com/x\n", "main.go": 'package main\n/*\n#cgo pkg-config: libpng\n*/\nimport "C"\nfunc main(){}\n'})
        self.assertIn("libpng", a.depends)


class Generation(unittest.TestCase):
    def test_arch_any_vs_native(self):
        _, py = gen({"a.py": "if __name__=='__main__': pass\n"})
        _, rs = gen({"Cargo.toml": '[package]\nname="x"\nversion="1.0.0"\n', "src/main.rs": "fn main(){}"})
        self.assertEqual(py.arch, ["any"])
        self.assertEqual(rs.arch, ["x86_64"])

    def test_no_invalid_pkgver(self):
        _, pb = gen({"package.json": '{"name":"x","version":"1.0.0-beta.1","bin":{"x":"x.js"}}'})
        self.assertNotIn("-", pb.pkgver)

    def test_generated_files_pass_bash_syntax_and_have_no_errors(self):
        for tree in ({"Cargo.toml": '[package]\nname="x"\nversion="1.0.0"\nlicense="MIT"\n', "src/main.rs": ""},
                     {"go.mod": "module example.com/x\n", "main.go": "package main\nfunc main(){}\n"},
                     {"meson.build": "project('x','c',version:'1.0',license:'MIT')\n"},
                     {"CMakeLists.txt": "project(x VERSION 1.0)\nadd_executable(x a.c)\n"},
                     {"configure.ac": "AC_INIT([x],[1.0])\n"}):
            with self.subTest(list(tree)[0]):
                _, pb = gen(tree, license="MIT", url="https://github.com/a/x", mode="release")
                errors = [i for i in lint(pb.render()) if i.level == "error"]
                self.assertEqual(errors, [])

    def test_git_mode_has_pkgver_function(self):
        _, pb = gen({"Cargo.toml": '[package]\nname="x"\nversion="1.0.0"\n', "src/main.rs": ""},
                    mode="git", url="https://github.com/a/x")
        self.assertTrue(pb.pkgname.endswith("-git"))
        self.assertIn("pkgver", pb.funcs)

    def test_srcinfo_expands_variables(self):
        from hel_builder import srcinfo
        _, pb = gen({"Cargo.toml": '[package]\nname="x"\nversion="1.0.0"\n', "src/main.rs": ""},
                    mode="release", url="https://github.com/a/x")
        si = srcinfo.from_pkgbuild_obj(pb)
        self.assertIn("source = x-1.0.0.tar.gz::https://github.com/a/x/archive/refs/tags/v1.0.0.tar.gz", si)


class Lint(unittest.TestCase):
    def test_catches_common_mistakes(self):
        bad = "pkgname=x\npkgver=1.0-2\npkgrel=1\narch=('any')\nmakedepends=('cargo')\nsource=('a' 'b')\n" \
              "sha256sums=('SKIP')\npackage() {\n  sudo make install\n  python setup.py install\n}\n"
        msgs = " | ".join(i.msg for i in lint(bad))
        for needle in ("hyphen", "license", "2 ", "sudo", "setup.py", "arch"):
            self.assertIn(needle, msgs)


class PkgText(unittest.TestCase):
    def test_array_editing(self):
        t = "depends=('a' 'b')\nmakedepends=(\n  'c'  # why (x)\n)\n"
        self.assertEqual(array_items(add_to_array(t, "depends", ["z"]), "depends"), ["a", "b", "z"])
        self.assertEqual(array_items(add_to_array(t, "makedepends", ["z"], "r"), "makedepends"), ["c", "z"])
        self.assertEqual(array_items(remove_from_array(t, "depends", "a"), "depends"), ["b"])
        self.assertIn("optdepends=('q')", add_to_array(t, "optdepends", ["q"]))


class Fixer(unittest.TestCase):
    LOG = textwrap.dedent("""
        main.c:3:10: fatal error: zlib.h: No such file or directory
        /usr/bin/ld: cannot find -lcurl
        Package 'gtk+-3.0', required by 'virtual:world', not found
        Could not find a package configuration file provided by "SDL2"
        ModuleNotFoundError: No module named 'yaml'
        /bin/sh: line 1: ninja: command not found
        error: target not found: python-foo
    """)

    def test_parse(self):
        got = {(f.kind, f.pkg) for f in parse_log(self.LOG, RES)}
        for want in (("depends", "zlib"), ("depends", "curl"), ("depends", "gtk3"), ("depends", "sdl2"),
                     ("makedepends", "python-yaml"), ("makedepends", "ninja"), ("remove", "python-foo")):
            self.assertIn(want, got)

    def test_apply_and_skip_existing(self):
        text = "depends=('zlib' 'python-foo')\n"
        new, applied, skipped = apply_fixes(text, parse_log(self.LOG, RES))
        self.assertIn("curl", array_items(new, "depends"))
        self.assertNotIn("python-foo", array_items(new, "depends"))
        self.assertTrue(any(f.pkg == "zlib" for f, _ in skipped))       # already listed

    def test_fix_loop_with_fake_builder(self):
        """A fake `extra-x86_64-build` that fails until zlib is in depends: the loop must add it and succeed."""
        from hel_builder import verify
        d = Path(tempfile.mkdtemp())
        (d / "PKGBUILD").write_text("pkgname=x\ndepends=('glibc')\n")
        fake = d / "bin" / "extra-x86_64-build"
        fake.parent.mkdir()
        fake.write_text("#!/bin/bash\ngrep -q zlib PKGBUILD && exit 0\n"
                        "echo 'main.c:1:10: fatal error: zlib.h: No such file or directory'\nexit 1\n")
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        old = os.environ["PATH"]
        os.environ["PATH"] = f"{fake.parent}:{old}"
        try:
            ok = verify.fix_loop(d / "PKGBUILD", "chroot", 3, echo=lambda *_: None, resolver=RES)
        finally:
            os.environ["PATH"] = old
        self.assertTrue(ok)
        self.assertIn("zlib", array_items((d / "PKGBUILD").read_text(), "depends"))


@unittest.skipUnless(shutil.which("gcc") and shutil.which("make"), "needs gcc + make")
class RealBuild(unittest.TestCase):
    def test_makefile_project_builds_and_installs(self):
        root = mk({"Makefile": "PREFIX ?= /usr/local\nall: hi\nhi: m.c\n\t$(CC) -o $@ $<\ninstall: hi\n\tinstall -Dm755 hi $(DESTDIR)$(PREFIX)/bin/hi\n",
                   "m.c": "int main(){return 0;}\n", "LICENSE": "MIT License\nPermission is hereby granted, free of charge\n"})
        a = analyze(root, RES)
        pb = generate(a, Options(version="1.0"))
        work = Path(tempfile.mkdtemp())
        (work / "PKGBUILD").write_text(pb.render())
        script = f'set -e; source {work}/PKGBUILD; srcdir={work}/src; pkgdir={work}/pkg; mkdir -p "$srcdir" "$pkgdir"; ' \
                 f'cp -r {root} "$srcdir/$_srcdir"; (cd "$srcdir"; build; package)'
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((work / "pkg/usr/bin/hi").exists())
        self.assertTrue((work / "pkg/usr/share/licenses").exists())


if __name__ == "__main__":
    unittest.main()
