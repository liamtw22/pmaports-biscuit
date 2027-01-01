#!/usr/bin/env python3
"""Home Assistant's update entity, its state file and the settings page's
update notice (device-amazon-biscuit biscuit_system.py and
biscuit-settings.py; CS14, Python half).

biscuit_system: release names (RELEASE_NAME, short_release,
display_version), the notes the package job fetched (release_notes: the name
bounded, the size cap), ha_update_state and the file it is written to
(/run/biscuit-packages/ha-update.json: its keys, one rename, written only when
it changed), "v1.1 (r352)" and "v1.1 (r353)" when two builds share a release
name, and Home Assistant's commands: Install does nothing at all, Check leaves
a request (not within five minutes of the last check, not while a job runs),
and start_job refuses any job for Home Assistant but a check. The settings
server's ha_update_tick writes the state and starts a requested check through
start_pkg_job.

biscuit_system is imported from its source file with every path pointed at a
temporary directory (an apk database, a release file, the job's run
directory). biscuit-settings.py is imported with importlib from its source
file, so its __main__ block does not run, with the device modules it imports
as stand-ins (as in test_settings_lock.py); its cases use the real
biscuit_system above in place of the stand-in. Temporary files go to
BISCUIT_TEST_TMP when it is set. Standard library only. Run from the
repository root:

    python3 -I -B tools/tests/test_ha_update.py -v

(Run as a script: with -I, "-m unittest PATH" cannot import the file.)
"""

import http.client
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DEV = REPO / "device" / "testing" / "device-amazon-biscuit"
SETTINGS = DEV / "biscuit-settings.py"
SYSTEM = DEV / "biscuit_system.py"
DEVICE_MODULES = ("biscuit_ring_config", "biscuit_services", "biscuit_system",
                  "biscuit_eq")
CORE = "device-amazon-biscuit"
KERNEL = "linux-amazon-biscuit"
REPO_URL = "https://example.org/owner/project"
STATE_KEYS = {"object_id", "title", "current_version", "latest_version", "in_progress",
              "release_url", "summary", "notes", "release_summary"}
HINT = "Install this from the Echo's settings page (Settings, Updates)."
NOTES = "### Fixes\n\n- The ring no longer **stays** lit.\n- `Check now` works.\n"
_MOD = {}


def tmpdir(test):
    path = tempfile.mkdtemp(prefix="ha-update-", dir=os.environ.get("BISCUIT_TEST_TMP"))
    test.addCleanup(shutil.rmtree, path, True)
    return path


def system_module():
    """biscuit_system from its source file, imported once."""
    if "system" not in _MOD:
        spec = importlib.util.spec_from_file_location("biscuit_system_ha", SYSTEM)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _MOD["system"] = mod
    return _MOD["system"]


class _StubLoader(importlib.machinery.SourceFileLoader):
    """Stands in for the device's own modules under /usr/bin."""

    def create_module(self, spec):
        return mock.MagicMock(name=spec.name)

    def exec_module(self, module):
        pass


def settings():
    """The settings page, imported once."""
    if "settings" in _MOD:
        return _MOD["settings"]
    real_spec = importlib.util.spec_from_file_location

    def spec_for(name, location=None, *args, **kwargs):
        if str(location).startswith("/usr/"):
            return importlib.machinery.ModuleSpec(
                name, _StubLoader(name, str(location)), origin=str(location))
        return real_spec(name, location, *args, **kwargs)

    stubs = {name: mock.MagicMock(name=name) for name in DEVICE_MODULES}
    env = {"BISCUIT_SETTINGS_PORT": "8099"}
    with mock.patch.dict(sys.modules, stubs), \
            mock.patch.dict(os.environ, env), \
            mock.patch.object(importlib.util, "spec_from_file_location", spec_for):
        spec = real_spec("biscuit_settings_ha", SETTINGS)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    _MOD["settings"] = mod
    return mod


def db_entry(name, version):
    return "P:%s\nV:%s\nI:4096\n\n" % (name, version)


# -- the page's own script, run under node ------------------------------------

def node():
    return shutil.which("node")


def js_function(source, name):
    """A top-level function of the page's script, by name, as written."""
    m = re.search(r"^(?:async )?function %s\(.*?^\}$" % re.escape(name), source, re.S | re.M)
    if not m:
        raise AssertionError("no function %s in the page" % name)
    return m.group(0)


def js_const(source, name):
    """A top-level const of the page's script: one statement, or an arrow
    function with a block body."""
    m = (re.search(r"^const %s = \([^)]*\) => \{\n.*?^\};$" % re.escape(name), source, re.S | re.M)
         or re.search(r"^const %s = .*?;$" % re.escape(name), source, re.S | re.M))
    if not m:
        raise AssertionError("no const %s in the page" % name)
    return m.group(0)


def run_js(test, code):
    path = Path(tmpdir(test)) / "case.js"
    path.write_text(code, encoding="utf-8")
    run = subprocess.run([node(), str(path)], capture_output=True, text=True, encoding="utf-8")
    test.assertEqual(run.returncode, 0, run.stderr)
    return json.loads(run.stdout)


class Device(unittest.TestCase):
    """biscuit_system with every file it reads in a temporary directory."""

    def setUp(self):
        self.sysm = m = system_module()
        self.tmp = tmpdir(self)
        self.run_dir = os.path.join(self.tmp, "run")
        os.makedirs(self.run_dir)
        paths = {
            "PKG_RUNDIR": self.run_dir,
            "UPDATES_FILE": os.path.join(self.run_dir, "updates"),
            "REBOOT_FLAG": os.path.join(self.run_dir, "reboot-required"),
            "BOOT_STATUS": os.path.join(self.run_dir, "boot-status.json"),
            "HA_UPDATE_FILE": os.path.join(self.run_dir, "ha-update.json"),
            "HA_CHECK_REQUEST": os.path.join(self.run_dir, "ha-check"),
            "APK_DB": os.path.join(self.tmp, "installed"),
            "APPS_FILE": os.path.join(self.tmp, "apps.json"),
            "RELEASE_FILE": os.path.join(self.tmp, "release"),
            "BOOT_RECORD": os.path.join(self.tmp, "boot-installed.json"),
            "BOOT_PREVIOUS": os.path.join(self.tmp, "boot-previous.img"),
            "BOOT_UNSAFE": os.path.join(self.tmp, "boot-unsafe"),
            "BOOT_HELD": os.path.join(self.tmp, "boot-held"),
            "APPS_PENDING": os.path.join(self.tmp, "apps-pending"),
            "APPS_RETRY": os.path.join(self.run_dir, "apps-retry"),
            "AUTO_CHECK_FILE": os.path.join(self.tmp, "update-check"),
            "_installed_cache": (None, None),
            "_manifest_cache": (None, None),
            "_ha_written": [None],
        }
        for name, value in paths.items():
            p = mock.patch.object(m, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.popen = mock.patch.object(m.subprocess, "Popen").start()
        self.addCleanup(mock.patch.stopall)
        self.write(m.APPS_FILE, json.dumps({"apps": [], "source": {"repo": REPO_URL, "path": "dev"}}))
        self.installed("6-r352")
        self.release("v1.1", "6-r352")

    # -- fixtures --------------------------------------------------------
    def write(self, path, text, mode="w"):
        with open(path, mode, **({} if "b" in mode else {"encoding": "utf-8", "newline": "\n"})) as f:
            f.write(text)

    def installed(self, core, kernel="7.0.0-r243"):
        self.write(self.sysm.APK_DB, db_entry(CORE, core) + db_entry(KERNEL, kernel))
        self.sysm._installed_cache = (None, None)

    def release(self, name, build):
        self.write(self.sysm.RELEASE_FILE, "release=%s\nbuild=%s\n" % (name, build))

    def checked(self, upd=(), target_release=None, when=None):
        lines = ["checked=%d" % (time.time() - 3600 if when is None else when), "ok=1", "why="]
        lines += ["upd=%s" % " ".join(u) for u in upd]
        if target_release is not None:
            lines.append("target_release=%s" % target_release)
        lines.append("other=0")
        self.write(self.sysm.UPDATES_FILE, "\n".join(lines) + "\n")

    def notes(self, name, text):
        self.write(os.path.join(self.run_dir, "release-notes-%s.md" % name), text,
                   "wb" if isinstance(text, bytes) else "w")

    def job(self, action, state, message=""):
        self.write(os.path.join(self.run_dir, "status"),
                   "action=%s\npackages=%s\nstate=%s\nmessage=%s\nfinished=%s\n"
                   % (action, CORE, state, message, "0" if state == "running" else "1"))


class Names(Device):
    def test_release_name(self):
        good = ("v1.0", "v1.0.1", "v12.34.56", "v1.5-jr")
        bad = ("", "v1", "1.0", "v1.0.1.2", "v1.0-RC", "v1.0-rc1", "v1.0-", "../v1.0", "v1.0/..",
               "v1.0\n", "v1.0 x", "v1.0;reboot", "v1.0$(id)", "V1.0")
        for name in good:
            self.assertTrue(self.sysm.RELEASE_NAME.fullmatch(name), name)
        for name in bad:
            self.assertIsNone(self.sysm.RELEASE_NAME.fullmatch(name), repr(name))

    def test_short_release(self):
        self.assertEqual(self.sysm.short_release("v1.5-jr"), "v1.5")
        self.assertEqual(self.sysm.short_release("v1.1"), "v1.1")
        self.assertEqual(self.sysm.short_release(""), "")
        self.assertEqual(self.sysm.short_release(None), "")

    def test_display_version(self):
        d = self.sysm.display_version
        self.assertEqual(d("6-r352"), "v1.1")              # the build this Echo runs
        self.assertEqual(d("6-r353"), "r353")              # another, named by nothing
        self.assertEqual(d("6-r353", "v1.2"), "v1.2")      # named by the feed
        self.assertEqual(d("6-r353", "v1.2-jr"), "v1.2")
        self.assertEqual(d(""), "")
        os.remove(self.sysm.RELEASE_FILE)
        self.assertEqual(d("6-r352"), "r352")

    def test_release_file_names(self):
        self.release("v1.5-jr", "6-r352")
        self.assertEqual(self.sysm.release(), {"name": "v1.5-jr", "build": "6-r352"})
        self.release("v1.1;x", "6-r352")
        self.assertEqual(self.sysm.release(), {"name": "", "build": ""})

    def test_links_for_a_named_target(self):
        links = self.sysm.source_links("6-r353", "v1.2")
        self.assertEqual(links["release"], REPO_URL + "/releases/tag/v1.2")
        self.assertEqual(links["tag"], "r353")
        self.assertEqual(self.sysm.source_links("6-r353")["release"], REPO_URL + "/releases")


class Notes(Device):
    def test_read(self):
        self.notes("v1.2", "\n" + NOTES + "\n\n")
        self.assertEqual(self.sysm.release_notes("v1.2"), NOTES.strip())

    def test_missing(self):
        self.assertEqual(self.sysm.release_notes("v1.2"), "")

    def test_name_is_bounded(self):
        """Nothing but a release's name names the file: no path, no other
        file in the run directory."""
        self.write(os.path.join(self.tmp, "secret.md"), "secret")
        self.write(os.path.join(self.run_dir, "status"), "state=ok\n")
        self.notes("v1.2", NOTES)
        for name in ("../secret", "../../secret", "v1.2/../../secret", "v1.2\x00", "", None,
                     "status", "v1.2.md", "/etc/passwd", "v1.2 ", "v1"):
            self.assertEqual(self.sysm.release_notes(name), "", repr(name))

    def test_size_cap(self):
        cap = self.sysm.NOTES_MAX_BYTES
        self.assertEqual(cap, 65536)
        self.notes("v1.2", b"a" * cap)
        self.assertEqual(len(self.sysm.release_notes("v1.2")), cap)
        self.notes("v1.2", b"a" * (cap + 1))
        self.assertEqual(self.sysm.release_notes("v1.2"), "")

    def test_bytes_that_are_not_utf8(self):
        self.notes("v1.2", b"caf\xe9 \xff\n")
        self.assertEqual(self.sysm.release_notes("v1.2"), "caf� �")


class State(Device):
    def state(self):
        st = self.sysm.ha_update_state()
        self.assertEqual(set(st), STATE_KEYS)
        return st

    def test_up_to_date(self):
        self.checked()
        st = self.state()
        self.assertEqual((st["current_version"], st["latest_version"]), ("v1.1", "v1.1"))
        self.assertEqual(st["object_id"], "software_update")
        self.assertEqual(st["title"], "Echo software")
        self.assertFalse(st["in_progress"])
        self.assertEqual(st["release_url"], REPO_URL + "/releases/tag/v1.1")
        self.assertEqual((st["summary"], st["notes"], st["release_summary"]), ("", "", ""))

    def test_never_checked(self):
        st = self.state()
        self.assertEqual((st["current_version"], st["latest_version"]), ("v1.1", "v1.1"))

    def test_update_with_notes(self):
        self.checked([(CORE, "6-r352", "6-r360")], "v1.2")
        self.notes("v1.2", NOTES)
        st = self.state()
        self.assertEqual((st["current_version"], st["latest_version"]), ("v1.1", "v1.2"))
        self.assertEqual(st["release_url"], REPO_URL + "/releases/tag/v1.2")
        self.assertEqual(st["summary"], HINT)
        self.assertEqual(st["notes"], NOTES.strip())
        self.assertEqual(st["release_summary"], HINT + "\n\n" + NOTES.strip())

    def test_update_without_a_name(self):
        self.checked([(CORE, "6-r352", "6-r360")])
        st = self.state()
        self.assertEqual(st["latest_version"], "r360")
        self.assertEqual(st["release_url"], REPO_URL + "/releases")
        self.assertEqual(st["notes"], "")
        self.assertEqual(st["release_summary"], HINT)

    def test_a_bad_name_is_ignored(self):
        for bad in ("v1.2;reboot", "../v1.2", "v1.2 x", "1.2"):
            self.checked([(CORE, "6-r352", "6-r360")], bad)
            self.notes("v1.2", NOTES)
            st = self.state()
            self.assertEqual(st["latest_version"], "r360", bad)
            self.assertEqual(st["notes"], "", bad)

    def test_equal_names_show_the_build(self):
        """A rebuild under the same release name still counts in Home
        Assistant, which compares the two strings."""
        self.checked([(CORE, "6-r352", "6-r353")], "v1.1")
        st = self.state()
        self.assertEqual((st["current_version"], st["latest_version"]), ("v1.1 (r352)", "v1.1 (r353)"))
        self.assertEqual(st["summary"], HINT)
        # The same with a fork's suffix on one side.
        self.checked([(CORE, "6-r352", "6-r353")], "v1.1-jr")
        st = self.state()
        self.assertEqual((st["current_version"], st["latest_version"]), ("v1.1 (r352)", "v1.1 (r353)"))

    def test_kernel_only(self):
        self.checked([(KERNEL, "7.0.0-r243", "7.0.0-r244")])
        st = self.state()
        self.assertEqual((st["current_version"], st["latest_version"]), ("v1.1", "v1.1 kernel r244"))
        self.assertEqual(st["summary"], HINT)

    def test_in_progress_and_failure(self):
        self.checked([(CORE, "6-r352", "6-r360")], "v1.2")
        self.job("update", "running", "Updating")
        self.assertTrue(self.state()["in_progress"])
        self.job("check", "running", "Checking for updates")
        self.assertFalse(self.state()["in_progress"])
        self.job("update", "failed", "The update did not complete: no space.")
        st = self.state()
        self.assertFalse(st["in_progress"])
        self.assertEqual(st["summary"], "The last update failed: The update did not complete: no space. " + HINT)

    def test_written_once_per_change(self):
        m = self.sysm
        self.checked()
        self.assertTrue(m.write_ha_update_state())
        with open(m.HA_UPDATE_FILE, "rb") as f:
            raw = f.read()
        self.assertNotIn(b"\r", raw)
        self.assertTrue(raw.endswith(b"}\n"))
        self.assertEqual(json.loads(raw.decode("utf-8")), m.ha_update_state())
        self.assertFalse(m.write_ha_update_state())        # unchanged: no write
        self.checked([(CORE, "6-r352", "6-r360")], "v1.2")
        self.notes("v1.2", "café\n")
        self.assertTrue(m.write_ha_update_state())
        with open(m.HA_UPDATE_FILE, encoding="utf-8") as f:
            st = json.load(f)
        self.assertEqual((st["latest_version"], st["notes"]), ("v1.2", "café"))
        os.remove(m.HA_UPDATE_FILE)                         # the file went: written again
        self.assertTrue(m.write_ha_update_state())
        self.assertTrue(os.path.exists(m.HA_UPDATE_FILE))
        self.assertEqual(sorted(os.listdir(self.run_dir)),
                         ["ha-update.json", "release-notes-v1.2.md", "updates"])

    def test_written_by_one_rename(self):
        m = self.sysm
        self.checked()
        with mock.patch.object(m.os, "replace", wraps=os.replace) as rep:
            m.write_ha_update_state()
        rep.assert_called_once()
        src, dst = rep.call_args[0]
        self.assertEqual(dst, m.HA_UPDATE_FILE)
        self.assertEqual(os.path.dirname(src), self.run_dir)
        # A temp file beside it, never the file itself: writing in place and
        # then renaming it onto itself would show a reader half a file.
        self.assertNotEqual(src, dst)
        self.assertTrue(src.endswith(".tmp"), src)


class Fields(Device):
    """/api/updates' fields for the Updates page: the offered release, its
    notes and its release page."""

    def updates(self):
        uname = mock.Mock(release="4.9.0-biscuit")
        with mock.patch.object(self.sysm.os, "uname", create=True, return_value=uname):
            return self.sysm.updates()

    def test_named_with_notes(self):
        self.checked([(CORE, "6-r352", "6-r360")], "v1.2")
        self.notes("v1.2", NOTES)
        u = self.updates()
        self.assertEqual((u["target"], u["target_name"], u["target_notes"]), ("6-r360", "v1.2", NOTES.strip()))
        self.assertEqual(u["target_links"]["release"], REPO_URL + "/releases/tag/v1.2")
        self.assertEqual(u["target_links"]["tag"], "r360")

    def test_unnamed(self):
        self.checked([(CORE, "6-r352", "6-r360")])
        self.notes("v1.2", NOTES)
        u = self.updates()
        self.assertEqual((u["target"], u["target_name"], u["target_notes"]), ("6-r360", "", ""))
        self.assertEqual(u["target_links"]["release"], REPO_URL + "/releases")

    def test_a_bad_name(self):
        self.checked([(CORE, "6-r352", "6-r360")], "v1.2/../x")
        self.assertEqual(self.updates()["target_name"], "")

    def test_notes_over_the_cap(self):
        self.checked([(CORE, "6-r352", "6-r360")], "v1.2")
        self.notes("v1.2", b"a" * (self.sysm.NOTES_MAX_BYTES + 1))
        u = self.updates()
        self.assertEqual((u["target_name"], u["target_notes"]), ("v1.2", ""))

    def test_a_subpackage_alone_is_not_named(self):
        """The name is the device package's: a newer subpackage alone is not
        that release."""
        self.write(self.sysm.APK_DB, db_entry(CORE, "6-r352") + db_entry(CORE + "-voice", "6-r352")
                   + db_entry(KERNEL, "7.0.0-r243"))
        self.sysm._installed_cache = (None, None)
        self.checked([(CORE + "-voice", "6-r352", "6-r360")], "v1.2")
        self.notes("v1.2", NOTES)
        u = self.updates()
        self.assertEqual((u["target"], u["target_name"], u["target_notes"]), ("6-r360", "", ""))

    def test_nothing_offered(self):
        self.checked(target_release="v1.2")
        self.notes("v1.2", NOTES)
        u = self.updates()
        self.assertEqual((u["target"], u["target_name"], u["target_notes"], u["target_links"]),
                         ("", "", "", None))

    def test_the_home_page_gets_the_name(self):
        src = SETTINGS.read_text(encoding="utf-8")
        self.assertIn('info["update_name"] = upd["target_name"]', src)


class PageScript(unittest.TestCase):
    """The page's own functions, run under node."""

    def setUp(self):
        if not node():
            self.skipTest("node is not installed")
        self.page = settings().PAGE

    def js(self, code):
        return run_js(self, code)


class PageNotes(PageScript):
    """notesHtml: the notes are text from the web, escaped before anything
    else; the only markup is h3, ul, li, p, b and code, none with attributes."""

    def notes(self, texts):
        code = (js_const(self.page, "esc") + "\n" + js_function(self.page, "notesHtml")
                + "\nconsole.log(JSON.stringify(%s.map(notesHtml)));\n" % json.dumps(texts))
        return self.js(code)

    def tags_ok(self, html):
        for tag in re.findall(r"<(/?[^>]*)>", html):
            self.assertRegex(tag, r"^/?(h3|ul|li|p|b|code)$", html)

    def test_markdown(self):
        out = self.notes([NOTES, "", None, "Plain text\nwraps on.\n\nNext & last."])
        self.assertEqual(out[0], "<h3>Fixes</h3><ul><li>The ring no longer <b>stays</b> lit.</li>"
                                 "<li><code>Check now</code> works.</li></ul>")
        self.assertEqual(out[1:3], ["", ""])
        self.assertEqual(out[3], "<p>Plain text wraps on.</p><p>Next &amp; last.</p>")

    def test_escaped_first(self):
        hostile = ["<script>alert(1)</script>",
                   "<img src=x onerror=alert(1)>",
                   "- [click](javascript:alert(1)) and [x](\"><svg onload=alert(1)>)",
                   "**<b onclick=alert(1)>x</b>**",
                   "# <svg onload=alert(1)>",
                   "`<iframe src=//example.org>`",
                   "<!-- a --> <a href=\"javascript:alert(1)\">a</a>",
                   "</p><p onclick=alert(1)>", "&lt;b&gt; stays &amp;lt;"]
        out = self.notes(hostile)
        for text, html in zip(hostile, out):
            self.tags_ok(html)                      # no other tag, no attribute
            self.assertNotRegex(html, r"<(script|img|svg|iframe|a)\b", text)
        self.assertEqual(out[0], "<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>")
        # A link keeps its words; an address with a ")" in it leaves the rest
        # as text.
        self.assertEqual(out[2], "<ul><li>click) and x&gt;)</li></ul>")
        self.assertEqual(out[6], "<p>&lt;a href=&quot;javascript:alert(1)&quot;&gt;a&lt;/a&gt;</p>")
        self.assertEqual(out[3], "<p><b>&lt;b onclick=alert(1)&gt;x&lt;/b&gt;</b></p>")
        self.assertEqual(out[4], "<h3>&lt;svg onload=alert(1)&gt;</h3>")
        self.assertEqual(out[5], "<p><code>&lt;iframe src=//example.org&gt;</code></p>")
        self.assertEqual(out[8], "<p>&amp;lt;b&amp;gt; stays &amp;amp;lt;</p>")

    def test_changelog_layout(self):
        """As the CHANGELOG writes an entry: a drafting comment, bullets that
        go on over indented lines, a list after a paragraph."""
        text = ("<!-- Draft: the release commit completes this.\n     Second line. -->\n\n"
                "Released 2026-12-01.\n"
                "- **Music.** The volume follows\n  the Echo's buttons.\n"
                "- **Voice.** Newer libraries.\n\n"
                "- After a blank line, the same list.\n"
                "Then text.\n")
        out = self.notes([text])[0]
        self.tags_ok(out)
        self.assertEqual(out, "<p>Released 2026-12-01.</p><ul><li><b>Music.</b> The volume follows the "
                              "Echo&#39;s buttons.</li><li><b>Voice.</b> Newer libraries.</li>"
                              "<li>After a blank line, the same list.</li></ul><p>Then text.</p>")


class PageNames(PageScript):
    """rel(): the build this Echo runs and the offered update by their
    releases, and two builds of one release by their numbers too."""

    def rel(self, release, target, builds):
        code = ("let RELEASE = %s;\nlet TARGET = %s;\n" % (json.dumps(release), json.dumps(target))
                + js_const(self.page, "rel")
                + "\nconsole.log(JSON.stringify(%s.map(rel)));\n" % json.dumps(builds))
        return self.js(code)

    def test_equal_names_show_the_build(self):
        mine = {"name": "v1.1", "build": "6-r352"}
        out = self.rel(mine, {"build": "6-r353", "name": "v1.1"}, ["6-r352", "6-r353", "6-r400", ""])
        self.assertEqual(out, ["v1.1 (r352)", "v1.1 (r353)", "r400", ""])
        out = self.rel(mine, {"build": "6-r353", "name": "v1.1-jr"}, ["6-r352", "6-r353"])
        self.assertEqual(out, ["v1.1 (r352)", "v1.1 (r353)"])

    def test_other_names(self):
        mine = {"name": "v1.1", "build": "6-r352"}
        self.assertEqual(self.rel(mine, {"build": "6-r360", "name": "v1.2"}, ["6-r352", "6-r360"]),
                         ["v1.1", "v1.2"])
        self.assertEqual(self.rel(mine, {"build": "6-r360", "name": "v1.5-jr"}, ["6-r360"]), ["v1.5"])
        self.assertEqual(self.rel(mine, {"build": "6-r360", "name": ""}, ["6-r352", "6-r360"]),
                         ["v1.1", "r360"])
        self.assertEqual(self.rel(mine, {"build": "", "name": ""}, ["6-r352", "6-r353"]), ["v1.1", "r353"])
        self.assertEqual(self.rel({"name": "", "build": ""}, {"build": "6-r360", "name": "v1.2"},
                                  ["6-r352", "6-r360", "7.0.0"]), ["r352", "v1.2", "7.0.0"])

    def test_api_keeps_the_target(self):
        answers = {"/api/updates": {"target": "6-r360", "target_name": "v1.2",
                                    "_release": {"name": "v1.1", "build": "6-r352"}},
                   "/api/about": {"update_available": "6-r361", "update_name": ""},
                   "/api/apps": {"apps": []}}
        code = ("let RELEASE = {name: '', build: ''};\nlet TARGET = {build: '', name: ''};\n"
                "const location = {href: ''};\nconst ANSWERS = %s;\n" % json.dumps(answers)
                + "async function fetch(path, opts) {\n"
                  "  return {status: 200, ok: true, json: async () => JSON.parse(JSON.stringify(ANSWERS[path]))};\n}\n"
                + js_function(self.page, "api")
                + "\n(async () => { const out = [];\n"
                  "  await api('/api/updates'); out.push(TARGET, RELEASE);\n"
                  "  await api('/api/apps'); out.push(TARGET);\n"
                  "  await api('/api/about'); out.push(TARGET);\n"
                  "  await api('/api/updates', {action: 'check'}); out.push(TARGET);\n"
                  "  console.log(JSON.stringify(out)); })();\n")
        out = self.js(code)
        self.assertEqual(out[0], {"build": "6-r360", "name": "v1.2"})
        self.assertEqual(out[1], {"name": "v1.1", "build": "6-r352"})
        self.assertEqual(out[2], {"build": "6-r360", "name": "v1.2"})     # another answer: kept
        self.assertEqual(out[3], {"build": "6-r361", "name": ""})
        self.assertEqual(out[4], {"build": "6-r361", "name": ""})         # a POST's answer: kept


class UpdatesPageNotes(unittest.TestCase):
    """The Updates page shows the notes in an open fold, and links to the
    release page only when there are none."""

    def setUp(self):
        self.page = settings().PAGE
        body = self.page[self.page.index('PAGES["updates"] = async function'):]
        self.updates = body[:body.index("\n};\n")]

    def test_link_only_without_notes(self):
        # The list is "ours" before the restructure and "software" after it.
        self.assertRegex(self.updates, r'if \(!u\.target_notes && u\.target_links && u\.target_links\.release\) '
                                       r'(ours|software)\.push\(linkRow\(\{ icon: "note", '
                                       r'title: "What\'s new in " \+ rel\(u\.target\)')
        self.assertIn("if (u.target && u.target_notes) blocks.push(whatsNew(u));", self.updates)

    def test_fold(self):
        fn = js_function(self.page, "whatsNew")
        self.assertIn('fold("What\'s new in " + rel(u.target)', fn)
        self.assertIn("notesHtml(u.target_notes)", fn)
        self.assertTrue(fn.rstrip("}").rstrip().endswith('"", true) : null;'), fn)

    def test_poll_sees_new_notes(self):
        self.assertIn('d.target_name, (d.target_notes || "").length', self.updates)


NOTICE_KEYS = {"target", "name", "kernel", "restart", "damaged", "unsafe", "boot_new"}


class Notice(Device):
    """update_notice(): what the line under every page's header needs, from
    files only."""

    def notice(self):
        n = self.sysm.update_notice()
        self.assertEqual(set(n), NOTICE_KEYS)
        return n

    def boot(self, **st):
        self.write(self.sysm.BOOT_STATUS, json.dumps(dict({"ok": True, "differs": False}, **st)))

    def test_nothing_waits(self):
        self.checked()
        self.assertEqual(self.notice(), {"target": "", "name": "", "kernel": "", "restart": False,
                                         "damaged": False, "unsafe": False, "boot_new": False})
        self.popen.assert_not_called()

    def test_never_checked(self):
        self.assertEqual(self.notice()["target"], "")

    def test_update_named(self):
        self.checked([(CORE, "6-r352", "6-r360")], "v1.2")
        n = self.notice()
        self.assertEqual((n["target"], n["name"]), ("6-r360", "v1.2"))
        self.checked([(CORE, "6-r352", "6-r360")], "v1.2;x")
        self.assertEqual(self.notice()["name"], "")

    def test_kernel(self):
        self.checked([(KERNEL, "7.0.0-r243", "7.0.0-r244")])
        n = self.notice()
        self.assertEqual((n["target"], n["kernel"]), ("", "7.0.0-r244"))

    def test_restart_damaged_unsafe(self):
        self.write(self.sysm.REBOOT_FLAG, "")
        self.write(os.path.join(self.run_dir, "boot-damaged"), "")
        self.write(self.sysm.BOOT_UNSAFE, "The boot slots are being written.\n")
        n = self.notice()
        self.assertEqual((n["restart"], n["damaged"], n["unsafe"]), (True, True, True))

    def test_boot_new(self):
        self.boot(differs=True)
        self.assertTrue(self.notice()["boot_new"])
        self.boot(differs=True, rolled_back=True)            # a Put back: the owner's choice
        self.assertFalse(self.notice()["boot_new"])
        self.boot(ok=False, differs=True)
        self.assertFalse(self.notice()["boot_new"])


class PageBar(PageScript):
    """The line under the header: its words, most pressing first, and where
    it shows."""

    def bar(self, cases, release=None, target=None):
        prelude = ("let RELEASE = %s;\nlet TARGET = %s;\nlet NOTICE = null;\nlet UPDBAR_HERE = false;\n"
                   "const bar = {textContent: '', hidden: true, cls: [],\n"
                   "  classList: {toggle(c, on) { bar.cls = on ? [c] : []; }}};\n"
                   "const $ = (id) => id === 'updbar' ? bar : null;\n"
                   % (json.dumps(release or {"name": "v1.1", "build": "6-r352"}),
                      json.dumps(target or {"build": "6-r360", "name": "v1.2"})))
        code = (prelude + js_const(self.page, "rel") + "\n" + js_function(self.page, "updateBarText") + "\n"
                + js_function(self.page, "showUpdateBar") + "\n"
                + "console.log(JSON.stringify(%s.map(([n, here]) => {\n"
                  "  NOTICE = n; UPDBAR_HERE = here; showUpdateBar();\n"
                  "  return [bar.textContent, bar.hidden, bar.cls.join(' ')]; })));\n" % json.dumps(cases))
        return self.js(code)

    def test_words_most_pressing_first(self):
        none = {"target": "", "name": "", "kernel": "", "restart": False, "damaged": False,
                "unsafe": False, "boot_new": False}
        every = dict(none, target="6-r360", name="v1.2", kernel="7.0.0-r244", restart=True,
                     damaged=True, unsafe=True, boot_new=True)
        steps = [every]
        for key in ("unsafe", "damaged", "boot_new", "restart", "target", "kernel"):
            steps.append(dict(steps[-1], **{key: "" if key in ("target", "kernel") else False}))
        out = self.bar([[n, True] for n in steps])
        self.assertEqual(out, [
            ["Do not restart yet", False, "warn"],
            ["A boot partition may be damaged: do not restart", False, "warn"],
            ["Install the new boot image", False, ""],
            ["Restart to finish updating", False, ""],
            ["Update available: v1.2", False, ""],
            ["Kernel update available", False, ""],
            ["", True, ""],
        ])

    def test_where_it_shows(self):
        n = {"target": "6-r360", "name": "v1.2", "kernel": "", "restart": False, "damaged": False,
             "unsafe": False, "boot_new": False}
        out = self.bar([[n, True], [n, False], [None, True], [n, True]])
        self.assertEqual([o[1] for o in out], [False, True, True, False])

    def test_equal_names_on_the_bar(self):
        n = {"target": "6-r353", "name": "v1.1", "kernel": "", "restart": False, "damaged": False,
             "unsafe": False, "boot_new": False}
        out = self.bar([[n, True]], target={"build": "6-r353", "name": "v1.1"})
        self.assertEqual(out[0][0], "Update available: v1.1 (r353)")

    def test_api_keeps_the_notice(self):
        notice = {"target": "6-r360", "name": "v1.2", "kernel": "", "restart": True, "damaged": False,
                  "unsafe": False, "boot_new": False}
        answers = {"/api/apps": {"apps": [], "_update": notice}, "/api/leds": {"on": True}}
        code = ("let RELEASE = {name: 'v1.1', build: '6-r352'};\nlet TARGET = {build: '', name: ''};\n"
                "let NOTICE = null;\nlet shown = 0;\nfunction showUpdateBar() { shown += 1; }\n"
                "const location = {href: ''};\nconst ANSWERS = %s;\n" % json.dumps(answers)
                + "async function fetch(path, opts) {\n"
                  "  return {status: 200, ok: true, json: async () => JSON.parse(JSON.stringify(ANSWERS[path]))};\n}\n"
                + js_function(self.page, "api")
                + "\n(async () => { const out = [];\n"
                  "  await api('/api/apps'); out.push(NOTICE, TARGET, shown);\n"
                  "  await api('/api/leds'); out.push(NOTICE, shown);\n"
                  "  console.log(JSON.stringify(out)); })();\n")
        out = self.js(code)
        self.assertEqual(out[0], notice)
        self.assertEqual(out[1], {"build": "6-r360", "name": "v1.2"})
        self.assertEqual(out[2], 1)
        self.assertEqual(out[3:], [notice, 1])          # an answer without one: kept, not redrawn


class BarMarkup(unittest.TestCase):
    """Where the line is: once, between the header and the page, a link to
    Updates; render() decides where it shows before the page draws."""

    def setUp(self):
        self.page = settings().PAGE

    def test_markup(self):
        tag = '<a id="updbar" href="#/updates" hidden></a>'
        self.assertEqual(self.page.count(tag), 1)
        self.assertEqual(self.page.count('id="updbar"'), 1)
        self.assertIn("</header>\n" + tag + "\n<main id=\"view\">", self.page)
        self.assertIn("#updbar[hidden] { display:none; }", self.page)

    def test_render_sets_where(self):
        fn = js_function(self.page, "render")
        here = fn.index('UPDBAR_HERE = page !== PAGES[""] && page !== PAGES["updates"];')
        self.assertLess(here, fn.index("showUpdateBar();"))
        self.assertLess(fn.index("showUpdateBar();"), fn.index("await page(") if "await page(" in fn
                        else len(fn))


def handler_routes(method):
    """Every path the settings server's do_GET or do_POST names."""
    src = SETTINGS.read_text(encoding="utf-8")
    get = src[src.index("    def do_GET(self):"):src.index("    def do_POST(self):")]
    post = src[src.index("    def do_POST(self):"):]
    post = post[:post.index("\n    def ", 10)]
    return re.findall(r'path == "(/[^"]*)"', get if method == "GET" else post)


class _LenientJson:
    """The settings module's json, with anything it cannot encode (the device
    modules' stand-ins) written as its repr, so every route can answer."""

    def __getattr__(self, name):
        return getattr(json, name)

    @staticmethod
    def dumps(obj, **kw):
        kw.setdefault("default", repr)
        return json.dumps(obj, **kw)


class SignedInOnly(Device):
    """Finding S6: the update notice (_update) is in answers to signed-in
    requests only. Every route the server has is asked without signing in,
    with a bad cookie, and as a browser; the sign-in itself, right and wrong;
    a kept-open connection that was signed in for one request and not the
    next; and a notice that fails."""

    RIGHT = "right password 1"

    def setUp(self):
        super().setUp()
        self.s = s = settings()
        self.checked([(CORE, "6-r352", "6-r360")], "v1.2")
        self.write(self.sysm.REBOOT_FLAG, "")
        s._failures.clear()
        s._account_failures.clear()
        s._account_locked_until[0] = 0.0
        for name, value in (("system", self.sysm), ("_pkg_started_at", [-1e9]),
                            ("verify_password", lambda user, password: password == self.RIGHT),
                            ("shipped_refused", lambda *a, **k: False),
                            ("unseal", lambda body, addr: body),
                            ("json", _LenientJson())):
            p = mock.patch.object(s, name, value)
            p.start()
            self.addCleanup(p.stop)
        s.netcfg.package_job.return_value = None
        s.services.JOB = None
        # The device modules' stand-ins answer with stand-ins; these four
        # routes answer with what they return, which on the device is a dict.
        for mod, name in ((s.netcfg, "system_info"), (s.netcfg, "ssh_state"),
                          (s.ring_config, "state"), (s.services, "snapshot")):
            mock.patch.object(mod, name, return_value={}).start()
        # A path the module took from a stand-in is a stand-in, which open()
        # takes for file descriptor 1 - and closes. Point it at no file.
        mock.patch.object(s, "LED_MAP_FILE", os.path.join(self.tmp, "led-map.json")).start()
        mock.patch.object(self.sysm.os, "uname", create=True,
                          return_value=mock.Mock(release="4.9.0-biscuit")).start()
        self.warn = mock.patch.object(s._LOGGER, "warning").start()
        mock.patch.object(s._LOGGER, "info").start()
        mock.patch.object(s.Handler, "log_message", lambda *a: None).start()

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True

        self.srv = Server(("127.0.0.1", 0), s.Handler)
        # A route that cannot run on this host fails in its thread: kept here,
        # not printed.
        self.server_errors = []
        self.srv.handle_error = lambda request, addr: self.server_errors.append(sys.exc_info()[1])
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.token = s.new_session("owner", "127.0.0.1")
        self.addCleanup(s._sessions.pop, self.token, None)
        self.notice = self.sysm.update_notice()
        self.assertEqual((self.notice["target"], self.notice["restart"]), ("6-r360", True))

    def connect(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=30)
        self.addCleanup(conn.close)
        return conn

    def ask(self, method, path, body=None, cookie=None, headers=None, conn=None):
        conn = conn or self.connect()
        h = dict(headers or {})
        if cookie:
            h["Cookie"] = "%s=%s" % (self.s.SESSION_COOKIE, cookie)
        if body is not None:
            h["Content-Type"] = "application/json"
        conn.request(method, path, body, h)
        r = conn.getresponse()
        return r.status, r.read()

    def assertNoNotice(self, what, data):
        self.assertNotIn(b"_update", data, what)
        self.assertNotIn(b"6-r360", data, what)              # the offered build, from the notice

    def test_every_get_route_signed_out(self):
        paths = handler_routes("GET") + ["/", "/index.html", "/nope", "/api/nope", "/api/updates?x=1"]
        self.assertGreater(len(paths), 30)
        asked = 0
        for path in paths:
            for cookie, accept in ((None, None), ("not-a-session", None), (None, "text/html"),
                                   ("", "application/json")):
                status, data = self.ask("GET", path, cookie=cookie,
                                        headers={"Accept": accept} if accept else None)
                what = "GET %s cookie=%r accept=%r -> %d" % (path, cookie, accept, status)
                self.assertNoNotice(what, data)
                if path.startswith("/api/") or path in ("/", "/index.html"):
                    self.assertIn(status, (401, 303), what)
                asked += 1
        self.assertEqual(asked, 4 * len(paths))

    def test_seal_signed_in_or_not(self):
        """/seal answers anyone, so never with the notice, even with a cookie."""
        for cookie in (None, self.token):
            status, data = self.ask("GET", "/seal", cookie=cookie)
            self.assertEqual(status, 200)
            self.assertIn("_release", json.loads(data))
            self.assertNoNotice("/seal cookie=%r" % cookie, data)

    def test_every_post_route_signed_out(self):
        for path in handler_routes("POST"):
            if path == "/login":
                continue
            for cookie in (None, "not-a-session"):
                status, data = self.ask("POST", path, json.dumps({"action": "check"}), cookie=cookie)
                self.assertEqual(status, 401, path)
                self.assertNoNotice("POST " + path, data)

    def test_the_sign_in_itself(self):
        cases = [("bad body", "{not json", 400),
                 ("wrong password", json.dumps({"username": "owner", "password": "wrong 1"}), 401),
                 ("right password", json.dumps({"username": "owner", "password": self.RIGHT}), 200)]
        for what, body, want in cases:
            status, data = self.ask("POST", "/login", body)
            self.assertEqual(status, want, what)
            self.assertNoNotice(what, data)
            if want == 200:
                self.assertEqual(json.loads(data), {"ok": True})
        with mock.patch.object(self.s, "shipped_refused", lambda *a, **k: True):
            status, data = self.ask("POST", "/login", cases[2][1])
        self.assertEqual(status, 403)
        self.assertNoNotice("shipped refused", data)
        # Refused before its body is read: sent without one, so nothing is
        # left on the connection.
        with mock.patch.object(self.s, "throttled", lambda addr: True):
            status, data = self.ask("POST", "/login", "")
        self.assertEqual(status, 429)
        self.assertNoNotice("throttled", data)

    def test_signed_in_answers_carry_it(self):
        status, data = self.ask("GET", "/api/updates", cookie=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["_update"], self.notice)
        # A refusal to a signed-in request: no notice either.
        status, data = self.ask("GET", "/api/package?name=", cookie=self.token)
        self.assertNotEqual(status, 200)
        self.assertNoNotice("signed-in 404", data)

    def test_every_page_gets_it_signed_in(self):
        """Every route a page reads answers a signed-in request with the
        notice, so the line under the header is there on every page. Routes
        that need the device itself (/proc, statvfs) cannot answer on a test
        host; they are counted, and every answer that does come has it."""
        page = self.s.PAGE
        used = sorted(set(re.findall(r'api\("(/api/[a-z0-9/_-]+)"\)', page)))
        self.assertGreater(len(used), 15)
        self.assertIn("/api/updates", used)
        answered, bad = [], []
        for path in used:
            try:
                status, data = self.ask("GET", path, cookie=self.token)
            except (http.client.HTTPException, OSError):
                continue                                    # this host cannot run that route
            answer = json.loads(data) if status == 200 else None
            if isinstance(answer, dict) and answer.get("_update") == self.notice:
                answered.append(path)
            else:
                bad.append((path, status, data[:160]))
        self.assertEqual(bad, [])
        self.assertIn("/api/updates", answered)
        self.assertGreaterEqual(len(answered), 10, answered)

    def test_every_json_answer_past_the_gate_goes_through_json(self):
        """What the routes above could not show on this host: past the
        sign-in check, an answer is a JSON one only through _json (which adds
        the notice to every 200 dict); the other 200s are a file download and
        the hardware report's text."""
        src = SETTINGS.read_text(encoding="utf-8")
        get = src[src.index("    def do_GET(self):"):src.index("    def do_POST(self):")]
        post = src[src.index("    def do_POST(self):"):]
        post = post[:post.index("\n    def ", 10)]
        for name, body in (("do_GET", get), ("do_POST", post)):
            gated = body[body.index("if not self._authed():"):]
            for send in re.findall(r"self\._send\(200,[^\n]*", gated):
                self.assertIn('"text/plain', send, name)
            self.assertNotRegex(gated, r"wfile\.write\((?!data\))", name)
        self.assertEqual(get[get.index("if not self._authed():"):].count("self.send_response(200)"), 1)
        self.assertIn('"Content-Type", "application/octet-stream"', get)

    def test_json_adds_it_only_when_signed_in(self):
        h = object.__new__(self.s.Handler)
        sent = []
        h._send = lambda code, body, ctype="application/json": sent.append((code, json.loads(body)))
        for signed_in in (True, False):
            h._signed_in = signed_in
            for code, obj in ((200, {"a": 1}), (200, {"_release": {}}), (200, []), (401, {"error": "x"}),
                              (404, {"error": "x"}), (409, {"error": "x"}), (500, {"error": "x"})):
                sent.clear()
                h._json(code, obj)
                has = isinstance(sent[0][1], dict) and "_update" in sent[0][1]
                self.assertEqual(has, signed_in and code == 200 and isinstance(obj, dict),
                                 (signed_in, code, obj))
        h._signed_in = True
        sent.clear()
        h._json(200, {"_update": "theirs"})
        self.assertEqual(sent[0][1]["_update"], "theirs")

    def test_one_connection_signed_in_then_not(self):
        """HTTP/1.1 keeps the connection, and the handler, for the next
        request: being signed in is the request's, not the connection's."""
        conn = self.connect()
        status, data = self.ask("GET", "/api/updates", cookie=self.token, conn=conn)
        self.assertEqual((status, "_update" in json.loads(data)), (200, True))
        status, data = self.ask("GET", "/seal", conn=conn)
        self.assertEqual(status, 200)
        self.assertNoNotice("/seal after a signed-in request", data)
        status, data = self.ask("GET", "/api/updates", conn=conn)
        self.assertEqual(status, 401)
        self.assertNoNotice("/api/updates signed out after a signed-in request", data)
        status, data = self.ask("POST", "/login", "{not json", conn=conn)
        self.assertEqual(status, 400)
        self.assertNoNotice("/login after a signed-in request", data)
        status, data = self.ask("GET", "/api/updates", cookie=self.token, conn=conn)
        self.assertEqual((status, "_update" in json.loads(data)), (200, True))

    def test_a_failing_notice_leaves_the_answer(self):
        with mock.patch.object(self.sysm, "update_notice", side_effect=OSError("disk\ngone")):
            status, data = self.ask("GET", "/api/updates", cookie=self.token)
        self.assertEqual(status, 200)
        answer = json.loads(data)
        self.assertNotIn("_update", answer)
        self.assertEqual(answer["target"], "6-r360")
        msgs = [c[0][0] % c[0][1:] for c in self.warn.call_args_list if "notice" in c[0][0]]
        self.assertEqual(msgs, ["update notice left out: OSError: disk gone"])

    def test_a_notice_json_cannot_carry(self):
        """Not a dict, or a dict JSON cannot encode: left out, like a failure,
        and the answer is sent as it would be without it."""
        for bad, why in ((mock.MagicMock(), "TypeError: not a dict but MagicMock"),
                         (["a", "list"], "TypeError: not a dict but list"),
                         ({"when": object()}, "TypeError: Object of type object is not JSON serializable")):
            self.warn.reset_mock()
            with mock.patch.object(self.sysm, "update_notice", return_value=bad), \
                    mock.patch.object(self.s, "json", json):
                status, data = self.ask("GET", "/api/updates", cookie=self.token)
            self.assertEqual(status, 200, why)
            answer = json.loads(data)
            self.assertNotIn("_update", answer, why)
            self.assertEqual(answer["target"], "6-r360", why)
            msgs = [c[0][0] % c[0][1:] for c in self.warn.call_args_list if "notice" in c[0][0]]
            self.assertEqual(msgs, ["update notice left out: " + why])


def js_page(source, name):
    """One page's function, PAGES["name"] = async function () {...};"""
    m = re.search(r'^PAGES\["%s"\] = async function \(\) \{\n.*?^\};$' % re.escape(name), source, re.S | re.M)
    if not m:
        raise AssertionError("no page %s" % name)
    return m.group(0)


# The page's building blocks as plain records, so a page's function can run
# under node and what it drew be compared: rows by title, groups and folds
# with their titles, help and whether they start open.
LAYOUT_STUBS = r"""
const PAGES = {};
let PAGE_TIMERS = [];
let RELEASE = { name: "v1.1", build: "6-r352" };
let TARGET = { build: "", name: "" };
const pollPage = () => {};
const label = (x) => (x && x.label) || undefined;
const row = (o) => ({ row: o.title, value: o.value, sub: o.sub || undefined, badge: o.badge,
                      go: o.go, end: label(o.end), href: o.href });
const linkRow = (o) => Object.assign(row(o), { link: true });
const btn = (text, o) => ({ label: text + ((o || {}).cls ? " [" + o.cls + "]" : "") });
const switchEl = (on) => ({ label: "switch " + (on ? "on" : "off") });
const meter = (title) => ({ row: title });
const duration = (s) => s + " s";
const boxed = (rows) => rows.filter(Boolean);
const flat = (c) => (Array.isArray(c) ? c : [c]).flat().filter(Boolean);
const group = (title, content, help) => ({ group: title, rows: flat(content), help: help || undefined });
const fold = (title, content, help, open) => ({ fold: title, open: !!open, items: flat(content),
                                               help: help || undefined });
const el = (html) => ({ html });
let ANSWERS = {};
const api = async (path) => {   // and, as api() does, the offered update
  const d = ANSWERS[path];
  if (path === "/api/updates" && d) TARGET = { build: d.target || "", name: d.target_name || "" };
  return d;
};
"""


class Layout(PageScript):
    """The Updates and About pages as they are drawn, run under node with the
    page's own helpers (rel, ago, putBackWarn, lastingRow, progressHtml,
    notesHtml, whatsNew) and the building blocks as records."""

    HELPERS = ("progressHtml", "notesHtml", "whatsNew", "putBackWarn", "lastingRow", "lastingText", "ago",
               "andList")

    def draw(self, page, answers):
        src = self.page
        code = (LAYOUT_STUBS + js_const(src, "esc") + "\n" + js_const(src, "rel") + "\n"
                + "\n".join(js_function(src, h) for h in self.HELPERS) + "\n"
                + (js_const(src, "HWREPORT_NOTE") + "\n" if page == "about" else "")
                + js_page(src, page) + "\n"
                + "ANSWERS = %s;\n" % json.dumps(answers)
                + "PAGES[%s]().then((r) => console.log(JSON.stringify(r.body.filter(Boolean))))"
                  ".catch((e) => { console.error(e.stack || e); process.exit(1); });\n" % json.dumps(page))
        return self.js(code)

    def updates(self, **over):
        u = {"version": "6-r352", "installed": {CORE: "6-r352"}, "checked_at": 1000, "check_ok": True,
             "check_why": "", "available": {}, "target": "", "target_name": "", "target_notes": "",
             "target_links": None, "links": {"tag": "r352", "release": REPO_URL + "/releases/tag/v1.1"},
             "system": [], "python": True, "reboot_required": False, "kernel": "7.0.0-r243",
             "kernel_available": "", "running_kernel": "4.9.0-biscuit",
             "boot": {"ok": True, "differs": False, "checked_at": 900, "rolled_back": False,
                      "last_apply": None, "rollback": {"available": False}},
             "boot_damaged": False, "boot_unsafe": None, "boot_held": None, "auto_check": True,
             "now": 1030, "job": None, "app_job": None}
        u.update(over)
        return self.draw("updates", {"/api/updates": u})

    @staticmethod
    def titles(block):
        return [r.get("row") for r in block.get("rows", block.get("items", [])) if "row" in r]

    def main(self, body):
        """The one list: the group with the Version row."""
        hits = [b for b in body if "group" in b and "Version" in self.titles(b)]
        self.assertEqual(len(hits), 1, body)
        return hits[0]

    def boot_fold(self, body):
        hits = [b for b in body if b.get("fold") == "Build, kernel and boot image"]
        self.assertEqual(len(hits), 1, body)
        return hits[0], [r.get("row") for g in hits[0]["items"] for r in g["rows"]]

    def test_up_to_date(self):
        body = self.updates()
        main = self.main(body)
        self.assertEqual(self.titles(main), ["Version", "Up to date", "Check automatically", "Release notes for v1.1"])
        version, up = main["rows"][0], main["rows"][1]
        self.assertEqual((version["value"], version["sub"]),
                         ("v1.1", "Build r352. The device software and its apps, which update together."))
        self.assertEqual((up["end"], up["sub"]), ("Check now [small]", "Checked just now."))
        self.assertIn("Home Assistant lists this Echo", main["help"])
        self.assertIn("Installing is done here", main["help"])
        for promise in ("can install", "restarts the Echo by itself", "install the same update"):
            self.assertNotIn(promise, main["help"])
        fold, rows = self.boot_fold(body)
        self.assertFalse(fold["open"])
        self.assertEqual(rows, ["Build", "Kernel", "Boot image is current"])
        build, kernel = fold["items"][0]["rows"][:2]
        self.assertEqual((build["value"], build["sub"]),
                         ("r352", '<span class="mono">device-amazon-biscuit-6-r352</span>'))
        self.assertEqual((kernel["value"], kernel["sub"]),
                         ("4.9.0-biscuit", '<span class="mono">linux-amazon-biscuit-7.0.0-r243</span>'))
        self.assertEqual([b.get("group", b.get("fold")) for b in body], ["", "Build, kernel and boot image"])

    def test_update_with_notes_and_system_updates(self):
        body = self.updates(target="6-r360", target_name="v1.2", target_notes=NOTES,
                            target_links={"release": REPO_URL + "/releases/tag/v1.2"},
                            system=[["musl", "1.2.6-r4", "1.2.6-r6"], ["busybox", "1.38.0-r7", "1.38.0-r8"]],
                            check_why="partial")
        main = self.main(body)
        self.assertEqual(self.titles(main), ["Version", "Update available: v1.2", "Check for updates",
                                             "2 system updates available", "Check automatically"])
        rows = {r["row"]: r for r in main["rows"]}
        self.assertEqual(rows["Update available: v1.2"]["end"], "Update [small suggested]")
        self.assertEqual(rows["Check for updates"]["end"], "Check now [small]")
        self.assertIn("could not be reached", rows["Check for updates"]["sub"])
        self.assertEqual(rows["2 system updates available"]["end"], "Update all [small suggested]")
        self.assertEqual([b.get("group", b.get("fold")) for b in body],
                         ["", "What's new in v1.2", "System updates · 2", "Build, kernel and boot image"])
        notes, system = body[1], body[2]
        self.assertTrue(notes["open"])
        self.assertIn("<b>stays</b>", notes["items"][0]["rows"][0]["html"])
        self.assertFalse(system["open"])
        self.assertIn("Python is held", system["help"])
        self.assertEqual([r["row"] for r in system["items"][0]["rows"]], ["musl", "busybox"])

    def test_update_without_notes_links_the_release(self):
        body = self.updates(target="6-r360", target_name="v1.2",
                            target_links={"release": REPO_URL + "/releases/tag/v1.2"})
        rows = {r["row"]: r for r in self.main(body)["rows"]}
        self.assertTrue(rows["What's new in v1.2"]["link"])
        self.assertNotIn("What's new in v1.2", [b.get("fold") for b in body])

    def test_version_row_shows_the_build(self):
        """The release name does not say which build this is; the row does."""
        rows = {r["row"]: r for r in self.main(self.updates(links={"tag": "r342", "release": REPO_URL + "/releases"}))["rows"]}
        self.assertEqual(rows["Version"]["sub"], "Build r342. The device software and its apps, which update together.")
        # A build that has no tag (an old one) says nothing rather than "Build ".
        rows = {r["row"]: r for r in self.main(self.updates(links={"tag": "", "release": ""}))["rows"]}
        self.assertEqual(rows["Version"]["sub"], "The device software and its apps, which update together.")

    def test_system_updates_row_says_new_packages_come_too(self):
        """The row counts the packages with a newer version; the result of Update all
        also counts the new ones they need, and the row says so."""
        body = self.updates(system=[["musl", "1.2.6-r4", "1.2.6-r6"]])
        rows = {r["row"]: r for r in self.main(body)["rows"]}
        sub = rows["1 system update available"]["sub"]
        self.assertIn("new packages", sub)
        self.assertIn("the result says how many of each", sub)

    def test_ago_words_follow_the_number_shown(self):
        """'Put back 2 hour ago': the word was chosen from the seconds and the number
        rounded, so 90 to 119 minutes read '2 hour'. Both now come from the rounded number."""
        cases = [(0, "just now"), (59, "just now"), (60, "1 minute ago"), (89, "1 minute ago"),
                 (90, "2 minutes ago"), (119, "2 minutes ago"), (120, "2 minutes ago"), (3569, "59 minutes ago"),
                 (3570, "1 hour ago"), (3600, "1 hour ago"), (5399, "1 hour ago"), (5400, "2 hours ago"),
                 (7199, "2 hours ago"), (7200, "2 hours ago"), (84599, "23 hours ago"), (84600, "1 day ago"),
                 (86400, "1 day ago"), (129599, "1 day ago"), (129600, "2 days ago"), (172800, "2 days ago"),
                 (86400 * 30, "30 days ago")]
        code = (js_function(self.page, "ago")
                + "\nconsole.log(JSON.stringify(%s.map(([s]) => ago(1000, 1000 + s))));\n" % json.dumps(cases))
        got = self.js(code)
        self.assertEqual(got, [want for _, want in cases])
        # No pair like "2 hour ago", "1 hours ago" or "60 minutes ago" anywhere in three days.
        code = (js_function(self.page, "ago")
                + "\nconst out = []; for (let s = 0; s < 3 * 86400; s += 7) out.push(ago(1000, 1000 + s));"
                  "\nconsole.log(JSON.stringify(out));\n")
        for text in set(self.js(code)):
            self.assertRegex(text, r"^(just now|1 (minute|hour|day) ago|([2-9]|[1-5][0-9]) minutes ago"
                                   r"|([2-9]|1[0-9]|2[0-3]) hours ago|([2-9]|[1-9][0-9]) days ago)$", text)

    def test_a_build_of_the_same_release(self):
        body = self.updates(target="6-r353", target_name="v1.1")
        titles = self.titles(self.main(body))
        self.assertIn("Update available: v1.1 (r353)", titles)
        self.assertEqual(self.main(body)["rows"][0]["value"], "v1.1 (r352)")

    def test_kernel_only(self):
        titles = self.titles(self.main(self.updates(kernel_available="7.0.0-r244")))
        self.assertEqual(titles[1:3], ["Kernel update available: 7.0.0-r244", "Check for updates"])

    def test_not_checked_and_could_not(self):
        self.assertEqual(self.titles(self.main(self.updates(checked_at=None, check_ok=False)))[1], "Not checked yet")
        main = self.main(self.updates(check_ok=False, check_why="offline"))
        self.assertEqual((main["rows"][1]["row"], main["rows"][1]["end"]), ("Could not check", "Check now [small]"))

    def test_top_rows_and_the_fold_opening(self):
        """The merged rows stay above the list, and the fold opens by itself
        when something in it needs a decision."""
        last = {"when": 1000, "kernel": "7.0.0-r243", "previous_kernel": "7.0.0-r243"}
        cases = [
            ({"boot_unsafe": "The boot slots are being written"}, "Do not restart yet", True),
            ({"boot_damaged": True, "boot": {"ok": True, "differs": False, "checked_at": 900, "damaged": True,
                                             "last_apply": last, "rollback": {"available": True}}},
             "A boot partition may be damaged", True),
            ({"reboot_required": True}, "Restart to finish", False),
            ({"reboot_required": True, "boot": {"ok": True, "differs": True, "kernel_differs": True,
                                                "initramfs_differs": True, "built": "2026-12-01 10:00",
                                                "checked_at": 900, "rolled_back": False, "last_apply": None,
                                                "rollback": {"available": False}}},
             "Install the boot image, then restart", True),
            ({"job": {"state": "running", "action": "update", "message": "Updating the device software",
                      "progress": {"phase": "packages", "done": 3, "total": 12, "text": "Upgrading x"}}},
             "Updating the device software", False),
            ({"job": {"state": "failed", "action": "update", "message": "no space"}},
             "The last attempt failed", False),
            ({"boot_held": "initramfs-extra is not gzip"}, None, True),
            ({"boot": {"ok": False, "error": "bad image", "rollback": {"available": False}}}, None, True),
            ({"boot": {"ok": False, "unsupported": True, "error": "older layout"}}, None, False),
        ]
        for over, top, opened in cases:
            body = self.updates(**over)
            if top:
                self.assertEqual(body[0]["group"], "", over)
                self.assertTrue(self.titles(body[0])[0].startswith(top), (over, body[0]))
            fold, _ = self.boot_fold(body)
            self.assertEqual(fold["open"], opened, over)
            self.assertIn("Version", self.titles(self.main(body)))

    def test_failed_after_apk_changed_packages(self):
        """An update or Update all that failed after apk had changed packages
        (the package job then sets reboot-required): the failure with the
        job's words, then the restart row with its button; while restarting
        is not safe, that row instead, and no Restart."""
        tail = "This Echo's software changed all the same. Restart to finish."
        for action, words in (("update", "The update did not complete: lib/apk/exec/"
                                         "device-amazon-biscuit-6-r360.post-upgrade: exited with error 1."),
                              ("sysupdate", "The system update did not complete: ERROR: lib/apk/exec/"
                                            "busybox-1.38.0-r9.post-upgrade: exited with error 1.")):
            job = {"state": "failed", "action": action, "message": words + " " + tail}
            top = self.updates(job=job, reboot_required=True)[0]
            self.assertEqual(top["group"], "", action)
            self.assertEqual(self.titles(top), ["The last attempt failed", "Restart to finish"], action)
            self.assertIn("Restart to finish.", top["rows"][0]["sub"])
            self.assertEqual(top["rows"][1]["end"], "Restart [small suggested]")
            unsafe = "The start-up files in /boot do not match the boot partitions"
            job = {"state": "failed", "action": action,
                   "message": words + " This Echo's software changed all the same, but restarting is not "
                              "safe yet: " + unsafe + ". Do not restart."}
            top = self.updates(job=job, reboot_required=True, boot_unsafe=unsafe)[0]
            self.assertEqual(self.titles(top), ["The last attempt failed", "Do not restart yet"], action)
            self.assertNotIn("Restart [small suggested]", [r.get("end") for r in top["rows"]])

    def test_put_back_and_after(self):
        """L-6's rows are in the fold: Put back after an install, and after a
        Put back, the previous image and the lasting note."""
        last = {"when": 1000, "kernel": "7.0.0-r243", "previous_kernel": "7.0.0-r242"}
        body = self.updates(boot={"ok": True, "differs": False, "checked_at": 900, "rolled_back": False,
                                  "last_apply": last,
                                  "rollback": {"available": True, "kernel_differs": True,
                                               "modules_missing": False}})
        fold, rows = self.boot_fold(body)
        self.assertEqual(rows[-1], "Put back the previous boot image")
        self.assertFalse(fold["open"])
        put = fold["items"][0]["rows"][-1]
        self.assertEqual(put["end"], "Put back [small]")
        body = self.updates(boot={"ok": True, "differs": True, "kernel_differs": False, "initramfs_differs": True,
                                  "checked_at": 900, "rolled_back": True,
                                  "last_apply": dict(last, rolled_back={"when": 1050}),
                                  "rollback": {"available": True}})
        fold, rows = self.boot_fold(body)
        self.assertTrue(fold["open"])
        self.assertIn("The previous boot image is in use", rows)

    def test_about(self):
        about = {"device_name": "echo", "bluetooth_name": "echo", "settings_url": "http://echo.local:8080",
                 "model": "Echo Dot (2nd gen)", "os": "postmarketOS edge", "version": "6-r352",
                 "device_pkg": CORE + "-6-r352", "kernel": "4.9.0-biscuit", "kernel_pkg": KERNEL + "-7.0.0-r243",
                 "wifi": {"mac": "x"}, "uptime": 60, "memory": None}
        upd = {"links": {"tree": REPO_URL + "/tree/r352/dev", "issues": REPO_URL + "/issues"}}
        body = self.draw("about", {"/api/about": about, "/api/services": {}, "/api/updates": upd})
        device = [b for b in body if b.get("group") == "Device"][0]
        self.assertEqual(self.titles(device), ["Model", "Operating system", "Version", "Wi-Fi address", "Up for"])
        version = device["rows"][2]
        self.assertEqual((version["value"], version["go"]), ("v1.1", "#/updates"))
        support = [b for b in body if b.get("group") == "Source and support"][0]
        self.assertEqual(self.titles(support), ["Source code", "Report a problem", "Hardware report"])

    def test_search_finds_the_new_names(self):
        src = SETTINGS.read_text(encoding="utf-8")
        self.assertIn('["System updates", "updates", "System › Updates", "postmarketos apk upgrade system packages",\n'
                      '   "system update"],', src)
        self.assertIn('["Build, kernel and boot image", "updates", "System › Updates",', src)
        self.assertNotIn('["System packages", "updates"', src)
        self.assertNotIn('["Kernel and boot image", "updates"', src)


class PollFlow(PageScript):
    """The Updates page's poll, with the page's own pollPage: a job that ends
    between the page being drawn and its first poll is drawn at that poll. The
    page's timer and render() are records; the poll runs by hand."""

    HELPERS = Layout.HELPERS
    RUNNING = {"state": "running", "action": "check", "message": "Comparing the installed versions",
               "progress": {"done": 2, "total": 3, "text": "Comparing", "unit": "step"}}
    ENDED = {"state": "ok", "action": "check", "message": "Up to date."}

    def flow(self, after, passes_rendered=True):
        """Draw the page while a check runs, let the job end, run the first
        poll (and a second one): how many times render() was called, and
        whether the page handed pollPage what it was drawn from."""
        src = self.page
        stubs = LAYOUT_STUBS.replace("const pollPage = () => {};\n", "")
        page = js_page(src, "updates")
        if not passes_rendered:
            # The same page, calling pollPage the way it did before the fix.
            self.assertTrue("busy ? 2500 : 10000, u);" in page, "the Updates page passes what it drew")
            page = page.replace("busy ? 2500 : 10000, u);", "busy ? 2500 : 10000);")
        code = (stubs + js_const(src, "esc") + "\n" + js_const(src, "rel") + "\n"
                + "\n".join(js_function(src, h) for h in self.HELPERS) + "\n"
                + js_function(src, "pollPage") + "\n"
                + """
let RENDERS = 0;
const render = () => { RENDERS += 1; };
const location = { hash: "#/updates" };
const document = { activeElement: null };
const $ = () => ({ hidden: true });
const TICKS = [];
const setInterval = (fn) => { TICKS.push(fn); return TICKS.length; };
const clearInterval = () => {};
""" + page + "\n"
                + "ANSWERS = %s;\n" % json.dumps({"/api/updates": self.base(job=self.RUNNING)})
                + """
(async () => {
  await PAGES["updates"]();
  ANSWERS = %s;       // the job ended while the page was being drawn
  const polls = TICKS.length;
  const seen = [];
  await TICKS[0]();
  seen.push(RENDERS);
  await TICKS[0]();
  seen.push(RENDERS);
  console.log(JSON.stringify({ polls, seen }));
})().catch((e) => { console.error(e.stack || e); process.exit(1); });
""" % json.dumps({"/api/updates": self.base(job=after)}))
        return self.js(code)

    def base(self, **over):
        u = {"version": "6-r352", "installed": {CORE: "6-r352"}, "checked_at": 1000, "check_ok": True,
             "check_why": "", "available": {}, "target": "", "target_name": "", "target_notes": "",
             "target_links": None, "links": {"tag": "r352", "release": REPO_URL + "/releases/tag/v1.1"},
             "system": [], "python": True, "reboot_required": False, "kernel": "7.0.0-r243",
             "kernel_available": "", "running_kernel": "4.9.0-biscuit",
             "boot": {"ok": True, "differs": False, "checked_at": 900, "rolled_back": False,
                      "last_apply": None, "rollback": {"available": False}},
             "boot_damaged": False, "boot_unsafe": None, "boot_held": None, "auto_check": True,
             "now": 1030, "job": None, "app_job": None}
        u.update(over)
        return u

    def test_a_job_that_ended_before_the_first_poll_is_drawn(self):
        got = self.flow(self.ENDED)
        self.assertEqual(got["polls"], 1)
        self.assertEqual(got["seen"], [1, 1], "drawn at the first poll, then the page is quiet")

    def test_a_job_still_running_is_not_drawn_again(self):
        got = self.flow(self.RUNNING)
        self.assertEqual(got["seen"], [0, 0])

    def test_without_what_it_was_drawn_from_the_end_is_missed(self):
        """The page as it was before: the first poll only takes a reading."""
        got = self.flow(self.ENDED, passes_rendered=False)
        self.assertEqual(got["seen"], [0, 0])

    def test_the_apps_page_passes_what_it_drew(self):
        src = self.page
        m = re.search(r'^PAGES\["apps"\] = async function \(\) \{\n.*?^\};$', src, re.S | re.M)
        self.assertTrue(m)
        self.assertTrue("busy ? 3000 : 15000, apps);" in m.group(0), "the Apps page passes what it drew")
        self.assertIn("function pollPage(fetcher, signature, everyMs, rendered) {", src)


class Commands(Device):
    def requested(self):
        return os.path.exists(self.sysm.HA_CHECK_REQUEST)

    def test_install_does_nothing(self):
        """With an update waiting, no job running and no check for hours:
        Install starts nothing, asks for nothing and writes nothing."""
        self.checked([(CORE, "6-r352", "6-r360")], "v1.2")
        before = sorted(os.listdir(self.run_dir))
        with mock.patch.object(self.sysm, "start_job") as start:
            for cmd in ("install", "INSTALL", "update", "upgrade", "", None, 1):
                self.assertEqual(self.sysm.ha_update_command(cmd), "", repr(cmd))
        start.assert_not_called()
        self.popen.assert_not_called()
        self.assertEqual(sorted(os.listdir(self.run_dir)), before)

    def test_check_leaves_a_request(self):
        self.checked()
        self.assertEqual(self.sysm.ha_update_command("check"), "check")
        self.assertTrue(self.requested())
        self.popen.assert_not_called()
        # Asked again: still one request.
        self.assertEqual(self.sysm.ha_update_command("check"), "check")
        self.assertEqual([n for n in os.listdir(self.run_dir) if n.startswith("ha-check")], ["ha-check"])
        self.assertTrue(self.sysm.take_ha_check_request())
        self.assertFalse(self.requested())
        self.assertFalse(self.sysm.take_ha_check_request())

    def test_check_keeps_the_gap(self):
        now = time.time()
        self.checked(when=now - 299)
        self.assertEqual(self.sysm.ha_update_command("check", now), "")
        self.assertFalse(self.requested())
        self.checked(when=now - 301)
        self.assertEqual(self.sysm.ha_update_command("check", now), "check")
        self.assertEqual(self.sysm.HA_CHECK_MIN_GAP, 300)

    def test_not_while_a_job_runs(self):
        self.checked()
        self.job("sysupdate", "running")
        self.assertEqual(self.sysm.ha_update_command("check"), "")
        self.assertFalse(self.requested())

    def test_an_old_request_is_dropped(self):
        self.sysm.ha_update_command("check")
        old = time.time() - 200
        os.utime(self.sysm.HA_CHECK_REQUEST, (old, old))
        self.assertFalse(self.sysm.take_ha_check_request())
        self.assertFalse(self.requested())

    def test_start_job_for_home_assistant(self):
        m = self.sysm
        for action in ("update", "sysupdate", "boot", "bootrollback"):
            with self.assertRaises(ValueError):
                m.start_job(action, origin="ha")
        with self.assertRaises(ValueError):
            m.start_job("check", origin="lan")
        self.popen.assert_not_called()
        with mock.patch.dict(os.environ, {"BISCUIT_PKGJOB_ORIGIN": "setup"}):
            m.start_job("check", origin="ha")
            argv = self.popen.call_args[0][0]
            env = self.popen.call_args[1]["env"]
            self.assertEqual(argv, ["setsid", m.PKG_JOB, "check", CORE])
            self.assertEqual(env["BISCUIT_PKGJOB_ORIGIN"], "ha")
            m.start_job("update")
            self.assertNotIn("BISCUIT_PKGJOB_ORIGIN", self.popen.call_args[1]["env"])


class Tick(Device):
    """The settings server's pass: writes the state, starts a requested check
    through start_pkg_job, and nothing else."""

    def setUp(self):
        super().setUp()
        self.s = s = settings()
        for name, value in (("system", self.sysm), ("_pkg_started_at", [-1e9])):
            p = mock.patch.object(s, name, value)
            p.start()
            self.addCleanup(p.stop)
        s.netcfg.package_job.return_value = None
        s.services.JOB = None
        self.log = mock.patch.object(s._LOGGER, "info").start()

    def started(self):
        return [c[0][0] for c in self.popen.call_args_list]

    def test_writes_the_state(self):
        self.checked([(CORE, "6-r352", "6-r360")], "v1.2")
        self.assertFalse(self.s.ha_update_tick())
        with open(self.sysm.HA_UPDATE_FILE, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["latest_version"], "v1.2")
        self.assertEqual(self.started(), [])
        self.assertEqual(self.s.HA_UPDATE_EVERY, 5)

    def test_install_then_tick_starts_nothing(self):
        self.checked([(CORE, "6-r352", "6-r360")], "v1.2")
        self.sysm.ha_update_command("install")
        self.assertFalse(self.s.ha_update_tick())
        self.assertEqual(self.started(), [])

    def test_check_then_tick_starts_one_check(self):
        self.checked()
        self.sysm.ha_update_command("check")
        self.assertTrue(self.s.ha_update_tick())
        self.assertEqual(self.started(), [["setsid", self.sysm.PKG_JOB, "check", CORE]])
        self.assertEqual(self.popen.call_args[1]["env"]["BISCUIT_PKGJOB_ORIGIN"], "ha")
        self.assertFalse(self.s.ha_update_tick())              # the request is used up
        self.assertEqual(len(self.started()), 1)

    def test_check_waits_for_the_start_lock(self):
        """A job the page started a moment ago (not yet in its status file)
        holds a requested check back: one start lock for both."""
        self.checked()
        self.s._pkg_started_at[0] = time.monotonic()
        self.sysm.ha_update_command("check")
        self.assertFalse(self.s.ha_update_tick())
        self.assertEqual(self.started(), [])

    def test_check_within_the_gap_is_not_started(self):
        self.checked()
        self.sysm.ha_update_command("check")
        self.checked(when=time.time() - 10)                     # a check ran meanwhile
        self.assertFalse(self.s.ha_update_tick())
        self.assertEqual(self.started(), [])
        self.assertFalse(os.path.exists(self.sysm.HA_CHECK_REQUEST))

    def test_the_loop_is_started(self):
        src = SETTINGS.read_text(encoding="utf-8")
        main = src[src.index("\ndef main():"):]
        self.assertIn("threading.Thread(target=ha_update_loop, daemon=True).start()", main)


if __name__ == "__main__":
    unittest.main()
