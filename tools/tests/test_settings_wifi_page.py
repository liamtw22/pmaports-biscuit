#!/usr/bin/env python3
"""The settings page's scripts for a change of Wi-Fi network (device-amazon-biscuit
biscuit-settings.py, the page's "Wi-Fi" section). Not a browser test: what the
owner sees on a phone is checked by hand on the unit.

- Without node (standard library only): every element the page's scripts look
  up by id is on the page; the Wi-Fi section's requests are only the back end's
  actions; the page sends no wpa_supplicant command and no scan of its own;
  confirm is sent only after the restart question was answered; nothing kept
  in the browser carries a password; the pure helpers touch no page element;
  the words the design asks for are there.
- With node on PATH (skipped without it): every inline script of the page
  parses; the pure helpers (between the "wifi-pure" lines) give the texts
  expected for each step, outcome and trial, names escaped where the text is
  HTML; and the ask-then-send functions (joinNetwork, wifiStart,
  forgetNetwork, wifiAnswered), run with stand-ins for the dialogs, requests,
  toasts and sessionStorage, ask before they send, send confirm only after
  Restart, send nothing on Cancel or while a refusal stands, and keep no
  password.

Runs on Linux or Windows. Run from the repository root:

    python3 -I tools/tests/test_settings_wifi_page.py -v

(Run as a script: with -I, "-m unittest PATH" cannot import the file.)
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SETTINGS = REPO / "device" / "testing" / "device-amazon-biscuit" / "biscuit-settings.py"


def page():
    """The main page's HTML, as the server sends it (PAGE in the source)."""
    src = SETTINGS.read_text(encoding="utf-8")
    m = re.search(r'^PAGE = r"""(.*?)^"""', src, re.S | re.M)
    assert m, "no PAGE in biscuit-settings.py"
    return m.group(1)


def scripts(html):
    return re.findall(r"<script>(.*?)</script>", html, re.S)


def wifi_section(html):
    """From the Wi-Fi heading to the next section's heading."""
    start = html.index(" * Wi-Fi\n")
    end = html.index(" * Bluetooth", start)
    return html[start:end]


def pure_block(html):
    m = re.search(r"/\* wifi-pure: begin \*/\n(.*?)/\* wifi-pure: end \*/", html, re.S)
    assert m, "no wifi-pure block"
    return m.group(1)


def wifi_function(section, name):
    """One function of the Wi-Fi section, by name, as written."""
    m = re.search(r"^(async )?function %s\(" % re.escape(name), section, re.M)
    assert m, "no function %s" % name
    end = section.index("\n}\n", m.start()) + 3
    return section[m.start():end]


def esc_def(html):
    m = re.search(r"^const esc = .*?\}\[c\]\)\);\n", html, re.S | re.M)
    assert m, "no esc() in the page"
    return m.group(0)


class Static(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = page()
        cls.wifi = wifi_section(cls.html)

    def test_ids_the_scripts_use_are_on_the_page(self):
        ids = set(re.findall(r'\bid="([^"]+)"', self.html))
        for body in scripts(self.html):
            for wanted in re.findall(r"""\$\(\s*["']([^"']+)["']\s*\)""", body):
                self.assertIn(wanted, ids, "a script looks up #%s, which the page does not have" % wanted)

    def test_wifi_requests_are_the_back_ends_actions(self):
        actions = set(re.findall(r'action:\s*"([a-z_]+)"', self.wifi))
        self.assertEqual(actions, {"connect", "select", "forget", "dismiss", "reconnect"})
        posts = re.findall(r'api\("(/api/[a-z/]+)"', self.wifi)
        self.assertEqual(set(posts), {"/api/wifi"})
        self.assertIn('fetch("/api/wifi/change"', self.wifi)

    def test_no_wpa_command_and_no_scan_of_its_own(self):
        for word in ("SELECT_NETWORK", "SAVE_CONFIG", "ENABLE_NETWORK", "DISABLE_NETWORK",
                     "REMOVE_NETWORK", "ADD_NETWORK", "SCAN TYPE", '"SCAN"', "REASSOCIATE"):
            self.assertNotIn(word, self.html, word)
        # The list's only scan is the existing GET, which the back end turns
        # into a scan-only request while associated.
        self.assertEqual(re.findall(r"scan=1", self.wifi), ["scan=1"])

    def test_confirm_only_after_the_question(self):
        self.assertEqual(self.wifi.count("confirm: true"), 1)
        self.assertEqual(self.wifi.count("confirm:"), 1)
        fn = self.wifi[self.wifi.index("async function wifiAnswered("):]
        fn = fn[:fn.index("\n}\n")]
        self.assertLess(fn.index('ans.state === "confirm"'), fn.index("confirmDialog("))
        self.assertLess(fn.index("confirmDialog("), fn.index("if (!go)"))
        self.assertLess(fn.index("if (!go)"), fn.index("confirm: true"))

    def test_nothing_kept_in_the_browser_carries_a_password(self):
        for call in re.findall(r"wifiKeep\(\{(.*?)\}\)", self.wifi, re.S):
            self.assertNotIn("psk", call)
            self.assertNotIn("password", call)
        self.assertNotIn("localStorage", self.wifi)

    def test_pure_block_touches_no_page(self):
        pure = pure_block(self.html)
        for word in ("document", "$(", "api(", "fetch(", "location", "sessionStorage", "render("):
            self.assertNotIn(word, pure, word)

    def test_words_the_design_asks_for(self):
        w = self.wifi
        for text in ("needs a restart", "nothing changes if you cancel", "Nothing was changed.",
                     "may lose its connection", "Afterwards the settings are at",
                     "about two minutes, or about five if the Echo has to go back",
                     "Could not join ", " Back on ", "Restart needed",
                     "The network cannot be changed now",
                     "No scan while the Wi-Fi network is being changed"):
            self.assertIn(text, w, text)
        home = self.html[self.html.index('PAGES[""] = async function'):]
        self.assertIn("about.wifi_change", home)

    def test_plain_refusals_match_the_back_end(self):
        # The codes wifi_change_refusal(plain=True) can return, and "state"
        # (the page's own, when the state cannot be read).
        m = re.search(r"const WIFI_PLAIN_REFUSALS = \[(.*?)\];", self.html, re.S)
        self.assertIsNotNone(m)
        self.assertEqual(set(re.findall(r'"([a-z_]+)"', m.group(1))),
                         {"no_wifi", "no_answer", "busy", "trial", "setup", "change_pending",
                          "restart_needed", "state"})

    def test_every_change_button_honours_a_refusal(self):
        # Join, Connect, hidden join and the current network's Forget.
        self.assertGreaterEqual(self.wifi.count("if (ch.refusal) { toast(ch.refusal.message, true); return; }"), 3)
        self.assertIn('btn("Connect", { cls: "small", disabled: refused', self.wifi)
        self.assertIn('btn("Forget", { cls: "small", disabled: refused', self.wifi)


# --- under node ----------------------------------------------------------------------

CASES = r"""
const out = {};
const url = "http://echo-test.local:8080/";
out.sentence = [wifiSentence("a reason"), wifiSentence("Done."), wifiSentence(""), wifiSentence(null)];
out.liveJoin = wifiLiveNote("join", "New<b>", "Home&", url);
out.liveJoinNone = wifiLiveNote("join", "NewNet", "", url);
out.liveSelect = wifiLiveNote("select", "Spare", "HomeNet", url);
out.liveForget = wifiLiveNote("forget", "", "HomeNet", url);
out.restartNote = wifiRestartNote(url);
out.restartNoteNoUrl = wifiRestartNote("");
out.wait = wifiRestartWait({ ssid: "NewNet", action: "join" }, url);
out.waitForget = wifiRestartWait({ ssid: "HomeNet", action: "forget" }, url);
const J = (o) => Object.assign({ state: "running", path: "live", action: "join", ssid: "NewNet",
                                 previous_ssid: "HomeNet" }, o);
out.steps = [
  wifiStepText(J({ step: "start" })), wifiStepText(J({ step: "join" })), wifiStepText(J({ step: "address" })),
  wifiStepText(J({ step: "save" })), wifiStepText(J({ step: "back", reason_text: "the password was not accepted" })),
  wifiStepText(J({ step: "join", action: "forget", ssid: "HomeNet" })),
  wifiStepText(J({ step: "back", action: "forget", ssid: "HomeNet", reason_text: "it did not connect in time" })),
  wifiStepText(J({ step: "back", previous_ssid: "", reason_text: "the network was not found" })),
  wifiStepText(J({ path: "restart", step: "prepare" })), wifiStepText(J({ path: "restart", step: "restart" })),
  wifiStepText(J({ path: "restart", step: "restart", action: "forget", ssid: "HomeNet" })),
  wifiStepText(J({ path: "restart", step: "restart", waiting: true })),
  wifiStepText(J({ path: "restart", step: "restart", action: "forget", ssid: "HomeNet", waiting: true })),
  wifiStepText(J({ state: "done", message: "Now on NewNet." })),
];
out.badges = ["joined", "restarting", "unsaved", "restart_needed", "interrupted", "failed", "refused"]
  .map((o) => wifiOutcomeBadge({ outcome: o }));
const now = 1000000;
out.kept = [
  wifiKeptFor({ action: "join" }, { action: "join", target: "NewNet", at: now - 60 }, now),
  wifiKeptFor({ action: "join" }, { action: "select", target: "NewNet", at: now - 60 }, now),
  wifiKeptFor({ action: "join" }, { action: "join", target: "NewNet", at: now - 4 * 3600 }, now),
  wifiKeptFor({ action: "join" }, { action: "join", target: "", at: now }, now),
  wifiKeptFor({ action: "join" }, null, now),
];
const T = (o) => Object.assign({ action: "join", result: "failed", reason: "no_address",
                                 reason_text: "the network gave no address",
                                 message: "The change did not work (the network gave no address); back on HomeNet." }, o);
const K = (a) => ({ action: a || "join", target: "NewNet" });
out.trial = [
  wifiTrialText(T({}), K(), "HomeNet"),
  wifiTrialText(T({}), K(), ""),
  wifiTrialText(T({}), null, "HomeNet"),
  wifiTrialText(T({ action: "forget", reason_text: "it did not connect in time" }), { action: "forget", target: "HomeNet" }, "HomeNet"),
  wifiTrialText(T({ result: "joined", reason: "", reason_text: "", message: "Now on NewNet." }), K(), "NewNet"),
  wifiTrialText(T({ action: "forget", result: "joined", message: "The network was forgotten; now on Spare." }),
                { action: "forget", target: "HomeNet" }, "Spare"),
  wifiTrialText(T({ action: "forget", result: "joined", message: "The network was forgotten; now on Spare." }), null, "Spare"),
  wifiTrialText(T({ result: "unsaved", message: "Now on NewNet, but ..." }), K(), "NewNet"),
  wifiTrialText(T({ restarting: true }), K(), "HomeNet"),
  wifiTrialText(T({ restarting: true }), K(), ""),
];
const C = (j) => ({ job: j, trial: null, restart_needed: null, refusal: null });
out.sig = [wifiChangeSig(C({ id: "a", state: "running", step: "join" })) ===
           wifiChangeSig(C({ id: "a", state: "running", step: "join", message: "x" })),
           wifiChangeSig(C({ id: "a", state: "running", step: "join" })) ===
           wifiChangeSig(C({ id: "a", state: "running", step: "address" })),
           wifiChangeSig(C({ id: "a", state: "running", step: "join" })) === wifiChangeSig(C(null)),
           wifiChangeSig(C({ id: "a", state: "running", step: "restart" })) ===
           wifiChangeSig(C({ id: "a", state: "running", step: "restart", waiting: true }))];
console.log(JSON.stringify(out));
"""


# The ask-then-send functions of the Wi-Fi section, run with stand-ins for the
# page's dialogs, requests, toasts and sessionStorage. Each scenario keeps
# what was asked, sent, shown and kept.
FLOWS = r"""
let calls, asked, answers, confirms, dialogValues, toasts, reloads;
const store = {};
function reset() {
  calls = []; asked = []; answers = []; confirms = []; dialogValues = []; toasts = []; reloads = 0;
  for (const k of Object.keys(store)) delete store[k];
}
globalThis.sessionStorage = { getItem: (k) => (k in store ? store[k] : null),
                              setItem: (k, v) => { store[k] = String(v); },
                              removeItem: (k) => { delete store[k]; } };
function api(path, body, how) {
  calls.push({ path, body, seal: !!(how && how.seal) });
  const a = answers.shift();
  return a instanceof Error ? Promise.reject(a) : Promise.resolve(a);
}
function confirmDialog(title, text, okLabel, destructive) {
  asked.push({ kind: "confirm", title, text, okLabel, destructive: !!destructive });
  return Promise.resolve(!!confirms.shift());
}
function dialog(opts) {
  asked.push({ kind: "dialog", title: opts.title, text: opts.text, okLabel: opts.okLabel });
  const v = dialogValues.shift();
  if (v == null) return Promise.resolve(null);
  return opts.onsubmit(v).then(() => v, (e) => { asked.push({ kind: "error", text: e.message }); return null; });
}
function toast(msg, bad) { toasts.push([msg, !!bad]); }
function reload() { reloads++; }
function wifiBands() { return "2.4 GHz"; }
const url = "http://echo-test.local:8080/";
const R = { path: { path: "restart" }, refusal: null, settings_url: url };
const L = { path: { path: "live" }, refusal: null, settings_url: url };
const NET = { ssid: "NewNet", security: "WPA2", open: false };
const Q = { ok: false, state: "confirm", path: "restart", code: "confirm", target: "NewNet", current: "HomeNet",
            message: "Changing the Wi-Fi network needs a restart on this Echo." };
const started = (path, msg) => ({ ok: true, state: "started", path, code: "", message: msg, target: "NewNet",
                                  current: "HomeNet", job: "j" });
const refused = (code, message) => Object.assign({}, L, { refusal: { code, message } });
/* FUNCTIONS */
const snap = () => JSON.parse(JSON.stringify({ calls, asked, toasts, reloads, store }));
(async () => {
  const out = {};
  reset(); dialogValues = [{ psk: "new-pass-1" }]; answers = [Q]; confirms = [false];
  await joinNetwork(NET, R, "HomeNet"); out.restartCancel = snap();
  reset(); dialogValues = [{ psk: "new-pass-1" }]; confirms = [true];
  answers = [Q, started("restart", "Restarting to try NewNet.")];
  await joinNetwork(NET, R, "HomeNet"); out.restartConfirm = snap();
  reset(); dialogValues = [{ psk: "new-pass-1" }]; answers = [started("live", "Joining NewNet.")];
  await joinNetwork(NET, L, "HomeNet"); out.liveJoin = snap();
  reset(); dialogValues = [{ psk: "short" }];
  await joinNetwork(NET, L, "HomeNet"); out.shortPassword = snap();
  reset();
  await joinNetwork(NET, refused("package_job", "Wait for the running update to finish."), "HomeNet");
  out.refused = snap();
  reset(); confirms = [true, false]; answers = [Object.assign({}, Q, { target: "Cafe" })];
  await joinNetwork({ ssid: "Cafe", security: "Open", open: true }, R, "HomeNet"); out.openRestart = snap();
  reset(); confirms = [false];
  await wifiStart(L, { action: "select", id: 1 }, "Switch to Spare?", "LIVE NOTE", "Switch");
  out.liveSelectCancel = snap();
  reset(); confirms = [true]; answers = [started("live", "Joining Spare.")];
  await wifiStart(L, { action: "select", id: 1 }, "Switch to Spare?", "LIVE NOTE", "Switch");
  out.liveSelect = snap();
  reset(); answers = [Q]; confirms = [false];
  await wifiStart(R, { action: "select", id: 1 }, "Switch to Spare?", "LIVE NOTE", "Switch");
  out.restartSelectCancel = snap();
  reset(); answers = [Q, new Error("Wait for the running update to finish.")]; confirms = [true];
  await wifiStart(R, { action: "select", id: 1 }, "Switch to Spare?", "LIVE NOTE", "Switch");
  out.refusedOnConfirm = snap();
  reset(); confirms = [true]; answers = [started("live", "Leaving HomeNet for another saved network.")];
  await forgetNetwork({ id: 0, ssid: "HomeNet", current: true }, L, url); out.forgetCurrentLive = snap();
  reset(); confirms = [true];
  answers = [{ ok: true, state: "done", path: "none", code: "", message: "Network forgotten." }];
  await forgetNetwork({ id: 1, ssid: "Spare", current: false },
                      refused("package_job", "Wait for the running update to finish."), url);
  out.plainForget = snap();
  reset(); confirms = [true];
  await forgetNetwork({ id: 1, ssid: "Spare", current: false },
                      refused("restart_needed", "Restart the Echo first: x"), url);
  out.plainForgetRestartNeeded = snap();
  reset();
  await forgetNetwork({ id: 1, ssid: "Spare", current: false },
                      refused("busy", "Another Wi-Fi change is still running. Wait for it to finish."), url);
  out.plainForgetBusy = snap();
  console.log(JSON.stringify(out));
})().catch((e) => { console.error((e && e.stack) || e); process.exit(1); });
"""


class UnderNode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.node = shutil.which("node")
        cls.html = page()

    def setUp(self):
        if not self.node:
            self.skipTest("node is not installed")
        self.tmp = Path(tempfile.mkdtemp(prefix="settings-js-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_scripts_parse(self):
        n = 0
        for i, body in enumerate(scripts(self.html)):
            path = self.tmp / ("page-%d.js" % i)
            path.write_text(body, encoding="utf-8")
            run = subprocess.run([self.node, "--check", str(path)], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(run.returncode, 0, "%s: %s" % (path.name, run.stderr))
            n += 1
        self.assertGreaterEqual(n, 2)

    def results(self):
        if not hasattr(self, "_out"):
            js = '"use strict";\n' + esc_def(self.html) + pure_block(self.html) + CASES
            path = self.tmp / "wifi-pure.js"
            path.write_text(js, encoding="utf-8")
            run = subprocess.run([self.node, str(path)], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(run.returncode, 0, run.stderr)
            self._out = json.loads(run.stdout)
        return self._out

    def flows(self):
        if not hasattr(self, "_flows"):
            wifi = wifi_section(self.html)
            fns = "".join(wifi_function(wifi, n) for n in (
                "wifiKept", "wifiKeep", "wifiSend", "wifiAnswered", "wifiStart", "joinNetwork",
                "forgetNetwork"))
            keep = re.search(r"^const WIFI_KEPT = .*;\n", wifi, re.M).group(0)
            js = ('"use strict";\n' + esc_def(self.html) + pure_block(self.html) + keep
                  + FLOWS.replace("/* FUNCTIONS */", fns, 1))
            path = self.tmp / "wifi-flows.js"
            path.write_text(js, encoding="utf-8")
            run = subprocess.run([self.node, str(path)], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(run.returncode, 0, run.stderr)
            self._flows = json.loads(run.stdout)
        return self._flows

    def test_restart_path_cancel_sends_nothing_more(self):
        o = self.flows()["restartCancel"]
        # The password dialog says first that a restart is needed; the one
        # request carries no confirm; Cancel at the question sends nothing.
        self.assertEqual([a["kind"] for a in o["asked"]], ["dialog", "confirm"])
        self.assertIn("needs a restart", o["asked"][0]["text"])
        self.assertTrue(o["asked"][1]["text"].startswith(
            "Changing the Wi-Fi network needs a restart on this Echo.<br><br>This takes about two "
            "minutes, or about five if the Echo has to go back."))
        self.assertEqual((o["asked"][1]["title"], o["asked"][1]["okLabel"]), ("Join NewNet?", "Restart"))
        self.assertEqual(o["calls"], [{"path": "/api/wifi", "seal": True, "body": {
            "action": "connect", "ssid": "NewNet", "psk": "new-pass-1", "path": "restart"}}])
        self.assertEqual(o["toasts"], [["Nothing was changed.", False]])
        self.assertEqual((o["reloads"], o["store"]), (0, {}))

    def test_restart_path_confirmed(self):
        o = self.flows()["restartConfirm"]
        self.assertEqual(len(o["calls"]), 2)
        self.assertEqual(o["calls"][1], {"path": "/api/wifi", "seal": True, "body": {
            "action": "connect", "ssid": "NewNet", "psk": "new-pass-1", "path": "restart",
            "confirm": True}})
        kept = json.loads(o["store"]["biscuit-wifi-change"])
        self.assertEqual((kept["action"], kept["target"]), ("join", "NewNet"))
        self.assertNotIn("new-pass-1", json.dumps(o["store"]))
        self.assertEqual(o["toasts"], [["Restarting to try NewNet.", False]])
        self.assertEqual(o["reloads"], 1)

    def test_live_join_warns_in_the_password_dialog(self):
        o = self.flows()["liveJoin"]
        self.assertEqual([a["kind"] for a in o["asked"]], ["dialog"])
        self.assertIn("may lose its connection", o["asked"][0]["text"])
        self.assertIn("http://echo-test.local:8080/", o["asked"][0]["text"])
        self.assertEqual(o["calls"], [{"path": "/api/wifi", "seal": True, "body": {
            "action": "connect", "ssid": "NewNet", "psk": "new-pass-1", "path": "live"}}])
        self.assertEqual(o["store"], {})
        self.assertEqual(o["toasts"], [["Joining NewNet.", False]])

    def test_short_password_is_refused_in_the_dialog(self):
        o = self.flows()["shortPassword"]
        self.assertEqual(o["calls"], [])
        self.assertEqual(o["asked"][-1], {"kind": "error", "text": "A Wi-Fi password is at least 8 characters."})

    def test_a_refusal_stands(self):
        o = self.flows()["refused"]
        self.assertEqual((o["calls"], o["asked"]), ([], []))
        self.assertEqual(o["toasts"], [["Wait for the running update to finish.", True]])

    def test_open_network_on_the_restart_path(self):
        o = self.flows()["openRestart"]
        self.assertEqual([a["kind"] for a in o["asked"]], ["confirm", "confirm"])
        self.assertIn("no password", o["asked"][0]["text"])
        self.assertIn("needs a restart", o["asked"][0]["text"])
        self.assertEqual(o["asked"][1]["okLabel"], "Restart")
        self.assertEqual(o["calls"], [{"path": "/api/wifi", "seal": False, "body": {
            "action": "connect", "ssid": "Cafe", "path": "restart"}}])
        self.assertEqual(o["toasts"], [["Nothing was changed.", False]])

    def test_live_connect_asks_first(self):
        f = self.flows()
        self.assertEqual(f["liveSelectCancel"]["calls"], [])
        self.assertEqual(f["liveSelectCancel"]["asked"][0]["text"], "LIVE NOTE")
        self.assertEqual(f["liveSelect"]["calls"], [{"path": "/api/wifi", "seal": False, "body": {
            "action": "select", "id": 1, "path": "live"}}])

    def test_restart_connect_asks_the_echos_question(self):
        f = self.flows()
        o = f["restartSelectCancel"]
        self.assertEqual([a["kind"] for a in o["asked"]], ["confirm"])
        self.assertEqual(o["calls"], [{"path": "/api/wifi", "seal": False, "body": {
            "action": "select", "id": 1, "path": "restart"}}])
        o = f["refusedOnConfirm"]
        self.assertEqual(o["calls"][1]["body"]["confirm"], True)
        self.assertEqual(o["toasts"], [["Wait for the running update to finish.", True]])
        self.assertEqual(o["reloads"], 1)
        self.assertEqual(o["store"], {})

    def test_forget(self):
        f = self.flows()
        o = f["forgetCurrentLive"]
        self.assertEqual(o["asked"][0]["destructive"], True)
        self.assertIn("leaves HomeNet for another saved network", o["asked"][0]["text"])
        self.assertEqual(o["calls"][0]["body"], {"action": "forget", "id": 0, "path": "live"})
        o = f["plainForget"]
        self.assertEqual(o["asked"][0]["text"], "You will need the password again to rejoin it.")
        self.assertEqual(o["calls"][0]["body"], {"action": "forget", "id": 1, "path": "live"})
        self.assertEqual(o["toasts"], [["Network forgotten.", False]])
        o = f["plainForgetBusy"]
        self.assertEqual((o["calls"], o["asked"]), ([], []))
        self.assertEqual(o["toasts"][0][1], True)
        # After a change that did not come back, or was cut off, a plain
        # Forget's save would write the other networks disabled: refused.
        o = f["plainForgetRestartNeeded"]
        self.assertEqual((o["calls"], o["asked"]), ([], []))
        self.assertEqual(o["toasts"], [["Restart the Echo first: x", True]])

    def test_sentence(self):
        self.assertEqual(self.results()["sentence"], ["A reason.", "Done.", "", ""])

    def test_live_notes(self):
        o = self.results()
        j = o["liveJoin"]
        self.assertIn("The Echo leaves Home&amp; and joins New&lt;b&gt; without a restart.", j)
        self.assertIn("It saves New&lt;b&gt; only once it has an address there, and the other saved "
                      "networks stay saved.", j)
        self.assertIn("If New&lt;b&gt; does not work, the Echo goes back to Home&amp;; if even that fails, "
                      "a restart puts it back on the networks saved now.", j)
        self.assertIn("This takes up to about five minutes.", j)
        self.assertIn("While the Echo changes network, this page may lose its connection to it.", j)
        self.assertIn("Afterwards the settings are at <b>http://echo-test.local:8080/</b>, from a phone "
                      "or computer on the same network as the Echo.", j)
        self.assertNotIn("New<b>", j)
        n = o["liveJoinNone"]
        self.assertIn("The Echo joins NewNet without a restart.", n)
        self.assertIn("If NewNet does not work, nothing is saved.", n)
        self.assertNotIn("goes back", n)
        self.assertIn("It makes Spare its first choice only once it has an address there", o["liveSelect"])
        f = o["liveForget"]
        self.assertIn("The Echo leaves HomeNet for another saved network without a restart, and forgets "
                      "HomeNet only once it has an address on the other network.", f)
        self.assertIn("If it joins none, or the one it joins gives it no address, it goes back to HomeNet "
                      "and keeps it", f)
        self.assertNotIn("none of them works", f)
        self.assertIn("You will need the password again to rejoin HomeNet later.", f)

    def test_restart_notes(self):
        o = self.results()
        self.assertEqual(o["restartNote"],
                         "This takes about two minutes, or about five if the Echo has to go back. Nothing "
                         "changes until you choose Restart.<br><br>Afterwards the settings are at "
                         "<b>http://echo-test.local:8080/</b>, from a phone or computer on the same network "
                         "as the Echo.")
        self.assertTrue(o["restartNoteNoUrl"].endswith("<br><br>"))
        self.assertTrue(o["wait"].startswith("The Echo restarts by itself and tries NewNet on its own. "
                                             "When this page can reach the Echo again it reloads by itself; "
                                             "after a restart it asks you to sign in again."))
        self.assertTrue(o["waitForget"].startswith("The Echo restarts by itself, without HomeNet."))

    def test_steps(self):
        self.assertEqual(self.results()["steps"], [
            "Starting the change…",
            "Joining NewNet…",
            "Joined NewNet; asking it for an address…",
            "Got an address on NewNet; saving…",
            "Could not join NewNet (the password was not accepted). Going back to HomeNet…",
            "Joining another saved network…",
            "Could not join another saved network (it did not connect in time). Going back to HomeNet…",
            "Could not join NewNet (the network was not found).",
            "Preparing the restart…",
            "Restarting to try NewNet…",
            "Restarting without HomeNet…",
            "Restarting to try NewNet once the running update or set-up session has finished…",
            "Restarting without HomeNet once the running update or set-up session has finished…",
            "Now on NewNet.",
        ])

    def test_badges(self):
        self.assertEqual(self.results()["badges"], [
            ["Done", "ok"], ["Restarting", "accent"], ["Not saved", "warn"], ["Restart needed", "warn"],
            ["Restart needed", "warn"], ["Not changed", "warn"], ["Not changed", "warn"]])

    def test_kept_name(self):
        kept = self.results()["kept"]
        self.assertEqual(kept[0]["target"], "NewNet")
        self.assertEqual(kept[1:], [None, None, None, None])

    def test_trial_texts(self):
        self.assertEqual(self.results()["trial"], [
            "Could not join NewNet (the network gave no address). Back on HomeNet.",
            "Could not join NewNet (the network gave no address).",
            "The change did not work (the network gave no address); back on HomeNet.",
            "Could not join another saved network (it did not connect in time), so HomeNet was kept. "
            "Back on HomeNet.",
            "Now on NewNet.",
            "Forgot HomeNet; now on Spare.",
            "The network was forgotten; now on Spare.",
            "Now on NewNet, but ...",
            "Could not join NewNet (the network gave no address). Back on HomeNet. The Echo is about to "
            "restart once more.",
            "Could not join NewNet (the network gave no address). The Echo is about to restart once more.",
        ])

    def test_signature(self):
        self.assertEqual(self.results()["sig"], [True, False, False, False])


if __name__ == "__main__":
    prog = unittest.main(verbosity=2, exit=False)
    if not shutil.which("node"):
        # Skipped is not passed: say so where it cannot be missed.
        print("NOT RUN: %d tests under node (node is not installed); run this file where node is."
              % len(prog.result.skipped), file=sys.stderr)
    sys.exit(0 if prog.result.wasSuccessful() else 1)
