#!/usr/bin/env python3
"""Host test of tools/check-feed.py, the check of a feed before it is published.

    python3 -I tools/tests/test_check_feed.py -v

Not packaged. Runs on Linux, WSL and Windows with Python 3.10 or newer; reads
no key and signs nothing. Each case writes a made-up feed into a temporary
folder: .apk files of given sizes (their contents are not read) and an
APKINDEX.tar.gz of two gzip streams, as apk writes it (the signature member,
when the case has one, then DESCRIPTION and APKINDEX). The package names and
the core's required dependencies are taken from check-feed.py itself (CORE,
SUBS, MARKER, CORE_NEEDS), so the cases follow that list as it grows.

What is checked: a good signed feed passes ("ok"); an unsigned one is refused
without --unsigned and passes with it ("ok, unsigned"); another --key is
refused; and each reason check-feed.py gives (missing file, another size, an
arch other than aarch64, a name with two versions, no provider of the marker,
each missing core dependency, a subpackage missing, of another version or not
depending on the core at its version, an .apk not in the index, no kernel, no
core) refuses the feed both signed and with --unsigned. With --older a feed
with one whole older release beside the new one passes, and is refused when a
name has one or three versions, the older release is another one or not whole,
or the newer kernel does not refuse the older device packages or refuses its
own.

CHECK_FEED=<path> runs every case against another copy of check-feed.py (for
example the one at 81db8a8, to see the --unsigned cases fail there).
Temporary files go under BISCUIT_TEST_TMP when it is set.
"""
import gzip
import importlib.util
import io
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.environ.get("CHECK_FEED") or os.path.join(HERE, "..", "check-feed.py")
# The constants come from the script in this tree, also when CHECK_FEED names
# an older copy: the cases are the same for both.
_spec = importlib.util.spec_from_file_location("check_feed", os.path.join(HERE, "..", "check-feed.py"))
CF = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(CF)

KEY = "biscuit-apk.rsa.pub"
V = "6-r353"
TMP = os.environ.get("BISCUIT_TEST_TMP") or None


def good():
    """The packages of a good feed, as index entries (one dict each)."""
    pkgs = [{"P": CF.CORE, "V": V, "A": "aarch64", "S": "1000", "D": " ".join(CF.CORE_NEEDS)}]
    for s in CF.SUBS:
        pkgs.append({"P": CF.CORE + s, "V": V, "A": "aarch64", "S": "200", "D": "%s=%s" % (CF.CORE, V)})
    pkgs.append({"P": "linux-amazon-biscuit", "V": "7.3.7-r250", "A": "aarch64", "S": "3000", "D": ""})
    pkgs.append({"P": "boot-deploy", "V": "0.25.0-r10", "A": "aarch64", "S": "300", "D": "",
                 "p": "%s=0.25.0-r10" % CF.MARKER})
    return pkgs


OLD = "6-r342"


def two():
    """A good feed that carries the older release OLD too."""
    new, old = good(), good()
    by(new, "linux-amazon-biscuit")["D"] = "/bin/sh !%s<6-r350" % CF.CORE
    for p in old:
        p["D"] = p["D"].replace(V, OLD)
        p["V"] = {V: OLD, "7.3.7-r250": "7.0.0_rc6-r247", "0.25.0-r10": "0.25.0-r9"}[p["V"]]
    return new + old


def tar(members):
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w", format=tarfile.USTAR_FORMAT) as t:
        for name, data in members:
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            t.addfile(ti, io.BytesIO(data))
    return b.getvalue()


def write_feed(d, pkgs, sign=KEY, files=None, extra=()):
    """The feed in d: index of pkgs, signed by sign (None: unsigned), and one
    file per entry of the size the entry gives (files: {name: size} instead)."""
    text = ""
    for p in pkgs:
        text += "".join("%s:%s\n" % (k, p[k]) for k in ("P", "V", "A", "S", "D", "p") if k in p) + "\n"
    index = b""
    if sign:
        index += gzip.compress(tar([(".SIGN.RSA." + sign, b"not a real signature")]), mtime=0)
    index += gzip.compress(tar([("DESCRIPTION", b"test"), ("APKINDEX", text.encode())]), mtime=0)
    with open(os.path.join(d, "APKINDEX.tar.gz"), "wb") as f:
        f.write(index)
    if files is None:
        files = {"%s-%s.apk" % (p["P"], p["V"]): int(p["S"]) for p in pkgs}
    for name in list(files) + list(extra):
        with open(os.path.join(d, name), "wb") as f:
            f.write(b"\0" * files.get(name, 10))


def by(pkgs, name):
    return next(p for p in pkgs if p["P"] == name)


class CheckFeedTest(unittest.TestCase):
    def run_check(self, pkgs, *args, **kw):
        with tempfile.TemporaryDirectory(dir=TMP) as d:
            write_feed(d, pkgs, **kw)
            r = subprocess.run([sys.executable, "-I", "-B", SCRIPT, d] + list(args),
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
            return r.returncode, r.stdout.decode(errors="replace")

    def test_signed_feed_passes(self):
        rc, out = self.run_check(good())
        self.assertEqual(rc, 0, out)
        self.assertIn("check-feed: ok (%d packages)" % len(good()), out)

    def test_unsigned_feed_refused_without_flag(self):
        rc, out = self.run_check(good(), sign=None)
        self.assertEqual(rc, 1, out)
        self.assertIn("index not signed by %s" % KEY, out)
        self.assertIn("check-feed: REFUSED", out)

    def test_unsigned_feed_passes_with_flag(self):
        rc, out = self.run_check(good(), "--unsigned", sign=None)
        self.assertEqual(rc, 0, out)
        self.assertIn("check-feed: ok, unsigned (%d packages)" % len(good()), out)
        self.assertNotIn("not signed", out)

    def test_flag_on_a_signed_feed_still_says_unsigned(self):
        rc, out = self.run_check(good(), "--unsigned")
        self.assertEqual(rc, 0, out)
        self.assertIn("check-feed: ok, unsigned", out)

    def test_another_key_refused(self):
        rc, out = self.run_check(good(), "--key", "other.rsa.pub")
        self.assertEqual(rc, 1, out)
        self.assertIn("index not signed by other.rsa.pub", out)

    def test_signed_by_another_key_refused(self):
        rc, out = self.run_check(good(), sign="other.rsa.pub")
        self.assertEqual(rc, 1, out)
        self.assertIn("index not signed by %s" % KEY, out)

    def reason(self, mutate, expect, files=None, extra=()):
        """mutate(pkgs) makes the feed bad; each mode must refuse it with expect."""
        for args, sign in (((), KEY), (("--unsigned",), None)):
            with self.subTest(mode=" ".join(args) or "signed"):
                pkgs = good()
                mutate(pkgs)
                rc, out = self.run_check(pkgs, *args, sign=sign, files=files, extra=extra)
                self.assertEqual(rc, 1, out)
                self.assertIn(expect, out)
                self.assertIn("check-feed: REFUSED", out)
                self.assertNotIn("not signed", out)

    def test_missing_file(self):
        self.reason(lambda p: None, "missing file linux-amazon-biscuit-7.3.7-r250.apk",
                    files={"%s-%s.apk" % (x["P"], x["V"]): int(x["S"]) for x in good()
                           if x["P"] != "linux-amazon-biscuit"})

    def test_other_size(self):
        def m(p):
            by(p, "boot-deploy")["S"] = "301"
        files = {"%s-%s.apk" % (x["P"], x["V"]): int(x["S"]) for x in good()}
        self.reason(m, "boot-deploy-0.25.0-r10.apk: size 300, index says 301", files=files)

    def test_noarch(self):
        def m(p):
            by(p, CF.CORE + CF.SUBS[0])["A"] = "noarch"
        self.reason(m, "%s%s-%s has arch noarch, not aarch64" % (CF.CORE, CF.SUBS[0], V))

    def test_two_versions(self):
        def m(p):
            old = dict(by(p, CF.CORE))
            old["V"] = "6-r341"
            p.append(old)
        self.reason(m, "%s has 2 versions in the index: %s 6-r341" % (CF.CORE, V))

    def test_no_marker(self):
        def m(p):
            del by(p, "boot-deploy")["p"]
        self.reason(m, "nothing provides %s" % CF.MARKER)

    def test_each_core_dependency(self):
        for dep in CF.CORE_NEEDS:
            with self.subTest(dependency=dep):
                def m(p, dep=dep):
                    core = by(p, CF.CORE)
                    core["D"] = " ".join(x for x in core["D"].split() if x != dep)
                self.reason(m, "%s does not depend on %s" % (CF.CORE, dep))

    def test_missing_subpackage(self):
        def m(p):
            p.remove(by(p, CF.CORE + CF.SUBS[-1]))
        self.reason(m, "no %s%s" % (CF.CORE, CF.SUBS[-1]))

    def test_subpackage_other_version(self):
        def m(p):
            s = by(p, CF.CORE + CF.SUBS[1])
            s["V"] = "6-r352"
        self.reason(m, "%s%s is 6-r352, core is %s" % (CF.CORE, CF.SUBS[1], V))

    def test_subpackage_not_depending_on_core_version(self):
        def m(p):
            by(p, CF.CORE + CF.SUBS[2])["D"] = CF.CORE
        self.reason(m, "%s%s does not depend on %s=%s" % (CF.CORE, CF.SUBS[2], CF.CORE, V))

    def test_unindexed_apk(self):
        self.reason(lambda p: None, "stray-1.0-r0.apk is not in the index", extra=("stray-1.0-r0.apk",))

    def test_no_kernel(self):
        def m(p):
            p.remove(by(p, "linux-amazon-biscuit"))
        self.reason(m, "no linux-amazon-biscuit")

    def test_no_core(self):
        def m(p):
            p.remove(by(p, CF.CORE))
        self.reason(m, "no %s" % CF.CORE)

    def older(self, mutate, expect, version=OLD):
        """mutate(pkgs) on a feed with two releases; expect None: it passes."""
        for args, sign in (((), KEY), (("--unsigned",), None)):
            with self.subTest(mode=" ".join(args) or "signed"):
                pkgs = two()
                mutate(pkgs)
                rc, out = self.run_check(pkgs, "--older", version, *args, sign=sign)
                self.assertEqual(rc, 0 if expect is None else 1, out)
                self.assertIn("ok" if expect is None else expect, out)

    def test_older_release_passes(self):
        self.older(lambda p: None, None)
        self.older(lambda p: p.reverse(), None)

    def test_two_releases_need_the_flag(self):
        rc, out = self.run_check(two())
        self.assertEqual(rc, 1, out)
        self.assertIn("%s has 2 versions in the index" % CF.CORE, out)

    def test_flag_on_a_feed_with_one_release(self):
        rc, out = self.run_check(good(), "--older", OLD)
        self.assertEqual(rc, 1, out)
        self.assertIn("%s has 1 version(s) in the index, not two" % CF.CORE, out)

    def test_older_release_is_another(self):
        self.older(lambda p: None, "the older %s is %s, not 6-r295" % (CF.CORE, OLD), version="6-r295")

    def test_older_release_not_whole(self):
        def one(p):
            p.remove(next(x for x in p if x["P"] == CF.CORE + CF.SUBS[0] and x["V"] == OLD))
        self.older(one, "%s%s has 1 version(s) in the index, not two" % (CF.CORE, CF.SUBS[0]))

        def dep(p):
            next(x for x in p if x["P"] == CF.CORE + CF.SUBS[0] and x["V"] == OLD)["D"] = CF.CORE
        self.older(dep, "older set: %s%s does not depend on %s=%s" % (CF.CORE, CF.SUBS[0], CF.CORE, OLD))

    def test_older_core_dependencies(self):
        def core(p, deps):
            next(x for x in p if x["P"] == CF.CORE and x["V"] == OLD)["D"] = deps
        self.older(lambda p: core(p, CF.MARKER), None)
        self.older(lambda p: core(p, "libgpiod"),
                   "older set: %s does not depend on %s" % (CF.CORE, CF.MARKER))

    def test_three_versions(self):
        def m(p):
            p.append(dict(by(p, "boot-deploy"), V="0.25.0-r8"))
        self.older(m, "boot-deploy has 3 version(s) in the index, not two")

    def test_new_kernel_must_refuse_the_older_release(self):
        for d in ("", "!%s<%s" % (CF.CORE, OLD), "%s<6-r350" % CF.CORE):
            def m(p, d=d):
                by(p, "linux-amazon-biscuit")["D"] = d
            self.older(m, "linux-amazon-biscuit-7.3.7-r250 does not refuse %s %s" % (CF.CORE, OLD))

    def test_new_kernel_must_not_refuse_its_own_release(self):
        def m(p):
            by(p, "linux-amazon-biscuit")["D"] = "!%s<6-r354" % CF.CORE
        self.older(m, "linux-amazon-biscuit-7.3.7-r250 refuses its own %s" % CF.CORE)


if __name__ == "__main__":
    unittest.main()
