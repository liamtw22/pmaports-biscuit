#!/usr/bin/env python3
"""The setup portal's page scripts (device-amazon-biscuit biscuit-portal.py):
every inline script of the setup page (a new Echo, an owned one, a page after
a refused confirmation) and of the Connected and Received pages parses, every
element a script looks up by id is on its page, and the page's proof hash
(TweetNaCl's nacl.hash in nacl-fast.min.js, as the phone runs it) is the
SHA-512 the portal compares; and the setup page's note that saving restarts
the Echo into a waiting update is there only while the update job's
reboot-required flag is. Not a browser test: the page's behaviour on a phone
is checked by hand.

Needs node (Node.js) on PATH for the parse and hash cases, which are skipped
without it; the id case needs only the standard library. Runs on Linux or
Windows (the portal's Unix-only imports are stubbed where missing). Run from
the repository root:

    python3 -I tools/tests/test_portal_page_scripts.py -v

(Run as a script: with -I, "-m unittest PATH" cannot import the file.)
"""

import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DEV = REPO / "device" / "testing" / "device-amazon-biscuit"
PORTAL = DEV / "biscuit-portal.py"
NACL = DEV / "nacl-fast.min.js"
_MOD = {}


def portal():
    """The module under test, imported once."""
    if "mod" not in _MOD:
        try:
            import pwd  # noqa: F401
        except ImportError:
            sys.modules["pwd"] = types.ModuleType("pwd")
        spec = importlib.util.spec_from_file_location("biscuit_portal_page", PORTAL)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _MOD["mod"] = mod
    return _MOD["mod"]


class _Key:
    available = True

    def public_b64(self):
        return "AAAA"


def pages():
    """{label: html} for every page that carries scripts."""
    P = portal()
    rundir = tempfile.mkdtemp(prefix="portal-page-", dir=os.environ.get("BISCUIT_TEST_TMP"))
    old = (P.RUNDIR, P.KEY, P.needs_account, P.owner)
    out = {}
    try:
        P.RUNDIR = rundir
        P.KEY = _Key()
        for label, needs, err in (("new", True, ""), ("owned", False, ""),
                                  ("bounced", True, "presence")):
            P.needs_account = lambda needs=needs: needs
            P.owner = lambda needs=needs: "" if needs else "someone"
            if err:
                Path(rundir, "last_error").write_text(err, encoding="utf-8")
            out[label] = P.Portal._form(None)
        for name in ("DONE", "RECEIVED"):
            out[name.lower()] = P.render(getattr(P, name), ssid="x", name="x", url="x",
                                         signin="x", ssid_setup="x", extras="")
    finally:
        P.RUNDIR, P.KEY, P.needs_account, P.owner = old
        shutil.rmtree(rundir, True)
    return out


def scripts(page):
    return re.findall(r"<script>(.*?)</script>", page, re.S)


class PageScripts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = pages()

    def test_every_page_has_its_scripts(self):
        for label in ("new", "owned", "bounced"):
            self.assertGreaterEqual(len(scripts(self.pages[label])), 2, label)

    def test_ids_the_scripts_use_are_on_the_page(self):
        """The setup page's script is shared by its variants and checks for the
        elements a variant leaves out, so an id need be on one of them."""
        for group in (("new", "owned", "bounced"), ("done",), ("received",)):
            ids = set()
            for label in group:
                ids.update(re.findall(r'\bid="([^"]+)"', self.pages[label]))
            for label in group:
                for body in scripts(self.pages[label]):
                    for wanted in re.findall(r"getElementById\(\s*['\"]([^'\"]+)['\"]\s*\)", body):
                        self.assertIn(wanted, ids,
                                      f"{label}: the script looks up #{wanted}, which no variant has")

    def test_scripts_parse(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        tmp = Path(tempfile.mkdtemp(prefix="portal-js-", dir=os.environ.get("BISCUIT_TEST_TMP")))
        self.addCleanup(shutil.rmtree, tmp, True)
        n = 0
        for label, page in self.pages.items():
            for i, body in enumerate(scripts(page)):
                path = tmp / f"{label}-{i}.js"
                path.write_text(body, encoding="utf-8")
                run = subprocess.run([node, "--check", str(path)], capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, f"{path.name}: {run.stderr}")
                n += 1
        print(f"  {n} inline scripts parse", flush=True)

    def test_proof_hash_is_sha512(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        secret = bytes(range(32))
        probe = ("var self = globalThis, window = globalThis;\n"
                 + NACL.read_text(encoding="utf-8")
                 + "\nvar lib = (typeof module !== 'undefined' && module.exports && module.exports.hash)"
                 + " ? module.exports : globalThis.nacl;"
                 + "\nvar s = new Uint8Array([%s]);" % ",".join(str(b) for b in secret)
                 + "\nvar h = lib.hash(s), o = '';"
                 + "\nfor (var i = 0; i < h.length; i++) o += ('0' + h[i].toString(16)).slice(-2);"
                 + "\nconsole.log(o);\n")
        tmp = Path(tempfile.mkdtemp(prefix="portal-nacl-", dir=os.environ.get("BISCUIT_TEST_TMP")))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "probe.js").write_text(probe, encoding="utf-8")
        run = subprocess.run([node, str(tmp / "probe.js")], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), hashlib.sha512(secret).hexdigest())


UPDATE_TEXT = ("An update is waiting for this Echo to restart. Saving a network here can restart it "
               "into the new version. If it does not, press Restart on the settings page afterwards.")


def form_with_flag(flag, files=None):
    """The setup page of an owned Echo, with the update job's reboot-required
    flag present (`flag` true) or absent, in a directory of its own."""
    P = portal()
    rundir = tempfile.mkdtemp(prefix="portal-note-", dir=os.environ.get("BISCUIT_TEST_TMP"))
    path = Path(rundir, "reboot-required")
    if flag:
        path.write_text("", encoding="utf-8")
    for name, text in (files or {}).items():
        Path(rundir, name).write_text(text, encoding="utf-8")
    old = (P.RUNDIR, P.KEY, P.needs_account, P.owner, getattr(P, "UPDATE_FLAG", None))
    olddirs = (getattr(P, "PKG_RUNDIR", None), getattr(P, "BOOT_STATE", None))
    try:
        # Neither the job's files nor the boot tool's record are the host's.
        P.PKG_RUNDIR = P.BOOT_STATE = rundir
        P.RUNDIR = rundir
        P.KEY = _Key()
        P.needs_account = lambda: False
        P.owner = lambda: "someone"
        P.UPDATE_FLAG = str(path)
        return P.Portal._form(None)
    finally:
        P.RUNDIR, P.KEY, P.needs_account, P.owner, P.UPDATE_FLAG = old
        P.PKG_RUNDIR, P.BOOT_STATE = olddirs
        shutil.rmtree(rundir, True)


class UpdateNote(unittest.TestCase):
    """The note that saving a network can restart the Echo into a waiting
    update: on the setup page only while /run/biscuit-packages/reboot-required
    exists."""

    def test_flag_path(self):
        self.assertEqual(portal().UPDATE_FLAG, "/run/biscuit-packages/reboot-required")

    def test_note_with_the_flag(self):
        page = form_with_flag(True)
        self.assertIn('<p class="note update">' + UPDATE_TEXT + "</p>", page)
        # Under the title, beside the reset note, before the steps.
        self.assertLess(page.index("<h1>Set up"), page.index(UPDATE_TEXT))
        self.assertLess(page.index(UPDATE_TEXT), page.index("Three steps:"))
        self.assertNotIn("{updatenote}", page)

    def test_no_note_without_the_flag(self):
        page = form_with_flag(False)
        self.assertNotIn("An update is waiting", page)
        self.assertNotIn('class="note update"', page)
        self.assertNotIn("{updatenote}", page)

    # The note is not shown where set-up's restart_refused() would refuse the
    # restart (biscuit-setup.sh): a package job running, a boot-unsafe marker,
    # a boot partition that may be damaged.
    def test_no_note_while_a_job_runs(self):
        page = form_with_flag(True, {"status": "state=running\nmessage=x\n"})
        self.assertNotIn("An update is waiting", page)

    def test_note_after_a_finished_job(self):
        self.assertIn(UPDATE_TEXT, form_with_flag(True, {"status": "state=done\nmessage=x\n"}))

    def test_no_note_with_a_boot_unsafe_marker(self):
        self.assertNotIn("An update is waiting", form_with_flag(True, {"boot-unsafe": "do not restart\n"}))

    def test_blank_boot_unsafe_marker_is_none(self):
        self.assertIn(UPDATE_TEXT, form_with_flag(True, {"boot-unsafe": " \n"}))

    def test_no_note_with_a_boot_damaged_marker(self):
        self.assertNotIn("An update is waiting", form_with_flag(True, {"boot-damaged": ""}))

    def test_no_note_with_a_damaged_record(self):
        rec = '{"damaged": true}'
        self.assertNotIn("An update is waiting", form_with_flag(True, {"boot-installed.json": rec}))

    def test_note_with_a_record_that_is_not_damaged(self):
        for rec in ('{"damaged": false}', '{"damaged": null}', '{"damaged": 0}'):
            self.assertIn(UPDATE_TEXT, form_with_flag(True, {"boot-installed.json": rec}), rec)

    def test_note_when_every_slot_was_checked_since_the_record(self):
        P = portal()
        old = (P.PKG_RUNDIR, P.BOOT_STATE)
        d = tempfile.mkdtemp(prefix="portal-damaged-", dir=os.environ.get("BISCUIT_TEST_TMP"))
        try:
            P.PKG_RUNDIR = P.BOOT_STATE = d
            rec, ver = Path(d, "boot-installed.json"), Path(d, "boot-verified")
            rec.write_text('{"damaged": true}', encoding="utf-8")
            ver.write_text("", encoding="utf-8")
            os.utime(rec, (1000, 1000))
            os.utime(ver, (2000, 2000))
            self.assertFalse(P.restart_refused())
            os.utime(ver, (1000, 1000))  # the same second: not newer
            self.assertTrue(P.restart_refused())
        finally:
            P.PKG_RUNDIR, P.BOOT_STATE = old
            shutil.rmtree(d, True)

    def test_note_has_its_style(self):
        self.assertRegex(portal().PAGE, r"\.note\.update\b[^{]*\{")


class TempFolder(unittest.TestCase):
    def test_every_mkdtemp_follows_biscuit_test_tmp(self):
        """BISCUIT_TEST_TMP (the folder a nearly full system drive's tests
        use) is honoured by every temporary folder this file makes."""
        import ast
        tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
        calls = [n for n in ast.walk(tree)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "mkdtemp"]
        self.assertGreaterEqual(len(calls), 4)
        for n in calls:
            kw = {k.arg: ast.unparse(k.value) for k in n.keywords}
            self.assertEqual(kw.get("dir"), "os.environ.get('BISCUIT_TEST_TMP')", f"line {n.lineno}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
