# -*- coding: utf-8 -*-
"""Project analysis: detect the build system and extract metadata + dependencies.

Principle: read what the project *declares* (Cargo.toml, pyproject.toml, CMakeLists.txt ...)
instead of guessing from source text; fall back to source scanning only when nothing is declared.
Every dependency keeps the reason why it was added.
"""
from __future__ import annotations
import ast
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from . import knowledge as K
from .model import (Analysis, BUILD_SYSTEMS, find_license_files, normalize_license, read_text,
                    sniff_license_file, walk, SKIP_DIRS)
from .resolver import Resolver

try:                       # Python >= 3.11
    import tomllib as _toml
except ImportError:        # pragma: no cover
    try:
        import tomli as _toml
    except ImportError:
        _toml = None

C_EXT = {".c", ".h"}
CXX_EXT = {".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx"}
LANG_EXT = {".rs": "Rust", ".go": "Go", ".py": "Python", ".js": "JavaScript", ".ts": "TypeScript",
            ".java": "Java", ".rb": "Ruby", ".pl": "Perl", ".pm": "Perl", ".zig": "Zig", ".sh": "Shell",
            ".lua": "Lua", ".cs": "C#", ".hs": "Haskell", ".kt": "Kotlin", ".vala": "Vala"}


def load_toml(p: Path) -> dict:
    if _toml is None or not p.is_file():
        return {}
    try:
        return _toml.loads(read_text(p))
    except Exception:
        return {}


# ============================================================ build system detection
STRONG = ["cargo", "go", "meson", "cmake", "autotools", "python", "npm", "maven", "gradle",
          "gem", "perl", "zig", "qmake", "make"]


def _detect_strong(d: Path) -> str:
    try:
        names = {p.name for p in d.iterdir() if p.is_file()}
    except OSError:
        return ""
    pyproj = load_toml(d / "pyproject.toml") if "pyproject.toml" in names else {}
    backend = (pyproj.get("build-system") or {}).get("build-backend", "")
    if backend in ("maturin",) or "setuptools_rust" in read_text(d / "setup.py", 20000):
        return "python"
    if "Cargo.toml" in names:
        return "cargo"
    if "go.mod" in names:
        return "go"
    if "meson.build" in names:
        return "meson"
    if "CMakeLists.txt" in names:
        return "cmake"
    if names & {"configure.ac", "configure.in", "configure"}:
        return "autotools"
    if names & {"pyproject.toml", "setup.py", "setup.cfg"}:
        return "python"
    if "package.json" in names:
        return "npm"
    if "pom.xml" in names:
        return "maven"
    if names & {"build.gradle", "build.gradle.kts"}:
        return "gradle"
    if any(n.endswith(".gemspec") for n in names):
        return "gem"
    if names & {"Makefile.PL", "Build.PL"}:
        return "perl"
    if "build.zig" in names:
        return "zig"
    if any(n.endswith(".pro") for n in names):
        return "qmake"
    if names & {"Makefile", "makefile", "GNUmakefile"}:
        return "make"
    return ""


def _detect_weak(d: Path) -> str:
    try:
        files = [p for p in d.iterdir() if p.is_file()]
    except OSError:
        return ""
    exts = [p.suffix.lower() for p in files]
    if ".py" in exts:
        return "python-script"
    if any(e in C_EXT | CXX_EXT for e in exts if e != ".h"):
        return "plain-c"
    if ".sh" in exts or any(read_text(p, 80).startswith(("#!/bin/sh", "#!/bin/bash", "#!/usr/bin/env bash", "#!/usr/bin/env sh")) for p in files):
        return "shell"
    return ""


def detect(root: Path):
    """Return (build_system, subdir)."""
    s = _detect_strong(root)
    if s:
        return s, ""
    subs = []
    try:
        subs = sorted(p for p in root.iterdir() if p.is_dir() and p.name not in SKIP_DIRS and not p.name.startswith("."))
    except OSError:
        pass
    skip_names = {"docs", "doc", "test", "tests", "examples", "example", "scripts", "packaging", "pkg"}
    best = None
    for d in subs:
        if d.name.lower() in skip_names:
            continue
        s = _detect_strong(d)
        if s:
            best = best or (s, d.name)
    if best:
        return best
    w = _detect_weak(root)
    if w:
        return w, ""
    for d in subs:
        if d.name.lower() in skip_names:
            continue
        w = _detect_weak(d)
        if w:
            return w, d.name
    return "unknown", ""


# ============================================================ git info
def _norm_git_url(u: str) -> str:
    u = u.strip()
    m = re.match(r"^(?:ssh://)?git@([^:/]+)[:/](.+?)(?:\.git)?/?$", u)
    if m:
        return f"https://{m.group(1)}/{m.group(2)}"
    u = re.sub(r"^git://", "https://", u)
    u = re.sub(r"^ssh://(?:git@)?", "https://", u)
    return re.sub(r"\.git/?$", "", u)


def git_info(root: Path):
    url, tags = "", []
    g = root / ".git"
    if g.is_dir():
        cfg = read_text(g / "config", 20000)
        m = re.search(r'\[remote "origin"\][^\[]*?url\s*=\s*(\S+)', cfg, re.S)
        if m:
            url = _norm_git_url(m.group(1))
        packed = read_text(g / "packed-refs", 200000)
        tags += re.findall(r"refs/tags/([^\s^]+)", packed)
        td = g / "refs" / "tags"
        if td.is_dir():
            tags += [p.name for p in td.iterdir()]
    tags = sorted(set(tags), key=lambda t: [int(x) for x in re.findall(r"\d+", t)] or [0])
    tags = [t for t in tags if re.search(r"\d", t)]
    return url, tags


# ============================================================ helpers
def _add_pkg(dst, pkg, reason):
    if pkg:
        dst.add(pkg, reason)


def _is_make_only(pkg: str) -> bool:
    return pkg in K.MAKE_ONLY


def _dep(a: Analysis, pkg: str, reason: str, optional: bool = False):
    if not pkg:
        return
    if optional:
        a.optdepends.setdefault(pkg, reason)
    elif _is_make_only(pkg):
        a.makedepends.add(pkg, reason)
    else:
        a.depends.add(pkg, reason)


def _strip_cmake_comments(t: str) -> str:
    return re.sub(r"(?m)#.*$", "", t)


def _first(pattern, text, flags=0):
    m = re.search(pattern, text, flags)
    return m.group(1).strip() if m else ""


def _pep508_name(req: str):
    """Return distribution name, or '' if the requirement is windows-only / an extra."""
    req = req.strip()
    m = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)", req)
    if not m:
        return ""
    marker = req.split(";", 1)[1] if ";" in req else ""
    if re.search(r"extra\s*==", marker):
        return ""
    if re.search(r"(sys_platform|platform_system|os_name)\s*(==|!=)\s*['\"](win32|Windows|nt|darwin|Darwin)", marker):
        if "!=" not in marker:
            return ""
    return m.group(1)


# ============================================================ source scanning (C/C++)
def scan_c_sources(a: Analysis, res: Resolver, limit: int = 3000):
    base = a.base
    exts = C_EXT | CXX_EXT
    own = set()
    files = []
    for p in walk(base, 20000):
        rel = p.relative_to(base).as_posix()
        own.add(rel)
        own.add(p.name)
        if p.suffix.lower() in exts and len(files) < limit:
            files.append(p)
    own_tails = {"/".join(r.split("/")[i:]) for r in own for i in range(r.count("/") + 1)}
    seen, unknown = {}, set()
    for p in files:
        for h in re.findall(r'^\s*#\s*include\s*<([^>]+)>', read_text(p, 60000), re.M):
            if h in seen or h in own_tails:
                continue
            seen[h] = p.name
    for h, fn in seen.items():
        pkg = res.header(h)
        if pkg:
            _dep(a, pkg, f"#include <{h}> in {fn}")
        elif "/" in h and not h.startswith(("sys/", "linux/", "netinet/", "arpa/", "bits/", "asm", "net/", "c++/")):
            unknown.add(h)
    a.extra["unknown_headers"] = sorted(unknown)[:15]
    cxx = sum(1 for p in files if p.suffix.lower() in CXX_EXT)
    c = sum(1 for p in files if p.suffix.lower() in {".c"})
    a.extra["c_files"], a.extra["cxx_files"] = c, cxx
    if cxx and "C++" not in a.languages:
        a.languages.append("C++")
    if c and "C" not in a.languages:
        a.languages.append("C")


# ============================================================ ecosystem analyzers
def an_cargo(a: Analysis, res: Resolver):
    base = a.base
    root = load_toml(base / "Cargo.toml")
    ws = root.get("workspace", {})
    pkg = root.get("package", {})
    crates = []   # (dir, toml)
    if ws.get("members"):
        for pat in ws["members"]:
            for d in sorted(base.glob(pat)):
                t = load_toml(d / "Cargo.toml")
                if t:
                    crates.append((d, t))
        if pkg:
            crates.insert(0, (base, root))
        a.note("Cargo workspace: all member crates will be built (`cargo build --release`).")
    else:
        crates.append((base, root))

    def pv(p, key):
        v = p.get(key)
        if isinstance(v, dict) and v.get("workspace"):
            v = ws.get("package", {}).get(key)
        return v

    a.name = a.name or pv(pkg, "name") or ""
    a.version = pv(pkg, "version") or ws.get("package", {}).get("version", "") or a.version
    a.description = pv(pkg, "description") or ws.get("package", {}).get("description", "")
    a.url = pv(pkg, "homepage") or pv(pkg, "repository") or ws.get("package", {}).get("repository", "") or a.url
    lic = pv(pkg, "license") or ws.get("package", {}).get("license", "")
    if lic:
        a.licenses = normalize_license(lic)
    bins = []
    for d, t in crates:
        p = t.get("package", {})
        for b in t.get("bin", []) or []:
            if b.get("name"):
                bins.append(b["name"])
        if (d / "src" / "main.rs").is_file() and p.get("name") and (not t.get("bin") or True):
            if p["name"] not in bins:
                bins.append(p["name"])
        if (d / "src" / "bin").is_dir():
            bins += [f.stem for f in (d / "src" / "bin").glob("*.rs") if f.stem not in bins]
            bins += [f.name for f in (d / "src" / "bin").iterdir() if f.is_dir() and f.name not in bins]
        deps = {}
        for sect in ("dependencies", "build-dependencies"):
            for k, v in (t.get(sect) or {}).items():
                deps[k] = (sect, v)
        for tgt, tv in (t.get("target") or {}).items():
            if "windows" in tgt or "macos" in tgt or "android" in tgt or "wasm" in tgt:
                continue
            for sect in ("dependencies", "build-dependencies"):
                for k, v in (tv.get(sect) or {}).items():
                    deps[k] = (sect, v)
        for k, (sect, v) in deps.items():
            real = (v.get("package") if isinstance(v, dict) else None) or k
            if real in K.RUST_SYS and K.RUST_SYS[real]:
                if isinstance(v, dict) and v.get("optional"):
                    a.optdepends.setdefault(K.RUST_SYS[real], f"optional crate `{real}`")
                else:
                    a.depends.add(K.RUST_SYS[real], f"crate `{real}` links a system library")
            if real in K.RUST_BUILD_TOOLS and K.RUST_BUILD_TOOLS[real]:
                a.makedepends.add(K.RUST_BUILD_TOOLS[real], f"build-dependency `{real}`")
            if real in ("cc", "cmake", "bindgen", "pkg-config"):
                a.native = True
    a.binaries = bins
    a.languages = ["Rust"]
    a.native = True
    a.depends.add("gcc-libs", "Rust binaries link libgcc_s")
    a.depends.add("glibc", "Rust binaries link libc")
    a.makedepends.add("cargo", "builds with cargo")
    a.extra["has_lock"] = (base / "Cargo.lock").is_file()
    if not a.extra["has_lock"]:
        a.note("No Cargo.lock: builds are not reproducible and `--locked` cannot be used. Commit one upstream if you can.")
    if not bins:
        a.note("No binary target found (library crate?). A library crate cannot be packaged as an application.")
    scan_c_sources(a, res, 300)


def an_go(a: Analysis, res: Resolver):
    base = a.base
    gomod = read_text(base / "go.mod", 100000)
    mod = _first(r"^module\s+(\S+)", gomod, re.M)
    a.extra["module"] = mod
    a.extra["go_version"] = _first(r"^go\s+(\S+)", gomod, re.M)
    last = re.sub(r"/v\d+$", "", mod).rstrip("/").split("/")[-1] if mod else ""
    a.name = a.name or last
    if mod.startswith(("github.com/", "gitlab.com/", "codeberg.org/")) and not a.url:
        a.url = "https://" + "/".join(re.sub(r"/v\d+$", "", mod).split("/")[:3])
    mains, cgo = [], False
    pc, ld = set(), set()
    skip = {"vendor", "testdata", "examples", "example", "hack", "tools", "scripts", "docs", "test", "tests", "_tools"}
    for p in walk(base, 15000):
        if p.suffix != ".go" or p.name.endswith("_test.go"):
            continue
        rel = p.relative_to(base)
        if any(part in skip for part in rel.parts[:-1]):
            continue
        t = read_text(p, 30000)
        if re.search(r"^package\s+main\b", t, re.M) and re.search(r"^func\s+main\s*\(", t, re.M):
            d = rel.parent.as_posix()
            if d not in mains:
                mains.append(d)
        if re.search(r'^import\s+"C"|^\s*"C"\s*$', t, re.M):
            cgo = True
            for m in re.finditer(r"#cgo\s+pkg-config:\s*(.+)", t):
                pc.update(m.group(1).split())
            for m in re.finditer(r"#cgo\s+[\w\s]*LDFLAGS:\s*(.+)", t):
                ld.update(re.findall(r"-l([\w.+-]+)", m.group(1)))
    mains.sort(key=lambda d: (d != "cmd" and not d.startswith("cmd/"), d.count("/"), d))
    a.extra["main_pkgs"] = mains
    for d in mains:
        a.binaries.append(last if d == "." else Path(d).name)
    a.languages = ["Go"]
    a.native = True
    a.makedepends.add("go", "builds with the Go toolchain")
    a.extra["cgo"] = cgo
    if cgo:
        a.depends.add("glibc", "cgo links libc")
        for n in sorted(pc):
            _dep(a, res.pkgconfig(n), f"#cgo pkg-config: {n}")
            if not res.pkgconfig(n):
                a.unresolved.append(f"pkg-config:{n}")
        for n in sorted(ld):
            _dep(a, res.lib(n), f"#cgo LDFLAGS: -l{n}")
    if not mains:
        a.note("No `package main` found: this looks like a Go library, not an application.")
    if (base / "vendor").is_dir():
        a.extra["vendored"] = True


def _py_ast_imports(path: Path):
    """Return (required, optional) top-level module names imported by a file."""
    try:
        tree = ast.parse(read_text(path, 500000))
    except (SyntaxError, ValueError):
        return set(), set()
    req, opt = set(), set()

    def names(node):
        if isinstance(node, ast.Import):
            return [n.name.split(".")[0] for n in node.names]
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            return [node.module.split(".")[0]]
        return []

    optional_nodes = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try) and any(
                (h.type is not None and "ImportError" in ast.dump(h.type)) or
                (h.type is not None and "ModuleNotFoundError" in ast.dump(h.type)) for h in node.handlers):
            for sub in node.body:
                for n in ast.walk(sub):
                    optional_nodes.add(id(n))
    for node in ast.walk(tree):
        for n in names(node):
            (opt if id(node) in optional_nodes else req).add(n)
    return req, opt


def an_python_script(a: Analysis, res: Resolver):
    base = a.base
    py = [p for p in walk(base, 5000) if p.suffix == ".py"]
    local = {p.stem for p in py} | {p.relative_to(base).parts[0] for p in py if len(p.relative_to(base).parts) > 1}
    local |= {d.name for d in base.iterdir() if d.is_dir()}
    mains = []
    for p in py:
        if re.search(r'^if\s+__name__\s*==\s*[\'"]__main__[\'"]', read_text(p, 200000), re.M):
            mains.append(p.relative_to(base).as_posix())
    a.extra["py_mains"] = mains
    pkg_name = a.name or base.name
    mains.sort(key=lambda m: (Path(m).stem not in ("main", "__main__", "app", pkg_name.replace("-", "_")), m.count("/"), m))
    a.extra["py_entry"] = mains[0] if mains else ""
    a.binaries = [pkg_name]
    a.languages = ["Python"]
    reqmods, optmods = {}, {}
    for p in py:
        r, o = _py_ast_imports(p)
        for m in r:
            reqmods.setdefault(m, p.name)
        for m in o:
            optmods.setdefault(m, p.name)
    for m, fn in sorted(reqmods.items()):
        if m in local or res.is_stdlib(m):
            continue
        pkg = res.py_import(m)
        _dep(a, pkg, f"`import {m}` in {fn}")
    for m, fn in sorted(optmods.items()):
        if m in local or res.is_stdlib(m) or m in reqmods:
            continue
        pkg = res.py_import(m)
        if pkg:
            a.optdepends.setdefault(pkg, f"optional import `{m}` in {fn}")
    req = base / "requirements.txt"
    if req.is_file():
        for line in read_text(req).splitlines():
            n = _pep508_name(line.split("#")[0]) if line.strip() and not line.startswith(("-", ".")) else ""
            if n:
                a.depends.add(res.pypi(n), f"requirements.txt: {n}")
    a.depends.add("python", "runs on the system Python")
    if not a.extra["py_entry"]:
        a.note("No `if __name__ == '__main__'` entry point found; the launcher will use the first .py file.")
    a.note("Python imports were guessed from source (no pyproject.toml/setup.py). Package names are heuristic: check them.")


def an_python(a: Analysis, res: Resolver):
    base = a.base
    pp = load_toml(base / "pyproject.toml")
    proj, poetry = pp.get("project", {}), (pp.get("tool", {}) or {}).get("poetry", {})
    bs = pp.get("build-system", {})
    a.languages = ["Python"]
    a.name = a.name or proj.get("name") or poetry.get("name") or ""
    a.version = proj.get("version") or poetry.get("version") or ""
    a.description = proj.get("description") or poetry.get("description") or ""
    urls = {k.lower(): v for k, v in (proj.get("urls") or {}).items()}
    a.url = urls.get("homepage") or urls.get("repository") or urls.get("source") or poetry.get("homepage") or poetry.get("repository") or a.url
    lic = proj.get("license") if proj else poetry.get("license")
    if isinstance(lic, dict):
        lic = lic.get("text") or ""
    lic = lic or ""
    if lic and len(lic) < 60:
        a.licenses = normalize_license(lic)
    if not a.licenses:
        for c in proj.get("classifiers", []) or []:
            if c.startswith("License ::"):
                l = normalize_license(c.split("::")[-1].strip())
                if l:
                    a.licenses = l
                    break
    deps = list(proj.get("dependencies", []) or [])
    for k, v in (poetry.get("dependencies") or {}).items():
        if k.lower() != "python":
            deps.append(k)
    st = {}
    # setup.py / setup.cfg (use ast, never execute)
    sp = base / "setup.py"
    if sp.is_file():
        try:
            for node in ast.walk(ast.parse(read_text(sp))):
                if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "setup":
                    for kw in node.keywords:
                        try:
                            st[kw.arg] = ast.literal_eval(kw.value)
                        except Exception:
                            st[kw.arg] = None
        except SyntaxError:
            pass
        a.name = a.name or (st.get("name") or "")
        a.version = a.version or (st.get("version") if isinstance(st.get("version"), str) else "")
        a.description = a.description or (st.get("description") or "")
        a.url = a.url or (st.get("url") or "")
        if not a.licenses and isinstance(st.get("license"), str):
            a.licenses = normalize_license(st["license"])
        deps += list(st.get("install_requires") or [])
        if st.get("ext_modules") is not None or "ext_modules" in st:
            a.native = True
    sc = base / "setup.cfg"
    if sc.is_file():
        import configparser
        cp = configparser.ConfigParser(interpolation=None)
        try:
            cp.read_string(read_text(sc))
            m, o = cp["metadata"] if "metadata" in cp else {}, cp["options"] if "options" in cp else {}
            a.name = a.name or m.get("name", "")
            a.version = a.version or (m.get("version", "") if not m.get("version", "").startswith(("attr:", "file:")) else "")
            a.description = a.description or m.get("description", "")
            a.url = a.url or m.get("url", "")
            if not a.licenses and m.get("license"):
                a.licenses = normalize_license(m["license"])
            deps += [x for x in (o.get("install_requires", "") if o else "").splitlines() if x.strip()]
        except Exception:
            pass
    for d in deps:
        n = _pep508_name(d)
        if n and n.lower() != "python":
            a.depends.add(res.pypi(n), f"declared dependency `{n}`")
    for extra, items in (proj.get("optional-dependencies") or {}).items():
        for d in items:
            n = _pep508_name(d.split(";")[0])
            if n:
                a.optdepends.setdefault(res.pypi(n), f"optional extra `{extra}`")
    # build backend
    backend = bs.get("build-backend", "")
    a.extra["backend"] = backend
    a.makedepends.add("python-build", "PEP 517 build frontend")
    a.makedepends.add("python-installer", "installs the wheel")
    a.makedepends.add("python-wheel", "wheel support")
    for pkg in K.PY_BUILD_BACKENDS.get(backend, []):
        a.makedepends.add(pkg, f"build backend `{backend}`")
    for r in bs.get("requires", []) or []:
        n = _pep508_name(r)
        if n:
            pkg = res.pypi(n)
            a.makedepends.add(pkg, f"build-system.requires `{n}`")
            if n.lower() in ("cython", "pybind11", "scikit-build", "scikit-build-core", "setuptools-rust",
                             "maturin", "cffi", "meson-python", "numpy"):
                a.native = True
    if not bs:
        a.makedepends.add("python-setuptools", "legacy setup.py project")
    if backend == "maturin" or "setuptools_rust" in read_text(sp, 20000):
        a.native = True
        a.makedepends.add("rust", "Rust extension module")
        a.depends.add("gcc-libs", "Rust extension links libgcc_s")
    # scripts
    scripts = list((proj.get("scripts") or {}).keys()) + list((poetry.get("scripts") or {}).keys())
    ep = st.get("entry_points") if isinstance(st.get("entry_points"), dict) else {}
    for line in (ep or {}).get("console_scripts", []) or []:
        scripts.append(line.split("=")[0].strip())
    a.binaries = scripts
    a.extra["py_library"] = not scripts
    a.depends.add("python", "runs on the system Python")
    # version fallback: __version__ in package
    if not a.version:
        for p in list(walk(base, 3000)):
            if p.name in ("__init__.py", "_version.py", "version.py", "__about__.py"):
                v = _first(r"^\s*(?:__version__|VERSION|version)\s*=\s*['\"]([^'\"]+)['\"]", read_text(p, 20000), re.M)
                if v:
                    a.version = v
                    break
    if not a.native:
        for p in walk(base, 3000):
            if p.suffix in (".c", ".cpp", ".pyx", ".rs") and "tests" not in p.parts:
                a.native = True
                a.note(f"Found native source ({p.name}): the package is marked architecture-specific.")
                break
    dyn = "version" in (proj.get("dynamic") or [])
    if dyn and not a.version:
        a.note("Version is dynamic (computed at build time); using git tag / fallback instead.")


def _cmake_files(base: Path):
    out = []
    for p in walk(base, 8000):
        if p.name == "CMakeLists.txt" or p.suffix == ".cmake":
            out.append(p)
        if len(out) >= 60:
            break
    return out


def an_cmake(a: Analysis, res: Resolver):
    base = a.base
    files = _cmake_files(base)
    root_txt = _strip_cmake_comments(read_text(base / "CMakeLists.txt"))
    m = re.search(r"project\s*\(\s*([\w.+-]+)([^)]*)\)", root_txt, re.I)
    if m:
        a.name = a.name or m.group(1)
        v = re.search(r"VERSION\s+([\d][\w.]*)", m.group(2))
        if v:
            a.version = v.group(1)
        langs = re.findall(r"\b(C|CXX)\b", m.group(2))
        a.languages = [{"C": "C", "CXX": "C++"}[x] for x in dict.fromkeys(langs)]
    a.native = True
    a.makedepends.add("cmake", "build system")
    has_install, exes, fetch = False, [], False
    for f in files:
        txt = _strip_cmake_comments(read_text(f))
        rel = f.relative_to(base).as_posix()
        if re.search(r"\binstall\s*\(", txt, re.I):
            has_install = True
        if re.search(r"FetchContent_|ExternalProject_Add|CPMAddPackage", txt):
            fetch = True
        for e in re.findall(r"add_executable\s*\(\s*([\w.+-]+)", txt, re.I):
            if "test" not in e.lower() and not e.startswith("${"):
                exes.append(e)
        for fm in re.finditer(r"find_package\s*\(\s*([^\s)]+)([^)]*)\)", txt, re.I):
            name, rest = fm.group(1), fm.group(2)
            required = bool(re.search(r"\bREQUIRED\b", rest))
            low = name.lower()
            if low in K.CMAKE_SKIP:
                continue
            if low.startswith("qt"):
                ver = "6" if "6" in name or "$" in name else ("5" if "5" in name else "")
                if low == "qt" or not ver:      # find_package(QT NAMES Qt6 Qt5 ...)
                    nm = re.search(r"NAMES\s+(.+?)(?:\s+(?:REQUIRED|COMPONENTS|COMPONENT|OPTIONAL)|$)", rest, re.S)
                    ver = "6" if (nm and "Qt6" in nm.group(1)) else "5"
                comps = re.split(r"\s+", re.sub(r"\b(REQUIRED|COMPONENTS|OPTIONAL_COMPONENTS|QUIET|NAMES|Qt\d)\b", " ", rest).strip())
                added = False
                for c in comps:
                    if c and not c.startswith("$") and c.lower() in K.QT_MODULES[ver]:
                        _dep(a, K.QT_MODULES[ver][c.lower()], f"{rel}: find_package({name} {c})", not required)
                        added = True
                if not added:
                    _dep(a, f"qt{ver}-base", f"{rel}: find_package({name})", not required)
                if "$" in name:
                    a.note(f"{rel}: Qt major version is a variable; assumed Qt{ver}. Check.")
                continue
            pkg = res.cmake(name)
            if pkg == "" and low in K.CMAKE_FIND:
                continue
            if pkg:
                if pkg == "python":
                    a.makedepends.add("python", f"{rel}: find_package({name})")
                else:
                    _dep(a, pkg, f"{rel}: find_package({name})", not required)
            else:
                a.unresolved.append(f"cmake:{name}")
        for pm in re.finditer(r"pkg_(?:check|search)_modules?\s*\(\s*\w+\s+([^)]*)\)", txt, re.I):
            required = bool(re.search(r"\bREQUIRED\b", pm.group(1)))
            for tok in pm.group(1).split():
                if tok.upper() in ("REQUIRED", "QUIET", "IMPORTED_TARGET", "GLOBAL", "NO_CMAKE_PATH", "NO_CMAKE_ENVIRONMENT_PATH") \
                        or tok.startswith("$") or re.match(r"^[<>=!]|^\d", tok):
                    continue
                pkg = res.pkgconfig(tok)
                if pkg:
                    _dep(a, pkg, f"{rel}: pkg_check_modules({tok})", not required)
                else:
                    a.unresolved.append(f"pkg-config:{tok}")
    a.binaries = list(dict.fromkeys(exes))
    a.extra["cmake_has_install"] = has_install
    if fetch:
        a.note("CMake downloads dependencies at configure time (FetchContent/ExternalProject). makepkg builds should be offline: vendor them or depend on system packages.")
    if not has_install:
        a.note("No install() rules in CMakeLists.txt: package() will copy the built executables by hand.")
    scan_c_sources(a, res)
    if not a.languages:
        a.languages = ["C++"] if a.extra.get("cxx_files") else ["C"]


def an_meson(a: Analysis, res: Resolver):
    base = a.base
    txt = re.sub(r"(?m)#.*$", "", read_text(base / "meson.build"))
    m = re.search(r"project\s*\(\s*'([^']+)'(.*?)\)\s*$", txt, re.S | re.M) or re.search(r"project\s*\(\s*'([^']+)'(.*?)\)", txt, re.S)
    if m:
        a.name = a.name or m.group(1)
        a.version = _first(r"version\s*:\s*'([^']+)'", m.group(2)) or a.version
        lic = re.search(r"license\s*:\s*(\[[^\]]*\]|'[^']*')", m.group(2))
        if lic:
            a.licenses = normalize_license(" OR ".join(re.findall(r"'([^']+)'", lic.group(1))))
        langs = re.findall(r"'(c|cpp|rust|vala)'", m.group(2))
        a.languages = [{"c": "C", "cpp": "C++", "rust": "Rust", "vala": "Vala"}[x] for x in langs if x in ("c", "cpp", "rust", "vala")]
    a.native = True
    a.makedepends.add("meson", "build system")
    skip = {"threads", "dl", "m", "openmp", "intl", "rt", "pthread"}
    for f in [p for p in walk(base, 5000) if p.name == "meson.build"][:40]:
        t = re.sub(r"(?m)#.*$", "", read_text(f))
        rel = f.relative_to(base).as_posix()
        for dm in re.finditer(r"dependency\s*\(\s*'([^']+)'([^)]*)\)", t):
            n, opts = dm.group(1), dm.group(2)
            if n.lower() in skip:
                continue
            optional = bool(re.search(r"required\s*:\s*false", opts)) or bool(re.search(r"required\s*:\s*get_option", opts))
            pkg = res.pkgconfig(n) or res.cmake(n)
            if pkg:
                if pkg == "wayland-protocols" or n in ("wayland-scanner",):
                    a.makedepends.add(pkg, f"{rel}: dependency('{n}')")
                else:
                    _dep(a, pkg, f"{rel}: dependency('{n}')", optional)
            else:
                a.unresolved.append(f"pkg-config:{n}")
        for e in re.findall(r"executable\s*\(\s*'([^']+)'", t):
            if "test" not in e.lower() and e not in a.binaries:
                a.binaries.append(e)
        if re.search(r"subproject\s*\(|wrap-", t):
            a.note(f"{rel}: uses Meson subprojects/wraps (may download at build time).")
    scan_c_sources(a, res)
    if not a.languages:
        a.languages = ["C++"] if a.extra.get("cxx_files") else ["C"]


def an_autotools(a: Analysis, res: Resolver):
    base = a.base
    ac = next((base / n for n in ("configure.ac", "configure.in") if (base / n).is_file()), None)
    txt = re.sub(r"(?m)^\s*(dnl|#).*$", "", read_text(ac)) if ac else ""
    m = re.search(r"AC_INIT\s*\(\s*\[?([^\],)]+)\]?\s*,\s*\[?([^\],)]+)\]?", txt)
    if m:
        n, v = m.group(1).strip(), m.group(2).strip()
        if not re.search(r"[$()]|m4_", n):
            a.name = a.name or n
        if not re.search(r"[$()]|m4_", v):
            a.version = v
    a.native = True
    if ac and not (base / "configure").is_file():
        a.makedepends.update(_dset({"autoconf": "configure.ac present but no generated configure",
                                    "automake": "needed by autoreconf"}))
    needs = {"LT_INIT": "libtool", "AC_PROG_LIBTOOL": "libtool", "AM_GNU_GETTEXT": "gettext", "AC_PROG_LEX": "flex",
             "AC_PROG_YACC": "bison", "AM_PROG_LEX": "flex", "AC_PROG_INTLTOOL": "intltool", "IT_PROG_INTLTOOL": "intltool"}
    for macro, pkg in needs.items():
        if macro in txt:
            a.makedepends.add(pkg, f"configure.ac uses {macro}")
    for pm in re.finditer(r"PKG_CHECK_MODULES\s*\(\s*\[?\w+\]?\s*,\s*\[?([^\],)]+)", txt):
        for tok in pm.group(1).split():
            if re.match(r"^[<>=!]|^\d|^\$", tok):
                continue
            pkg = res.pkgconfig(tok)
            if pkg:
                _dep(a, pkg, f"configure.ac: PKG_CHECK_MODULES({tok})")
            else:
                a.unresolved.append(f"pkg-config:{tok}")
    for lm in re.finditer(r"AC_(?:CHECK|SEARCH)_LIB[S]?\s*\(\s*\[?(\w[\w.+-]*)\]?", txt):
        n = lm.group(1)
        pkg = res.lib(n)
        if pkg:
            _dep(a, pkg, f"configure.ac: AC_CHECK_LIB({n})")
    for hm in re.finditer(r"AC_CHECK_HEADERS?\s*\(\s*\[([^\]]+)\]", txt):
        for h in hm.group(1).split():
            pkg = res.header(h)
            if pkg:
                _dep(a, pkg, f"configure.ac: AC_CHECK_HEADERS({h})")
    a.extra["needs_autoreconf"] = bool(ac) and not (base / "configure").is_file()
    a.extra["has_autogen"] = next((n for n in ("autogen.sh", "bootstrap", "bootstrap.sh") if (base / n).is_file()), "")
    mk = read_text(base / "Makefile.am", 50000)
    a.binaries = re.findall(r"^bin_PROGRAMS\s*=\s*(.+)$", mk, re.M)
    a.binaries = [b for line in a.binaries for b in line.split()]
    scan_c_sources(a, res)
    if not a.languages:
        a.languages = ["C++"] if a.extra.get("cxx_files") else ["C"]


def _dset(d: dict):
    from .model import DepSet
    s = DepSet()
    for k, v in d.items():
        s.add(k, v)
    return s


def an_make(a: Analysis, res: Resolver):
    base = a.base
    mf = next((base / n for n in ("GNUmakefile", "Makefile", "makefile") if (base / n).is_file()), None)
    txt = read_text(mf) if mf else ""
    a.native = True
    a.extra["make_install_target"] = bool(re.search(r"^install\s*:", txt, re.M))
    a.extra["make_destdir"] = "DESTDIR" in txt
    a.extra["make_prefix"] = bool(re.search(r"^\s*(PREFIX|prefix)\s*[:?]?=", txt, re.M))
    tgt = _first(r"^\s*(?:TARGET|PROG|PROGRAM|BIN|NAME|EXEC|APP|OUT)\s*[:?]?=\s*([\w.+-]+)\s*$", txt, re.M)
    if tgt and not tgt.startswith("$"):
        a.binaries.append(tgt)
    nolines = [l for l in txt.splitlines() if not l.lstrip().startswith("#")]
    for line in nolines:
        for pm in re.finditer(r"(?:pkg-config|pkgconf|\$\(PKG_CONFIG\)|\$\{PKG_CONFIG\})\s+((?:--[\w-]+(?:=\S+)?\s+)*)([\w+.\s<>=-]+)", line):
            for tok in pm.group(2).split():
                if re.match(r"^[<>=!]|^\d", tok) or tok.startswith("-"):
                    continue
                pkg = res.pkgconfig(tok)
                if pkg:
                    _dep(a, pkg, f"{mf.name}: pkg-config {tok}")
                elif re.match(r"^[a-z][\w+.-]*$", tok) and tok not in ("cflags", "libs", "echo"):
                    a.unresolved.append(f"pkg-config:{tok}")
        if re.search(r"(LDFLAGS|LDLIBS|LIBS|LFLAGS)\s*[:+?]?=", line):
            for l in re.findall(r"-l([\w.+-]+)", line):
                _dep(a, res.lib(l), f"{mf.name}: -l{l}")
    scan_c_sources(a, res)
    if not a.languages:
        a.languages = ["C++"] if a.extra.get("cxx_files") else ["C"]
    if not a.extra["make_install_target"]:
        a.note("Makefile has no `install` target: package() will install the built binary by hand. Check the file list.")
    elif not a.extra["make_destdir"]:
        a.note("Makefile `install` does not mention DESTDIR: using PREFIX=\"$pkgdir/usr\" instead. Verify nothing is written outside $pkgdir.")


def an_plain_c(a: Analysis, res: Resolver):
    a.native = True
    scan_c_sources(a, res)
    a.extra["srcs"] = sorted({p.relative_to(a.base).as_posix() for p in walk(a.base, 2000)
                              if p.suffix.lower() in {".c", ".cc", ".cpp", ".cxx"}
                              and len(p.relative_to(a.base).parts) <= 2
                              and not re.search(r"test|example", p.name, re.I)})
    a.binaries = [a.name or a.base.name]
    if not a.languages:
        a.languages = ["C++"] if a.extra.get("cxx_files") else ["C"]
    a.note("No build system found: the build line is a guess (all sources compiled together). Review it.")


def an_qmake(a: Analysis, res: Resolver):
    base = a.base
    pro = next(base.glob("*.pro"))
    txt = read_text(pro)
    a.name = a.name or pro.stem
    a.native = True
    a.languages = ["C++"]
    v6 = "QT_MAJOR_VERSION" in txt or "qt6" in txt.lower()
    ver = "6" if v6 else "5"
    qt_line = _first(r"^\s*QT\s*[+]?=\s*(.+)$", txt, re.M)
    for c in qt_line.split():
        c = c.lower()
        if c in K.QT_MODULES[ver]:
            a.depends.add(K.QT_MODULES[ver][c], f"{pro.name}: QT += {c}")
    a.depends.add(f"qt{ver}-base", f"{pro.name}: Qt project")
    a.extra["qt_ver"] = ver
    a.extra["qmake_install"] = bool(re.search(r"^\s*(INSTALLS|target\.path)", txt, re.M))
    a.makedepends.add(f"qt{ver}-base", "provides qmake")
    a.binaries = [_first(r"^\s*TARGET\s*=\s*([\w.+-]+)", txt, re.M) or pro.stem]
    for lm in re.findall(r"-l([\w.+-]+)", txt):
        _dep(a, res.lib(lm), f"{pro.name}: -l{lm}")
    scan_c_sources(a, res)


def an_npm(a: Analysis, res: Resolver):
    base = a.base
    try:
        pj = json.loads(read_text(base / "package.json"))
    except json.JSONDecodeError:
        pj = {}
    a.languages = ["JavaScript"] + (["TypeScript"] if (base / "tsconfig.json").is_file() else [])
    a.name = a.name or pj.get("name", "")
    a.version = pj.get("version", "")
    a.description = pj.get("description", "")
    h = pj.get("homepage") or (pj.get("repository") if isinstance(pj.get("repository"), str) else (pj.get("repository") or {}).get("url", ""))
    a.url = re.sub(r"^git\+|\.git$", "", h or a.url)
    lic = pj.get("license")
    if isinstance(lic, dict):
        lic = lic.get("type")
    if lic:
        a.licenses = normalize_license(str(lic))
    bin_ = pj.get("bin")
    a.binaries = [bin_ and (pj.get("name", "").split("/")[-1])] if isinstance(bin_, str) else list((bin_ or {}).keys())
    a.binaries = [b for b in a.binaries if b]
    deps = {**(pj.get("dependencies") or {}), **(pj.get("devDependencies") or {})}
    a.depends.add("nodejs", "runs on Node.js")
    a.makedepends.add("npm", "installs dependencies and packs")
    a.extra["scripts"] = list((pj.get("scripts") or {}).keys())
    a.extra["electron"] = "electron" in deps
    a.extra["main"] = pj.get("main", "")
    a.extra["pkg_name_raw"] = pj.get("name", "")
    if a.extra["electron"]:
        a.depends.discard("nodejs")
        a.depends.add("electron", "Electron app: uses the system Electron")
    native = (base / "binding.gyp").is_file() or pj.get("gypfile") or any(d in K.NODE_NATIVE_HINTS for d in (pj.get("dependencies") or {}))
    if native:
        a.native = True
        a.makedepends.update(_dset({"python": "node-gyp needs Python", "gcc": "native addon build", "make": "native addon build"}))
        a.note("Native Node addons detected: package marked architecture-specific.")
    if not a.binaries and not a.extra["electron"]:
        a.note("package.json has no `bin` entry and is not Electron: unclear what to install. A launcher is generated from `main`.")
    a.note("npm downloads dependencies during build(); this is normal for AUR but not allowed in official repos.")


def an_maven(a: Analysis, res: Resolver):
    base = a.base
    txt = re.sub(r'\sxmlns="[^"]+"', "", read_text(base / "pom.xml"), count=1)
    try:
        root = ET.fromstring(txt)
    except ET.ParseError:
        root = None
    a.languages = ["Java"]
    if root is not None:
        g = lambda tag: (root.findtext(tag) or "").strip()
        a.name = a.name or g("artifactId")
        a.version = g("version") or (root.findtext("parent/version") or "").strip()
        a.description = g("description") or g("name")
        a.url = g("url") or a.url
        ln = root.findtext("licenses/license/name") or ""
        if ln:
            a.licenses = normalize_license(ln)
        a.extra["packaging"] = g("packaging") or "jar"
        a.extra["main_class"] = (re.search(r"<mainClass>([^<]+)</mainClass>", txt) or [None, ""])[1]
    a.makedepends.update(_dset({"maven": "build system", "jdk-openjdk": "Java compiler"}))
    a.depends.add("java-runtime", "runs on a JRE")
    a.binaries = [a.name]
    a.note("Maven downloads dependencies at build time. Verify the jar path in package().")


def an_gradle(a: Analysis, res: Resolver):
    base = a.base
    f = base / "build.gradle" if (base / "build.gradle").is_file() else base / "build.gradle.kts"
    txt = read_text(f)
    a.languages = ["Java"]
    a.version = a.version or _first(r"^\s*version\s*=?\s*['\"]([^'\"]+)['\"]", txt, re.M)
    a.name = a.name or _first(r"rootProject\.name\s*=\s*['\"]([^'\"]+)['\"]", read_text(base / "settings.gradle") + read_text(base / "settings.gradle.kts"))
    a.extra["main_class"] = _first(r"mainClass(?:Name)?\s*(?:=|\.set\()?\s*['\"]([^'\"]+)['\"]", txt)
    a.makedepends.update(_dset({"gradle": "build system", "jdk-openjdk": "Java compiler"}))
    a.depends.add("java-runtime", "runs on a JRE")
    a.binaries = [a.name] if a.name else []
    a.note("Gradle downloads dependencies at build time and the output jar path is a guess. Verify package().")


def an_gem(a: Analysis, res: Resolver):
    base = a.base
    gs = next(base.glob("*.gemspec"))
    txt = read_text(gs)
    a.languages = ["Ruby"]
    a.extra["gemspec"] = gs.name
    a.name = a.name or _first(r"\.name\s*=\s*['\"]([^'\"]+)['\"]", txt) or gs.stem
    v = _first(r"\.version\s*=\s*['\"]([^'\"]+)['\"]", txt)
    if not v:
        for p in walk(base, 2000):
            if p.name == "version.rb":
                v = _first(r"VERSION\s*=\s*['\"]([^'\"]+)['\"]", read_text(p, 5000))
                if v:
                    break
    a.version = v
    a.description = _first(r"\.summary\s*=\s*['\"]([^'\"]+)['\"]", txt) or _first(r"\.description\s*=\s*['\"]([^'\"]+)['\"]", txt)
    a.url = _first(r"\.homepage\s*=\s*['\"]([^'\"]+)['\"]", txt) or a.url
    lic = _first(r"\.licenses?\s*=\s*\[?\s*['\"]([^'\"]+)['\"]", txt)
    if lic:
        a.licenses = normalize_license(lic)
    a.depends.add("ruby", "Ruby gem")
    for d in re.findall(r"add_(?:runtime_)?dependency\s*\(?\s*['\"]([^'\"]+)['\"]", txt):
        a.depends.add(f"ruby-{d.lower().replace('_', '-')}", f"gemspec dependency `{d}`")
    a.binaries = re.findall(r"executables\s*=\s*\[?\s*['\"]([^'\"]+)['\"]", txt)
    if (base / "ext").is_dir() or "extensions" in txt:
        a.native = True
    a.note("Ruby dependency names are guesses (`ruby-<gem>`): check they exist in the repos/AUR.")


def an_perl(a: Analysis, res: Resolver):
    base = a.base
    mp = base / "Makefile.PL"
    bp = base / "Build.PL"
    f = mp if mp.is_file() else bp
    txt = read_text(f)
    a.languages = ["Perl"]
    a.extra["perl_builder"] = "makemaker" if f == mp else "build"
    mod = _first(r"(?:NAME|module_name)\s*(?:=>|,)\s*['\"]([\w:]+)['\"]", txt)
    a.extra["perl_module"] = mod
    a.name = a.name or (mod.replace("::", "-") if mod else base.name)
    a.version = _first(r"\bVERSION\s*=>\s*['\"]([\d._]+)['\"]", txt)
    if not a.version:
        vf = _first(r"VERSION_FROM\s*=>\s*['\"]([^'\"]+)['\"]", txt)
        if vf:
            a.version = _first(r"\$VERSION\s*=\s*['\"]?([\d._]+)", read_text(base / vf, 20000))
    a.description = _first(r"ABSTRACT\s*=>\s*['\"]([^'\"]+)['\"]", txt)
    a.depends.add("perl", "Perl module")
    blk = _first(r"(?:PREREQ_PM|requires)\s*(?:=>)?\s*\{([^}]*)\}", txt, re.S)
    core = ("List::Util", "Scalar::Util", "File::Spec", "File::Basename", "File::Temp", "File::Path", "File::Copy",
            "File::Find", "Carp", "Exporter", "Data::Dumper", "Getopt::Long", "POSIX", "Storable", "Time::HiRes",
            "Test::More", "Cwd", "Encode", "JSON::PP", "IO::File", "IO::Handle", "Time::Local", "Text::Wrap",
            "Digest::MD5", "Digest::SHA", "MIME::Base64", "Socket", "Sys::Hostname", "constant", "parent", "base")
    for mod_name in re.findall(r"['\"]([A-Z][\w:]+)['\"]\s*=>", blk):
        if mod_name != "perl" and mod_name not in core:
            a.depends.add("perl-" + mod_name.lower().replace("::", "-"), f"prerequisite {mod_name}")
    a.native = any(p.suffix in (".xs", ".c") for p in walk(base, 2000))
    a.binaries = [p.name for p in (base / "bin").glob("*")] if (base / "bin").is_dir() else []
    a.note("Perl dependency names are guesses (`perl-<module>`): check them.")


def an_zig(a: Analysis, res: Resolver):
    base = a.base
    zon = read_text(base / "build.zig.zon")
    a.languages = ["Zig"]
    a.name = a.name or _first(r"\.name\s*=\s*\.?\"?([\w-]+)\"?", zon) or base.name
    a.version = _first(r"\.version\s*=\s*\"([^\"]+)\"", zon)
    a.native = True
    a.makedepends.add("zig", "builds with the Zig toolchain")
    a.binaries = re.findall(r"addExecutable\s*\(\s*\.\{[^}]*\.name\s*=\s*\"([^\"]+)\"", read_text(base / "build.zig"))
    a.note("Zig builds may fetch dependencies from build.zig.zon at build time.")


def an_shell(a: Analysis, res: Resolver):
    base = a.base
    a.languages = ["Shell"]
    scripts = [p for p in base.iterdir() if p.is_file() and (p.suffix == ".sh" or read_text(p, 60).startswith("#!"))]
    exe = [p for p in scripts if read_text(p, 60).startswith("#!")] or scripts
    a.extra["scripts"] = [p.name for p in exe]
    a.binaries = [Path(p).stem if p.suffix == ".sh" else p.name for p in exe][:5]
    sh = read_text(exe[0], 120) if exe else ""
    a.depends.add("bash", "shell script")
    # external commands commonly used
    cmdmap = {"curl": "curl", "wget": "wget", "jq": "jq", "git": "git", "notify-send": "libnotify",
              "rsync": "rsync", "ffmpeg": "ffmpeg", "xdotool": "xdotool", "zenity": "zenity",
              "fzf": "fzf", "yad": "yad", "dialog": "dialog", "ssh": "openssh", "convert": "imagemagick",
              "pacman": "pacman", "xclip": "xclip", "wl-copy": "wl-clipboard", "rofi": "rofi", "dmenu": "dmenu"}
    for p in exe:
        t = read_text(p, 100000)
        for cmd, pkg in cmdmap.items():
            if re.search(rf"(?m)(?:^|[|;&(`$]|\s)\s*{re.escape(cmd)}\s", t):
                a.depends.add(pkg, f"`{cmd}` is called in {p.name}")


ANALYZERS = {
    "cargo": an_cargo, "go": an_go, "python": an_python, "python-script": an_python_script,
    "cmake": an_cmake, "meson": an_meson, "autotools": an_autotools, "make": an_make,
    "plain-c": an_plain_c, "qmake": an_qmake, "npm": an_npm, "maven": an_maven, "gradle": an_gradle,
    "gem": an_gem, "perl": an_perl, "zig": an_zig, "shell": an_shell,
}


# ============================================================ entry point
def _folder_name(root: Path) -> str:
    n = root.name.lower()
    n = re.sub(r"[-_.](main|master|trunk|dev|git)$", "", n)
    n = re.sub(r"[-_.]v?\d+(\.\d+)*$", "", n)
    return n


def desktop_and_icons(a: Analysis):
    for p in walk(a.root, 6000):
        rel = p.relative_to(a.base if a.subdir and a.base in p.parents else a.root).as_posix()
        if p.suffix == ".desktop" and not p.name.endswith(".in"):
            a.desktop_files.append(rel)
        elif p.suffix in (".svg", ".png") and "test" not in rel.lower() and (
                re.search(r"(icon|pixmap|logo)", rel, re.I) or p.parent.name.lower() in
                {"assets", "icons", "images", "img", "resources", "res", "data", "share"}):
            a.icon_files.append(rel)
    a.desktop_files = a.desktop_files[:3]
    a.icon_files = a.icon_files[:6]


def readme_description(base: Path) -> str:
    """First real sentence of the README (skips headings, badges, html, code)."""
    for n in ("README.md", "README.rst", "README", "README.txt", "readme.md"):
        t = read_text(base / n, 6000)
        if not t:
            continue
        for para in re.split(r"\n\s*\n", t):
            line = " ".join(para.split())
            if not line or line.startswith(("#", "!", "[!", "<", "```", "=", "-", "*", "|", ">")):
                continue
            if re.match(r"^[=\-~]{3,}$", line) or len(line) < 12:
                continue
            line = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", line)
            return re.split(r"(?<=[.!?])\s", line)[0][:100]
    return ""


def verify_names(a: Analysis, res: Resolver):
    """On Arch: drop package names that do not exist in the repos and report them."""
    if not res.pacman:
        return
    for ds, label in ((a.depends, "depends"), (a.makedepends, "makedepends")):
        for pkg in list(ds):
            if res.exists(pkg) is False:
                a.unresolved.append(f"not-in-repos:{pkg}")
                ds.discard(pkg)
                a.note(f"`{pkg}` ({label}) was not found in the official repositories: maybe AUR or a wrong name.")
    for pkg in list(a.optdepends):
        if res.exists(pkg) is False:
            del a.optdepends[pkg]


def analyze(path, resolver: Resolver | None = None, force: str = "") -> Analysis:
    root = Path(path).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"{root} is not a directory")
    res = resolver or Resolver()
    primary, sub = detect(root)
    if force:
        primary = force
        sub = sub if (root / sub).is_dir() else ""
    a = Analysis(root=root, subdir=sub, primary=primary)
    a.git_url, a.git_tags = git_info(root)
    a.url = a.git_url
    # language census
    cnt = {}
    for p in walk(a.base, 8000):
        l = "C" if p.suffix.lower() in C_EXT else "C++" if p.suffix.lower() in CXX_EXT else LANG_EXT.get(p.suffix.lower())
        if l:
            cnt[l] = cnt.get(l, 0) + 1
    a.extra["lang_census"] = dict(sorted(cnt.items(), key=lambda x: -x[1]))
    a.languages = list(a.extra["lang_census"])[:3]
    fn = ANALYZERS.get(primary)
    if fn:
        fn(a, res)
    # fall-backs
    if not a.name and a.git_url:
        a.name = a.git_url.rstrip("/").split("/")[-1]
    if not a.name and len(a.binaries) == 1 and a.primary in ("make", "autotools", "plain-c", "shell"):
        a.name = a.binaries[0]
    a.name = a.name or _folder_name(root)
    if a.primary == "python-script":
        a.binaries = [a.name]
    if not a.version and a.git_tags:
        a.version = a.git_tags[-1].lstrip("vV")
        a.extra["version_from_tag"] = True
    # license
    a.license_files = find_license_files(a.base)
    if not a.licenses and a.license_files:
        sn = sniff_license_file(a.base / a.license_files[0], a.base)
        if sn:
            a.licenses = [sn]
            a.extra["license_sniffed"] = True
    if not a.licenses:
        a.note("License could not be detected: set it by hand (license=(...)).")
    if a.extra.get("license_sniffed") and any(l.startswith(("GPL", "LGPL", "AGPL")) for l in a.licenses):
        a.note(f"License guessed from the license text/headers as {a.licenses[0]}: confirm '-only' vs '-or-later'.")
    if not a.description:
        a.description = readme_description(a.base) or readme_description(a.root)
    desktop_and_icons(a)
    verify_names(a, res)
    a.unresolved = sorted(set(a.unresolved))
    return a
