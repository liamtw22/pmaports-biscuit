#!/usr/bin/env python3
"""The Updates page's progress, its Put back texts, and the sign-in form
(device-amazon-biscuit biscuit-settings.py).

Progress: what job_progress() and updates_state() make of the files a running
package job leaves in its run directory - apk's step lines in *.out (padded
and unpadded numbers), the phases of update.out, apk's own percentage in
"progress" (garbage included), "Starting" before the job has written
anything, output older than the job, which is not its progress, and the wait
between two runs of an update (phase=wait), which has none.

Put back: the dialog's text and its Wi-Fi warning for the boot tool's
rollback.modules_missing true, false and null; the row while the tool refuses
Install again (install_again); and the sentence on the two "Restart to
finish" rows.

Sign-in: the form password managers recognise (method, action, input names
and types, a submit button) posts nothing by itself: an inline onsubmit
refuses the plain post until the page's script takes the form over, and with
scripts off a <noscript> rule hides it.

The page is imported with importlib from its source file, so its __main__
block does not run; the device modules it imports are stand-ins (as in
test_settings_lock.py). The cases that run the page's own JavaScript
functions, and the parse of every inline script, need node (Node.js) on PATH
and are skipped without it. Temporary files go to BISCUIT_TEST_TMP when it is
set. Standard library only. Run from the repository root:

    python3 -I -B tools/tests/test_settings_progress.py -v

BISCUIT_TEST_SETTINGS=<path> runs the cases against another copy of the page,
such as an earlier release's, to see which cases that copy fails.

(Run as a script: with -I, "-m unittest PATH" cannot import the file.)
"""

import html.parser
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SETTINGS = Path(os.environ.get("BISCUIT_TEST_SETTINGS")
                or REPO / "device" / "testing" / "device-amazon-biscuit" / "biscuit-settings.py")
DEVICE_MODULES = ("biscuit_ring_config", "biscuit_services", "biscuit_system",
                  "biscuit_eq")
JOB_ACTIONS = ("check", "update", "sysupdate", "boot", "bootrollback")
_MOD = {}


class _StubLoader(importlib.machinery.SourceFileLoader):
    """Stands in for the device's own modules under /usr/bin."""

    def create_module(self, spec):
        return mock.MagicMock(name=spec.name)

    def exec_module(self, module):
        pass


def settings():
    """The module under test, imported once."""
    if "mod" in _MOD:
        return _MOD["mod"]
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
        spec = real_spec("biscuit_settings_progress", SETTINGS)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    _MOD["mod"] = mod
    return mod


def tmpdir(test):
    path = tempfile.mkdtemp(prefix="settings-progress-", dir=os.environ.get("BISCUIT_TEST_TMP"))
    test.addCleanup(shutil.rmtree, path, True)
    return path


# apk-tools 3 lines of an "Update all", padded and unpadded numbers (the same
# lines tools/tests/test-pkgjob.sh feeds the job).
SYSUPDATE = """Downloading 165 packages...
(  1/165) Downloading musl-1.2.6-r6
( 41/165) Downloading boot-deploy-0.25.0-r0
(165/165) Downloading mpv-libs-0.41.0-r9
Proceeding with upgrade...
(  1/170) Upgrading musl (1.2.6-r4 -> 1.2.6-r6)
(  9/170) Upgrading ca-certificates-bundle (20260909-r0 -> 20261020-r0)
"""


class Progress(unittest.TestCase):
    """job_progress(): the newest *.out of the run directory, and "progress"."""

    def setUp(self):
        self.s = settings()
        self.run = tmpdir(self)
        p = mock.patch.object(self.s.netcfg, "PKG_RUNDIR", self.run)
        p.start()
        self.addCleanup(p.stop)

    def out(self, name, text, age=0.0):
        path = os.path.join(self.run, name)
        with open(path, "wb") as f:
            f.write(text if isinstance(text, bytes) else text.encode("utf-8"))
        when = time.time() - age
        os.utime(path, (when, when))
        return path

    def progress(self, data):
        with open(os.path.join(self.run, "progress"), "wb") as f:
            f.write(data)

    def test_padded_step(self):
        self.out("sysupdate.out", "Downloading 165 packages...\n(  1/165) Downloading musl-1.2.6-r6\n")
        p = self.s.job_progress()
        self.assertEqual((p["phase"], p["done"], p["total"]), ("packages", 1, 165))
        self.assertEqual(p["text"], "Downloading musl-1.2.6-r6")

    def test_padded_two_digits(self):
        self.out("sysupdate.out", "( 41/165) Downloading boot-deploy-0.25.0-r0\n")
        p = self.s.job_progress()
        self.assertEqual((p["done"], p["total"]), (41, 165))

    def test_unpadded_step(self):
        self.out("add.out", "(165/165) Downloading mpv-libs-0.41.0-r9\n")
        p = self.s.job_progress()
        self.assertEqual((p["phase"], p["done"], p["total"]), ("packages", 165, 165))
        self.out("add.out", "(3/12) Upgrading name (1 -> 2)\n")
        self.assertEqual(self.s.job_progress()["done"], 3)

    def test_last_step_counts(self):
        """The last step line, here a padded one after unpadded ones."""
        self.out("sysupdate.out", SYSUPDATE)
        p = self.s.job_progress()
        self.assertEqual((p["done"], p["total"]), (9, 170))
        self.assertEqual(p["text"], "Upgrading ca-certificates-bundle")

    def test_every_padded_line_reads(self):
        for line in SYSUPDATE.splitlines():
            if line.startswith("("):
                self.out("sysupdate.out", line + "\n")
                p = self.s.job_progress()
                self.assertEqual(p["phase"], "packages", line)
                self.assertIsNotNone(p["total"], line)

    def test_triggers(self):
        self.out("sysupdate.out", SYSUPDATE + "Executing busybox-1.38.0-r7.trigger\n")
        p = self.s.job_progress()
        self.assertEqual(p["phase"], "triggers")
        self.assertEqual(p["text"], "Finishing: rebuilding the start-up files")

    def test_no_step_yet(self):
        self.out("sysupdate.out", "Downloading 165 packages...\n")
        self.assertEqual(self.s.job_progress()["phase"], "fetch")

    def test_newest_out_is_read(self):
        self.out("update.out", "OK: 512 distinct packages available\n", age=60)
        self.out("sysupdate.out", "( 41/165) Downloading boot-deploy-0.25.0-r0\n")
        self.assertEqual(self.s.job_progress()["done"], 41)

    def _repositories(self, lines):
        repos = os.path.join(self.run, "repositories")
        with open(repos, "w", encoding="utf-8") as f:
            f.write(lines)
        real = open

        def fake_open(path, *args, **kwargs):
            if path == "/etc/apk/repositories":
                path = repos
            return real(path, *args, **kwargs)

        p = mock.patch.object(self.s, "open", fake_open, create=True)
        p.start()
        self.addCleanup(p.stop)

    def test_update_out_phases(self):
        self._repositories("# a comment\nhttp://mirror.example/postmarketos/master\n"
                           "http://mirror.example/alpine/edge/main\n\nhttps://feed.example/biscuit-apk/\n")
        self.out("update.out", "")
        p = self.s.job_progress()
        self.assertEqual((p["phase"], p["text"]), ("check", "Checking for updates"))
        self.out("update.out", "v20260929-0-g1 [http://mirror.example/postmarketos/master]\n")
        p = self.s.job_progress()
        self.assertEqual((p["phase"], p["done"], p["total"], p.get("unit")), ("packages", 1, 3, "source"))
        self.assertEqual(p["text"], "Loaded mirror.example")
        self.out("update.out", "v20260929-0-g1 [http://mirror.example/postmarketos/master]\n"
                               "OK: 512 distinct packages available\n")
        p = self.s.job_progress()
        self.assertEqual((p["phase"], p["text"]), ("check", "Comparing the installed versions"))

    def test_update_out_without_repositories(self):
        self._repositories("")
        self.out("update.out", "v20260929-0-g1 [http://mirror.example/postmarketos/master]\n")
        self.assertEqual(self.s.job_progress()["text"], "Checking for updates")

    def test_percent_from_apk(self):
        self.out("sysupdate.out", "( 41/165) Downloading boot-deploy-0.25.0-r0\n")
        self.progress(b"12/100 download\n45/100 download\n")
        p = self.s.job_progress()
        self.assertEqual(p["percent"], 45)
        self.assertEqual((p["done"], p["total"]), (41, 165))
        self.assertEqual(p["text"], "Downloading boot-deploy-0.25.0-r0")

    def test_percent_before_the_first_step(self):
        self.out("sysupdate.out", "Downloading 165 packages...\n")
        self.progress(b"7/100 download\n")
        p = self.s.job_progress()
        self.assertEqual((p["phase"], p["percent"], p["text"]), ("packages", 7, "Downloading"))
        self.assertIsNone(p["total"])

    def test_percent_capped(self):
        self.out("sysupdate.out", "(  9/170) Upgrading musl (1 -> 2)\n")
        self.progress(b"130/100 install\n")
        self.assertEqual(self.s.job_progress()["percent"], 100)

    def test_garbage_progress_is_ignored(self):
        self.out("sysupdate.out", "( 41/165) Downloading boot-deploy-0.25.0-r0\n")
        for junk in (b"\xff\xfe\x00\x80garbage\n\x81", b"0/0 download\n", b"/100 install\n",
                     b"\x00" * 600, b"12/x download\n"):
            self.progress(junk)
            p = self.s.job_progress()
            self.assertNotIn("percent", p, junk[:20])
            self.assertEqual(p["done"], 41)

    def test_garbage_output_is_not_a_step(self):
        self.out("sysupdate.out", b"\xff\xfe(\x00 1/2) \x80\n\x00\x00\n")
        self.assertEqual(self.s.job_progress()["phase"], "fetch")

    def test_since(self):
        """Output older than the job (5 s grace) is not its progress."""
        self.out("sysupdate.out", SYSUPDATE, age=600)
        now = int(time.time())
        self.assertIsNone(self.s.job_progress(now))
        self.assertIsNotNone(self.s.job_progress(now - 600))
        self.assertIsNotNone(self.s.job_progress(0))

    def test_nothing_written(self):
        self.assertIsNone(self.s.job_progress())


class Updates(unittest.TestCase):
    """updates_state(): which job gets a progress, and "Starting"."""

    def setUp(self):
        self.s = settings()
        self.run = tmpdir(self)
        self.job = None
        sys_ = self.s.system
        patches = [
            mock.patch.object(self.s.netcfg, "PKG_RUNDIR", self.run),
            mock.patch.object(self.s.netcfg, "PKG_STATUS", os.path.join(self.run, "status")),
            mock.patch.object(self.s.netcfg, "package_job",
                              lambda path=None: dict(self.job) if self.job else None),
            mock.patch.object(sys_, "updates", lambda: {}),
            mock.patch.object(sys_, "JOB_ACTIONS", JOB_ACTIONS),
            mock.patch.object(sys_, "app_labels", lambda packages: []),
            mock.patch.object(sys_, "plausible_time", lambda t: t),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def running(self, action, message="Updating system packages", age=0):
        self.job = {"action": action, "packages": [], "state": "running", "message": message,
                    "finished": False, "reason": "", "origin": "", "time": int(time.time() - age),
                    "id": "1-1"}

    def out(self, name, text, age=0.0):
        path = os.path.join(self.run, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        when = time.time() - age
        os.utime(path, (when, when))

    def test_starting_before_any_output(self):
        self.running("sysupdate")
        u = self.s.updates_state()
        self.assertEqual(u["job"]["progress"], self.s._STARTING)
        self.assertEqual(u["job"]["progress"]["text"], "Starting")

    def test_starting_while_only_older_output_is_there(self):
        """The last job's output is not this job's progress."""
        self.out("sysupdate.out", SYSUPDATE, age=600)
        self.running("sysupdate")
        self.assertEqual(self.s.updates_state()["job"]["progress"], self.s._STARTING)

    def test_running_update(self):
        self.running("sysupdate", age=30)
        self.out("sysupdate.out", SYSUPDATE)
        p = self.s.updates_state()["job"]["progress"]
        self.assertEqual((p["done"], p["total"]), (9, 170))

    def test_finished_job_has_no_progress(self):
        self.running("sysupdate")
        self.job["state"] = "ok"
        self.out("sysupdate.out", SYSUPDATE)
        self.assertNotIn("progress", self.s.updates_state()["job"])

    def test_boot_jobs_have_no_progress(self):
        """Installing or putting back the boot image runs no apk: its own
        output is not read as apk's."""
        for action in ("boot", "bootrollback"):
            self.running(action, "Installing the boot image")
            self.out("boot.out", "wrote boot_a: 10799104 bytes\n")
            job = self.s.updates_state()["job"]
            self.assertNotIn("progress", job, action)

    def test_app_job(self):
        self.running("add", "")
        self.out("add.out", "( 2/46) Installing c-ares (1.34.9-r0)\n")
        u = self.s.updates_state()
        self.assertIsNone(u["job"])
        self.assertEqual(u["app_job"]["progress"]["done"], 2)

    # Between two runs of an update whose downloads did not all arrive the
    # job writes phase=wait (biscuit-pkgjob.sh update_system). netcfg's reader
    # keeps only the keys it knows, so the server reads that key from the
    # same status file, matched by the record's id.

    WAIT_MSG = ("2 of 165 downloads did not arrive. Nothing has been installed yet. "
                "Trying again in 1 min (try 2 of 3).")

    def status_file(self, phase=None):
        """Writes the run directory's status as the job does; the job record
        the server would read from it, with its id."""
        lines = ["action=sysupdate", "packages=", "state=running",
                 "message=" + self.WAIT_MSG, "finished=0", "reason=", "origin=",
                 "time=%d" % int(time.time())]
        if phase is not None:
            lines.append("phase=" + phase)
        path = os.path.join(self.run, "status")
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        st = os.stat(path)
        self.running("sysupdate", self.WAIT_MSG)
        self.job["id"] = "%d-%d" % (st.st_ino, st.st_mtime_ns)

    def test_wait_has_no_progress(self):
        """While it waits the message says when it tries again; no bar and no
        "Starting" from the last run's older output."""
        self.out("sysupdate.out", SYSUPDATE, age=120)
        self.status_file("wait")
        self.assertEqual(self.s.job_phase(self.job), "wait")
        job = self.s.updates_state()["job"]
        self.assertIsNone(job["progress"])
        self.assertEqual(job["message"], self.WAIT_MSG)

    def test_no_phase_key(self):
        """A status with no phase= (every job but that wait, and v1.0's job):
        progress as before."""
        self.status_file()
        self.assertEqual(self.s.job_phase(self.job), "")
        self.assertEqual(self.s.updates_state()["job"]["progress"], self.s._STARTING)

    def test_wait_of_another_record_is_not_read(self):
        """A status written since the record was read (another id) is not
        taken as this record's phase."""
        self.status_file("wait")
        self.job["id"] = "1-1"
        self.assertEqual(self.s.job_phase(self.job), "")
        self.assertEqual(self.s.updates_state()["job"]["progress"], self.s._STARTING)

    def test_no_status_file(self):
        self.running("sysupdate")
        self.assertEqual(self.s.job_phase(self.job), "")
        self.assertEqual(self.s.job_phase(None), "")


class RestartRows(unittest.TestCase):
    """The two "Restart to finish" rows say that set-up can restart the
    Echo too (the setup page's own note says the same): it does only while
    v1.0's Wi-Fi driver runs, which keeps its link."""

    SENTENCE = "Setting up Wi-Fi again before restarting can also restart the Echo, into the new version."

    def test_both_rows(self):
        page = settings().PAGE
        for title in ('title: "Restart to finish updating"', 'title: "Restart to finish"'):
            at = page.index(title)
            row_end = page.index("}", at)
            self.assertIn(self.SENTENCE, page[at:row_end], title)
        self.assertEqual(page.count(self.SENTENCE), 2)


def form_markup(page):
    """The sign-in page's form: its attributes, its inputs and buttons, and
    the markup before it."""

    class Parser(html.parser.HTMLParser):
        def __init__(self):
            super().__init__()
            self.form = None
            self.fields = []
            self.buttons = []

        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if tag == "form" and a.get("id") == "f":
                self.form = a
            elif tag == "input" and self.form is not None:
                self.fields.append(a)
            elif tag == "button" and self.form is not None:
                self.buttons.append(a)

    p = Parser()
    p.feed(page)
    return p


class SignInForm(unittest.TestCase):
    def setUp(self):
        self.page = settings().LOGIN_PAGE

    def test_four_attributes(self):
        """method and action on the form, name and type on its inputs, and a
        submit button: what a password manager recognises."""
        p = form_markup(self.page)
        self.assertEqual(p.form.get("method"), "post")
        self.assertEqual(p.form.get("action"), "/login")
        fields = {f.get("id"): f for f in p.fields}
        self.assertEqual((fields["u"].get("name"), fields["u"].get("type")), ("username", "text"))
        self.assertEqual((fields["p"].get("name"), fields["p"].get("type")), ("password", "password"))
        self.assertEqual(fields["u"].get("autocomplete"), "username")
        self.assertEqual(fields["p"].get("autocomplete"), "current-password")
        self.assertEqual([b.get("type") for b in p.buttons], ["submit"])

    def test_inline_onsubmit_refuses_the_plain_post(self):
        p = form_markup(self.page)
        self.assertEqual(p.form.get("onsubmit"), "return false")
        # The script takes the form over by replacing that handler.
        self.assertIn('document.getElementById("f").onsubmit = async (e) => {', self.page)
        self.assertIn("e.preventDefault();", self.page)

    def test_noscript_hides_the_form(self):
        rule = '<noscript><style>#f{display:none}</style><p>This page needs JavaScript.</p></noscript>'
        self.assertEqual(self.page.count(rule), 1)
        self.assertLess(self.page.index(rule), self.page.index('<form id="f"'))
        # Nothing else in the page posts: one form, and no other submit control.
        self.assertEqual(len(re.findall(r"<form\b", self.page)), 1)
        self.assertEqual(len(re.findall(r'type="submit"', self.page)), 1)


def node():
    return shutil.which("node")


def page_scripts(page):
    return re.findall(r"<script>(.*?)</script>", page, re.S)


def js_function(source, name):
    """A top-level function of the page's script, by name, as written."""
    m = re.search(r"^function %s\(.*?^\}$" % re.escape(name), source, re.S | re.M)
    if not m:
        raise AssertionError("no function %s in the page" % name)
    return m.group(0)


def run_js(test, code):
    path = Path(tmpdir(test)) / "case.js"
    path.write_text(code, encoding="utf-8")
    run = subprocess.run([node(), str(path)], capture_output=True, text=True)
    test.assertEqual(run.returncode, 0, run.stderr)
    return json.loads(run.stdout)


ESC = ('const esc = (s) => String(s == null ? "" : s).replace(/[&<>"\']/g,'
       ' (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", \'"\': "&quot;", "\'": "&#39;"})[c]);\n')


class PageScripts(unittest.TestCase):
    def setUp(self):
        if not node():
            self.skipTest("node is not installed")
        self.s = settings()

    def test_scripts_parse(self):
        tmp = Path(tmpdir(self))
        n = 0
        for label, page in (("login", self.s.LOGIN_PAGE), ("page", self.s.PAGE)):
            for i, body in enumerate(page_scripts(page)):
                path = tmp / f"{label}-{i}.js"
                path.write_text(body, encoding="utf-8")
                run = subprocess.run([node(), "--check", str(path)], capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, f"{path.name}: {run.stderr}")
                n += 1
        self.assertGreaterEqual(n, 3)

    def test_progress_html(self):
        fn = js_function(self.s.PAGE, "progressHtml")
        cases = [
            None,
            {"phase": "start", "done": None, "total": None, "text": "Starting"},
            {"phase": "packages", "done": 41, "total": 165, "text": "Downloading x"},
            {"phase": "packages", "done": None, "total": None, "text": "Downloading", "percent": 7},
            {"phase": "packages", "done": 9, "total": 170, "text": "Upgrading <b>", "percent": 45},
        ]
        out = run_js(self, ESC + fn + "\nconsole.log(JSON.stringify(%s.map(progressHtml)));\n"
                     % json.dumps(cases))
        self.assertEqual(out[0], "")
        self.assertIn('<progress max="100" style=', out[1])        # moving, no value
        self.assertIn("Starting", out[1])
        self.assertIn('value="25"', out[2])
        self.assertIn("Step 41 of 165: Downloading x", out[2])
        self.assertIn('value="7"', out[3])
        self.assertIn("Downloading: 7%", out[3])
        self.assertIn("Upgrading &lt;b&gt; (step 9 of 170): 45%", out[4])


USB = ("only USB networking (a network USB mode chosen before the Put back) or a reinstall from TWRP "
       "reaches the Echo.")


class PutBack(unittest.TestCase):
    """L-6's page side: the Put back dialog's text and Wi-Fi warning, driven
    by the boot tool's rollback.modules_missing (true, false, null), and the
    row shown when the tool refuses Install again (install_again)."""

    def setUp(self):
        self.s = settings()

    def warn(self, backs):
        if not node():
            self.skipTest("node is not installed")
        fn = js_function(self.s.PAGE, "putBackWarn")
        return run_js(self, fn + "\nconsole.log(JSON.stringify(%s.map(putBackWarn)));\n"
                      % json.dumps(backs))

    def test_modules_missing(self):
        """True warns that Wi-Fi will not start, whatever kernel_differs says."""
        for kd in (True, False, None):
            out = self.warn([{"available": True, "kernel_differs": kd, "modules_missing": True}])[0]
            self.assertEqual(out, " <b>The previous kernel's modules are not on this Echo</b>: Wi-Fi will "
                                  "not start after the restart, and then " + USB, kd)

    def test_modules_present(self):
        """False: no warning, even where the kernel differs."""
        for kd in (True, False, None):
            out = self.warn([{"available": True, "kernel_differs": kd, "modules_missing": False}])[0]
            self.assertEqual(out, "", kd)

    def test_modules_unknown(self):
        """Null, or no key (a status from before v1.1, or before the first
        check after a restart): the kernel_differs text, with the USB sentence."""
        tail = ", whose modules stay: Wi-Fi may not start, and then " + USB
        for back in ({"available": True, "modules_missing": None},
                     {"available": True}):
            out = self.warn([dict(back, kernel_differs=True), dict(back, kernel_differs=None),
                             dict(back, kernel_differs=False)])
            self.assertEqual(out[0], " <b>Its kernel is older than the installed one</b>" + tail)
            self.assertEqual(out[1], " <b>If its kernel is older than the installed one</b>" + tail)
            self.assertEqual(out[2], "")

    def test_modules_unknown_kernel_differs(self):
        """Null (another build of the same release, or no answer) with
        kernel_differs true still warns, with the USB sentence."""
        out = self.warn([{"available": True, "modules_missing": None, "kernel_differs": True}])[0]
        self.assertIn("<b>Its kernel is older than the installed one</b>", out)
        self.assertTrue(out.endswith(USB))

    def test_dialog_text(self):
        page = self.s.PAGE
        at = page.index('"Put back the previous boot image?"')
        dialog = page[at:page.index('"Put back")', at)]
        # The files are put back only when this Echo kept them (boot-good).
        self.assertIn("This writes the previous image to both boot slots. The previous start-up files "
                      "are put back too, if this Echo kept them. ", dialog.replace('" +\n        "', ""))
        self.assertIn("+ warn", dialog)
        self.assertIn("const warn = putBackWarn(back);", page)

    def test_install_again_refused(self):
        """While the tool refuses Install again, the row says the newer kernel
        comes back with the next update that brings one, and offers no Install."""
        page = self.s.PAGE
        at = page.index("} else if (rolledBack && boot.install_again) {")
        branch = page[at:page.index("} else if (rolledBack) {", at)]
        self.assertIn("The newer kernel comes back with the next update that brings one.", branch)
        self.assertNotIn("Update again to reinstall", branch)
        self.assertNotIn("btn(", branch)
        self.assertNotIn('action: "boot"', branch)

    def test_page_refreshes_on_the_new_keys(self):
        page = self.s.PAGE
        at = page.index('PAGES["updates"]')
        poll = page[at:page.index("busy ? 2500 : 10000", at)]
        self.assertIn("d.boot.install_again", poll)
        self.assertIn("d.boot.rollback.modules_missing", poll)

    # The lasting row after a Put back that put the start-up files back.
    def lasting(self, cases):
        """[[shown, text-or-null], ...] for each (boot, rolledBack) case."""
        if not node():
            self.skipTest("node is not installed")
        fns = js_function(self.s.PAGE, "lastingRow") + "\n" + js_function(self.s.PAGE, "lastingText")
        return run_js(self, fns + "\nconsole.log(JSON.stringify(%s.map(([b, r]) => "
                      "[lastingRow(b, r), lastingRow(b, r) ? lastingText(b) : null])));\n"
                      % json.dumps(cases))

    @staticmethod
    def booted(modules_missing="absent", set_restored=True, again=None, ok=True):
        boot = {"ok": ok, "rolled_back": True,
                "last_apply": {"rolled_back": {"set_restored": set_restored}},
                "rollback": {"available": True, "kernel_differs": False}}
        if modules_missing != "absent":
            boot["rollback"]["modules_missing"] = modules_missing
        if again:
            boot["install_again"] = again
        return boot

    def test_lasting_row_shows_unless_modules_present(self):
        """Rolled back, set_restored true, modules_missing true, null or
        absent: shown, whatever kernel_differs says (false after a whole Put
        back); false hides it."""
        cases = [[self.booted(m), True] for m in (True, None, "absent", False)]
        out = self.lasting(cases)
        self.assertEqual([o[0] for o in out], [True, True, True, False])

    def test_lasting_row_needs_set_restored(self):
        out = self.lasting([[self.booted(True, False), True], [self.booted(True, None), True],
                            [{"ok": True, "rolled_back": True, "rollback": {"modules_missing": True}}, True]])
        self.assertEqual([o[0] for o in out], [False, False, False])

    def test_lasting_row_needs_a_put_back_that_stands(self):
        out = self.lasting([[self.booted(True), False], [None, True]])
        self.assertEqual([o[0] for o in out], [False, False])

    def test_lasting_row_before_the_first_check(self):
        """ok null (status not known yet): the record decides, the stand-in
        rollback has no modules_missing, so the row shows; Install may be
        refused or absent there, so the last sentence is the next-update one
        (with or without install_again). The ok-false case is a lastingText unit
        case only: the page never builds that row while ok is false."""
        nxt = "The newer kernel comes back with the next update that brings one."
        for again in (None, "newer files not saved"):
            boot = self.booted("absent", True, again, ok=None)
            boot["rollback"] = {"available": True}
            row = self.lasting([[boot, True]])[0]
            self.assertTrue(row[0])
            self.assertTrue(row[1].endswith(nxt), row[1])
            self.assertNotIn("Install the boot image again", row[1])
        bad = self.booted("absent", True, None, ok=False)
        bad["rollback"] = {"available": True}
        row = self.lasting([[bad, True]])[0]
        self.assertTrue(row[0])
        self.assertTrue(row[1].endswith(nxt), row[1])

    def test_lasting_text(self):
        """The last sentence names an action that exists: Install while the
        tool kept the newer files; otherwise the next update with a kernel."""
        head = ("The previous start-up files are back. The installed kernel's modules stay, so Wi-Fi may not "
                "start. ")
        out = self.lasting([[self.booted(True), True], [self.booted(True, True, "newer files not saved"), True]])
        self.assertEqual(out[0][1], head + "Install the boot image again when you want the new kernel.")
        self.assertEqual(out[1][1], head + "The newer kernel comes back with the next update that brings one.")

    def test_lasting_row_is_on_the_page(self):
        page = self.s.PAGE
        at = page.index("if (lastingRow(boot, rolledBack)) {")
        row = page[at:page.index("}", at)]
        self.assertIn("The previous start-up files are back", row)
        self.assertIn("lastingText(boot)", row)
        self.assertNotIn("kernel_differs", js_function(page, "lastingRow"))
        self.assertNotIn("modules_restored", page)


if __name__ == "__main__":
    unittest.main(verbosity=2)
