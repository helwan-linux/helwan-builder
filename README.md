# Hel-Builder

Generate, check and **repair** `PKGBUILD` files for Arch Linux, for projects in many languages.

Hel-Builder reads what a project *declares* (`Cargo.toml`, `pyproject.toml`, `CMakeLists.txt`, `meson.build`,
`configure.ac`, `go.mod`, `package.json` …) instead of guessing from source text, maps the dependencies to Arch
packages, writes a PKGBUILD that follows the Arch packaging guidelines, and can build it in a clean chroot and fix
missing dependencies by reading the build errors.

| Language / build system | What is detected |
|---|---|
| **C / C++**: CMake, Meson, autotools, Makefile, qmake, plain `.c` | `find_package`, `pkg_check_modules`, `dependency()`, `PKG_CHECK_MODULES`, `AC_CHECK_LIB`, `-l` flags, `pkg-config` calls, `#include <...>` headers |
| **Rust** (cargo, workspaces) | binaries, `*-sys` crates → system libs, build tools (`bindgen`, `cmake`…), `Cargo.lock` |
| **Go** | `package main` dirs, cgo (`#cgo pkg-config/LDFLAGS`), module name |
| **Python** | PEP 517 (hatchling, poetry, flit, setuptools, maturin…), `setup.py`/`setup.cfg`, or loose scripts (real `ast` import analysis: stdlib and local modules are ignored, `try/except ImportError` → optdepends) |
| **Node.js** | CLI packages (`bin`), Electron apps, native addons |
| **Java** (Maven, Gradle), **Ruby** gems, **Perl**, **Zig**, **shell** scripts | metadata + templates |

## Usage

```bash
hel-builder analyze ./project              # what is it, what does it need, and WHY (reason per dependency)
hel-builder gen ./project                  # writes hel-out/<pkgname>/PKGBUILD + .SRCINFO
hel-builder gen ./project --mode git       # -git package with pkgver()
hel-builder gen ./project --explain        # comment every dependency with its reason
hel-builder check PKGBUILD --namcap        # lint (+ namcap if installed)
hel-builder fix PKGBUILD                   # build in a clean chroot, read errors, add missing deps, repeat
hel-builder fix PKGBUILD --log build.log   # same, from a saved log (no build)
hel-builder resolve pc:gtk+-3.0 header:zlib.h lib:ssl cmake:SDL2 cmd:ninja py:yaml
hel-builder gui                            # Qt interface (needs python-pyqt5)
```

`gen --fix` generates and immediately runs the build/repair loop.

## What to expect (honest limits)

* Standard projects usually give a PKGBUILD that builds, or needs one or two dependency fixes
  (the repair loop does those for you). Unusual projects (custom build scripts, patches, downloads at build time)
  give a good draft plus a **“Review before publishing”** list at the top of the file.
* Dependency names that are not in the built-in tables are resolved with `pacman -F` when running on Arch;
  names that do not exist in the repos are removed and reported.
* A package is only “correct” when it **builds in a clean chroot and `namcap` is quiet**: that is what
  `hel-builder fix` and `check --namcap` verify. Always do that before publishing to the AUR.
* Checksums are `SKIP` unless you pass `--fetch-checksum` (downloads the tarball) or run `updpkgsums`.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## بالعربي باختصار

الأداة بتقرا ملفات المشروع نفسه (مش بتخمّن من الكود)، بتحدد نظام البناء واللغة، بتستخرج الاعتماديات وتحوّلها لأسماء حزم Arch،
وبتكتب `PKGBUILD` و`.SRCINFO` بالمعايير الرسمية. وأمر `hel-builder fix` بيبني الحزمة في chroot نظيف، يقرا رسالة الخطأ،
يضيف الاعتمادية الناقصة ويعيد المحاولة. كل اعتمادية بتتسجل معاها **سبب إضافتها**. الأداة بتدّيك مسودة قوية وفحص آلي،
والمشاريع الغريبة هتحتاج مراجعتك (القائمة في أول الملف).
