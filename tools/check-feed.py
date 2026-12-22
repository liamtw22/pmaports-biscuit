#!/usr/bin/env python3
"""Check a built apk feed before it is published.

    python3 -I tools/check-feed.py FEED_DIR [--key biscuit-apk.rsa.pub]

FEED_DIR holds APKINDEX.tar.gz and the .apk files, as tools/publish-feed.sh in
liamtw22/biscuit-apk is given them. Exit 1, with every reason, when:
  - the index is not signed by --key;
  - an entry's file is missing or of another size, or its arch is not
    aarch64 (apk fetches <arch>/<name>-<version>.apk, so a noarch entry is
    looked for under noarch/, which the feed does not have: index with
    `apk index --rewrite-arch aarch64`);
  - a name appears with two versions (the feed is latest-only: an older
    device-amazon-biscuit left in it lets apk downgrade to it);
  - nothing provides boot-deploy-mtk-dtb, or the core does not depend on it;
  - the core lacks a dependency v1.0.1 relies on;
  - the device packages are not all one version, or a subpackage does not
    depend on the core at exactly that version;
  - an .apk in FEED_DIR is not in the index, or the kernel is missing.
"""
import argparse
import gzip
import io
import os
import sys
import tarfile

CORE = "device-amazon-biscuit"
SUBS = ("-voice", "-sendspin", "-pulseaudio", "-nonfree-firmware")
MARKER = "boot-deploy-mtk-dtb"
CORE_NEEDS = (MARKER, "postmarketos-mkinitfs", "bluez-alsa>=5.0.0", "bluez-alsa-openrc>=5.0.0",
              "bluez-alsa-utils>=5.0.0", "so:libspeexdsp.so.1")


def entries(text):
    out, cur = [], {}
    for line in text.splitlines() + [""]:
        if not line:
            if cur:
                out.append(cur)
            cur = {}
        elif len(line) > 2 and line[1] == ":":
            cur[line[0]] = line[2:]
    return out


def provides(p, name):
    return any(x == name or x.startswith(name + "=") for x in p.get("p", "").split())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("feed")
    ap.add_argument("--key", default="biscuit-apk.rsa.pub")
    a = ap.parse_args()
    bad = []
    with open(os.path.join(a.feed, "APKINDEX.tar.gz"), "rb") as f:
        raw = gzip.decompress(f.read())          # every member: signature, then index
    members, text = [], ""
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:", ignore_zeros=True) as t:
        for m in t:
            members.append(m.name)
            if m.name == "APKINDEX":
                text = t.extractfile(m).read().decode()
    if ".SIGN.RSA." + a.key not in members:
        bad.append("index not signed by %s (members: %s)" % (a.key, ", ".join(members)))
    pkgs = entries(text)
    seen = {}
    for p in pkgs:
        name, ver, arch = p.get("P"), p.get("V"), p.get("A")
        seen.setdefault(name, []).append(ver)
        path = os.path.join(a.feed, "%s-%s.apk" % (name, ver))
        if arch != "aarch64":
            bad.append("%s-%s has arch %s, not aarch64" % (name, ver, arch))
        if not os.path.isfile(path):
            bad.append("missing file %s" % os.path.basename(path))
        elif str(os.path.getsize(path)) != p.get("S"):
            bad.append("%s: size %d, index says %s" % (os.path.basename(path), os.path.getsize(path), p.get("S")))
    bad += ["%s has %d versions in the index: %s" % (n, len(v), " ".join(v))
            for n, v in seen.items() if len(v) > 1]
    by = {p.get("P"): p for p in pkgs}
    if not any(provides(p, MARKER) for p in pkgs):
        bad.append("nothing provides %s" % MARKER)
    core = by.get(CORE)
    if not core:
        bad.append("no %s" % CORE)
    else:
        deps = core.get("D", "").split()
        bad += ["%s does not depend on %s" % (CORE, d) for d in CORE_NEEDS if d not in deps]
        for s in SUBS:
            sub = by.get(CORE + s)
            if not sub:
                bad.append("no %s%s" % (CORE, s))
                continue
            if sub.get("V") != core.get("V"):
                bad.append("%s%s is %s, core is %s" % (CORE, s, sub.get("V"), core.get("V")))
            if "%s=%s" % (CORE, core.get("V")) not in sub.get("D", "").split():
                bad.append("%s%s does not depend on %s=%s" % (CORE, s, CORE, core.get("V")))
    if "linux-amazon-biscuit" not in by:
        bad.append("no linux-amazon-biscuit")
    listed = {"%s-%s.apk" % (p.get("P"), p.get("V")) for p in pkgs}
    bad += ["%s is not in the index" % f for f in sorted(os.listdir(a.feed))
            if f.endswith(".apk") and f not in listed]
    for line in bad:
        print("check-feed: " + line)
    print("check-feed: %s (%d packages)" % ("REFUSED" if bad else "ok", len(pkgs)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
