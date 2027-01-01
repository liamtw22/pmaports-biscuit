#!/usr/bin/env python3
"""Check a built apk feed before it is published.

    python3 -I tools/check-feed.py FEED_DIR [--key biscuit-apk.rsa.pub]
    python3 -I tools/check-feed.py FEED_DIR --unsigned
    python3 -I tools/check-feed.py FEED_DIR --older 6-r342

FEED_DIR holds APKINDEX.tar.gz and the .apk files, as tools/publish-feed.sh in
liamtw22/biscuit-apk is given them. Exit 1, with every reason, when:
  - the index is not signed by --key;
  - an entry's file is missing or of another size, or its arch is not
    aarch64 (apk fetches <arch>/<name>-<version>.apk, so a noarch entry is
    looked for under noarch/, which the feed does not have: index with
    `apk index --rewrite-arch aarch64`);
  - a name appears with two versions (an older device-amazon-biscuit left in
    the feed lets apk downgrade to it), but see --older;
  - nothing provides boot-deploy-mtk-dtb, or the core does not depend on it;
  - the core lacks a dependency v1.0.1 relies on;
  - the device packages are not all one version, or a subpackage does not
    depend on the core at exactly that version;
  - an .apk in FEED_DIR is not in the index, or the kernel is missing.
--unsigned checks a feed before it is signed (tools/ci/feed.sh stops there):
every reason above but the signature, and the summary says "ok, unsigned".
Check the signed feed again without it before publishing.
--older VERSION: the feed also carries the whole older release whose device
packages are VERSION, on purpose. v1.0's "Update all" holds Python at 3.14, so
apk needs v1.0.1's set to have somewhere to go from there. Then every name must
have exactly two versions, both sets must pass the checks above (of the core's
dependencies the older one only has to have boot-deploy-mtk-dtb), and the newer
kernel must refuse the older device packages (!device-amazon-biscuit<...):
without that, apk puts the new kernel under the old software.
"""
import argparse
import gzip
import io
import os
import re
import sys
import tarfile

CORE = "device-amazon-biscuit"
SUBS = ("-voice", "-sendspin", "-pulseaudio", "-nonfree-firmware")
MARKER = "boot-deploy-mtk-dtb"
KERNEL = "linux-amazon-biscuit"
CORE_NEEDS = (MARKER, "postmarketos-mkinitfs", "bluez-alsa>=5.0.0", "bluez-alsa-openrc>=5.0.0",
              "bluez-alsa-utils>=5.0.0", "so:libspeexdsp.so.1", "libgpiod")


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


def numbers(version):
    """A version as its numbers: enough to order the versions of one package."""
    return tuple(int(n) for n in re.findall(r"[0-9]+", version or ""))


def check_set(by, needs, label=""):
    """The reasons one release's packages ({name: entry}) are not a whole set."""
    bad = []
    if not any(provides(p, MARKER) for p in by.values()):
        bad.append("nothing provides %s" % MARKER)
    core = by.get(CORE)
    if not core:
        bad.append("no %s" % CORE)
    else:
        deps = core.get("D", "").split()
        bad += ["%s does not depend on %s" % (CORE, d) for d in needs if d not in deps]
        for s in SUBS:
            sub = by.get(CORE + s)
            if not sub:
                bad.append("no %s%s" % (CORE, s))
                continue
            if sub.get("V") != core.get("V"):
                bad.append("%s%s is %s, core is %s" % (CORE, s, sub.get("V"), core.get("V")))
            if "%s=%s" % (CORE, core.get("V")) not in sub.get("D", "").split():
                bad.append("%s%s does not depend on %s=%s" % (CORE, s, CORE, core.get("V")))
    if KERNEL not in by:
        bad.append("no %s" % KERNEL)
    return [label + b for b in bad]


def kernel_refuses(kernel, version):
    """Whether the kernel's entry has a conflict that covers this core version."""
    for d in kernel.get("D", "").split():
        if d.startswith("!" + CORE + "<") and numbers(version) < numbers(d[len(CORE) + 2:]):
            return True
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("feed")
    ap.add_argument("--key", default="biscuit-apk.rsa.pub")
    ap.add_argument("--unsigned", action="store_true",
                    help="a feed before signing: check everything but the signature")
    ap.add_argument("--older", metavar="VERSION",
                    help="the device packages' version of an older release the feed carries too")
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
    if not a.unsigned and ".SIGN.RSA." + a.key not in members:
        bad.append("index not signed by %s (members: %s)" % (a.key, ", ".join(members)))
    pkgs = entries(text)
    seen, sets = {}, {}
    for p in pkgs:
        name, ver, arch = p.get("P"), p.get("V"), p.get("A")
        seen.setdefault(name, []).append(ver)
        sets.setdefault(name, []).append(p)
        path = os.path.join(a.feed, "%s-%s.apk" % (name, ver))
        if arch != "aarch64":
            bad.append("%s-%s has arch %s, not aarch64" % (name, ver, arch))
        if not os.path.isfile(path):
            bad.append("missing file %s" % os.path.basename(path))
        elif str(os.path.getsize(path)) != p.get("S"):
            bad.append("%s: size %d, index says %s" % (os.path.basename(path), os.path.getsize(path), p.get("S")))
    if a.older:
        bad += ["%s has %d version(s) in the index, not two: %s" % (n, len(v), " ".join(v))
                for n, v in seen.items() if len(set(v)) != 2 or len(v) != 2]
        for v in sets.values():
            v.sort(key=lambda p: numbers(p.get("V")))
        new, old = {n: v[-1] for n, v in sets.items()}, {n: v[0] for n, v in sets.items()}
        bad += check_set(new, CORE_NEEDS) + check_set(old, (MARKER,), "older set: ")
        have = old.get(CORE, {}).get("V")
        if have != a.older:
            bad.append("the older %s is %s, not %s" % (CORE, have, a.older))
        if KERNEL in new and not kernel_refuses(new[KERNEL], a.older):
            bad.append("%s-%s does not refuse %s %s" % (KERNEL, new[KERNEL].get("V"), CORE, a.older))
        if KERNEL in new and kernel_refuses(new[KERNEL], new.get(CORE, {}).get("V")):
            bad.append("%s-%s refuses its own %s" % (KERNEL, new[KERNEL].get("V"), CORE))
    else:
        bad += ["%s has %d versions in the index: %s" % (n, len(v), " ".join(v))
                for n, v in seen.items() if len(v) > 1]
        bad += check_set({p.get("P"): p for p in pkgs}, CORE_NEEDS)
    listed = {"%s-%s.apk" % (p.get("P"), p.get("V")) for p in pkgs}
    bad += ["%s is not in the index" % f for f in sorted(os.listdir(a.feed))
            if f.endswith(".apk") and f not in listed]
    for line in bad:
        print("check-feed: " + line)
    print("check-feed: %s (%d packages)" % (
        "REFUSED" if bad else "ok, unsigned" if a.unsigned else "ok", len(pkgs)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
