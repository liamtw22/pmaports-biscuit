#!/usr/bin/env python3
"""Compare two folders of built .apk packages, apart from build time and signature.

    python3 -I tools/ci/compare-apks.py DIR_A DIR_B [--allow-differ GLOB]...

For a build made by tools/ci/build.sh against the packages of a candidate built
on the build VM (or two runs of the same build). Packages are matched by file
name, so a folder may hold several versions of one package (a pmbootstrap
packages folder does), each compared with the file of the same name. Two
folders compare equal when they hold the same package files, and each pair has
  - the same package name and version in .PKGINFO;
  - the same .PKGINFO, leaving out builddate and datahash (the data hash covers
    file times, which differ between any two builds);
  - the same control scripts (.pre-install and the others), byte for byte;
  - the same file list, and for every path the same type, mode, owner ids,
    link target and sha256 of the content;
  - for a kernel package, the same banner ("Linux version ...") in the
    gunzipped boot/vmlinuz.
Signatures (.SIGN.*) and file times are not compared. --allow-differ GLOB (may
be repeated) names package paths whose content may differ (matched with
fnmatch against "PACKAGE:PATH", PACKAGE the package's name); they are listed,
not counted. Exit 1, with every difference, when anything else differs; 2 when
a folder or package cannot be read. Prints package file names, versions and
paths, nothing else; each difference starts with the package's file name.
"""
import argparse
import fnmatch
import gzip
import hashlib
import io
import os
import re
import sys
import tarfile
import zlib

PKGINFO_SKIP = ("builddate", "datahash")
BANNER = re.compile(rb"Linux version [^\n\x00]{1,300}")


def read_apk(path):
    """name, version, pkginfo dict, control {name: sha256}, files {path: tuple}, banner."""
    with open(path, "rb") as f:
        raw = gzip.decompress(f.read())          # the three gzip streams, one after another
    info, control, files, banner = {}, {}, {}, None
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:", ignore_zeros=True) as t:
        for m in t:
            if m.name.startswith(".SIGN."):
                continue
            data = t.extractfile(m).read() if m.isfile() else b""
            if m.name == ".PKGINFO":
                for line in data.decode("utf-8", "replace").splitlines():
                    if " = " in line and not line.startswith("#"):
                        k, v = line.split(" = ", 1)
                        if k not in PKGINFO_SKIP:
                            info.setdefault(k, []).append(v)
                continue
            if m.name.startswith(".") and "/" not in m.name:
                control[m.name] = hashlib.sha256(data).hexdigest()
                continue
            kind = "d" if m.isdir() else "l" if m.issym() else "h" if m.islnk() else "f" if m.isfile() else "o"
            files[m.name.rstrip("/")] = (kind, "%o" % (m.mode & 0o7777), m.uid, m.gid,
                                         m.linkname if kind in "lh" else "",
                                         hashlib.sha256(data).hexdigest() if kind == "f" else "")
            if m.name in ("boot/vmlinuz", "./boot/vmlinuz"):
                banner = kernel_banner(data)
    name = (info.get("pkgname") or [""])[0]
    ver = (info.get("pkgver") or [""])[0]
    return name, ver, info, control, files, banner


def kernel_banner(data):
    i = data.find(b"\x1f\x8b\x08")
    if i < 0:
        return None
    try:
        plain = zlib.decompressobj(31).decompress(data[i:])
    except zlib.error:
        return None
    m = BANNER.search(plain)
    return m.group(0) if m else None


def load(folder):
    """{file name: (name, version, pkginfo, control, files, banner)} of every .apk."""
    out = {}
    for fn in sorted(os.listdir(folder)):
        if fn.endswith(".apk"):
            try:
                out[fn] = read_apk(os.path.join(folder, fn))
            except (OSError, EOFError, tarfile.TarError, zlib.error) as e:
                print("compare-apks: cannot read %s: %s" % (fn, e.__class__.__name__))
                sys.exit(2)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("a")
    ap.add_argument("b")
    ap.add_argument("--allow-differ", action="append", default=[])
    a = ap.parse_args()
    for d in (a.a, a.b):
        if not os.path.isdir(d):
            print("compare-apks: no folder %s" % d)
            return 2
    A, B = load(a.a), load(a.b)
    bad, allowed = [], []
    for n in sorted(set(A) | set(B)):
        if n not in B or n not in A:
            bad.append("%s: only in %s" % (n, a.a if n in A else a.b))
            continue
        na, va, ia, ca, fa, ba = A[n]
        nb, vb, ib, cb, fb, bb = B[n]
        if (na, va) != (nb, vb):
            bad.append("%s: package %s %s against %s %s" % (n, na, va, nb, vb))
            continue
        for k in sorted(set(ia) | set(ib)):
            if ia.get(k) != ib.get(k):
                bad.append("%s: .PKGINFO %s differs" % (n, k))
        for c in sorted(set(ca) | set(cb)):
            if ca.get(c) != cb.get(c):
                bad.append("%s: control file %s differs" % (n, c))
        for p in sorted(set(fa) | set(fb)):
            if p not in fa or p not in fb:
                bad.append("%s: %s only in %s" % (n, p, a.a if p in fa else a.b))
                continue
            if fa[p] == fb[p]:
                continue
            what = [label for label, x, y in zip(("type", "mode", "uid", "gid", "link", "content"), fa[p], fb[p])
                    if x != y]
            line = "%s: %s: %s differs" % (n, p, ", ".join(what))
            if what == ["content"] and any(fnmatch.fnmatch("%s:%s" % (na, p), g) for g in a.allow_differ):
                allowed.append(line)
            else:
                bad.append(line)
        if ba != bb:
            bad.append("%s: kernel banner differs" % n)
    for line in allowed:
        print("compare-apks: allowed: " + line)
    for line in bad:
        print("compare-apks: " + line)
    common = len(set(A) & set(B))
    print("compare-apks: %s (%d package files in both, %d differences, %d allowed)" % (
        "DIFFERENT" if bad else "same", common, len(bad), len(allowed)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
