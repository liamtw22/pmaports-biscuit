#!/usr/bin/env python3
"""Home Assistant's update entity in the LED agent (device-amazon-biscuit
biscuit-va-leds.py), CS14's voice half: the agent registers the entity
(object id software_update) with the others, reads the update state the
settings server writes (/run/biscuit-packages/ha-update.json, written by
biscuit_system.write_ha_update_state) and sends it to the voice assistant
before registrations_done and then every time it changes. Home Assistant's
Install is answered with that state again, the settings page's sentence first
in its notes, and starts nothing; its Check is passed to
biscuit_system.ha_update_command, which leaves the settings server a request.

The state files here are the settings server's own: biscuit_system (imported
from its source file) writes them from a made-up installed database, release
file, check record and notes, all in a temporary directory. watch_update() runs
on an event loop against a fake websocket; run() runs against fake connections
of the peripheral transport, with every other watcher idle. The Contract class
reads lva-src/peripheral_api.py and lva-src/entity.py with ast: the commands
the agent sends are the ones the assistant accepts, and the fields it sends
are the ones the entity takes.

The agent is imported with importlib from its source file, as
test_va_gestures.py does, so its __main__ block does not run. Standard library
only. Run from the repository root:

    python3 -I -B tools/tests/test_va_update.py -v

(Run as a script: with -I, "-m unittest PATH" cannot import the file.)
Temporary files go under BISCUIT_TEST_TMP when it is set. VA_LEDS=PATH runs
the cases against another copy of biscuit-va-leds.py. If the agent cannot be
imported on a host, every case that needs it is skipped with the reason.
"""

import ast
import asyncio
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DEVICE = REPO / "device" / "testing" / "device-amazon-biscuit"
VA_LEDS = Path(os.environ.get("VA_LEDS") or DEVICE / "biscuit-va-leds.py")
_TMP = os.environ.get("BISCUIT_TEST_TMP") or None
_MOD = {}

CORE = "device-amazon-biscuit"
KERNEL = "linux-amazon-biscuit"
REPO_URL = "https://example.invalid/echo"
HINT = "Install this from the Echo's settings page (Settings, Updates)."
NOTES = "### Fixes\n\n- The ring no longer **stays** lit.\n- `Check now` works.\n"


def agent():
    """The module under test, imported once; SkipTest if this host cannot."""
    if "mod" in _MOD:
        return _MOD["mod"]
    if "skip" in _MOD:
        raise unittest.SkipTest(_MOD["skip"])
    real_spec = importlib.util.spec_from_file_location

    def spec_for(name, location=None, *args, **kwargs):
        loc = str(location)
        if loc.startswith("/usr/bin/"):
            location = DEVICE / loc[len("/usr/bin/"):]
        return real_spec(name, location, *args, **kwargs)

    sys.path.insert(0, str(DEVICE))
    try:
        with mock.patch.object(importlib.util, "spec_from_file_location", spec_for):
            spec = real_spec("biscuit_va_leds_update_test", VA_LEDS)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
    except Exception as err:  # noqa: BLE001 - reported as the skip reason
        _MOD["skip"] = "cannot import %s on this host: %r" % (VA_LEDS, err)
        raise unittest.SkipTest(_MOD["skip"])
    finally:
        sys.path.remove(str(DEVICE))
    _MOD["mod"] = mod
    return mod


def system():
    """biscuit_system from its source file, imported once (the settings server's side)."""
    if "system" not in _MOD:
        spec = importlib.util.spec_from_file_location("biscuit_system_va_update", DEVICE / "biscuit_system.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _MOD["system"] = mod
    return _MOD["system"]


def tmpdir(test):
    path = tempfile.mkdtemp(prefix="va-update-", dir=_TMP)
    test.addCleanup(shutil.rmtree, path, True)
    return path


def run_loop(coro):
    return asyncio.run(coro)


def retried(work):
    """work(), tried again for up to a second while Windows refuses it: there a file
    another thread has open (the agent reading it) can be neither replaced nor removed."""
    for _ in range(100):
        try:
            return work()
        except PermissionError:
            time.sleep(0.01)
    return work()


class SettingsServer(unittest.TestCase):
    """biscuit_system with every file it reads in a temporary directory, writing
    the state file there; the agent reads that file."""

    def setUp(self):
        self.mod = agent()
        self.sysm = m = system()
        self.tmp = tmpdir(self)
        self.run_dir = os.path.join(self.tmp, "run")
        os.makedirs(self.run_dir)
        paths = {
            "PKG_RUNDIR": self.run_dir,
            "UPDATES_FILE": os.path.join(self.run_dir, "updates"),
            "HA_UPDATE_FILE": os.path.join(self.run_dir, "ha-update.json"),
            "HA_CHECK_REQUEST": os.path.join(self.run_dir, "ha-check"),
            "APK_DB": os.path.join(self.tmp, "installed"),
            "APPS_FILE": os.path.join(self.tmp, "apps.json"),
            "RELEASE_FILE": os.path.join(self.tmp, "release"),
            "_installed_cache": (None, None),
            "_manifest_cache": (None, None),
            "_ha_written": [None],
        }
        for name, value in paths.items():
            patcher = mock.patch.object(m, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(self.mod, "HA_UPDATE_FILE", m.HA_UPDATE_FILE)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.popen = mock.patch.object(m.subprocess, "Popen").start()
        self.addCleanup(mock.patch.stopall)
        self.write(m.APPS_FILE, json.dumps({"apps": [], "source": {"repo": REPO_URL, "path": "dev"}}))
        self.installed("6-r352")
        self.write(m.RELEASE_FILE, "release=v1.1\nbuild=6-r352\n")

    def write(self, path, text, mode="w"):
        with open(path, mode, **({} if "b" in mode else {"encoding": "utf-8", "newline": "\n"})) as f:
            f.write(text)

    def installed(self, core, kernel="7.0.0-r243"):
        self.write(self.sysm.APK_DB, "P:%s\nV:%s\nI:4096\n\nP:%s\nV:%s\nI:4096\n\n" % (CORE, core, KERNEL, kernel))
        self.sysm._installed_cache = (None, None)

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

    def offered(self, notes=NOTES):
        """v1.2 (6-r360) offered over v1.1 (6-r352), with its notes."""
        self.checked([(CORE, "6-r352", "6-r360")], "v1.2")
        if notes is not None:
            self.notes("v1.2", notes)

    def serve(self):
        """The settings server's tick: the state file as it writes it."""
        retried(self.sysm.write_ha_update_state)
        with open(self.sysm.HA_UPDATE_FILE, encoding="utf-8") as f:
            return json.load(f)


class ReadState(SettingsServer):
    """read_update_state() reads the settings server's file, and nothing else as a state."""

    def test_the_settings_servers_file(self):
        self.offered()
        written = self.serve()
        state = self.mod.read_update_state()
        self.assertEqual(state, {key: written[key] for key in self.mod.UPDATE_TEXT_FIELDS + ("in_progress",)})
        self.assertEqual((state["current_version"], state["latest_version"]), ("v1.1", "v1.2"))
        self.assertEqual(state["summary"], HINT)
        self.assertEqual(state["notes"], NOTES.strip())
        self.assertEqual(state["release_url"], REPO_URL + "/releases/tag/v1.2")
        self.assertIs(state["in_progress"], False)

    def test_up_to_date_and_installing(self):
        self.checked()
        state = (self.serve(), self.mod.read_update_state())[1]
        self.assertEqual((state["current_version"], state["latest_version"], state["summary"]), ("v1.1", "v1.1", ""))
        self.offered()
        self.job("update", "running")
        self.serve()
        self.assertIs(self.mod.read_update_state()["in_progress"], True)

    def test_no_file_or_not_its_file_is_no_state(self):
        path = self.sysm.HA_UPDATE_FILE
        self.assertIsNone(self.mod.read_update_state(), "no file")
        cases = [b"", b"\xff\xfe{}", b"not json", b"[]", b'"text"', b"null", b"{" * 100000,
                 b"{}" + b" " * self.mod.UPDATE_FILE_MAX]
        for content in cases:
            self.write(path, content, "wb")
            self.assertIsNone(self.mod.read_update_state(), "case %d" % cases.index(content))
        os.remove(path)
        os.mkdir(path)
        self.assertIsNone(self.mod.read_update_state(), "a folder")

    def test_fields_of_the_wrong_kind(self):
        self.write(self.sysm.HA_UPDATE_FILE, json.dumps({
            "current_version": 1, "latest_version": "v1.2", "title": None, "notes": ["x"], "summary": {},
            "release_url": True, "in_progress": "yes", "extra": "x"}))
        self.assertEqual(self.mod.read_update_state(), {
            "current_version": "", "latest_version": "v1.2", "title": "", "notes": "", "summary": "",
            "release_url": "", "in_progress": False})


def message_size(message):
    """The bytes the agent sends for a message (json.dumps, as run() and watch_update send it)."""
    return len(json.dumps(message).encode("utf-8"))


class Budget(SettingsServer):
    """update_message() keeps every message under UPDATE_MESSAGE_BUDGET (12000) bytes as sent,
    whatever the file holds; the transport refuses over 16384 and closes the connection.
    release_summary is the summary, the notes and the release page, each a paragraph; notes
    that do not fit stop at the last whole paragraph that does, with the whole lines of the
    next one that still fit, and "More in the release notes: <page>" ends it. Sizes count
    what json.dumps sends: a character outside ASCII costs 6 bytes, outside the BMP 12."""

    URL = REPO_URL + "/releases/tag/v1.2"
    MORE = "\n\nMore in the release notes: " + URL

    def message(self, notes, **fields):
        """The message for a state file holding these notes, written directly (the agent
        does not rely on the settings server's 65536-byte cap)."""
        state = {"current_version": "v1.1", "latest_version": "v1.2", "title": "Echo software",
                 "summary": HINT, "notes": notes, "release_url": self.URL, "in_progress": False}
        state.update(fields)
        self.write(self.sysm.HA_UPDATE_FILE, json.dumps(state, sort_keys=True, ensure_ascii=False) + "\n")
        return self.mod.update_message(self.mod.read_update_state())

    def kept_notes(self, message):
        """The notes part of a cut release_summary, checked to be framed by the lead and MORE."""
        text = message["data"]["release_summary"]
        self.assertLess(message_size(message), 12000)
        self.assertTrue(text.startswith(HINT + "\n\n"), "the lead is not first")
        self.assertTrue(text.endswith(self.MORE), "the release page does not end it")
        return text[len(HINT) + 2:-len(self.MORE)]

    def assert_cut_at_a_line(self, message, notes):
        """The notes kept are the notes' start up to a line break, and the next line would not have fit."""
        kept = self.kept_notes(message)
        self.assertTrue(notes.startswith(kept), "the notes kept are not the notes' start")
        self.assertIn(notes[len(kept)], "\n", "the notes were cut inside a line")
        rest = notes[len(kept):].lstrip("\n")
        next_line = rest.split("\n", 1)[0]
        joint = notes[len(kept):len(notes) - len(rest)]
        longer = dict(message["data"], release_summary=HINT + "\n\n" + kept + joint + next_line + self.MORE)
        self.assertGreaterEqual(message_size({"command": "update_state", "data": longer}), 12000,
                                "a further line would have fitted")
        return kept

    def test_the_budget_is_under_the_transports_cap(self):
        tree = ast.parse((DEVICE / "lva-src" / "peripheral_transport.py").read_text(encoding="utf-8"))
        [cap] = [ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                 and any(ast.unparse(t) == "MAX_MESSAGE" for t in n.targets)]
        self.assertEqual((self.mod.UPDATE_MESSAGE_BUDGET, cap), (12000, 16384))

    def test_short_notes_are_whole_with_the_release_page(self):
        self.offered()
        self.serve()
        message = self.mod.update_message(self.mod.read_update_state())
        self.assertEqual(message["data"]["release_summary"], "\n\n".join([
            HINT, "### Fixes", "- The ring no longer **stays** lit.\n- `Check now` works.", self.URL]))
        self.assertLess(message_size(message), 12000)

    def test_the_largest_notes_the_settings_server_keeps(self):
        notes = "\n\n".join("### Part %d\n\n- %s" % (i, "x" * 200) for i in range(150))[:32000].rstrip()
        self.offered(notes)
        self.assertEqual(self.serve()["notes"], notes, "the settings server did not keep the notes")
        message = self.mod.update_message(self.mod.read_update_state())
        kept = self.assert_cut_at_a_line(message, notes)
        self.assertGreater(len(kept), 9000, "far less than the budget was used")
        print("  RECORD CS14: notes of %d bytes give a message of %d bytes"
              % (len(notes), message_size(message)), flush=True)

    def test_a_40_kb_note_is_cut_at_a_paragraph(self):
        notes = "\n\n".join("Paragraph %d. %s" % (i, "y" * 400) for i in range(100))
        self.assertGreater(len(notes), 40000)
        message = self.message(notes)
        kept = self.assert_cut_at_a_line(message, notes)
        self.assertTrue(notes[len(kept):].startswith("\n\n"), "not cut at a paragraph")
        self.assertEqual(len(kept.split("\n\n")), 27)

    def test_a_long_list_keeps_its_whole_lines(self):
        notes = "### Fixes\n\n" + "\n".join("- fix %d %s" % (i, "z" * 60) for i in range(600))
        message = self.message(notes)
        kept = self.assert_cut_at_a_line(message, notes)
        self.assertTrue(kept.startswith("### Fixes\n\n- fix 0 "))
        self.assertGreater(kept.count("\n- fix"), 100)

    def test_text_outside_ascii_counts_as_sent(self):
        notes = "\n\n".join("%d %s %s" % (i, "\u00e9" * 300, "\U0001f389" * 50) for i in range(60))
        message = self.message(notes)
        self.assert_cut_at_a_line(message, notes)
        self.assertGreater(message_size(message), 9000)

    def test_one_line_longer_than_the_budget(self):
        message = self.message("w" * 40000)
        self.assertEqual(self.kept_notes(message), "", "part of a line was kept")
        lead = "The last update failed: " + "v" * 40000
        message = self.message("", summary=lead)
        text = message["data"]["release_summary"]
        self.assertLess(message_size(message), 12000)
        self.assertTrue(text.startswith("The last update failed: vvv") and text.endswith(self.MORE))

    def test_no_release_page(self):
        message = self.message("\n\n".join("p%d %s" % (i, "q" * 500) for i in range(40)), release_url="")
        text = message["data"]["release_summary"]
        self.assertLess(message_size(message), 12000)
        self.assertTrue(text.endswith("\n\nMore on the Echo's settings page (Settings, Updates)."))
        self.assertEqual(self.message("short")["data"]["release_summary"], HINT + "\n\nshort\n\n" + self.URL)
        self.assertEqual(self.message("short", release_url="")["data"]["release_summary"], HINT + "\n\nshort")

    def test_fields_the_settings_server_keeps_short(self):
        message = self.message("n " * 3000, release_url="https://example.invalid/" + "u" * 20000,
                               title="t" * 20000, latest_version="v" * 20000)
        data = message["data"]
        self.assertLess(message_size(message), 12000)
        self.assertEqual(data["release_url"], "")
        self.assertLessEqual(len(data["title"]), 1000)
        self.assertLessEqual(len(data["latest_version"]), 1000)
        self.assertEqual(data["current_version"], "v1.1")


class FakeWebSocket:
    def __init__(self):
        self.sent = []

    async def send(self, text):
        self.sent.append(json.loads(text))


class Watch(SettingsServer):
    """watch_update() sends the file's state when it differs from what was sent, and only then."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(self.mod, "UPDATE_POLL_S", 0.02)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def watching(self, steps, sent=None):
        ws = FakeWebSocket()
        ring = types.SimpleNamespace(update_install=asyncio.Event())
        task = asyncio.create_task(self.mod.watch_update(ws, ring, sent))
        out = []
        try:
            for step in steps:
                step()
                await asyncio.sleep(0.15)
                out.append(list(ws.sent))
                ws.sent.clear()
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        return out

    def test_only_a_change_is_sent(self):
        self.checked()
        self.serve()
        first = self.mod.read_update_state()

        def remove():
            retried(lambda: os.remove(self.sysm.HA_UPDATE_FILE))

        steps = [lambda: None, lambda: (self.offered(), self.serve()), lambda: None, remove,
                 lambda: (self.sysm._ha_written.__setitem__(0, None), self.serve())]
        out = run_loop(self.watching(steps, sent=first))
        self.assertEqual(out[0], [], "an unchanged state was sent")
        self.assertEqual(len(out[1]), 1, "the change was not sent once")
        self.assertEqual(out[1][0], self.mod.update_message(self.mod.read_update_state()))
        self.assertEqual(out[1][0]["data"]["latest_version"], "v1.2")
        self.assertEqual(out[2], [], "the same state was sent again")
        self.assertEqual(out[3], [], "a file that went away sent something")
        self.assertEqual(out[4], [], "the same state, written again, was sent again")

    def test_a_first_state_is_sent(self):
        out = run_loop(self.watching([lambda: None, lambda: (self.offered(), self.serve())], sent=None))
        self.assertEqual(out[0], [], "no file sent something")
        self.assertEqual([m["command"] for m in out[1]], ["update_state"])


class Install(SettingsServer):
    """Home Assistant's Install starts nothing: the agent's Ring (as run() hands it the
    event) has watch_update() send the state again at once, with the settings page's
    sentence first in its notes, and that stays until the file changes. No file, job,
    process or biscuit_system call comes of it."""

    FAILED = "The last update failed: not enough space"
    INSTALL = {"object_id": "software_update", "command": "install"}

    def setUp(self):
        super().setUp()
        # biscuit_system as the agent would import it: every use is recorded.
        self.system_used = mock.MagicMock()
        modules = mock.patch.dict(sys.modules, {"biscuit_system": self.system_used})
        modules.start()
        self.addCleanup(modules.stop)

    def poll(self, seconds):
        patcher = mock.patch.object(self.mod, "UPDATE_POLL_S", seconds)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def answering(self, steps, sent):
        """watch_update() with a real Ring; each step(ring) runs, then what was sent in the next
        0.3 s is kept."""
        ring = self.mod.Ring()
        ws = FakeWebSocket()
        task = asyncio.create_task(self.mod.watch_update(ws, ring, sent))
        out = []
        try:
            for step in steps:
                step(ring)
                await asyncio.sleep(0.3)
                out.append(list(ws.sent))
                ws.sent.clear()
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.ring = ring
        return out

    def install(self, ring):
        ring.event("update_command", dict(self.INSTALL))

    def files(self):
        out = {}
        for folder, _dirs, names in os.walk(self.tmp):
            for name in names:
                with open(os.path.join(folder, name), "rb") as f:
                    out[os.path.relpath(os.path.join(folder, name), self.tmp)] = f.read()
        return out

    def failed_offer(self):
        """v1.2 offered after a failed update: the settings server's summary has its sentence last."""
        self.offered()
        self.job("update", "failed", "not enough space")
        written = self.serve()
        self.assertEqual(written["summary"], self.FAILED + " " + HINT)
        return self.mod.read_update_state()

    def test_answered_at_once_with_the_settings_page_first(self):
        self.poll(60)        # no poll in the test: what is sent is the answer
        sent = self.failed_offer()
        plain = self.mod.update_message(sent)
        out = run_loop(self.answering([lambda ring: None, self.install, lambda ring: None], sent))
        self.assertEqual(out[0], [], "an unchanged state was sent")
        self.assertEqual(len(out[1]), 1, "the Install was not answered at once, once")
        answer = out[1][0]
        self.assertEqual(answer, self.mod.update_message(sent, install=True))
        self.assertEqual(answer["command"], "update_state")
        self.assertTrue(answer["data"]["release_summary"].startswith(HINT + " " + self.FAILED + "\n\n### Fixes"),
                        answer["data"]["release_summary"][:200])
        self.assertTrue(plain["data"]["release_summary"].startswith(self.FAILED + " " + HINT))
        self.assertEqual({k: v for k, v in answer["data"].items() if k != "release_summary"},
                         {k: v for k, v in plain["data"].items() if k != "release_summary"})
        self.assertFalse(answer["data"]["in_progress"])
        self.assertEqual(out[2], [], "the answer was sent again")

    def test_the_answer_stays_until_the_file_changes(self):
        self.poll(0.02)
        sent = self.failed_offer()

        def installing(ring):
            self.job("update", "running")
            self.serve()

        out = run_loop(self.answering([self.install, lambda ring: None, installing], sent))
        self.assertEqual([m["data"]["release_summary"][:len(HINT)] for m in out[0]], [HINT])
        self.assertEqual(out[1], [], "the polls took the answer back")
        self.assertEqual(len(out[2]), 1, "the file's change was not sent")
        self.assertEqual(out[2][0], self.mod.update_message(self.mod.read_update_state()))
        self.assertTrue(out[2][0]["data"]["in_progress"])

    def test_it_starts_nothing(self):
        self.poll(0.02)
        sent = self.failed_offer()
        before = self.files()
        out = run_loop(self.answering([self.install, self.install, lambda ring: None], sent))
        self.assertEqual([len(sent_now) for sent_now in out], [1, 1, 0])
        self.assertEqual(self.files(), before, "a file changed")
        self.assertFalse(os.path.exists(self.sysm.HA_CHECK_REQUEST))
        self.popen.assert_not_called()
        self.assertEqual(self.system_used.mock_calls, [], "biscuit_system was used")
        self.assertEqual((self.ring.jobs._queue, self.ring.jobs._task), ([], None), "a job was queued")
        self.assertFalse(self.ring.update_install.is_set())

    def test_no_state_yet_is_nothing_to_answer_with(self):
        self.poll(0.02)

        def appears(ring):
            self.checked()
            self.serve()

        out = run_loop(self.answering([self.install, appears], None))
        self.assertEqual(out[0], [], "something was sent with no state")
        self.assertEqual(len(out[1]), 1)
        self.assertEqual(out[1][0], self.mod.update_message(self.mod.read_update_state()),
                         "the first state was not the file's own")

    def test_other_entities_and_commands_are_not_an_install(self):
        self.poll(60)
        sent = self.failed_offer()
        others = [{"object_id": "ring", "command": "install"}, {"object_id": "software_update", "command": "none"},
                  {"object_id": "software_update"}, {"command": "install"}, ["install"], "install"]

        def other(ring):
            for data in others:
                ring.update_command(data)
            ring.event("update_command", None)
            self.assertFalse(ring.update_install.is_set())

        out = run_loop(self.answering([other], sent))
        self.assertEqual(out, [[]])

    def test_the_sentence_leads_whatever_the_notes(self):
        self.checked()
        self.serve()
        up_to_date = self.mod.read_update_state()
        self.assertEqual(up_to_date["summary"], "")
        self.assertEqual(self.mod.update_message(up_to_date, install=True)["data"]["release_summary"].split("\n\n")[0],
                         HINT)
        # 29 KB: notes the settings server keeps (at most 65536 bytes), cut here.
        self.offered("\n\n".join("Paragraph %d. " % i + "y" * 400 for i in range(70)))
        self.serve()
        state = self.mod.read_update_state()
        self.assertGreater(len(state["notes"]), 28000)
        message = self.mod.update_message(state, install=True)
        self.assertLess(message_size(message), self.mod.UPDATE_MESSAGE_BUDGET)
        self.assertTrue(message["data"]["release_summary"].startswith(HINT + "\n\nParagraph 0. "))
        self.assertTrue(message["data"]["release_summary"].endswith("More in the release notes: "
                                                                    + message["data"]["release_url"]))


class Check(SettingsServer):
    """Home Assistant's Check goes to the settings server through biscuit_system's
    ha_update_command (the real module, as the agent imports it), in the agent's job queue, off
    the event loop: the request is left for the settings server, which takes it (its tick then
    starts the check: tools/tests/test_ha_update.py). Not within five minutes of the last check,
    not while a package job runs. The agent itself starts nothing."""

    CHECK = {"object_id": "software_update", "command": "check"}

    def setUp(self):
        super().setUp()
        modules = mock.patch.dict(sys.modules, {"biscuit_system": self.sysm})
        modules.start()
        self.addCleanup(modules.stop)
        self.calls = []
        real = self.sysm.ha_update_command

        def spy(*args, **kwargs):
            self.calls.append((args, kwargs, threading.get_ident()))
            return real(*args, **kwargs)

        patcher = mock.patch.object(self.sysm, "ha_update_command", spy)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def drained(self, ring):
        for _ in range(500):
            if not ring.jobs._queue and (ring.jobs._task is None or ring.jobs._task.done()):
                return
            await asyncio.sleep(0.01)
        self.fail("the job queue did not drain")

    async def pressing(self, *commands):
        """A real Ring given these update_command events as run() hands them over; the event
        loop's thread."""
        ring = self.mod.Ring()
        for data in commands:
            ring.event("update_command", data)
        await self.drained(ring)
        self.ring = ring
        return threading.get_ident()

    def request(self):
        try:
            with open(self.sysm.HA_CHECK_REQUEST, encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            return None

    def test_a_check_is_asked_of_the_settings_server(self):
        self.checked(when=time.time() - 3600)
        with self.assertLogs("biscuit-va-leds", "INFO") as logs:
            loop_thread = run_loop(self.pressing(dict(self.CHECK)))
        self.assertEqual([(args, kwargs) for args, kwargs, _ in self.calls], [(("check",), {})])
        self.assertNotEqual(self.calls[0][2], loop_thread, "biscuit_system ran on the event loop")
        self.assertEqual(self.request(), "check\n")
        self.assertIn("asked of the settings server", "\n".join(logs.output))
        self.popen.assert_not_called()
        self.assertFalse(self.ring.update_install.is_set())
        self.assertTrue(self.sysm.take_ha_check_request(), "the settings server would not take the request")

    def test_not_within_five_minutes_or_while_a_job_runs(self):
        self.checked(when=time.time() - 60)
        with self.assertLogs("biscuit-va-leds", "INFO") as logs:
            run_loop(self.pressing(dict(self.CHECK)))
        self.assertIsNone(self.request())
        self.assertIn("not now", "\n".join(logs.output))
        self.checked(when=time.time() - 3600)
        self.job("check", "running")
        run_loop(self.pressing(dict(self.CHECK)))
        self.assertIsNone(self.request())
        self.assertEqual(len(self.calls), 2)
        self.popen.assert_not_called()

    def test_only_a_check_for_this_entity(self):
        self.checked(when=time.time() - 3600)
        run_loop(self.pressing({"object_id": "ring", "command": "check"},
                               {"object_id": "software_update", "command": "none"},
                               {"object_id": "software_update", "command": "CHECK"},
                               {"object_id": "software_update", "command": "install"}, {"command": "check"}))
        self.assertEqual(self.calls, [])
        self.assertIsNone(self.request())
        self.popen.assert_not_called()

    def test_a_check_that_fails_is_logged_and_the_queue_goes_on(self):
        self.checked(when=time.time() - 3600)

        async def twice():
            ring = self.mod.Ring()
            with mock.patch.dict(sys.modules, {"biscuit_system": None}):     # cannot be imported
                ring.event("update_command", dict(self.CHECK))
                await self.drained(ring)
            ring.event("update_command", dict(self.CHECK))
            await self.drained(ring)

        with self.assertLogs("biscuit-va-leds", "WARNING") as logs:
            run_loop(twice())
        self.assertIn("request_update_check failed", "\n".join(logs.output))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.request(), "check\n")


class Link:
    """One connection of the peripheral transport as run() uses it: what the agent sends is
    recorded; drop() ends it as a dropped link does."""

    def __init__(self):
        self.log = []
        self.closed = False
        self._dropped = asyncio.Event()

    def drop(self):
        self._dropped.set()

    async def send(self, text):
        if self.closed:
            raise ConnectionError("the link is closed")
        self.log.append(json.loads(text))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        await self._dropped.wait()
        raise ConnectionError("the link dropped")


class FakeRing:
    """What run() uses of Ring, doing nothing."""

    def __init__(self):
        self.volume = types.SimpleNamespace(connect=lambda: None)
        self.sync = types.SimpleNamespace(reset=lambda *args, **kwargs: None)
        self.ducker = types.SimpleNamespace(saved=None, restore=lambda: None)
        self._duck_queued = False

    def light_state(self):
        return {}

    def push_brightness(self):
        pass

    def event(self, name, data):
        pass

    def _clear(self):
        pass

    def _duck_async(self, work):
        pass


class Connect(SettingsServer):
    """run() registers the entity with the others and sends its state, when there is one,
    before registrations_done: Home Assistant's first look shows it."""

    def setUp(self):
        super().setUp()
        self.links = []

        async def idle(*args, **kwargs):
            await asyncio.Event().wait()

        for name in ("watch_hardware_mute", "watch_ambient_light", "watch_action_button", "watch_device_volume",
                     "watch_ring_config", "watch_wake_direction", "watch_mic_profile", "watch_settings",
                     "watch_duck_timeout", "watch_update"):
            patcher = mock.patch.object(self.mod, name, idle)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name, value in (("Ring", FakeRing), ("PERIPHERAL_RETRY_S", 0.05), ("settings_stamp", lambda: 0),
                            ("build_registrations", lambda: [self.mod.UPDATE_REGISTRATION]),
                            ("read_hw_muted", lambda: False), ("read_headphones", lambda: None),
                            ("ring_effects", lambda: [])):
            patcher = mock.patch.object(self.mod, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        def connect():
            self.links.append(Link())
            return self.links[-1]

        package = types.ModuleType("linux_voice_assistant")
        transport = types.ModuleType("linux_voice_assistant.peripheral_transport")
        transport.connect = connect
        package.peripheral_transport = transport
        modules = mock.patch.dict(sys.modules, {"linux_voice_assistant": package,
                                                "linux_voice_assistant.peripheral_transport": transport})
        modules.start()
        self.addCleanup(modules.stop)

    async def first_link(self):
        task = asyncio.create_task(self.mod.run())
        try:
            for _ in range(300):
                if self.links and any(m["command"] == "registrations_done" for m in self.links[0].log):
                    break
                await asyncio.sleep(0.01)
            return list(self.links[0].log) if self.links else []
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    def test_registered_and_its_state_sent_first(self):
        self.offered()
        self.serve()
        log = run_loop(self.first_link())
        self.assertEqual([m["command"] for m in log],
                         ["register_update", "light_state", "update_state", "registrations_done"])
        self.assertEqual(log[0]["data"]["object_id"], "software_update")
        self.assertEqual(log[2], self.mod.update_message(self.mod.read_update_state()))

    def test_no_state_yet_is_no_state_sent(self):
        log = run_loop(self.first_link())
        self.assertEqual([m["command"] for m in log], ["register_update", "light_state", "registrations_done"])


class Contract(unittest.TestCase):
    """By reading the code: the agent reads the file the settings server writes, registers
    the entity among its registrations, and sends what lva-src accepts."""

    def lva_commands(self):
        tree = ast.parse((DEVICE / "lva-src" / "peripheral_api.py").read_text(encoding="utf-8"))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "LVACommand")
        return {node.value.value for node in cls.body
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)}

    def entity_fields(self):
        tree = ast.parse((DEVICE / "lva-src" / "entity.py").read_text(encoding="utf-8"))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "PeripheralUpdateEntity")
        [fields] = [ast.literal_eval(node.value) for node in cls.body if isinstance(node, ast.Assign)
                    and any(ast.unparse(t) == "TEXT_FIELDS" for t in node.targets)]
        return fields

    def test_the_file_and_the_id_are_the_settings_servers(self):
        mod, sysm = agent(), system()
        self.assertEqual(mod.HA_UPDATE_FILE, sysm.HA_UPDATE_FILE.replace(os.sep, "/"))
        self.assertEqual(mod.HA_UPDATE_ID, sysm.HA_UPDATE_ID)
        self.assertEqual(mod.HA_UPDATE_ID, "software_update")
        self.assertEqual(mod.INSTALL_HINT, sysm.HA_INSTALL_HINT)
        self.assertEqual(mod.INSTALL_HINT, HINT)

    def test_the_commands_and_fields_are_the_assistants(self):
        mod = agent()
        commands = self.lva_commands()
        self.assertIn(mod.UPDATE_REGISTRATION["command"], commands)
        state = {key: "x" for key in mod.UPDATE_TEXT_FIELDS}
        state["in_progress"] = False
        message = mod.update_message(state)
        self.assertIn(message["command"], commands)
        self.assertEqual(set(message["data"]) - {"object_id"}, set(self.entity_fields()) | {"in_progress"})
        self.assertEqual(message["data"]["object_id"], "software_update")

    def test_the_entity_is_among_the_registrations(self):
        mod = agent()
        updates = [r for r in mod.build_registrations() if r["command"] == "register_update"]
        self.assertEqual(updates, [mod.UPDATE_REGISTRATION])
        self.assertEqual(updates[0]["data"]["object_id"], "software_update")


if __name__ == "__main__":
    unittest.main()
