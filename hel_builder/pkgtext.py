# -*- coding: utf-8 -*-
"""Tiny PKGBUILD text utilities: find/edit bash arrays and scalars without executing anything."""
from __future__ import annotations
import re
import shlex


def find_array(text: str, name: str):
    """Return (start, end, body) of `name=( ... )` or None. Respects quotes and # comments."""
    m = re.search(rf"(?m)^[ \t]*{re.escape(name)}\+?=\(", text)
    if not m:
        return None
    i = m.end()
    depth, q = 1, ""
    start_body = i
    while i < len(text):
        c = text[i]
        if q:
            if c == "\\" and q == '"':
                i += 1
            elif c == q:
                q = ""
        elif c in "'\"":
            q = c
        elif c == "#":
            while i < len(text) and text[i] != "\n":
                i += 1
            continue
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return m.start(), i + 1, text[start_body:i]
        i += 1
    return None


def array_items(text: str, name: str) -> list:
    r = find_array(text, name)
    if not r:
        return []
    try:
        return shlex.split(r[2], comments=True)
    except ValueError:
        return re.findall(r"""['"]([^'"]+)['"]""", r[2])


def scalar(text: str, name: str) -> str:
    m = re.search(rf'(?m)^{re.escape(name)}=(?:"([^"]*)"|\'([^\']*)\'|(\S*))', text)
    if not m:
        return ""
    return next((g for g in m.groups() if g is not None), "")


def add_to_array(text: str, name: str, pkgs: list, comment: str = "") -> str:
    pkgs = [p for p in pkgs if p not in array_items(text, name)]
    if not pkgs:
        return text
    r = find_array(text, name)
    if r is None:
        # insert a new array after the last of the usual header lines
        line = f"{name}=(" + " ".join(f"'{p}'" for p in pkgs) + ")"
        anchor = None
        for key in ("depends", "license", "arch", "pkgdesc"):
            m = re.search(rf"(?m)^{key}=.*$", text)
            if m:
                anchor = m
                break
        if anchor is None:
            return line + "\n" + text
        return text[:anchor.end()] + "\n" + line + text[anchor.end():]
    s, e, body = r
    if "\n" in body:
        add = "".join(f"\n  '{p}'" + (f"  # {comment}" if comment else "") for p in pkgs)
        return text[:text.index("(", s) + 1] + body.rstrip() + add + "\n" + text[e - 1:]
    body2 = body.strip()
    new = (body2 + " " if body2 else "") + " ".join(f"'{p}'" for p in pkgs)
    return text[:text.index("(", s) + 1] + new + text[e - 1:]


def remove_from_array(text: str, name: str, pkg: str) -> str:
    r = find_array(text, name)
    if not r or pkg not in array_items(text, name):
        return text
    s, e, body = r
    lines = body.split("\n")
    if len(lines) > 1:
        kept = [l for l in lines if not re.search(rf"""['"]{re.escape(pkg)}['"]""", l)]
        body2 = "\n".join(kept)
    else:
        body2 = re.sub(rf"""\s*['"]{re.escape(pkg)}['"]""", "", body).strip()
    return text[:text.index("(", s) + 1] + body2 + text[e - 1:]
