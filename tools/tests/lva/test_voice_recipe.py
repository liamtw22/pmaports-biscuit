#!/usr/bin/env python3
"""The voice bundle's recipe (build-voice-venv.sh and its inputs), checked without
building anything: standard library only, no network, any operating system.

    python3 -I tools/tests/lva/test_voice_recipe.py -v

What it covers: the requirements file is exact (every line; PENDING_VM1 names a
line a bundle round still has to pin, none now) and obeys what
linux-voice-assistant v2.2.1 and aioesphomeapi 46.33.0 declare (copied below as
data, with the file they come from); the lock is the requirements plus pip and
the assistant at LVA_COMMIT; the committed tarball holds exactly the lock's
distributions, the assistant at LVA_COMMIT and the tag's wake words, and
biscuit-voice.lock.sha256 names the committed files; no
build tool is asked for; the script's shape (fixed final path, no build tool
installed into the bundle, no pip cache, its checks run before the archive is
made, the four source builds match the requirements, the commit; the dist-info is found by
glob, one of them, never by a version in its name); the overlay layout (lva-src's flat names
and where each lands inside the package, in the script and in the APKBUILD, run with a POSIX
shell); the wake word layout (the same at v2.0.0 and v2.2.1): the copy and its name guard (check_wakewords) are run with a POSIX
shell where one is at hand (dash, and busybox sh where there is one), against
the tag's real file list (a fixture below; also read from LVA_UPSTREAM=DIR when
it is set: a tree of the tag, or a bundle's site-packages) and against lists
that must be refused; the openWakeWord guards' paths; `sh -n` where a shell is
at hand; and the Python checks of voice-venv-checks.py, run against a made-up
tree (where `packaging`, or pip's copy of it, is importable). What it cannot
cover is the build itself: that needs the aarch64 chroot. Temporary files go
under BISCUIT_TEST_TMP when it is set.
"""
import ast
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
DEV = REPO / "device" / "testing" / "device-amazon-biscuit"
REQ = DEV / "voice-venv-requirements.txt"
LOCK = DEV / "biscuit-voice.requirements.lock"
SCRIPT = DEV / "build-voice-venv.sh"
CHECKS = DEV / "voice-venv-checks.py"

# linux-voice-assistant v2.2.1 (re-pin of 18 December 2026; v2.0.0 was 989c61ff5f80ee4edd7c017c29708a521d4e8e9c).
LVA_COMMIT = "a9363adc83906b06fe9829e9a89f37b4922293fb"
OLD_LVA_COMMIT = "989c61ff5f80ee4edd7c017c29708a521d4e8e9c"
# False until the bundle round for v2.2.1 has made the new biscuit-voice-venv.tar.gz, the lock and the
# lock.sha256, and they are committed: until then the committed tarball is still v2.0.0's and the Bundle
# tests (tarball against lock) cannot hold; one test then checks that the pending state is real. Set it to
# True in the commit that brings the bundle; every Bundle test is strict from then on.
BUNDLE_AT_RECIPE = True
# Its pyproject.toml, [project] dependencies.
UPSTREAM = {
    "aioesphomeapi": "==46.33.0", "netifaces2": "==0.0.22", "pulsectl-asyncio": "==1.3.2", "soundcard": "<1",
    "numpy": ">=2,<3", "pymicro-wakeword": "==2.5.0", "pyopen-wakeword": ">=1,<2", "python-mpv": ">=1,<2",
    "zeroconf": "<1", "getmac": "<1", "types-protobuf": "", "websockets": "==17.4", "webrtc-noise-gain": ">=1,<2",
}
# aioesphomeapi 46.33.0, METADATA Requires-Dist: the same list as 46.30.1's (BRIEF-COMMON of the wakecheck
# lane, from PyPI; 46.30.1 read on 28 November 2026, review notes recheck-log.md:12). websockets 17.4 has no
# dependencies.
AIOESPHOMEAPI = {
    "aiohappyeyeballs": ">=2.7.1", "async-interrupt": ">=1.2.2", "protobuf": "<8,>=6", "tzdata": ">=2026.6",
    "tzlocal": "<6,>=5.3.1", "zeroconf": "<2,>=0.152.1", "chacha20poly1305-reuseable": ">=0.13.2",
    "cryptography": ">=50.0.2", "noiseprotocol": "<1,>=0.3.1",
}
# ... and these only below Python 3.14 (a marker); the bundle is Python 3.15, so they are not pinned.
AIOESPHOMEAPI_BELOW_314 = {"backports-zstd"}
# The other libraries' own requirements that matter for the set (PyPI METADATA of the pinned versions).
# pulsectl-asyncio 1.3.2's bounds on pulsectl: its METADATA in the bundle of the round VM-1 (5 December 2026).
OTHERS = {"cryptography": {"cffi": ">=2.0.0"}, "cffi": {"pycparser": ""}, "chacha20poly1305-reuseable": {"cryptography": ">=43.0.0"},
          "noiseprotocol": {"cryptography": ">=2.8"}, "pymicro-wakeword": {"pymicro-features": "<3,>=2"},
          "soundcard": {"cffi": ""}, "pulsectl-asyncio": {"pulsectl": "<=24.12.0,>=23.5.0"}}
FROM_ALPINE = {"numpy", "ifaddr"}
BUILD_TOOLS = {"setuptools", "wheel", "packaging", "pybind11"}
SOURCE_BUILT = {"pymicro-features", "pymicro-wakeword", "pyopen-wakeword", "webrtc-noise-gain"}
# The lines without a version until a bundle round: pip takes the version on the build VM, and the commit
# that brings that bundle pins it (in the requirements and the lock) and empties this set. VM-1 pinned
# pulsectl (24.12.0), the only such line; a later re-pin that adds a library may use it again.
PENDING_VM1 = set()

# The tag's wake word files: `git ls-tree -r --name-only v2.2.1 -- wakewords/` (18 December 2026; the same
# files as at v2.0.0, `git diff v2.0.0 v2.2.1 -- wakewords` is empty).
TAG_MWW = [
    "alexa.json", "alexa.tflite", "choo_choo_homie.json", "choo_choo_homie.tflite",
    "hey_home_assistant.json", "hey_home_assistant.tflite", "hey_jarvis.json", "hey_jarvis.tflite",
    "hey_luna.json", "hey_luna.tflite", "hey_morgan.json", "hey_morgan.tflite",
    "hey_mycroft.json", "hey_mycroft.tflite", "okay_computer.json", "okay_computer.tflite",
    "okay_nabu.json", "okay_nabu.tflite", "stop.json", "stop.tflite",
]   # under wakewords/internal/microwakeword/
TAG_WAKEWORDS_OTHER = [
    "custom/microwakeword/.gitkeep", "custom/openwakeword/.gitkeep",
    "downloaded/microwakeword/.gitkeep", "downloaded/openwakeword/.gitkeep",
    "internal/openwakeword/alexa_v0.1.json", "internal/openwakeword/alexa_v0.1.tflite",
    "internal/openwakeword/hey_jarvis_v0.1.json", "internal/openwakeword/hey_jarvis_v0.1.tflite",
    "internal/openwakeword/hey_mycroft_v0.1.json", "internal/openwakeword/hey_mycroft_v0.1.tflite",
    "internal/openwakeword/hey_rhasspy_v0.1.json", "internal/openwakeword/hey_rhasspy_v0.1.tflite",
    "internal/openwakeword/ok_nabu_v0.1.json", "internal/openwakeword/ok_nabu_v0.1.tflite",
]   # the rest of wakewords/
APKBUILD = DEV / "APKBUILD"
# Contract 1 of the wakecheck lane: lva-src stays flat (abuild flattens sources by basename); these names land
# deeper inside site-packages/linux_voice_assistant/, every other name lands at the top, under the same name.
LAYOUT = {
    "pipeline_standard.py": "pipeline/standard.py",
    "pipeline_wake_word_verification.py": "pipeline/wake_word_verification.py",
    "wake_word_download.py": "wake_word/download.py",
    "libmpv.py": "player/libmpv.py",
}
# The new lva-src files of v2.2.1's check (#549, #730), in the order the APKBUILD's source= lists them.
NEW_SOURCES = ["pipeline_standard.py", "pipeline_wake_word_verification.py", "wake_word_audio.py"]
EMPTY_DIRS = ["downloaded/microwakeword", "downloaded/openwakeword", "custom/microwakeword", "custom/openwakeword"]


def canon(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def pins():
    """name -> version from the requirements file; None for a line of PENDING_VM1."""
    out = {}
    for line in REQ.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            m = re.fullmatch(r"([A-Za-z0-9._-]+)==([0-9][A-Za-z0-9.]*)", line)
            if m:
                out[canon(m.group(1))] = m.group(2)
            elif re.fullmatch(r"[A-Za-z0-9._-]+", line) and canon(line) in PENDING_VM1:
                out[canon(line)] = None
            else:
                raise AssertionError("not an exact pin: %r" % line)
    return out


def lock_rows():
    """name -> version (or "@" + commit for the assistant, None for a line of PENDING_VM1) from the lock."""
    out = {}
    for line in LOCK.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        m = re.fullmatch(r"([A-Za-z0-9._-]+)==([0-9][A-Za-z0-9.]*)", line)
        g = re.fullmatch(r"linux-voice-assistant @ git\+https://github\.com/OHF-Voice/linux-voice-assistant@([0-9a-f]{40})", line)
        if m:
            out[canon(m.group(1))] = m.group(2)
        elif g:
            out["linux-voice-assistant"] = "@" + g.group(1)
        elif re.fullmatch(r"[A-Za-z0-9._-]+", line) and canon(line) in PENDING_VM1:
            out[canon(line)] = None
        else:
            raise AssertionError("not a line of a lock: %r" % line)
    return out


def marked_for_vm1(path, name):
    """The comment lines right above the bare line `name` of path carry the VM-1 marker."""
    lines = path.read_text(encoding="utf-8").splitlines()
    at = lines.index(name)
    above = []
    for line in reversed(lines[:at]):
        if not line.startswith("#"):
            break
        above.append(line)
    return any(">>> VM-1" in line for line in above)


def specifier():
    try:
        from packaging.specifiers import SpecifierSet
        from packaging.version import Version
    except ImportError:
        try:
            from pip._vendor.packaging.specifiers import SpecifierSet
            from pip._vendor.packaging.version import Version
        except ImportError:
            return None, None
    return SpecifierSet, Version


class Requirements(unittest.TestCase):
    def test_exact_pins_and_no_build_tools(self):
        got = pins()
        self.assertGreaterEqual(len(got), 20)
        self.assertFalse(BUILD_TOOLS & set(got), "a build tool is pinned: it would ship")
        self.assertFalse(FROM_ALPINE & set(got), "numpy and ifaddr come from Alpine, not the venv")
        self.assertFalse(AIOESPHOMEAPI_BELOW_314 & set(got), "only asked for below Python 3.14")
        self.assertNotIn("linux-voice-assistant", got, "the script installs it from its commit")

    def test_only_the_vm1_line_has_no_version_and_it_is_marked(self):
        got = pins()
        self.assertEqual({n for n, v in got.items() if v is None}, PENDING_VM1)
        for name in PENDING_VM1:
            self.assertTrue(marked_for_vm1(REQ, name), "no >>> VM-1 comment above %s in the requirements" % name)
        if not PENDING_VM1:   # pinned: no marker may be left behind in either file
            for path in (REQ, LOCK):
                self.assertNotIn(">>> VM-1", path.read_text(encoding="utf-8"), "a VM-1 marker is left in %s" % path.name)

    def test_pulsectl_is_pinned_from_the_bundle_round(self):
        got, lock = pins(), lock_rows()
        self.assertEqual(got["pulsectl"], "24.12.0")
        self.assertEqual(lock["pulsectl"], "24.12.0")

    def test_what_upstream_and_the_libraries_declare_is_obeyed(self):
        spec_set, version = specifier()
        if spec_set is None:
            self.skipTest("no packaging module here")
        got = pins()
        for name, spec in UPSTREAM.items():
            if name in FROM_ALPINE:
                continue
            self.assertIn(name, got, name)
            self.assertIn(version(got[name]), spec_set(spec), "%s %s against upstream's %r" % (name, got[name], spec))
        for name, spec in AIOESPHOMEAPI.items():
            self.assertIn(version(got[name]), spec_set(spec), "%s %s against aioesphomeapi's %r" % (name, got[name], spec))
        for owner, needs in OTHERS.items():
            for name, spec in needs.items():
                self.assertIn(name, got, "%s needs %s" % (owner, name))
                if got[name] is None:   # PENDING_VM1: pip check on the VM is the check
                    continue
                self.assertIn(version(got[name]), spec_set(spec), "%s %s against %s's %r" % (name, got[name], owner, spec))

    def test_the_held_pins_are_upstreams(self):
        got = pins()
        self.assertEqual(got["aioesphomeapi"], "46.33.0")
        self.assertEqual(got["netifaces2"], "0.0.22")
        self.assertEqual(got["websockets"], "17.4")   # "==17.4" (#535)
        self.assertEqual(got["pulsectl-asyncio"], "1.3.2")
        self.assertEqual(got["pymicro-wakeword"], "2.5.0")

    def test_every_pin_is_closed_over_its_requirements(self):
        got = pins()
        for owner, needs in OTHERS.items():
            for name in needs:
                self.assertIn(name, got | {n: "" for n in FROM_ALPINE})

    def test_the_lock_is_the_requirements_plus_pip_and_the_assistant(self):
        got, lock = pins(), lock_rows()
        self.assertEqual(set(lock), set(got) | {"pip", "linux-voice-assistant"})
        for name, ver in got.items():
            self.assertEqual(lock[name], ver, name)
        self.assertEqual(lock["linux-voice-assistant"], "@" + LVA_COMMIT)
        for name in PENDING_VM1:
            self.assertTrue(marked_for_vm1(LOCK, name), "no >>> VM-1 comment above %s in the lock" % name)


class Bundle(unittest.TestCase):
    """The committed tarball against the lock files that go with it (read with tarfile, nothing extracted)."""
    SITE = "linux-voice-assistant/lib/python3.15/site-packages/"

    @classmethod
    def setUpClass(cls):
        cls.sums = {}
        for name in ("biscuit-voice-venv.tar.gz", "tflite-aarch64-musl.tar.gz", "biscuit-voice.requirements.lock"):
            cls.sums[name] = hashlib.sha256((DEV / name).read_bytes()).hexdigest()
        cls.dists, cls.mww, cls.commits = {}, [], []
        with tarfile.open(DEV / "biscuit-voice-venv.tar.gz") as tar:
            for member in tar:
                rest = member.name[len(cls.SITE):] if member.name.startswith(cls.SITE) else None
                if rest is None:
                    continue
                top = rest.split("/", 1)[0]
                if top.endswith(".dist-info") and rest == top + "/METADATA":
                    name, ver = top[:-len(".dist-info")].rsplit("-", 1)
                    cls.dists[canon(name)] = ver
                if re.fullmatch(r"linux_voice_assistant-[^/]+\.dist-info/direct_url\.json", rest):
                    cls.commits.append(json.loads(tar.extractfile(member).read())["vcs_info"]["commit_id"])
                if rest.startswith("wakewords/internal/microwakeword/") and member.isfile():
                    cls.mww.append(rest.rsplit("/", 1)[1])

    def setUp(self):
        if not BUNDLE_AT_RECIPE and self._testMethodName != "test_the_bundle_round_is_still_pending_while_the_flag_says_so":
            self.skipTest("BUNDLE_AT_RECIPE is False: the v2.2.1 bundle round has not been run yet")

    def test_lock_sha256_names_the_committed_files(self):
        lines = (DEV / "biscuit-voice.lock.sha256").read_text(encoding="utf-8").splitlines()
        got = dict(reversed(line.split("  ", 1)) for line in lines)
        self.assertEqual(got, self.sums)

    def test_the_bundle_holds_exactly_the_lock(self):
        lock, dists = lock_rows(), dict(self.dists)
        self.assertEqual(lock.pop("linux-voice-assistant"), "@" + LVA_COMMIT)
        self.assertIn("linux-voice-assistant", dists)   # its version comes from git tags (#725): not pinned here
        dists.pop("linux-voice-assistant")
        self.assertEqual(dists, lock)
        self.assertEqual(self.commits, [LVA_COMMIT], "one linux_voice_assistant dist-info, at the commit")

    def test_the_bundle_round_is_still_pending_while_the_flag_says_so(self):
        """Not skipped: while BUNDLE_AT_RECIPE is False the committed tarball is v2.0.0's (one dist-info, at
        the old commit) and the lock names the new one, so the package stops at sha256sum -c, as intended."""
        if BUNDLE_AT_RECIPE:
            self.skipTest("the bundle is at the recipe")
        self.assertEqual(self.commits, [OLD_LVA_COMMIT])

    def test_the_bundle_holds_the_tags_wake_words(self):
        self.assertEqual(sorted(self.mww), sorted(TAG_MWW))

    def test_building_md_says_the_lock_names_the_tarballs_distributions(self):
        text = " ".join((REPO / "BUILDING.md").read_text(encoding="utf-8").split())
        self.assertIn("is the tarball's list of distributions, written by the recipe from the finished venv", text)
        self.assertNotIn("does not match the tarball exactly", text)


class Script(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raw = SCRIPT.read_bytes()
        assert b"\r" not in raw, "CR bytes in the script"
        cls.text = raw.decode("utf-8")
        cls.code = "\n".join(l for l in cls.text.splitlines() if not l.lstrip().startswith("#"))

    def test_the_header_records_that_vm1_ran_the_v2_recipe(self):
        head = self.text.split("set -eu", 1)[0]
        self.assertNotIn("NOT RUN YET", head)
        self.assertIn("RUN on the build VM on 5 December", head)

    def test_final_path_and_its_the_only_venv(self):
        self.assertIn("\nVENV=/usr/lib/linux-voice-assistant\n", self.text)
        self.assertEqual(len(re.findall(r'python3 -m venv .*"\$VENV"', self.code)), 1)

    def test_no_build_tool_goes_into_the_bundle(self):
        for line in self.code.splitlines():
            if '"$VENV"/bin/pip install' in line or '"$VENV"/bin/pip wheel' in line:
                self.assertNotRegex(line, r"setuptools|pip install[^|]*\bwheel\b|packaging|pybind11", line)
        # the one setuptools is pinned and goes into a throwaway venv under $BUILD
        self.assertRegex(self.code, r'"\$BUILD"/webrtc-tools/bin/pip install --quiet "setuptools==\$WEBRTC_SETUPTOOLS"')
        self.assertIn("buildtools", self.code)

    def test_no_pip_cache_and_no_dependency_resolution_surprises(self):
        self.assertIn("PIP_NO_CACHE_DIR=1", self.code)
        joined = self.code.replace("\\\n", " ")
        main_install = [l for l in joined.splitlines() if '-r "$REQ"' in l]
        self.assertEqual(len(main_install), 1)
        self.assertIn("--no-deps", main_install[0])
        self.assertIn("--ignore-installed", main_install[0])
        self.assertIn("--only-binary :all:", main_install[0])

    def test_the_source_builds_match_the_requirements(self):
        table = re.search(r'SDISTS="\n(.*?)"\n', self.text, re.S).group(1).split("\n")
        rows = [r.split() for r in table if r.strip()]
        self.assertEqual({canon(r[0]) for r in rows}, SOURCE_BUILT)
        got = pins()
        for name, ver, digest in rows:
            self.assertEqual(got[canon(name)], ver)
            self.assertRegex(digest, r"^[0-9a-f]{64}$")

    def test_the_checks_come_before_the_archive(self):
        order = ["$CK buildtools", "pip check", " imports ", "linux-voice-assistant --help", " options ", " engine ",
                 "tar --sort=name"]
        at = [self.code.find(token) for token in order]
        self.assertNotIn(-1, at, dict(zip(order, at)))
        self.assertEqual(at, sorted(at))

    def test_the_lock_files_are_written_for_the_package(self):
        for name in ("biscuit-voice.requirements.lock", "biscuit-voice.lock.sha256", "tflite-aarch64-musl.tar.gz",
                     "biscuit-voice-venv.tar.gz"):
            self.assertIn(name, self.code)

    def test_it_installs_the_voice_assistant_from_upstream_at_its_commit(self):
        m = re.search(r"^LVA_COMMIT=([0-9a-f]{40})$", self.text, re.M)
        self.assertEqual(m.group(1), LVA_COMMIT)
        self.assertIn('"git+$LVA_REPO@$LVA_COMMIT"', self.code)

    def test_the_dist_info_is_found_by_glob_never_by_a_version(self):
        """#725: v2.2.1 has a [tool.setuptools_scm] table, so the dist-info is no longer
        linux_voice_assistant-0.0.0.dist-info. Exactly one must exist, and its direct_url.json carries the commit."""
        self.assertNotRegex(self.code, r"linux_voice_assistant-\d")
        self.assertNotIn("0.0.0.dist-info", self.code)
        self.assertIn('ls -d "$SP"/linux_voice_assistant-*.dist-info | wc -l)" = 1', self.code)
        self.assertIn('grep -q "$LVA_COMMIT" "$SP"/linux_voice_assistant-*.dist-info/direct_url.json', self.code)
        at = [self.code.find(t) for t in ('ls -d "$SP"/linux_voice_assistant-*.dist-info', 'grep -q "$LVA_COMMIT"',
                                          'git clone --quiet "$LVA_REPO"')]
        self.assertNotIn(-1, at)
        self.assertEqual(at, sorted(at))
        checks = CHECKS.read_text(encoding="utf-8")
        self.assertNotIn("0.0.0", checks)   # cmd_lock finds the distribution by name through importlib.metadata
        self.assertIn('if name == "linux-voice-assistant":', checks)

    def test_the_header_says_v2_2_1_and_that_the_round_is_still_to_run(self):
        head = self.text.split("set -eu", 1)[0]
        self.assertIn("with linux-voice-assistant v2.2.1", head)
        self.assertIn("still has\n# to be RUN on the build VM", head)
        self.assertNotIn("v2.0.0 (tag of", self.text)

    def test_internal_mww_names_the_tags_ten_words(self):
        m = re.search(r'^INTERNAL_MWW="([a-z0-9_ ]+)"$', self.text, re.M)
        self.assertIsNotNone(m, "no INTERNAL_MWW line")
        words = m.group(1).split()
        self.assertEqual(len(words), 10)
        self.assertEqual(sorted(words), sorted({n.rsplit(".", 1)[0] for n in TAG_MWW}))
        self.assertEqual(sorted(TAG_MWW), sorted("%s.%s" % (w, x) for w in words for x in ("json", "tflite")))
        for needed in ("alexa", "okay_nabu", "stop"):   # the three the port uses
            self.assertIn(needed, words)

    def test_the_wake_words_are_copied_in_v2_layout(self):
        self.assertIn('for _d in internal/microwakeword downloaded/microwakeword downloaded/openwakeword \\\n'
                      '\tcustom/microwakeword custom/openwakeword; do mkdir -p "$SP/wakewords/$_d"; done\n'
                      'for _f in "$BUILD"/lva/wakewords/internal/microwakeword/*; do\n'
                      '\t[ -f "$_f" ] && cp "$_f" "$SP/wakewords/internal/microwakeword/"\n'
                      'done\n', self.text)
        self.assertNotIn('"$BUILD"/lva/wakewords/*;', self.code, "the flat copy of v1.1.18's layout")
        self.assertNotRegex(self.code, r'mkdir[^\n]*"\$SP/local"', "v2.0.0 has no local/")
        at = [self.code.find(t) for t in ('for _f in "$BUILD"/lva/wakewords/internal/microwakeword/*',
                                          'check_wakewords "$SP"', "tar --sort=name")]
        self.assertNotIn(-1, at)
        self.assertEqual(at, sorted(at), "the guard runs after the copy and before the archive")

    def test_the_overlay_drops_upstreams_peripheral_api_package(self):
        """Upstream's peripheral_api/ package (#614) is deleted from the overlay before lva-src is laid
        over it (as the APKBUILD deletes it from the package): left there, it would shadow the port's
        peripheral_api.py, and the overlay's imports check would load upstream's version 2 code."""
        copy = 'cp -R "$SP/linux_voice_assistant" "$BUILD/overlay/linux_voice_assistant"'
        rm = 'rm -rf "$BUILD/overlay/linux_voice_assistant/peripheral_api"'
        lay = 'for _f in "$HERE"/lva-src/*.py; do'
        check = 'PYTHONPATH="$BUILD/overlay:$BUILD/stub" "$VENV"/bin/python -B "$CHECKS" imports "$VENV"'
        lines = self.code.splitlines()
        self.assertEqual(lines.count(rm), 1, "no rm -rf of the overlay's peripheral_api/ on a line of its own")
        at = [self.code.find(t) for t in (copy, rm, lay, check)]
        self.assertNotIn(-1, at, dict(zip(("copy", "rm", "lay", "check"), at)))
        self.assertEqual(at, sorted(at), "copy, then rm -rf peripheral_api/, then lva-src, then the imports check")
        self.assertEqual(lines[lines.index(copy) + 1], rm, "the deletion follows the copy at once")

    def test_the_overlay_layout_follows_the_contract_table(self):
        """Contract 1: lva-src stays flat; four names land in a subpackage (three renamed or deeper)."""
        loop = cut(self.text, 'for _f in "$HERE"/lva-src/*.py; do', "done")
        for name, dest in LAYOUT.items():
            self.assertIn('\t%s) cp "$_f" "$BUILD/overlay/linux_voice_assistant/%s" ;;' % (name, dest), loop)
        self.assertEqual(loop.count(") cp"), len(LAYOUT) + 1)   # and the default below
        self.assertIn('*) cp "$_f" "$BUILD/overlay/linux_voice_assistant/$(basename "$_f")" ;;', loop)

    def test_the_overlay_layout_runs_as_the_table_says(self):
        loop = cut(self.text, 'for _f in "$HERE"/lva-src/*.py; do', "done")
        names = sorted(set(LAYOUT) | {"satellite.py", "__main__.py", "wake_word_audio.py", "models.py", "peripheral_api.py"})

        def prepare(tmp):
            (tmp / "here" / "lva-src").mkdir(parents=True)
            for n in names:
                (tmp / "here" / "lva-src" / n).write_text("# " + n + "\n", encoding="utf-8")
            for d in ("", "pipeline", "player", "wake_word"):   # the pristine package's folders
                (tmp / "b" / "overlay" / "linux_voice_assistant" / d).mkdir(parents=True, exist_ok=True)
            return ["HERE=%s" % posix(tmp / "here"), "BUILD=%s" % posix(tmp / "b")]

        root = run_snippet_in_shells(self, loop, prepare)
        expect = sorted(LAYOUT.get(n, n) for n in names)
        for tmp in root:
            base = tmp / "b" / "overlay" / "linux_voice_assistant"
            got = sorted(posix(p.relative_to(base)) for p in base.rglob("*") if p.is_file())
            self.assertEqual(got, expect)
            for n in names:   # each file landed where the table says, with its own content
                self.assertEqual((base / LAYOUT.get(n, n)).read_text(encoding="utf-8"), "# " + n + "\n")

    def test_the_openwakeword_guards_use_v2_paths(self):
        guard = [l for l in self.code.splitlines() if l.startswith("if find \"$VENV\"")]
        self.assertEqual(len(guard), 1)
        self.assertIn("-path '*/wakewords/internal/openwakeword*'", guard[0])
        self.assertIn("-name '*_v0.1.*'", guard[0])
        self.assertNotIn("wakewords/openWakeWord", self.code, "v1.1.18's folder name")
        checks = CHECKS.read_text(encoding="utf-8")
        self.assertIn('os.path.join(site, "wakewords", "internal", "microwakeword", "alexa.json")', checks)
        self.assertNotIn('"wakewords", "alexa.json"', checks)

    def test_syntax(self):
        shell = shutil.which("dash") or shutil.which("sh")
        if shell is None:
            self.skipTest("no sh here")
        run = subprocess.run([shell, "-n", str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)


def shells():
    """The POSIX shells at hand to run the script's code with: dash, and busybox's sh (the Alpine chroot's)."""
    out = []
    if shutil.which("dash"):
        out.append([shutil.which("dash")])
    if shutil.which("busybox"):
        out.append([shutil.which("busybox"), "sh"])
    if not out and shutil.which("sh"):
        out.append([shutil.which("sh")])
    return out


def posix(path):
    return str(path).replace("\\", "/")


def cut(text, start, end):
    """The lines from the first one that starts with `start` up to and including the next one equal to `end`."""
    lines = text.splitlines()
    at = next(i for i, l in enumerate(lines) if l.startswith(start))
    to = next(i for i in range(at, len(lines)) if lines[i] == end)
    return "\n".join(lines[at:to + 1]) + "\n"


def run_snippet_in_shells(case, snippet, prepare):
    """Run a cut-out piece of the recipe in every POSIX shell at hand, each in its own made-up tree. `prepare(tmp)`
    makes the tree and returns the `NAME=value` lines to put in front. Returns the trees (return code and stderr
    are asserted to be 0 and empty). Skips the test when there is no shell."""
    found = shells()
    if not found:
        case.skipTest("no POSIX shell here")
    trees = []
    for n, shell in enumerate(found):
        tmp = Path(tempfile.mkdtemp(dir=os.environ.get("BISCUIT_TEST_TMP") or None, prefix="voice-snip-"))
        case.addCleanup(shutil.rmtree, tmp, True)
        head = prepare(tmp)
        script = tmp / "run.sh"
        with open(script, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("set -eu\nPATH=/usr/bin:/bin:$PATH\nexport PATH\n" + "\n".join(head) + "\n" + snippet)
        run = subprocess.run(shell + [posix(script)], capture_output=True, text=True)
        case.assertEqual((run.returncode, run.stderr), (0, ""), shell)
        trees.append(tmp)
    return trees


def upstream_wakewords():
    """The files under LVA_UPSTREAM/wakewords/ (relative, "/"), or None when LVA_UPSTREAM is not set."""
    root = os.environ.get("LVA_UPSTREAM")
    if not root:
        return None
    base = Path(root) / "wakewords"
    if not (base / "internal" / "microwakeword").is_dir():
        raise AssertionError("LVA_UPSTREAM=%s has no wakewords/internal/microwakeword" % root)
    return sorted(posix(p.relative_to(base)) for p in base.rglob("*") if p.is_file())


class WakeWordGuard(unittest.TestCase):
    """The script's own check_wakewords (and its copy loop), cut out of build-voice-venv.sh and run."""

    @classmethod
    def setUpClass(cls):
        cls.shells = shells()
        text = SCRIPT.read_text(encoding="utf-8")
        parts = [
            re.search(r"^die\(\) \{\n.*?\n\}\n", text, re.M | re.S),
            re.search(r'^INTERNAL_MWW="[a-z0-9_ ]+"\n', text, re.M),
            re.search(r"^check_wakewords\(\) \{\n.*?\n\}\n", text, re.M | re.S),
        ]
        copy = re.search(r'^for _d in internal/microwakeword .*?^check_wakewords "\$SP"\n', text, re.M | re.S)
        assert all(parts) and copy, "die, INTERNAL_MWW, check_wakewords or the copy loop not found in the script"
        # PATH: Git for Windows' dash must find its own find and cp, not Windows' find.exe.
        head = "set -eu\nPATH=/usr/bin:/bin:$PATH\nexport PATH\n" + "".join(p.group(0) for p in parts)
        cls.guard_sh = head + 'check_wakewords "$1"\n'
        cls.copy_sh = head + 'BUILD=$1\nSP=$2\n' + copy.group(0)

    def setUp(self):
        if not self.shells:
            self.skipTest("no POSIX shell here")
        self.tmp = Path(tempfile.mkdtemp(dir=os.environ.get("BISCUIT_TEST_TMP") or None, prefix="voice-ww-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def script(self, name, body):
        path = self.tmp / name
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(body)
        return path

    def run_sh(self, body, *args):
        """Run body with every shell at hand; they must agree. Returns (returncode, stderr of the first)."""
        path = self.script("run.sh", body)
        results = []
        for shell in self.shells:
            run = subprocess.run(shell + [posix(path)] + [posix(a) for a in args], capture_output=True, text=True)
            results.append((run.returncode, run.stderr))
        self.assertEqual(len({rc for rc, _ in results}), 1, "the shells disagree: %r" % results)
        return results[0]

    def site(self, mww_names, extra_dirs=()):
        site = self.tmp / "site"
        mww = site / "wakewords" / "internal" / "microwakeword"
        mww.mkdir(parents=True)
        for name in mww_names:
            (mww / name).write_bytes(b"x")
        for d in extra_dirs:
            (site / d).mkdir(parents=True)
        return site

    def guard(self, site):
        return self.run_sh(self.guard_sh, site)

    def test_the_tags_list_passes(self):
        rc, err = self.guard(self.site(TAG_MWW))
        self.assertEqual((rc, err), (0, ""))

    def test_the_list_read_from_lva_upstream_passes_and_equals_the_fixture(self):
        files = upstream_wakewords()
        if files is None:
            self.skipTest("LVA_UPSTREAM is not set")
        names = [f.split("/", 2)[2] for f in files if f.startswith("internal/microwakeword/")]
        self.assertEqual(sorted(names), sorted(TAG_MWW), "the tree's words differ from the fixture: a re-pin")
        rc, err = self.guard(self.site(names))
        self.assertEqual((rc, err), (0, ""))

    def test_one_name_missing_is_refused(self):
        rc, err = self.guard(self.site([n for n in TAG_MWW if not n.startswith("hey_luna.")]))
        self.assertEqual(rc, 1)
        self.assertIn("wakewords/internal/microwakeword/hey_luna.json is missing", err)

    def test_half_a_pair_is_refused(self):
        rc, err = self.guard(self.site([n for n in TAG_MWW if n != "okay_nabu.tflite"]))
        self.assertEqual(rc, 1)
        self.assertIn("okay_nabu.tflite is missing", err)

    def test_one_extra_file_is_refused(self):
        for extra in ("hey_rhasspy.json", "alexa_v0.1.tflite", "README.md", ".gitkeep", "alexa.json.orig"):
            with self.subTest(extra=extra):
                shutil.rmtree(self.tmp / "site", True)
                rc, err = self.guard(self.site(TAG_MWW + [extra]))
                self.assertEqual(rc, 1)
                self.assertIn("wakewords/internal/microwakeword/%s is not a file of the words" % extra, err)

    def test_an_extra_directory_is_refused(self):
        rc, err = self.guard(self.site(TAG_MWW, ["wakewords/internal/microwakeword/okay_nabu.tflite.d"]))
        self.assertEqual(rc, 1)
        self.assertIn("okay_nabu.tflite.d is not a file of the words", err)

    def test_one_name_missing_and_one_extra_file_are_refused(self):
        names = [n for n in TAG_MWW if not n.startswith("stop.")] + ["hey_rhasspy.json", "hey_rhasspy.tflite"]
        rc, err = self.guard(self.site(names))
        self.assertEqual(rc, 1)
        self.assertIn("stop.json is missing", err)

    def test_internal_openwakeword_and_local_are_refused(self):
        for d, words in (("wakewords/internal/openwakeword", "wakewords/internal/openwakeword is in the bundle"),
                         ("local", "local/ is in the bundle")):
            with self.subTest(d=d):
                shutil.rmtree(self.tmp / "site", True)
                rc, err = self.guard(self.site(TAG_MWW, [d]))
                self.assertEqual(rc, 1)
                self.assertIn(words, err)

    def test_r10_empty_downloaded_and_custom_folders_pass(self):
        """R10: the APKBUILD makes wakewords/downloaded/ and wakewords/custom/ (both
        kinds, empty) for the voice service; check_wakewords accepts them."""
        rc, err = self.guard(self.site(TAG_MWW, ["wakewords/" + d for d in EMPTY_DIRS]))
        self.assertEqual((rc, err), (0, ""))

    def test_the_copy_makes_v2_layout_from_the_tags_tree(self):
        """The copy loop over a tree laid out as the tag's wakewords/ (the fixture, or LVA_UPSTREAM's)."""
        files = upstream_wakewords() or (["internal/microwakeword/" + n for n in TAG_MWW] + TAG_WAKEWORDS_OTHER)
        build = self.tmp / "build"
        for f in files:
            path = build / "lva" / "wakewords" / f
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")
        sp = self.tmp / "sp"
        (sp / "sounds").mkdir(parents=True)
        rc, err = self.run_sh(self.copy_sh, build, sp)
        self.assertEqual((rc, err), (0, ""))
        ww = sp / "wakewords"
        self.assertEqual(sorted(p.name for p in (ww / "internal" / "microwakeword").iterdir()), sorted(TAG_MWW))
        for d in EMPTY_DIRS:
            self.assertTrue((ww / d).is_dir(), d)
            self.assertEqual(list((ww / d).iterdir()), [], d)
        self.assertEqual(sorted(p.name for p in ww.iterdir()), ["custom", "downloaded", "internal"])
        self.assertEqual(sorted(p.name for p in (ww / "internal").iterdir()), ["microwakeword"])
        self.assertFalse((sp / "local").exists())


class ApkbuildVoiceBlock(unittest.TestCase):
    """The voice block of the APKBUILD (source= lines, the lva-src install loop, the bundle check), cut out and run."""

    @classmethod
    def setUpClass(cls):
        raw = APKBUILD.read_bytes()
        assert b"\r" not in raw, "CR bytes in the APKBUILD"
        cls.text = raw.decode("utf-8")
        cls.source = cut(cls.text, "source=", '"')
        cls.sources = re.findall(r"^\tlva-src/(\S+)$", cls.source, re.M)
        cls.loop = cut(cls.text, "\tfor _f in peripheral_api.py", "\tdone")
        cls.names = cls.loop.split("; do\n", 1)[0].replace("\\\n", " ").split(" in ", 1)[1].split()
        cls.check = cut(cls.text, '\tset -- "$_lvasp"/linux_voice_assistant-*.dist-info', "\tfi")

    def test_the_new_files_follow_models_and_precede_the_download_module_in_source(self):
        s = self.sources
        self.assertEqual(s[s.index("models.py") + 1:s.index("wake_word_download.py")], NEW_SOURCES)
        self.assertEqual(len(s), len(set(s)))
        self.assertEqual(s[0], "peripheral_api.py")

    def test_every_lva_src_file_is_a_source_and_is_installed(self):
        files = sorted(p.name for p in (DEV / "lva-src").glob("*.py"))
        self.assertEqual(sorted(self.names), sorted(self.sources), "the install loop and source= differ")
        for name in files:
            self.assertIn(name, self.sources, "lva-src/%s is not in source=" % name)
        self.assertEqual(sorted(set(self.sources) - set(files)), sorted(set(NEW_SOURCES) - set(files)) if not set(NEW_SOURCES) <= set(files) else [],
                         "source= names a file that lva-src/ does not have")

    def test_the_wakecheck_files_exist_in_lva_src(self):
        """Depends on part M1 (pipeline_standard.py, pipeline_wake_word_verification.py, wake_word_audio.py)."""
        for name in NEW_SOURCES:
            self.assertTrue((DEV / "lva-src" / name).is_file(), "lva-src/%s does not exist yet" % name)

    def test_libmpv_has_no_install_of_its_own_any_more(self):
        self.assertNotIn("install -Dm644 \"$srcdir\"/libmpv.py", self.text)
        self.assertIn("libmpv.py", self.names)

    def test_the_install_loop_follows_the_contract_table(self):
        for name, dest in LAYOUT.items():
            self.assertIn("\t\t%s) _dest=%s ;;" % (name, dest), self.loop)
        self.assertEqual(self.loop.count(") _dest="), len(LAYOUT) + 1)
        self.assertIn("\t\t*) _dest=$_f ;;", self.loop)

    def test_the_install_loop_runs_as_the_table_says(self):
        names = self.names

        def prepare(tmp):
            (tmp / "src").mkdir(parents=True)
            for n in names:
                (tmp / "src" / n).write_text("# " + n + "\n", encoding="utf-8")
            return ["srcdir=%s" % posix(tmp / "src"), "pkgdir=%s" % posix(tmp / "pkg"),
                    'install() { mkdir -p "$(dirname "$3")" && cp "$2" "$3"; }']

        for tmp in run_snippet_in_shells(self, self.loop, prepare):
            base = tmp / "pkg" / "usr" / "lib" / "linux-voice-assistant" / "lib" / "python3.15" / "site-packages" / "linux_voice_assistant"
            got = sorted(posix(p.relative_to(base)) for p in base.rglob("*") if p.is_file())
            self.assertEqual(got, sorted(LAYOUT.get(n, n) for n in names))
            for n in names:
                self.assertEqual((base / LAYOUT.get(n, n)).read_text(encoding="utf-8"), "# " + n + "\n")

    def test_the_installed_file_guards_pass_on_lva_src(self):
        """package() refuses the package when an installed LVA file still contains a guarded word (the network
        peripheral socket). The port's copy in lva-src/ is what is installed there, comments included, so the
        word must not occur anywhere in it, not even in a comment saying the option is gone."""
        guards = re.findall(r'^\tif grep -q "([^"]+)" "\$pkgdir"/usr/lib/linux-voice-assistant/lib/python3\.15/'
                            r'site-packages/linux_voice_assistant/(\S+); then$', self.text, re.M)
        self.assertIn(("peripheral-host", "__main__.py"), guards)
        for word, installed in guards:
            self.assertRegex(word, r"^[A-Za-z0-9_-]+$")   # a plain word: grep and Python agree
            self.assertNotIn("/", installed)             # top-level files are lva-src/<name> by the layout table
            source = (DEV / "lva-src" / installed).read_text(encoding="utf-8")
            self.assertNotIn(word, source, f"lva-src/{installed} fails the APKBUILD guard on {word!r}")

    def test_the_commit_check_names_v2_2_1_and_finds_its_dist_info_by_glob(self):
        self.assertIn(LVA_COMMIT, self.check)
        self.assertNotIn(OLD_LVA_COMMIT, self.text)
        self.assertNotIn("0.0.0.dist-info", self.text)
        self.assertIn("is not linux-voice-assistant v2.2.1", self.check)
        self.assertIn("PRISTINE linux-voice-assistant v2.2.1\n\t# (%s;" % LVA_COMMIT, self.text)

    def test_the_commit_check_accepts_one_dist_info_at_the_commit_only(self):
        cases = {
            "one at the commit, a version name": ([("linux_voice_assistant-2.2.1", LVA_COMMIT)], True),
            "one at the commit, a dev version": ([("linux_voice_assistant-2.2.2.dev4+gabcdef0", LVA_COMMIT)], True),
            "one at the commit, the old name": ([("linux_voice_assistant-0.0.0", LVA_COMMIT)], True),
            "one at the old commit": ([("linux_voice_assistant-2.0.0", OLD_LVA_COMMIT)], False),
            "two": ([("linux_voice_assistant-2.2.1", LVA_COMMIT), ("linux_voice_assistant-2.0.0", LVA_COMMIT)], False),
            "none": ([], False),
            "no direct_url.json": ([("linux_voice_assistant-2.2.1", None)], False),
        }
        for label, (infos, ok) in cases.items():
            with self.subTest(label):
                def prepare(tmp, infos=infos):
                    site = tmp / "site"
                    site.mkdir(parents=True)
                    (site / "sounds").mkdir()
                    (site / "sounds" / "pipeline_ended_low.flac").write_bytes(b"x")
                    for name, commit in infos:
                        (site / (name + ".dist-info")).mkdir()
                        if commit:
                            (site / (name + ".dist-info") / "direct_url.json").write_text(
                                json.dumps({"url": "x", "vcs_info": {"vcs": "git", "commit_id": commit}}), encoding="utf-8")
                    return ["_lvasp=%s" % posix(site), "error() { :; }", "RES=%s" % posix(tmp / "res")]

                body = "f() {\n" + self.check + "}\nif f; then echo ok > \"$RES\"; else echo no > \"$RES\"; fi\n"
                for tmp in run_snippet_in_shells(self, body, prepare):
                    self.assertEqual((tmp / "res").read_text().strip(), "ok" if ok else "no")


def load_checks():
    spec_set, _ = specifier()
    if spec_set is None:
        raise unittest.SkipTest("no packaging module here")
    spec = importlib.util.spec_from_file_location("voice_venv_checks", CHECKS)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def dist(site, name, version, requires=()):
    info = site / ("%s-%s.dist-info" % (name.replace("-", "_"), version))
    info.mkdir(parents=True)
    body = "Metadata-Version: 2.1\nName: %s\nVersion: %s\n" % (name, version)
    body += "".join("Requires-Dist: %s\n" % r for r in requires)
    (info / "METADATA").write_text(body, encoding="utf-8")


class Checks(unittest.TestCase):
    def setUp(self):
        self.mod = load_checks()
        self.tmp = Path(tempfile.mkdtemp(dir=os.environ.get("BISCUIT_TEST_TMP") or None, prefix="voice-checks-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.venv = self.tmp / "linux-voice-assistant"
        self.site = self.venv / "lib" / "python3.15" / "site-packages"
        self.site.mkdir(parents=True)
        (self.venv / "bin").mkdir()
        (self.venv / "pyvenv.cfg").write_text(
            "home = /usr/bin\ninclude-system-site-packages = true\n"
            "command = /usr/bin/python3 -m venv --system-site-packages /usr/lib/linux-voice-assistant\n")

    def run_check(self, name, *args):
        import io
        import contextlib
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = getattr(self.mod, "cmd_" + name)(*args)
        return rc, err.getvalue()

    def test_buildtools_passes_a_clean_tree(self):
        dist(self.site, "zeroconf", "0.154.0", ["ifaddr>=0.1.7"])
        self.assertEqual(self.run_check("buildtools", str(self.venv))[0], 0)

    def test_buildtools_names_a_tool_and_a_requirer(self):
        dist(self.site, "wheel", "0.48.0")
        dist(self.site, "somelib", "1.0", ["setuptools>=60"])
        dist(self.site, "extralib", "1.0", ["pybind11; extra == 'build'"])
        rc, err = self.run_check("buildtools", str(self.venv))
        self.assertEqual(rc, 1)
        self.assertIn("wheel 0.48.0 is in the venv", err)
        self.assertIn("somelib requires setuptools>=60", err)
        self.assertNotIn("extralib", err)   # an extra nobody asks for does not count
        (self.site / "pkg_resources").mkdir()
        self.assertIn("pkg_resources/ is in site-packages", self.run_check("buildtools", str(self.venv))[1])

    def test_paths_wants_the_final_interpreter_and_no_build_directory(self):
        final = "/usr/lib/linux-voice-assistant"
        (self.venv / "bin" / "linux-voice-assistant").write_text("#!%s/bin/python3\nimport sys\n" % final)
        self.assertEqual(self.run_check("paths", str(self.venv), "/tmp/voice-build", final)[0], 0)
        (self.venv / "bin" / "getmac").write_text("#!/tmp/voice-build/venv/bin/python3\n")
        rc, err = self.run_check("paths", str(self.venv), "/tmp/voice-build", final)
        self.assertEqual(rc, 1)
        self.assertIn("bin/getmac starts with", err)
        self.assertIn("names the build directory", err)

    def test_elf_refuses_the_wrong_machine(self):
        good = b"\x7fELF\x02\x01\x01\x00" + bytes(8) + b"\x03\x00\xb7\x00" + bytes(40)   # e_machine 183: aarch64
        bad = b"\x7fELF\x02\x01\x01\x00" + bytes(8) + b"\x03\x00\x3e\x00" + bytes(40)    # 62: x86-64
        (self.site / "a.so").write_bytes(good)
        self.assertEqual(self.run_check("elf", str(self.venv))[0], 0)
        (self.site / "libtensorflowlite_c.so").write_bytes(bad)
        rc, err = self.run_check("elf", str(self.venv))
        self.assertEqual(rc, 1)
        self.assertIn("libtensorflowlite_c.so is not a 64-bit little-endian aarch64", err)

    def test_options_are_checked_against_the_ports_own_parser(self):
        """The options of lva-src/__main__.py (read with ast, not run) are what --help will define."""
        tree = ast.parse((DEV / "lva-src" / "__main__.py").read_text(encoding="utf-8"))
        defined = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "add_argument":
                defined |= {a.value for a in node.args if isinstance(a, ast.Constant) and str(a.value).startswith("--")}
        self.assertGreater(len(defined), 30)
        help_file = self.tmp / "help.txt"
        help_file.write_text("options:\n" + "\n".join("  %s X" % o for o in sorted(defined)) + "\n", encoding="utf-8")
        args = (str(help_file), str(DEV / "biscuit-voice-assistant.initd"), str(DEV / "biscuit-earcon-map.py"))
        self.assertEqual(self.run_check("options", *args), (0, ""))
        full = help_file.read_text()
        help_file.write_text(full.replace("--wake-input-agc", "--other"), encoding="utf-8")
        rc, err = self.run_check("options", *args)
        self.assertEqual(rc, 1)
        self.assertIn("--wake-input-agc", err)
        # N-1: the start script passes the encryption options in _va_enc lines, checked too.
        for option in ("--enable-encryption", "--encryption-key-file", "--require-encryption"):
            help_file.write_text(full.replace("  %s X" % option, "  --other X"), encoding="utf-8")
            rc, err = self.run_check("options", *args)
            self.assertEqual(rc, 1, option)
            self.assertIn("%s (passed by the start script)" % option, err)


if __name__ == "__main__":
    unittest.main(verbosity=2)
