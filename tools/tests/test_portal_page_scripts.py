#!/usr/bin/env python3
"""The setup portal's page scripts (device-amazon-biscuit biscuit-portal.py):
every inline script of the setup page (a new Echo, an owned one, a page after
a refused confirmation) and of the Connected and Received pages parses, every
element a script looks up by id is on its page, and the page's proof hash
(TweetNaCl's nacl.hash in nacl-fast.min.js, as the phone runs it) is the
SHA-512 the portal compares. Not a browser test: the page's behaviour on a
phone is checked by hand.

Needs node (Node.js) on PATH for the parse and hash cases, which are skipped
without it; the id case needs only the standard library. Runs on Linux or
Windows (the portal's Unix-only imports are stubbed where missing). Run from
the repository root:

    python3 -I tools/tests/test_portal_page_scripts.py -v

(Run as a script: with -I, "-m unittest PATH" cannot import the file.)
"""

import hashlib
import importlib.util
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
    rundir = tempfile.mkdtemp(prefix="portal-page-")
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
        tmp = Path(tempfile.mkdtemp(prefix="portal-js-"))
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
        tmp = Path(tempfile.mkdtemp(prefix="portal-nacl-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "probe.js").write_text(probe, encoding="utf-8")
        run = subprocess.run([node, str(tmp / "probe.js")], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), hashlib.sha512(secret).hexdigest())


if __name__ == "__main__":
    unittest.main(verbosity=2)
