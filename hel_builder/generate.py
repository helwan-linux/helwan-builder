# -*- coding: utf-8 -*-
"""Turn an Analysis into a PKGBUILD (+ .SRCINFO) following the Arch packaging guidelines."""
from __future__ import annotations
import hashlib
import re
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from . import knowledge as K
from .model import Analysis, clean_desc, sanitize_pkgname, sanitize_version, SKIP_DIRS


@dataclass
class Options:
    mode: str = "auto"            # auto | release | git | local
    name: str = ""
    version: str = ""
    url: str = ""                 # project homepage
    desc: str = ""                # description override
    license: str = ""             # license override (SPDX, space separated)
    source_url: str = ""          # explicit source tarball / git url
    maintainer: str = ""
    arch: str = ""                # override, e.g. "x86_64 aarch64"
    pkgrel: int = 1
    explain: bool = False         # annotate dependencies with the reason they were added
    fetch_checksum: bool = False  # download the release tarball and compute sha256
    with_check: bool = False      # add a check() function when the build system has tests
    build_system: str = ""        # force a build system


@dataclass
class PkgBuild:
    pkgname: str = ""
    pkgver: str = ""
    pkgrel: int = 1
    pkgdesc: str = ""
    arch: list = field(default_factory=list)
    url: str = ""
    license: list = field(default_factory=list)
    depends: list = field(default_factory=list)
    makedepends: list = field(default_factory=list)
    checkdepends: list = field(default_factory=list)
    optdepends: dict = field(default_factory=dict)
    provides: list = field(default_factory=list)
    conflicts: list = field(default_factory=list)
    options: list = field(default_factory=list)
    source: list = field(default_factory=list)
    checksums: list = field(default_factory=list)
    sums_type: str = "sha256sums"
    vars: list = field(default_factory=list)          # raw `_x=...` lines
    funcs: dict = field(default_factory=dict)         # name -> [lines]
    header: list = field(default_factory=list)
    reasons: dict = field(default_factory=dict)       # pkg -> reason (for --explain)
    todo: list = field(default_factory=list)          # things the human must review

    # ------------------------------------------------------------ rendering
    @staticmethod
    def q(s: str) -> str:
        return "'" + str(s).replace("'", "'\\''") + "'"

    def _arr(self, name, items, explain=False):
        if not items:
            return []
        if explain and any(self.reasons.get(i) for i in items):
            out = [f"{name}=("]
            for i in items:
                r = self.reasons.get(i, "")
                out.append(f"  {self.q(i)}" + (f"  # {r}" if r else ""))
            out.append(")")
            return out
        return [f"{name}=(" + " ".join(self.q(i) for i in items) + ")"]

    def render(self, explain: bool = False) -> str:
        d = self.pkgdesc.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
        L = list(self.header)
        L += [f"pkgname={self.pkgname}", f"pkgver={self.pkgver}", f"pkgrel={self.pkgrel}"]
        L.append(f'pkgdesc="{d}"')
        L.append("arch=(" + " ".join(self.q(a) for a in self.arch) + ")")
        L.append(f'url="{self.url}"' if self.url else "url=''  # TODO: project homepage")
        if self.license == ["unknown"]:
            L.append("license=('unknown')  # TODO: could not detect the license")
        else:
            L.append("license=(" + " ".join(self.q(x) for x in self.license) + ")")
        L += self._arr("depends", self.depends, explain)
        L += self._arr("makedepends", self.makedepends, explain)
        L += self._arr("checkdepends", self.checkdepends, explain)
        if self.optdepends:
            if explain or True:
                L.append("optdepends=(")
                for k, v in self.optdepends.items():
                    L.append("  " + self.q(f"{k}: {v}" if v else k))
                L.append(")")
        L += self._arr("provides", self.provides)
        L += self._arr("conflicts", self.conflicts)
        L += self._arr("options", self.options)
        if self.source:
            L.append("source=(" + " ".join('"%s"' % s.replace('"', '\\"') for s in self.source) + ")")
            L.append(f"{self.sums_type}=(" + " ".join(self.q(x) for x in self.checksums) + ")")
        else:
            L.append("source=()  # TODO: add the source tarball / git URL")
            L.append(f"{self.sums_type}=()")
        L.append("")
        L += self.vars
        if self.vars:
            L.append("")
        for name in ("pkgver", "prepare", "build", "check", "package"):
            body = self.funcs.get(name)
            if body:
                L.append(f"{name}() {{")
                L += [("  " + l if l else "") for l in body]
                L.append("}")
                L.append("")
        return "\n".join(L).rstrip() + "\n"


# ====================================================================== source planning
def _host(url: str):
    m = re.match(r"https://([^/]+)/([^/]+)/([^/#?]+)", url or "")
    if not m:
        return "", "", ""
    return m.group(1).lower(), m.group(2), re.sub(r"\.git$", "", m.group(3))


def _pick_tag(a: Analysis, version: str) -> str:
    for t in reversed(a.git_tags):
        if t.lstrip("vV") == version or t.endswith(version):
            return t
    if a.git_tags and version:
        return ("v" if a.git_tags[-1].lower().startswith("v") else "") + version
    return "v" + version if version else ""


def plan_source(a: Analysis, o: Options, pb: PkgBuild, version: str):
    """Fills pb.source/vars/pkgver func; returns the shell expression of the unpacked source dir."""
    repo_url = o.source_url if o.source_url.startswith("https://") and not o.source_url.endswith((".tar.gz", ".zip")) else ""
    repo_url = repo_url or a.git_url or (o.url if _host(o.url)[0] in ("github.com", "gitlab.com", "codeberg.org") else "") or (a.url if _host(a.url)[0] in ("github.com", "gitlab.com", "codeberg.org") else "")
    host, user, repo = _host(repo_url)
    mode = o.mode
    if mode == "auto":
        if repo_url and a.git_tags and host in ("github.com", "gitlab.com", "codeberg.org") and version:
            mode = "release"
        elif repo_url and not a.git_tags and version and not a.extra.get("version_from_tag") and host in ("github.com", "gitlab.com", "codeberg.org") and not a.git_url:
            mode = "release"
        elif repo_url:
            mode = "git"
        else:
            mode = "local"
    a.extra["source_mode"] = mode
    if o.source_url.endswith((".tar.gz", ".zip", ".tar.xz")):
        pb.source = [f"{pb.pkgname}-{pb.pkgver}.tar.gz::{o.source_url}"]
        pb.checksums = ["SKIP"]
        pb.todo.append("source URL was given by hand: run `updpkgsums` to fill the checksum, and check the extracted directory name (_srcdir).")
        pb.vars.append('_srcdir="$pkgname-$pkgver"  # TODO: must match the folder inside the tarball')
        return '"$srcdir/$_srcdir"'
    if mode == "release":
        tag = _pick_tag(a, version)
        san = sanitize_version(version)
        tagtpl = tag.replace(version, "$pkgver") if (version == san and version in tag) else tag
        pb.vars.append(f"_repo={repo}")
        pb.vars.append(f'_tag="{tagtpl}"')
        if host == "github.com":
            pb.source = ["$_repo-$pkgver.tar.gz::https://github.com/%s/%s/archive/refs/tags/$_tag.tar.gz" % (user, repo)]
            pb.vars.append('_srcdir="$_repo-${_tag#v}"')
        elif host == "gitlab.com":
            pb.source = ["$_repo-$pkgver.tar.gz::https://gitlab.com/%s/%s/-/archive/$_tag/$_repo-$_tag.tar.gz" % (user, repo)]
            pb.vars.append('_srcdir="$_repo-$_tag"')
        else:
            pb.source = ["$_repo-$pkgver.tar.gz::https://%s/%s/%s/archive/$_tag.tar.gz" % (host, user, repo)]
            pb.vars.append('_srcdir="$_repo"')
        tarball = pb.source[0].split("::", 1)[1].replace("$_tag", tag).replace("$pkgver", san)
        pb.checksums = ["SKIP"]
        if o.fetch_checksum:
            try:
                with urllib.request.urlopen(tarball, timeout=40) as r:
                    pb.checksums = [hashlib.sha256(r.read()).hexdigest()]
            except Exception as e:      # offline / 404
                pb.todo.append(f"could not download {tarball} ({e.__class__.__name__}); run `updpkgsums` on a connected machine.")
        else:
            pb.todo.append("sha256sums is 'SKIP': run `updpkgsums` (or use --fetch-checksum) before publishing.")
        pb.todo.append(f"release tag assumed to be '{tag}': check it exists upstream.")
        return '"$srcdir/$_srcdir"'
    if mode == "git":
        pb.makedepends = sorted(set(pb.makedepends) | {"git"})
        pb.reasons.setdefault("git", "clones the repository")
        pb.vars.append(f"_repo={repo or sanitize_pkgname(a.name)}")
        pb.source = [f"git+{repo_url or a.git_url}"]
        pb.checksums = ["SKIP"]
        pb.vars.append('_srcdir="$_repo"')
        base = sanitize_pkgname(o.name or a.name)
        pb.provides = [base]
        pb.conflicts = [base]
        if a.git_tags:
            pb.funcs["pkgver"] = ['cd "$srcdir/$_srcdir"',
                                  "git describe --long --tags --abbrev=7 | sed 's/^[vV]//;s/\\([^-]*-g\\)/r\\1/;s/-/./g'"]
        else:
            pb.funcs["pkgver"] = ['cd "$srcdir/$_srcdir"',
                                  'printf "r%s.%s" "$(git rev-list --count HEAD)" "$(git rev-parse --short=7 HEAD)"']
        return '"$srcdir/$_srcdir"'
    # local
    pb.todo.append("no upstream URL found: fill `source=()` (tarball or git+URL) and `sha256sums`.")
    pb.vars.append('_srcdir="$pkgname-$pkgver"  # TODO: folder name inside the source archive')
    return '"$srcdir/$_srcdir"'


# ====================================================================== templates
def _work(ctx, sub=True):
    w = ctx["work"]
    return w


def _cd(ctx):
    return f"cd {ctx['work_sub']}"


def _launcher(path_expr: str, exec_line: str):
    """A /usr/bin launcher written with printf (no heredoc, so indentation is safe)."""
    return [f"printf '%s\\n' '#!/bin/sh' {exec_line} | install -Dm755 /dev/stdin {path_expr}"]


def t_cargo(a, ctx, o):
    lock = a.extra.get("has_lock")
    L_fetch = f'cargo fetch {"--locked " if lock else ""}--target "$(rustc -vV | sed -n \'s/host: //p\')"'
    f = {"prepare": [_cd(ctx), "export RUSTUP_TOOLCHAIN=stable", L_fetch],
         "build": [_cd(ctx), "export RUSTUP_TOOLCHAIN=stable", "export CARGO_TARGET_DIR=target",
                   f"cargo build {'--frozen ' if lock else ''}--release"],
         "package": [_cd(ctx)]}
    if o.with_check:
        f["check"] = [_cd(ctx), "export RUSTUP_TOOLCHAIN=stable", "export CARGO_TARGET_DIR=target",
                      f"cargo test {'--frozen' if lock else ''}".strip()]
    for b in a.binaries or [a.name]:
        f["package"].append(f'install -Dm755 "target/release/{b}" "$pkgdir/usr/bin/{b}"')
    return f


def t_go(a, ctx, o):
    gf = ['export CGO_CPPFLAGS="${CPPFLAGS}"', 'export CGO_CFLAGS="${CFLAGS}"',
          'export CGO_CXXFLAGS="${CXXFLAGS}"', 'export CGO_LDFLAGS="${LDFLAGS}"',
          'export GOFLAGS="-buildmode=pie -trimpath -mod=readonly -modcacherw"']
    build = [_cd(ctx)] + gf
    pkg = [_cd(ctx)]
    mains = a.extra.get("main_pkgs") or ["."]
    # prefer cmd/* when present, otherwise everything that has package main
    chosen = [m for m in mains if m == "cmd" or m.startswith("cmd/")] or mains[:3]
    for m, b in zip(mains, a.binaries):
        if m in chosen:
            tgt = "." if m == "." else f"./{m}"
            build.append(f'go build -o "build/{b}" -ldflags "-linkmode external -extldflags \\"${{LDFLAGS}}\\"" {tgt}')
            pkg.append(f'install -Dm755 "build/{b}" "$pkgdir/usr/bin/{b}"')
    f = {"prepare": [_cd(ctx), "mkdir -p build"], "build": build, "package": pkg}
    if o.with_check:
        f["check"] = [_cd(ctx), "go test ./..."]
    return f


def t_python(a, ctx, o):
    b = [_cd(ctx)]
    if any(p in a.makedepends for p in ("python-setuptools-scm", "python-hatch-vcs")) and not a.extra.get("source_mode") == "git":
        b.append('export SETUPTOOLS_SCM_PRETEND_VERSION="$pkgver"')
    b.append("python -m build --wheel --no-isolation")
    f = {"build": b, "package": [_cd(ctx), 'python -m installer --destdir="$pkgdir" dist/*.whl']}
    if o.with_check:
        f["check"] = [_cd(ctx), "python -m pytest  # TODO: adjust, tests may need extra checkdepends"]
    return f


def _copy_entries(a):
    skip_names = {"PKGBUILD", ".SRCINFO", "README", "README.md", "README.rst", "LICENSE", "COPYING", "setup.py",
                  "setup.cfg", "pyproject.toml", "requirements.txt", "MANIFEST.in", "tox.ini", "Makefile"}
    out = []
    for p in sorted(a.base.iterdir()):
        n = p.name
        if n.startswith(".") or n in skip_names or n in SKIP_DIRS or n.endswith((".desktop", ".pyc", ".md", ".spec", ".orig")):
            continue
        if re.match(r"(?i)(licen[sc]e|copying|tests?|docs?|\.git)", n):
            continue
        out.append(n)
    return out


def t_python_script(a, ctx, o):
    entries = _copy_entries(a)
    entry = a.extra.get("py_entry") or next((e for e in entries if e.endswith(".py")), "main.py")
    d = '"$pkgdir/usr/share/$_name"'
    pk = [_cd(ctx), f"install -d {d}",
          f"cp -r --no-preserve=ownership {' '.join(entries)} {d}/"]
    pk += _launcher('"$pkgdir/usr/bin/$_name"', f'"exec python /usr/share/${{_name}}/{entry} \\"\\$@\\""')
    return {"package": pk}


def t_cmake(a, ctx, o):
    f = {"build": [f'cmake -B build -S {ctx["work_sub"]} -DCMAKE_BUILD_TYPE=None -DCMAKE_INSTALL_PREFIX=/usr -Wno-dev',
                   "cmake --build build"]}
    if a.extra.get("cmake_has_install", True):
        f["package"] = ['DESTDIR="$pkgdir" cmake --install build']
    else:
        pk = []
        for e in a.binaries[:6]:
            pk.append(f'install -Dm755 "build/{e}" "$pkgdir/usr/bin/{e}"')
        f["package"] = pk or ["# TODO: no install() rules: install the built files by hand"]
    if o.with_check:
        f["check"] = ["ctest --test-dir build --output-on-failure"]
    return f


def t_meson(a, ctx, o):
    f = {"build": [f'arch-meson {ctx["work_sub"]} build', "meson compile -C build"],
         "package": ['meson install -C build --destdir "$pkgdir"']}
    if o.with_check:
        f["check"] = ["meson test -C build --print-errorlogs"]
    return f


def t_autotools(a, ctx, o):
    f = {}
    if a.extra.get("needs_autoreconf"):
        f["prepare"] = [_cd(ctx), "autoreconf -fiv" + ("  # upstream also has " + a.extra["has_autogen"] if a.extra.get("has_autogen") else "")]
    f["build"] = [_cd(ctx), "./configure --prefix=/usr", "make"]
    f["package"] = [_cd(ctx), 'make DESTDIR="$pkgdir" install']
    if o.with_check:
        f["check"] = [_cd(ctx), "make check"]
    return f


def t_make(a, ctx, o):
    f = {"build": [_cd(ctx), "make"]}
    if a.extra.get("make_install_target"):
        if a.extra.get("make_destdir"):
            f["package"] = [_cd(ctx), 'make DESTDIR="$pkgdir" PREFIX=/usr install']
        else:
            f["package"] = [_cd(ctx), 'make PREFIX="$pkgdir/usr" prefix="$pkgdir/usr" install  # TODO: Makefile ignores DESTDIR, verify']
    else:
        pk = [_cd(ctx)]
        for b in (a.binaries or [a.name])[:5]:
            pk.append(f'install -Dm755 "{b}" "$pkgdir/usr/bin/{b}"  # TODO: Makefile has no install target')
        f["package"] = pk
    if o.with_check:
        f["check"] = [_cd(ctx), "make check  # TODO: remove if the Makefile has no `check` target"]
    return f


def t_plain_c(a, ctx, o):
    cxx = a.extra.get("cxx_files", 0) and not a.extra.get("c_files", 0)
    srcs = " ".join(a.extra.get("srcs") or ["*.c"])
    libs = []
    for pkg in a.depends:
        for lib, p in K.LINKLIBS.items():
            if p == pkg and lib not in libs:
                libs.append(lib)
                break
    cc = '${CXX:-c++} $CXXFLAGS' if cxx else '${CC:-cc} $CFLAGS'
    name = (a.binaries or [a.name])[0]
    return {"build": [_cd(ctx), f'{cc} $CPPFLAGS $LDFLAGS -o "{name}" {srcs}' + "".join(f" -l{l}" for l in libs)],
            "package": [_cd(ctx), f'install -Dm755 "{name}" "$pkgdir/usr/bin/{name}"']}


def t_qmake(a, ctx, o):
    q = "qmake6" if a.extra.get("qt_ver") == "6" else "qmake"
    f = {"build": [_cd(ctx), f"{q} PREFIX=/usr", "make"]}
    if a.extra.get("qmake_install"):
        f["package"] = [_cd(ctx), 'make INSTALL_ROOT="$pkgdir" install']
    else:
        f["package"] = [_cd(ctx)] + [f'install -Dm755 "{b}" "$pkgdir/usr/bin/{b}"' for b in a.binaries[:3]]
    return f


def t_npm(a, ctx, o):
    raw = a.extra.get("pkg_name_raw") or a.name
    scripts = a.extra.get("scripts", [])
    b = [_cd(ctx), 'npm install --cache "$srcdir/npm-cache"']
    if "build" in scripts:
        b.append("npm run build")
    if a.extra.get("electron"):
        b.append('npm prune --omit=dev --cache "$srcdir/npm-cache"')
        pk = [_cd(ctx), 'install -d "$pkgdir/usr/lib/$_name"',
              'cp -r --no-preserve=ownership . "$pkgdir/usr/lib/$_name/"',
              'rm -rf "$pkgdir/usr/lib/$_name"/{.git,.github,.gitignore}']
        pk += _launcher('"$pkgdir/usr/bin/$_name"', '"exec electron /usr/lib/${_name} \\"\\$@\\""')
        return {"build": b, "package": pk}
    b.append("npm pack --silent")
    pk = [_cd(ctx), 'npm install -g --prefix "$pkgdir/usr" --no-audit --no-fund --cache "$srcdir/npm-cache" ./*.tgz',
          "find \"$pkgdir/usr\" -type d -exec chmod 755 {} +",
          "find \"$pkgdir\" -name package.json -print0 | xargs -r -0 sed -i '/_where/d'"]
    if not a.binaries and a.extra.get("main"):
        pk += _launcher('"$pkgdir/usr/bin/$_name"', f'"exec node /usr/lib/node_modules/{raw}/{a.extra["main"]} \\"\\$@\\""')
    return {"build": b, "package": pk}


def t_jvm(a, ctx, o, tool):
    if tool == "maven":
        build = [_cd(ctx), 'mvn clean package -DskipTests -Dmaven.repo.local="$srcdir/m2"']
        jar = "target"
    else:
        build = [_cd(ctx), "gradle build -x test --no-daemon --project-cache-dir \"$srcdir/gradle-cache\""]
        jar = "build/libs"
    pk = [_cd(ctx),
          f'_jar="$(ls {jar}/*.jar | grep -v -e sources -e javadoc -e original -e plain | head -n1)"',
          'install -Dm644 "$_jar" "$pkgdir/usr/share/java/$_name/$_name.jar"']
    pk += _launcher('"$pkgdir/usr/bin/$_name"', '"exec java -jar /usr/share/java/${_name}/${_name}.jar \\"\\$@\\""')
    return {"build": build, "package": pk}


def t_gem(a, ctx, o):
    gs = a.extra.get("gemspec", f"{a.name}.gemspec")
    return {"build": [_cd(ctx), f"gem build {gs}"],
            "package": [_cd(ctx), '_gemdir="$(gem env gemdir)"',
                        f'gem install --ignore-dependencies --no-user-install -i "$pkgdir/$_gemdir" -n "$pkgdir/usr/bin" "{a.name}-$pkgver.gem"',
                        f'rm -f "$pkgdir/$_gemdir/cache/{a.name}-$pkgver.gem"']}


def t_perl(a, ctx, o):
    if a.extra.get("perl_builder") == "build":
        return {"build": [_cd(ctx), "perl Build.PL --installdirs=vendor", "./Build"],
                "package": [_cd(ctx), './Build install --destdir="$pkgdir"',
                            'find "$pkgdir" -name .packlist -delete', 'find "$pkgdir" -name perllocal.pod -delete']}
    return {"build": [_cd(ctx), "PERL_MM_USE_DEFAULT=1 perl Makefile.PL INSTALLDIRS=vendor", "make"],
            "package": [_cd(ctx), 'make install DESTDIR="$pkgdir"',
                        'find "$pkgdir" -name .packlist -delete', 'find "$pkgdir" -name perllocal.pod -delete']}


def t_zig(a, ctx, o):
    return {"build": [_cd(ctx), 'export ZIG_GLOBAL_CACHE_DIR="$srcdir/zig-cache"', "zig build -Doptimize=ReleaseSafe -Dcpu=baseline"],
            "package": [_cd(ctx), 'install -d "$pkgdir/usr"', 'cp -a zig-out/. "$pkgdir/usr/"']}


def t_shell(a, ctx, o):
    pk = [_cd(ctx)]
    for s, b in zip(a.extra.get("scripts", []), a.binaries):
        pk.append(f'install -Dm755 "{s}" "$pkgdir/usr/bin/{b}"')
    return {"package": pk}


TEMPLATES = {"cargo": t_cargo, "go": t_go, "python": t_python, "python-script": t_python_script,
             "cmake": t_cmake, "meson": t_meson, "autotools": t_autotools, "make": t_make,
             "plain-c": t_plain_c, "qmake": t_qmake, "npm": t_npm,
             "maven": lambda a, c, o: t_jvm(a, c, o, "maven"), "gradle": lambda a, c, o: t_jvm(a, c, o, "gradle"),
             "gem": t_gem, "perl": t_perl, "zig": t_zig, "shell": t_shell}

# build systems whose own install step already ships desktop files / icons / man pages
SELF_INSTALLING = {"cmake", "meson", "autotools", "perl", "gem", "qmake"}   # python: wheels do not ship .desktop/icons


def extras(a: Analysis, ctx) -> list:
    """License, desktop file, icon, man pages. Paths are absolute ($srcdir/...), so cwd does not matter."""
    L = []
    root = ctx["work_sub"][:-1]            # '"$srcdir/$_srcdir/sub' (closing quote removed)

    def src(rel):
        return f'{root}/{rel}"'

    lic_ids = a.licenses
    needs_copy = not (lic_ids and all(any(l.startswith(c) for c in K.COMMON_LICENSES) for l in lic_ids))
    if a.license_files and needs_copy:
        for lf in a.license_files[:3]:
            L.append(f'install -Dm644 {src(lf)} "$pkgdir/usr/share/licenses/$pkgname/{Path(lf).name}"')
    if a.primary in SELF_INSTALLING or (a.primary == "make" and a.extra.get("make_install_target")):
        return L
    icon_png = next((i for i in a.icon_files if i.lower().endswith(".png")), "")
    icon_svg = next((i for i in a.icon_files if i.lower().endswith(".svg")), "")
    has_icon = bool(icon_svg or icon_png)
    for d in a.desktop_files[:2]:
        dn = Path(d).name
        L.append(f'install -Dm644 {src(d)} "$pkgdir/usr/share/applications/{dn}"')
        if a.primary != "python":     # properly packaged projects ship a correct Exec=/Icon=
            sed = '-e "s|^Exec=.*|Exec=${_name}|"' + (' -e "s|^Icon=.*|Icon=${_name}|"' if has_icon else "")
            L.append(f'sed -i {sed} "$pkgdir/usr/share/applications/{dn}"')
            a.extra["desktop_rewritten"] = True
    if icon_svg:
        L.append(f'install -Dm644 {src(icon_svg)} "$pkgdir/usr/share/icons/hicolor/scalable/apps/$_name.svg"')
    elif icon_png:
        L.append(f'install -Dm644 {src(icon_png)} "$pkgdir/usr/share/pixmaps/$_name.png"')
    n = 0
    for p in sorted(a.base.glob("**/*")):
        if p.is_file() and re.fullmatch(r"[\w.+-]+\.[1-8]", p.name) and not any(x in SKIP_DIRS for x in p.parts):
            sec = p.name.rsplit(".", 1)[1]
            L.append(f'install -Dm644 {src(p.relative_to(a.base).as_posix())} "$pkgdir/usr/share/man/man{sec}/{p.name}"')
            n += 1
            if n >= 6:
                break
    return L


# ====================================================================== main entry
def _pkgname(a: Analysis, o: Options) -> str:
    n = o.name or a.name
    n = n.split("/")[-1] if n.startswith("@") else n
    n = sanitize_pkgname(n)
    if a.primary == "python" and a.extra.get("py_library") and not n.startswith("python-"):
        n = "python-" + n
    if a.primary == "perl" and not n.startswith("perl-"):
        n = "perl-" + n
    if a.primary == "gem" and not n.startswith("ruby-"):
        n = "ruby-" + n
    return n


def generate(a: Analysis, o: Options | None = None) -> PkgBuild:
    o = o or Options()
    if o.build_system and o.build_system != a.primary:
        raise ValueError("use analyze(force=...) to override the build system")
    pb = PkgBuild()
    base_name = _pkgname(a, o)
    version = o.version or a.version
    pb.pkgver = sanitize_version(version) if version else "0.1.0"
    if not version:
        pb.todo.append("version could not be detected: set pkgver by hand.")
    pb.pkgrel = o.pkgrel
    pb.pkgname = base_name
    pb.pkgdesc = clean_desc(o.desc or a.description) or "TODO: short description"
    if pb.pkgdesc.lower().startswith(base_name.lower() + " "):
        pb.pkgdesc = pb.pkgdesc[len(base_name) + 1:].lstrip("- :")
    pb.url = o.url or a.url
    pb.license = o.license.split() if o.license else (list(a.licenses) or ["unknown"])
    pb.arch = (o.arch.split() if o.arch else (["x86_64"] if a.native else ["any"]))
    # dependencies
    pb.depends = sorted(a.depends)
    pb.makedepends = sorted(a.makedepends)
    pb.checkdepends = sorted(a.checkdepends)
    pb.optdepends = dict(sorted(a.optdepends.items()))
    for ds in (a.depends, a.makedepends):
        pb.reasons.update(ds.items)
    # source
    work_root = plan_source(a, o, pb, version)
    if a.extra.get("source_mode") == "git":
        pb.pkgname = base_name + ("" if base_name.endswith("-git") else "-git")
        pb.pkgver = pb.pkgver if a.git_tags else "r0.0"
    pb.vars.insert(0, f"_name={base_name}")
    pb.makedepends = sorted(set(pb.makedepends) - set(pb.depends))
    sub = a.subdir
    work_sub = work_root[:-1] + (f"/{sub}" if sub else "") + '"'
    ctx = {"work": work_root, "work_sub": work_sub}
    tpl = TEMPLATES.get(a.primary)
    if tpl is None:
        pb.funcs["package"] = ["# TODO: could not detect how to build/install this project"]
        pb.todo.append("build system not recognised: write build()/package() by hand.")
    else:
        funcs = tpl(a, ctx, o)
        ex = extras(a, ctx)
        if ex:
            funcs.setdefault("package", []).extend(ex)
        pb.funcs.update(funcs)
    # human-review items
    pb.todo += [n for n in a.notes if not (o.license and n.startswith("License could not"))]
    if a.unresolved:
        pb.todo.append("could not map to an Arch package: " + ", ".join(a.unresolved[:12]))
    maint = o.maintainer or "Your Name <you@example.com>"
    pb.header = [f"# Maintainer: {maint}", f"# Generated by hel-builder {__version__} ({a.primary}). Review before publishing."]
    if pb.todo:
        pb.header += ["#", "# Review before publishing:"] + [f"#  - {t}" for t in pb.todo]
    pb.header.append("")
    return pb
