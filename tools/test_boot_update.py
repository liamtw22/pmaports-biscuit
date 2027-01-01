#!/usr/bin/env python3
"""Host test of biscuit-boot-update: status, sync, save-good, Put back and
Install again. Not packaged.

    python3 -I -B tools/test_boot_update.py [V10_REF]

Run from anywhere inside the repository. Needs git and Python 3; installs
nothing and touches nothing outside a temporary directory (in
$BISCUIT_TEST_TMP when it is set). BOOT_UPDATE_TOOL=<path> runs the cases
against another copy of the tool (for example the cut point's).

Each case builds a small /boot set (boot.img, initramfs, initramfs-extra), two
boot "partitions" as plain files, a firmware store and a state directory in a
temporary directory, points the tool's paths at them, and calls the tool's own
functions. The images are made the way mkinitfs and boot-deploy make them on
the Echo, only small: a kernel with the MediaTek header, a gzip newc initramfs
with init, and an Android boot image whose ramdisk is that initramfs.

The L-6 cases (Put back puts the start-up files back, the status rule,
Install again, the modules warning) build an Echo that started from an image
O, kept O's set (the guard), and installed N (the sync). A power cut is
emulated by stopping the tool before its k-th write (PowerCut), for every k,
and reading the status as after a restart. "Starts consistently" means the
extra in /boot is the one of the set that built boot_a's image: what stage 1
reads at the next start.

The last case loads the settings server's biscuit_system.py, and the boot tool
itself, as they were in V10_REF (default: the commit v1.0.1 was branched
from). v1.0's server and update job read this tool's status during the first
update to v1.0.1, so every status the cases produced must load in v1.0's
boot_status(), and must keep every key v1.0's tool printed for the same
outcome, with the same type.

Prints PASS or FAIL per check; exits 1 if any check failed.
"""
import gzip
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
DEV = os.path.join(REPO, "device", "testing", "device-amazon-biscuit")
TOOL = os.environ.get("BOOT_UPDATE_TOOL") or os.path.join(DEV, "biscuit-boot-update")
V10_REF = sys.argv[1] if len(sys.argv) > 1 else "98c903d"

PAGE = 2048
MTK_MAGIC = 0x58881688
SLOT_SIZE = 1 << 20
ROOT_UUID = "00000000-0000-4000-8000-000000000001"
BOOT_UUID = "00000000-0000-4000-8000-000000000002"
OTHER_UUID = "00000000-0000-4000-8000-000000000003"

failed = []


def ok(cond, what):
    print("%s  %s" % ("PASS" if cond else "FAIL", what))
    if not cond:
        failed.append(what)
    return cond


# ---------------------------------------------------------------------------
# Loading the tool on any host
# ---------------------------------------------------------------------------

def load(path, name):
    """Load a file without a .py suffix as a module. On a host without fcntl
    or without the POSIX signal calls (Windows), stand-ins are given to the
    tool only: flock does nothing, and blocking signals is a no-op."""
    saved = {}
    if importlib.util.find_spec("fcntl") is None:
        fake = types.ModuleType("fcntl")
        fake.LOCK_EX = 2
        fake.flock = lambda f, op: None
        saved["fcntl"] = sys.modules.get("fcntl")
        sys.modules["fcntl"] = fake
    if not hasattr(signal, "pthread_sigmask") or not hasattr(signal, "SIGHUP"):
        fake = types.ModuleType("signal")
        fake.__dict__.update(signal.__dict__)
        fake.SIGHUP = getattr(signal, "SIGHUP", 1)
        fake.SIG_BLOCK, fake.SIG_SETMASK = 0, 2
        fake.pthread_sigmask = lambda how, sigs: set()
        saved["signal"] = sys.modules.get("signal")
        sys.modules["signal"] = fake
    try:
        loader = importlib.machinery.SourceFileLoader(name, path)
        spec = importlib.util.spec_from_loader(name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    if os.name == "nt":
        # Windows cannot open a directory to fsync it, and has no os.sync.
        def write_file(path, data):
            tmp = path + ".tmp"
            with open(tmp, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        mod.write_file = write_file
        if not hasattr(os, "sync"):
            os.sync = lambda: None
    return mod


def git_show(ref, path):
    return subprocess.run(["git", "-C", REPO, "show", "%s:%s" % (ref, path)],
                          capture_output=True, check=True).stdout


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

def newc(entries):
    out = bytearray()
    ino = 100
    for name, mode, data in list(entries) + [("TRAILER!!!", 0, b"")]:
        nb = name.encode() + b"\0"
        out += b"070701" + b"".join(b"%08X" % v for v in (
            ino, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(nb), 0))
        out += nb
        out += b"\0" * ((-len(out)) % 4)
        out += data
        out += b"\0" * ((-len(out)) % 4)
        ino += 1
    return bytes(out)


def gz(data):
    return gzip.compress(data, mtime=0)


def zstd_or_fake(data):
    try:
        from compression import zstd
        return zstd.compress(data)
    except ImportError:
        return b"\x28\xb5\x2f\xfd" + data


def initramfs(marker=b"1"):
    """Stage 1 as mkinitfs writes it on the Echo: lib is a link to usr/lib,
    and the firmware is not in it yet (the tool appends it)."""
    return gz(newc([("usr", 0o40755, b""), ("usr/lib", 0o40755, b""),
                    ("lib", 0o120777, b"usr/lib"),
                    ("init", 0o100755, b"#!/bin/sh\n# stage 1 " + marker + b"\n")]))


def extra(with_init2=True, marker=b"1"):
    files = [("usr", 0o40755, b""), ("usr/bin", 0o40755, b""),
             ("usr/bin/tool", 0o100755, b"stage 2 " + marker + b"\n")]
    if with_init2:
        files.append(("init_2nd.sh", 0o100755, b"#!/bin/sh\n# stage 2 " + marker + b"\n"))
    return gz(newc(files))


def kernel(mtk=True, marker=b"1", release=None):
    """A kernel section: the MediaTek header and a gzip payload. With a
    release, the payload carries the banner the tool reads it from."""
    body = b"kernel image " + marker + b"\n" * 300
    if release is not None:
        body += b"Linux version " + release + b" (user@host) (cc) #1 SMP\n" + b"\n" * 100
    payload = gz(body)
    if not mtk:
        return payload
    hdr = struct.pack("<II", MTK_MAGIC, len(payload)) + b"KERNEL".ljust(32, b"\0")
    return hdr + b"\xff" * (512 - len(hdr)) + payload


def bootimg(kern, ramdisk, root_uuid=ROOT_UUID):
    """An Android boot image as boot-deploy writes it: bootopt still 32-bit,
    as on the Echo, which the tool's build turns to 64."""
    def pad(n):
        return (n + PAGE - 1) // PAGE * PAGE
    h = bytearray(PAGE)
    h[0:8] = b"ANDROID!"
    struct.pack_into("<10I", h, 8, len(kern), 0x40080000, len(ramdisk), 0x45000000,
                     0, 0x40f00000, 0x4e000000, PAGE, 0, 0)
    cmd = ("bootopt=64S3,32N2,32N2 pmos_root_uuid=%s pmos_boot_uuid=%s console=tty0"
           % (root_uuid, BOOT_UUID)).encode()
    h[64:64 + len(cmd)] = cmd
    s = hashlib.sha1()
    for p in (kern, ramdisk, b""):
        s.update(p)
        s.update(struct.pack("<I", len(p)))
    h[576:608] = s.digest() + b"\0" * 12
    return (bytes(h) + kern + b"\0" * (pad(len(kern)) - len(kern))
            + ramdisk + b"\0" * (pad(len(ramdisk)) - len(ramdisk)))


# ---------------------------------------------------------------------------
# A fixture: one Echo's /boot, slots and state
# ---------------------------------------------------------------------------

class Echo:
    def __init__(self, tool, root):
        self.t, self.root = tool, root
        self.boot = os.path.join(root, "boot")
        self.state = os.path.join(root, "state")
        self.run = os.path.join(root, "run")
        self.slots = (os.path.join(root, "boot_a"), os.path.join(root, "boot_b"))
        fw = os.path.join(root, "fwstore")
        for d in (self.boot, self.state, os.path.join(fw, "mediatek")):
            os.makedirs(d)
        for src, _dest in tool.FIRMWARE:
            with open(os.path.join(fw, src), "wb") as f:
                f.write(b"firmware " + src.encode() + b"\n")
        self.mounts = {"ro": False}
        self.remounts = []
        point(tool, root)

    def write_boot(self, kern=None, ramdisk=None, xtra=None, root_uuid=ROOT_UUID, initfs=None):
        ramdisk = initramfs() if ramdisk is None else ramdisk
        files = {"boot.img": bootimg(kernel() if kern is None else kern, ramdisk, root_uuid),
                 "initramfs": ramdisk if initfs is None else initfs,
                 "initramfs-extra": extra() if xtra is None else xtra}
        for name, data in files.items():
            # A new file, not the old one rewritten: on the Echo /boot is its
            # own file system, so a saved copy of a /boot file is never a
            # hard link to it. Here it can be one.
            path = os.path.join(self.boot, name)
            with open(path + ".new", "wb") as f:
                f.write(data)
            os.replace(path + ".new", path)
        return files

    def boot_files(self):
        out = {}
        for name in ("boot.img", "initramfs", "initramfs-extra"):
            with open(os.path.join(self.boot, name), "rb") as f:
                out[name] = f.read()
        return out

    def set_slots(self, image):
        for s in self.slots:
            with open(s, "wb") as f:
                f.write(image + b"\0" * (SLOT_SIZE - len(image)))

    def slot_images(self):
        return [self.t.current(s) for s in self.slots]

    def exists(self, *p):
        return os.path.exists(os.path.join(self.root, *p))


def point(t, root):
    """Every path the tool uses, inside root; the calls that need a real
    Echo (filesystem UUIDs, the /boot mount) answered by the fixture."""
    t.BOOT_IMG = os.path.join(root, "boot", "boot.img")
    t.BOOT_DIR = os.path.join(root, "boot")
    t.SLOTS = (os.path.join(root, "boot_a"), os.path.join(root, "boot_b"))
    t.LEGACY_SLOT = os.path.join(root, "boot_a_x")
    t.FIRMWARE_STORE = os.path.join(root, "fwstore")
    t.STATE_DIR = os.path.join(root, "state")
    t.PREVIOUS = os.path.join(t.STATE_DIR, "boot-previous.img")
    t.RECORD = os.path.join(t.STATE_DIR, "boot-installed.json")
    # build()'s defaults were bound when the tool was loaded.
    t.build.__defaults__ = (t.BOOT_IMG, t.FIRMWARE_STORE, t.FIRMWARE)
    t._uuid_of = lambda mnt: {"/": ROOT_UUID, "/boot": BOOT_UUID}.get(mnt)
    if hasattr(t, "GOOD_DIR"):
        t.GOOD_DIR = os.path.join(t.STATE_DIR, "boot-good")
        t.GOOD_MANIFEST = os.path.join(t.GOOD_DIR, "manifest.json")
        t.SYNC_STATE = os.path.join(t.STATE_DIR, "boot-sync.json")
        t.UNSAFE = os.path.join(t.STATE_DIR, "boot-unsafe")
        t.BOOT_HELD = os.path.join(t.STATE_DIR, "boot-held")
        t.LOCK = os.path.join(t.STATE_DIR, "boot-update.lock")
        t.PKG_RUNDIR = os.path.join(root, "run")
    if hasattr(t, "MODULES_DIR"):
        t.MODULES_DIR = os.path.join(root, "modules")


def bind_mounts(t, echo):
    t.boot_mounted_ro = lambda: echo.mounts["ro"]

    def remount(mode):
        echo.remounts.append(mode)
        echo.mounts["ro"] = mode == "ro"
        return True
    t.remount_boot = remount


def quiet(fn, *a):
    """Call fn, keeping what it prints (the commit hook sends it to a log)."""
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rv = fn(*a)
    return rv, buf.getvalue()


# ---------------------------------------------------------------------------
# The cases
# ---------------------------------------------------------------------------

def main():
    t = load(TOOL, "biscuit_boot_update")
    tmp = tempfile.mkdtemp(prefix="biscuit-boot-update-test-", dir=os.environ.get("BISCUIT_TEST_TMP"))
    statuses = {}
    v10 = load_v10(tmp)

    def fresh(name, installed=True, **boot):
        """An Echo whose slots hold what a good /boot set builds, and then
        /boot changed to **boot (if given)."""
        e = Echo(t, os.path.join(tmp, name))
        bind_mounts(t, e)
        e.write_boot()
        if installed:
            e.set_slots(t.build()[0])
        if boot:
            e.write_boot(**boot)
        return e

    def v10_status(name):
        """What v1.0's tool says about the fixture just made."""
        point(v10["tool"], os.path.join(tmp, name))
        return v10["tool"].status()

    try:
        # (a) the extra is zstd: stage 1 could not unpack it.
        e = fresh("a", xtra=zstd_or_fake(gzip.decompress(extra())))
        st = statuses["a"] = (t.status(), v10_status("a"))
        st = st[0]
        ok(st["ok"] is False and st["safe"] is False and st["differs"] is None
           and "not gzip" in st["error"],
           "(a) zstd initramfs-extra: ok false, safe false, differs null")

        # (b) the extra has no init_2nd.sh.
        e = fresh("b", xtra=extra(with_init2=False))
        st = statuses["b"] = (t.status(), v10_status("b"))
        ok(st[0]["ok"] is False and "init_2nd.sh" in st[0]["error"],
           "(b) initramfs-extra without init_2nd.sh: ok false")

        # (c) boot.img's ramdisk is not /boot/initramfs (two mkinitfs runs).
        e = fresh("c", ramdisk=initramfs(b"2"), initfs=initramfs(b"3"), xtra=extra(marker=b"2"))
        st = statuses["c"] = (t.status(), v10_status("c"))
        ok(st[0]["ok"] is False and "/boot/initramfs" in st[0]["error"],
           "(c) boot.img not built from /boot/initramfs: ok false")

        # (d) the kernel has no MediaTek header (upstream boot-deploy 0.25).
        e = fresh("d", kern=kernel(mtk=False))
        st = statuses["d"] = (t.status(), v10_status("d"))
        ok(st[0]["ok"] is False and "MediaTek" in st[0]["error"],
           "(d) kernel without the MediaTek header: ok false")

        # (e) the good set the slots were built from.
        e = fresh("e")
        st = statuses["e"] = (t.status(), v10_status("e"))
        ok(st[0]["ok"] is True and st[0]["differs"] is False and st[0]["safe"] is True,
           "(e) good set: ok, differs false, safe true")
        e2 = fresh("e2", ramdisk=initramfs(b"2"), xtra=extra(marker=b"2"))
        st = statuses["e2"] = (t.status(), v10_status("e2"))
        ok(st[0]["ok"] is True and st[0]["differs"] is True and st[0]["safe"] is False,
           "(e) a newer good set: ok, differs true, safe false")

        # save-good, as the guard runs it while the slots still match /boot.
        e = fresh("save")
        before = e.boot_files()
        rc, out = quiet(t.main, ["biscuit-boot-update", "save-good"])
        man = t.read_json(t.GOOD_MANIFEST)
        ok(rc == 0 and "saved the /boot set" in out
           and man.get("slot_sha256") == t.sha(e.slot_images()[0])
           and all(man["files"][n] == t.sha(before[n]) for n in before),
           "save-good keeps the /boot set boot_a was built from")
        e.write_boot(ramdisk=initramfs(b"2"), xtra=extra(marker=b"2"))
        rc, out = quiet(t.save_good)
        ok(rc == 0 and "not saving /boot" in out
           and t.read_json(t.GOOD_MANIFEST) == man,
           "save-good does not keep a set the slots were not built from")

        # (f) sync: the new image is refused (its root UUID is not this
        # system's), and the guard had saved the set the slots hold.
        for name, change in (("f", dict(ramdisk=initramfs(b"2"), xtra=extra(marker=b"2"),
                                        root_uuid=OTHER_UUID)),
                             ("f2", dict(xtra=zstd_or_fake(gzip.decompress(extra(marker=b"2")))))):
            e = fresh(name)
            good = e.boot_files()
            slots = e.slot_images()
            quiet(t.save_good)
            e.write_boot(**change)
            e.mounts["ro"] = False          # 05-boot-rw left /boot writable
            rc, out = quiet(t.main, ["biscuit-boot-update", "sync"])
            sync_state = t.read_json(t.SYNC_STATE)
            st = statuses[name] = (t.status(), v10_status(name))
            what = "apply refused" if name == "f" else "status not ok"
            ok(rc == 0 and sync_state.get("result") == "restored"
               and e.boot_files() == good and e.slot_images() == slots
               and e.exists("state", "boot-held") and not e.exists("state", "boot-unsafe")
               and not e.exists("run", "boot-damaged") and not e.exists("run", "boot-unsafe"),
               "(f) sync, %s, saved set: /boot restored byte-identical, slots untouched, "
               "boot-held, no unsafe marker, result restored" % what)
            ok(st[0]["ok"] is True and st[0]["differs"] is False and st[0]["safe"] is True
               and st[0]["held_reason"] and "put back" in st[0]["held_reason"],
               "(f) %s: status afterwards ok, differs false, safe, held_reason" % what)
            ok(e.remounts[-1:] == ["ro"], "(f) %s: /boot remounted read-only after the sync" % what)

        # (g) the same without a saved set.
        e = fresh("g", ramdisk=initramfs(b"2"), xtra=extra(marker=b"2"), root_uuid=OTHER_UUID)
        changed = e.boot_files()
        slots = e.slot_images()
        rc, out = quiet(t.main, ["biscuit-boot-update", "sync"])
        st = statuses["g"] = (t.status(), v10_status("g"))
        ok(rc == 0 and t.read_json(t.SYNC_STATE).get("result") == "unsafe"
           and e.exists("state", "boot-unsafe") and e.exists("run", "boot-damaged")
           and e.exists("run", "boot-unsafe") and e.boot_files() == changed
           and e.slot_images() == slots,
           "(g) sync, apply refused, nothing saved: boot-unsafe and run/boot-damaged, "
           "result unsafe, nothing written")
        ok(st[0]["ok"] is True and st[0]["safe"] is False and st[0]["unsafe_reason"],
           "(g) status afterwards: safe false, unsafe_reason")

        # (h) a Put back stands: sync changes nothing.
        e = fresh("h")
        older = t.build()[0]
        e.write_boot(ramdisk=initramfs(b"2"), xtra=extra(marker=b"2"))
        newer = t.build()[0]
        e.set_slots(older)
        with open(t.PREVIOUS, "wb") as f:
            f.write(older)
        with open(t.RECORD, "w") as f:
            json.dump({"sha256": t.sha(newer), "when": 1, "boot_id": "x",
                       "kernel": t.sections(newer)[0], "previous_kernel": t.sections(older)[0],
                       "rolled_back": {"sha256": t.sha(older), "when": 2}}, f)
        before = e.boot_files()
        rc, out = quiet(t.main, ["biscuit-boot-update", "sync"])
        st = statuses["h"] = (t.status(), v10_status("h"))
        ok(rc == 0 and t.read_json(t.SYNC_STATE).get("result") == "rolled-back"
           and e.slot_images() == [older, older] and e.boot_files() == before
           and not e.exists("state", "boot-unsafe") and not e.exists("state", "boot-held"),
           "(h) rolled back: sync changes nothing")
        ok(st[0]["rolled_back"] is True and st[0]["differs"] is True and st[0]["safe"] is True,
           "(h) status: rolled_back, differs, safe")

        # (i) /boot unchanged since the last sync: skipped, status not even run.
        e = fresh("i")
        rc, out = quiet(t.sync)
        first = t.read_json(t.SYNC_STATE).get("result")
        calls = []
        real = t.status
        t.status = lambda: calls.append(1) or real()
        try:
            rc, out = quiet(t.sync)
        finally:
            t.status = real
        st = statuses["i"] = (t.status(), v10_status("i"))
        ok(first == "in-step" and rc == 0 and not calls and "unchanged since the last sync" in out,
           "(i) unchanged fingerprint: skipped")

        # sync installs a new good image: both slots, previous kept, markers cleared.
        e = fresh("k", ramdisk=initramfs(b"2"), xtra=extra(marker=b"2"))
        old = e.slot_images()[0]
        want = t.build()[0]
        t.mark_unsafe("left over from an earlier commit")
        with open(t.BOOT_HELD, "w") as f:
            f.write("an earlier note\n")
        rc, out = quiet(t.main, ["biscuit-boot-update", "sync"])
        rec = t.read_record()
        st = statuses["k"] = (t.status(), v10_status("k"))
        with open(t.PREVIOUS, "rb") as f:
            prev = f.read()
        ok(rc == 0 and t.read_json(t.SYNC_STATE).get("result") == "in-step"
           and e.slot_images() == [want, want] and prev == old
           and rec.get("sha256") == t.sha(want) and rec.get("previous_sha256") == t.sha(old)
           and not e.exists("state", "boot-unsafe") and not e.exists("run", "boot-damaged")
           and e.exists("run", "boot-verified") and not e.exists("state", "boot-held"),
           "sync with a new good set: both slots written, previous image and its sha256 "
           "kept, markers cleared")
        ok(st[0]["ok"] is True and st[0]["differs"] is False and st[0]["safe"] is True,
           "sync with a new good set: status afterwards ok, differs false, safe")

        # The older layout: nothing is written, status says unsupported.
        e = fresh("u")
        open(t.LEGACY_SLOT, "wb").close()
        rc, out = quiet(t.sync)
        st = statuses["u"] = (t.status(), v10_status("u"))
        ok(st[0]["ok"] is False and st[0]["unsupported"] is True
           and t.read_json(t.SYNC_STATE).get("result") == "unsupported"
           and not e.exists("state", "boot-unsafe"),
           "older layout: unsupported, sync writes nothing and marks nothing")

        # A failed install marked restarting unsafe; the owner then pressed
        # Put back. The next sync (the Check runs it while the mark stands)
        # finds the Put back standing and clears the mark. (l): the guard had
        # saved the older set, so the Put back puts it back and the Put back
        # stands by the second branch of the rule (/boot builds the put-back
        # image). (l2): no saved set, /boot stays newer, the first branch.
        for name in ("l", "l2"):
            e = fresh(name)
            older = e.slot_images()[0]
            older_set = e.boot_files()
            if name == "l":
                quiet(t.save_good)
            with open(t.PREVIOUS, "wb") as f:
                f.write(older)
            e.write_boot(ramdisk=initramfs(b"2"), xtra=extra(marker=b"2"))
            newer = t.build()[0]
            newer_set = e.boot_files()
            e.set_slots(newer)                  # what the failed install left
            with open(t.RECORD, "w") as f:
                json.dump({"sha256": t.sha(newer), "when": 1, "boot_id": "x",
                           "damaged": {"sha256": t.sha(newer), "when": 1, "error": "boot_b: test"}}, f)
            t.mark_unsafe("A boot partition may be damaged: boot_b: test")
            rc, out = quiet(t.main, ["biscuit-boot-update", "rollback"])
            rc2, out2 = quiet(t.main, ["biscuit-boot-update", "sync"])
            st = statuses[name] = (t.status(), v10_status(name))
            st = st[0]
            rolled = t.read_record().get("rolled_back") or {}
            ok(rc == 0 and rc2 == 0 and e.slot_images() == [older, older]
               and t.read_json(t.SYNC_STATE).get("result") == "rolled-back"
               and not e.exists("state", "boot-unsafe") and not e.exists("run", "boot-unsafe")
               and not e.exists("run", "boot-damaged")
               and st["rolled_back"] is True and st["safe"] is True,
               "(%s) after a damaged install and a Put back, sync clears the unsafe mark" % name)
            if name == "l":
                ok(e.boot_files() == older_set and st["differs"] is False
                   and rolled.get("set_restored") is True,
                   "(l) the saved older set is put back: differs false, and the Put back still stands")
            else:
                ok(e.boot_files() == newer_set and st["differs"] is True
                   and rolled.get("set_restored") is False,
                   "(l2) no saved set: /boot stays newer, differs true, the Put back stands as before")

        # A damage record while every slot already holds what /boot builds:
        # sync clears the record as well as the markers.
        e = fresh("m")
        have = e.slot_images()[0]
        with open(t.RECORD, "w") as f:
            json.dump({"sha256": t.sha(have), "when": 1, "boot_id": "x",
                       "damaged": {"sha256": t.sha(have), "when": 1, "error": "read back"}}, f)
        t.mark_unsafe("A boot partition may be damaged: read back")
        rc, out = quiet(t.main, ["biscuit-boot-update", "sync"])
        st = t.status()
        ok(rc == 0 and t.read_json(t.SYNC_STATE).get("result") == "in-step"
           and not t.read_record().get("damaged") and st["safe"] is True
           and not e.exists("state", "boot-unsafe"),
           "damage record with the slots in step: sync clears the record and the markers")

        # Ctrl-C during the sync, /boot already rewritten: restarting is
        # marked unsafe, and the interruption goes on to the caller.
        e = fresh("n", ramdisk=initramfs(b"2"), xtra=extra(marker=b"2"))
        real = t.status

        def interrupted():
            raise KeyboardInterrupt
        t.status = interrupted
        try:
            try:
                quiet(t.sync)
                raised = False
            except KeyboardInterrupt:
                raised = True
        finally:
            t.status = real
        ok(raised and e.exists("state", "boot-unsafe") and e.exists("run", "boot-damaged"),
           "Ctrl-C during the sync: marked unsafe, the interruption is passed on")

        # Two updates before a restart. The first installs N1 and keeps the
        # image the Echo started from (O) as boot-previous.img; the second's
        # guard must not replace O's saved set, which the repair zip puts
        # back with boot-previous.img, and the sync can still put N1's back.
        e = fresh("o")
        o_img = e.slot_images()[0]
        quiet(t.save_good)
        e.write_boot(ramdisk=initramfs(b"2"), xtra=extra(marker=b"2"))
        rc, out = quiet(t.main, ["biscuit-boot-update", "sync"])
        n1_img = t.build()[0]
        n1_set = e.boot_files()
        rc2, out2 = quiet(t.main, ["biscuit-boot-update", "save-good"])
        rec = t.read_record()
        man = t.read_json(t.GOOD_MANIFEST)
        beside = t.read_json(os.path.join(t.GOOD_DIR + "-unbooted", "manifest.json"))
        ok(rc == 0 and rc2 == 0 and e.slot_images() == [n1_img, n1_img]
           and rec.get("previous_sha256") == t.sha(o_img)
           and man.get("slot_sha256") == t.sha(o_img)
           and beside.get("slot_sha256") == t.sha(n1_img),
           "second update before a restart: the previous image's saved set stays, "
           "the new one is kept beside it")
        e.write_boot(ramdisk=initramfs(b"3"), xtra=extra(marker=b"3"), root_uuid=OTHER_UUID)
        e.mounts["ro"] = False
        rc, out = quiet(t.main, ["biscuit-boot-update", "sync"])
        ok(rc == 0 and t.read_json(t.SYNC_STATE).get("result") == "restored"
           and e.boot_files() == n1_set and e.slot_images() == [n1_img, n1_img]
           and t.read_json(t.GOOD_MANIFEST).get("slot_sha256") == t.read_record().get("previous_sha256"),
           "second update refused: the set beside is put back, the repair zip's pair still matches")
        e.write_boot(ramdisk=initramfs(b"4"), xtra=extra(marker=b"4"))
        n2_img = t.build()[0]
        rc, out = quiet(t.main, ["biscuit-boot-update", "sync"])
        ok(rc == 0 and e.slot_images() == [n2_img, n2_img]
           and t.read_record().get("previous_sha256") == t.sha(o_img)
           and t.read_json(t.GOOD_MANIFEST).get("slot_sha256") == t.sha(o_img),
           "second update installed: boot-previous.img and the saved set are both still O's")
        # A restart later, the next update saves over GOOD_DIR as before.
        with open(t.RECORD) as f:
            rec = json.load(f)
        rec["boot_id"] = "an earlier boot"
        with open(t.RECORD, "w") as f:
            json.dump(rec, f)
        rc, out = quiet(t.save_good)
        ok(rc == 0 and t.read_json(t.GOOD_MANIFEST).get("slot_sha256") == t.sha(n2_img)
           and not os.path.exists(t.GOOD_DIR + "-unbooted"),
           "after a restart: save-good replaces the saved set and drops the one beside it")

        l6_cases(t, tmp, statuses, v10_status)
        check_v10(v10, statuses, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("%d check(s) failed" % len(failed) if failed else "all checks passed")
    return 1 if failed else 0


# ---------------------------------------------------------------------------
# L-6: Put back puts the start-up files back; the status rule; Install again;
# the modules warning
# ---------------------------------------------------------------------------

REL_O, REL_N, REL_N2 = b"7.0.0-test-o", b"7.3.5-test-n", b"7.3.7-test-n2"


class PowerCut(BaseException):
    """The power going off: the tool does nothing after this point."""


def cut_before(t, k):
    """Wrap the tool's writers (whole files, slots, kept files) so that the
    k-th write does not happen: PowerCut is raised instead. k = 0 counts only.
    Returns the list of writes asked for and an undo."""
    events = []
    names = [n for n in ("write_file", "write_slot", "keep_file") if hasattr(t, n)]
    orig = {n: getattr(t, n) for n in names}

    def wrap(name, fn):
        def writer(*a, **kw):
            events.append((name, a[1] if name == "keep_file" else a[0]))
            if k and len(events) == k:
                raise PowerCut(events[-1][1])
            return fn(*a, **kw)
        return writer
    for n, fn in orig.items():
        setattr(t, n, wrap(n, fn))

    def undo():
        for n, fn in orig.items():
            setattr(t, n, fn)
    return events, undo


def zip_reads(path):
    """What the boot repair zip's sed lines read from the record: its own
    sha256 and the Put back's (installer/zip/boot-repair/update-binary)."""
    import re
    with open(path) as f:
        line = f.read().splitlines()[0]
    own = line.replace('"rolled_back": {"sha256"', '"rolled_back": {"x"').replace(
        '"damaged": {"sha256"', '"damaged": {"x"')
    m1 = re.match(r'.*"sha256": "([0-9a-f]*)".*', own)
    m2 = re.match(r'.*"rolled_back": \{"sha256": "([0-9a-f]*)".*', line)
    return (m1.group(1) if m1 else None, m2.group(1) if m2 else None)


def l6_cases(t, tmp, statuses, v10_status):
    real_boot_id = t.boot_id
    t.boot_id = lambda: "boot-1"
    try:
        _l6_cases(t, tmp, statuses, v10_status)
    finally:
        t.boot_id = real_boot_id


def _l6_cases(t, tmp, statuses, v10_status):
    def case(what, fn):
        """Run one case; an exception is a FAIL (the cut point's tool lacks
        the functions some cases call)."""
        try:
            fn()
        except PowerCut:
            raise
        except Exception as err:                 # noqa: BLE001 - reported
            ok(False, "%s: raised %s: %s" % (what, type(err).__name__, err))

    def modules(e, *releases, order=True):
        for rel in releases:
            d = os.path.join(e.root, "modules", rel.decode())
            os.makedirs(d, exist_ok=True)
            if order:
                with open(os.path.join(d, "modules.order"), "w") as f:
                    f.write("kernel/drivers/test.ko\n")

    def updated(name, saved=True, mods=(REL_O, REL_N), rel_o=REL_O):
        """An Echo that started from O, kept O's /boot set (the guard's
        save-good, unless saved is false), then had N written to /boot by
        an update, and the sync installed N."""
        e = Echo(t, os.path.join(tmp, name))
        bind_mounts(t, e)
        modules(e, *mods)
        e.write_boot(kern=kernel(marker=b"o", release=rel_o))
        o_img = t.build()[0]
        e.set_slots(o_img)
        o_set = e.boot_files()
        if saved:
            quiet(t.save_good)
        e.write_boot(kern=kernel(marker=b"n", release=REL_N), ramdisk=initramfs(b"n"),
                     xtra=extra(marker=b"n"))
        n_img = t.build()[0]
        n_set = e.boot_files()
        rc, out = quiet(t.main, ["biscuit-boot-update", "sync"])
        if not (rc == 0 and e.slot_images() == [n_img, n_img]):
            raise AssertionError("the fixture's update did not install N: " + out[-300:])
        return types.SimpleNamespace(e=e, name=name, o_img=o_img, o_set=o_set, n_img=n_img, n_set=n_set)

    def put_back(s):
        return quiet(t.main, ["biscuit-boot-update", "rollback"])

    def install(s):
        return quiet(t.main, ["biscuit-boot-update", "apply"])

    def newer(s):
        return os.path.join(t.STATE_DIR, "boot-good-newer")

    def starts_consistently(s):
        """At the next start, boot_a's stage 1 reads /boot's extra: is it
        the one of the set that built boot_a's image?"""
        a = s.e.slot_images()[0]
        x = s.e.boot_files()["initramfs-extra"]
        return (a == s.o_img and x == s.o_set["initramfs-extra"]) or (
            a == s.n_img and x == s.n_set["initramfs-extra"])

    # (a) A matching saved set: both slots and /boot become O's.
    def a():
        s = updated("L6a")
        s.e.mounts["ro"] = True
        rc, out = put_back(s)
        rec = t.read_record()
        rolled = rec.get("rolled_back") or {}
        st = statuses["L6a"] = (t.status(), v10_status("L6a"))
        st = st[0]
        ok(rc == 0 and s.e.slot_images() == [s.o_img, s.o_img] and s.e.boot_files() == s.o_set
           and rolled.get("set_restored") is True and rolled.get("newer_saved") is True
           and "put back the start-up files the previous image was built from" in out,
           "L6 (a) Put back with O's saved set: both slots and /boot are O's, set_restored, newer_saved")
        ok(st["ok"] is True and st["rolled_back"] is True and st["differs"] is False
           and st["safe"] is True and st.get("install_again", "absent") is None,
           "L6 (a) status afterwards: rolled_back true, differs false, safe true, install_again null")
        man = t.read_json(os.path.join(newer(s), "manifest.json"))
        kept = {}
        for n in s.n_set:
            with open(os.path.join(newer(s), n), "rb") as f:
                kept[n] = f.read()
        ok(man.get("slot_sha256") == t.sha(s.n_img) and kept == s.n_set,
           "L6 (a) N's set is kept in boot-good-newer, its manifest naming N")
        ok(s.e.remounts[-2:] == ["rw", "ro"] and s.e.mounts["ro"] is True,
           "L6 (a) /boot opened for the restore and read-only again afterwards")
        ok(zip_reads(t.RECORD) == (t.sha(s.n_img), t.sha(s.o_img)),
           "L6 (a) the repair zip's sed lines still read the record's image (N) and the Put back's (O)")
        ok(t.read_json(t.GOOD_MANIFEST).get("slot_sha256") == t.sha(s.o_img),
           "L6 (a) boot-good still holds O's set, the pair of boot-previous.img")
        rc, out = quiet(t.save_good)
        ok(rc == 0 and "a Put back stands" in out
           and t.read_json(t.GOOD_MANIFEST).get("slot_sha256") == t.sha(s.o_img),
           "L6 (a) save-good keeps skipping while the Put back stands")
        rc, out = quiet(t.main, ["biscuit-boot-update", "sync"])
        ok(rc == 0 and t.read_json(t.SYNC_STATE).get("result") == "rolled-back"
           and s.e.boot_files() == s.o_set and s.e.slot_images() == [s.o_img, s.o_img],
           "L6 (a) the commit hook's sync leaves the Put back alone")
    case("L6 (a)", a)

    # (b) No saved set: the slots only, as before L-6.
    def b():
        s = updated("L6b", saved=False)
        rc, out = put_back(s)
        rolled = t.read_record().get("rolled_back") or {}
        st = statuses["L6b"] = (t.status(), v10_status("L6b"))
        st = st[0]
        ok(rc == 0 and s.e.slot_images() == [s.o_img, s.o_img] and s.e.boot_files() == s.n_set
           and rolled.get("set_restored") is False
           and "no saved set; the start-up files in /boot stay as they are" in out,
           "L6 (b) no saved set: slots O, /boot stays N's, set_restored false, says so")
        ok(st["rolled_back"] is True and st["differs"] is True and st["safe"] is True
           and st.get("install_again", "absent") is None,
           "L6 (b) status: rolled_back true (first branch), differs true, install_again null")
    case("L6 (b)", b)

    # (c) A damaged saved set, or one of another image, is not put back.
    def c():
        for name, spoil in (("L6c", "file"), ("L6c2", "manifest")):
            s = updated(name)
            if spoil == "file":
                with open(os.path.join(t.GOOD_DIR, "initramfs"), "ab") as f:
                    f.write(b"x")
            else:
                man = t.read_json(t.GOOD_MANIFEST)
                man["slot_sha256"] = "0" * 64
                with open(t.GOOD_MANIFEST, "w") as f:
                    json.dump(man, f)
            rc, out = put_back(s)
            rolled = t.read_record().get("rolled_back") or {}
            ok(rc == 0 and s.e.slot_images() == [s.o_img, s.o_img] and s.e.boot_files() == s.n_set
               and rolled.get("set_restored") is False and "no saved set" in out,
               "L6 (c) a saved set with a %s that does not match is refused: /boot untouched"
               % ("damaged file" if spoil == "file" else "manifest of another image"))
    case("L6 (c)", c)

    # (d) A power cut at every write of a Put back. Read as after a restart.
    def d():
        s = updated("L6d-count")
        events, undo = cut_before(t, 0)
        try:
            put_back(s)
        finally:
            undo()
        total = len(events)
        kinds = [os.path.basename(str(x[1])) for x in events]
        bad, inconsistent = [], []
        boot_writes = [i for i, x in enumerate(events, 1)
                       if x[0] == "write_file" and os.path.dirname(x[1]) == t.BOOT_DIR]
        first_boot_file, last_boot_file = boot_writes[0], boot_writes[-1]
        for k in range(1, total + 1):
            s = updated("L6d-%d" % k)
            events, undo = cut_before(t, k)
            try:
                put_back(s)
                bad.append("%d: no cut" % k)
            except PowerCut:
                pass
            finally:
                undo()
            t.boot_id = lambda: "after-a-cut"
            try:
                st = t.status()
            finally:
                t.boot_id = lambda: "boot-1"
            if st.get("safe") and not starts_consistently(s):
                bad.append("%d (before %s): safe, but the next start mixes two sets" % (k, kinds[k - 1]))
            if first_boot_file < k <= last_boot_file and st.get("safe"):
                bad.append("%d (before %s): an interrupted restore reads safe" % (k, kinds[k - 1]))
            if k == first_boot_file + 1 and not (st.get("ok") and st.get("differs") is True
                                                 and st.get("safe") is False):
                bad.append("%d: after the first restored file, not 'differs, not safe'" % k)
            if not starts_consistently(s):
                inconsistent.append("before %s" % kinds[k - 1])
        for p in bad:
            print("      " + p)
        ok(not bad and total >= 8,
           "L6 (d) a power cut before each of the %d writes of a Put back (%s): never safe when the next start "
           "would mix two sets, never safe while the restore is cut short, and 'differs, not safe' after its "
           "first file" % (total, ", ".join(kinds)))
        print("      (cut points whose next start mixes O's stage 1 with N's extra, reported not safe, as "
              "v1.0.1's Put back leaves it for good: %s)" % ("; ".join(inconsistent) or "none"))
    case("L6 (d)", d)

    # (e) Put back twice: the second changes nothing.
    def e_():
        s = updated("L6e")
        put_back(s)
        rec = t.read_record()
        files = s.e.boot_files()
        man = t.read_json(os.path.join(newer(s), "manifest.json"))
        rc, out = put_back(s)
        ok(rc == 0 and "already holds" in out and t.read_record() == rec and s.e.boot_files() == files
           and t.read_json(os.path.join(newer(s), "manifest.json")) == man,
           "L6 (e) a second Put back changes nothing: record, /boot and the kept newer set as they were")
    case("L6 (e)", e_)

    # After a power cut inside a Put back, what follows it: Put back again,
    # Install, or the next commit hook's sync. Beyond 3.7 (report F3).
    def part_way():
        s = updated("L6pw-count")
        events, undo = cut_before(t, 0)
        try:
            put_back(s)
        finally:
            undo()
        total = len(events)
        kinds = [os.path.basename(str(x[1])) for x in events]
        bad = {"put back": [], "install": [], "sync": []}
        for then in bad:
            for k in range(1, total + 1):
                s = updated("L6pw-%s-%d" % (then[0], k))
                events, undo = cut_before(t, k)
                try:
                    put_back(s)
                    bad[then].append("%d: no cut" % k)
                except PowerCut:
                    pass
                finally:
                    undo()
                t.boot_id = lambda: "after-a-cut"
                try:
                    events, undo = cut_before(t, 0)
                    try:
                        if then == "put back":
                            rc, out = put_back(s)
                        elif then == "install":
                            rc, out = install(s)
                        else:
                            rc, out = quiet(t.main, ["biscuit-boot-update", "sync"])
                    finally:
                        undo()
                    st = t.status()
                finally:
                    t.boot_id = lambda: "boot-1"
                where = "%d (before %s)" % (k, kinds[k - 1])
                to_boot = [os.path.basename(x[1]) for x in events
                           if x[0] == "write_file" and os.path.dirname(x[1]) == t.BOOT_DIR]
                if rc != 0:
                    bad[then].append("%s: exit %s: %s" % (where, rc, out.strip()[-160:]))
                if st.get("safe") and not starts_consistently(s):
                    bad[then].append("%s: safe, but the next start mixes two sets" % where)
                if then == "put back":
                    rolled = t.record_rolled(t.read_record())
                    if not (s.e.slot_images() == [s.o_img, s.o_img] and s.e.boot_files() == s.o_set
                            and rolled.get("set_restored") and st.get("rolled_back") and st.get("safe")):
                        bad[then].append("%s: not a whole Put back (slots O, O's set, recorded, safe)" % where)
                elif then == "install" and not (starts_consistently(s) and st.get("safe")):
                    bad[then].append("%s: Install leaves a start that mixes two sets, or not safe" % where)
                if then != "put back" and s.e.slot_images()[0] == s.n_img and s.e.boot_files() != s.n_set:
                    bad[then].append("%s: N installed beside start-up files that are not N's" % where)
                if (s.e.slot_images()[0] == s.n_img and "initramfs-extra" in to_boot
                        and to_boot[-1] != "initramfs-extra"):
                    bad[then].append("%s: N's extra was not the last file written to /boot" % where)
        for then, lines in bad.items():
            for p in lines:
                print("      %s: %s" % (then, p))
            ok(not lines and total >= 8,
               "L6 after a power cut before each of the %d writes of a Put back, %s %s" % (
                   total, then, {"put back": "again finishes it: slots O, O's set, recorded, safe",
                                 "install": "leaves a start that does not mix two sets, and safe",
                                 "sync": "is never safe while the next start mixes two sets, and installs N "
                                         "only with N's set"}[then]))

        # Slots that hold boot-previous.img for another reason still get
        # "already holds", with nothing written: an install refused after
        # every slot was put back as it was (boot-previous.img then is the
        # image the slots hold), and slots written outside the tool.
        s = updated("L6pwg1")
        e = s.e
        e.write_boot(kern=kernel(marker=b"m", release=REL_N2), ramdisk=initramfs(b"m"), xtra=extra(marker=b"m"))
        m_set = e.boot_files()
        real, calls = t.write_slot, []

        def first_fails(slot, image):
            calls.append(slot)
            return False if len(calls) == 1 else real(slot, image)
        t.write_slot = first_fails
        t.boot_id = lambda: "boot-2"              # N has started: the install keeps N as the image to put back
        try:
            rc1, out1 = install(s)
            rec = t.read_record()
            rc2, out2 = put_back(s)
        finally:
            t.write_slot = real
            t.boot_id = lambda: "boot-1"
        with open(t.PREVIOUS, "rb") as f:
            prev = f.read()
        first = (rc1 == t.EXIT_REFUSED and e.slot_images() == [s.n_img, s.n_img] and prev == s.n_img
                 and rc2 == 0 and "already holds" in out2 and t.read_record() == rec
                 and e.boot_files() == m_set)
        s2 = updated("L6pwg2")
        s2.e.set_slots(s2.o_img)
        rec2 = t.read_record()
        rc3, out3 = put_back(s2)
        ok(first and rc3 == 0 and "already holds" in out3 and t.read_record() == rec2
           and s2.e.boot_files() == s2.n_set,
           "L6 Put back still answers 'already holds' and writes nothing when the slots hold "
           "boot-previous.img after a refused install, or were written outside the tool")
    case("L6 part-way Put back", part_way)

    # (f) Put back after a second update before a restart: O's set comes back
    # from boot-good, not N1's from boot-good-unbooted.
    def f():
        s = updated("L6f")
        n1_img, n1_set = s.n_img, s.n_set
        quiet(t.main, ["biscuit-boot-update", "save-good"])
        s.e.write_boot(kern=kernel(marker=b"n2", release=REL_N2), ramdisk=initramfs(b"n2"),
                       xtra=extra(marker=b"n2"))
        n2_img, n2_set = t.build()[0], s.e.boot_files()
        modules(s.e, REL_N2)
        rc0, _ = quiet(t.main, ["biscuit-boot-update", "sync"])
        beside = t.read_json(os.path.join(t.GOOD_DIR + "-unbooted", "manifest.json"))
        rc, out = put_back(s)
        st = t.status()
        ok(rc0 == 0 and rc == 0 and s.e.slot_images() == [s.o_img, s.o_img] and s.e.boot_files() == s.o_set
           and beside.get("slot_sha256") == t.sha(n1_img)
           and t.read_json(os.path.join(t.GOOD_DIR + "-unbooted", "manifest.json")) == beside
           and t.read_json(os.path.join(newer(s), "manifest.json")).get("slot_sha256") == t.sha(n2_img)
           and st["rolled_back"] is True and st["safe"] is True,
           "L6 (f) after two updates before a restart, Put back restores O's set (boot-good), keeps N2's "
           "as the newer, and leaves N1's set beside")
        rc, out = install(s)
        ok(rc == 0 and s.e.slot_images() == [n2_img, n2_img] and s.e.boot_files() == n2_set
           and n1_set != n2_set,
           "L6 (f) Install again then installs N2 with N2's set")
    case("L6 (f)", f)

    # (g) Install again: the newer set back, then the install; refused without it.
    def g():
        s = updated("L6g")
        put_back(s)
        s.e.mounts["ro"] = True
        rc, out = install(s)
        rec = t.read_record()
        st = t.status()
        with open(t.PREVIOUS, "rb") as fh:
            prev = fh.read()
        ok(rc == 0 and s.e.slot_images() == [s.n_img, s.n_img] and s.e.boot_files() == s.n_set
           and rec.get("sha256") == t.sha(s.n_img) and "rolled_back" not in rec
           and rec.get("previous_sha256") == t.sha(s.o_img) and prev == s.o_img
           and not os.path.exists(newer(s)) and "put back the start-up files of the newer image" in out,
           "L6 (g) Install again puts N's set back, installs N, keeps O as the image to put back, "
           "drops boot-good-newer")
        ok(st["ok"] is True and st["differs"] is False and st["rolled_back"] is False and st["safe"] is True
           and s.e.mounts["ro"] is True
           and t.read_json(t.GOOD_MANIFEST).get("slot_sha256") == t.sha(s.o_img),
           "L6 (g) afterwards in step, /boot read-only again, boot-good still O's (the repair zip's pair)")
        rc, out = put_back(s)
        rc2, out2 = install(s)
        ok(rc == 0 and rc2 == 0 and s.e.slot_images() == [s.n_img, s.n_img] and s.e.boot_files() == s.n_set,
           "L6 (g) Put back and Install again a second time")
        for name, spoil in (("L6g-none", "none"), ("L6g-damaged", "damaged"), ("L6g-other", "other"),
                            ("L6g-lying", "lying")):
            s = updated(name)
            put_back(s)
            d = newer(s)
            if spoil == "none":
                t.drop_good(d)
            elif spoil == "damaged":
                with open(os.path.join(d, "boot.img"), "ab") as fh:
                    fh.write(b"x")
            elif spoil == "other":
                man = t.read_json(os.path.join(d, "manifest.json"))
                man["slot_sha256"] = "0" * 64
                with open(os.path.join(d, "manifest.json"), "w") as fh:
                    json.dump(man, fh)
            else:
                # A set that names N but whose files are O's: it must never
                # bring the older image back as "the newer" one.
                files = {}
                for n in s.o_set:
                    with open(os.path.join(d, n), "wb") as fh:
                        fh.write(s.o_set[n])
                    files[n] = t.sha(s.o_set[n])
                with open(os.path.join(d, "manifest.json"), "w") as fh:
                    json.dump({"slot_sha256": t.sha(s.n_img), "files": files, "when": 1}, fh)
            st = t.status()
            if spoil == "none":
                statuses["L6g-refused"] = (st, v10_status(name))
            before = (s.e.slot_images(), s.e.boot_files(), t.read_record())
            rc, out = install(s)
            ok(st.get("install_again") == "newer files not saved" and rc == t.EXIT_REFUSED
               and "newer files not saved" in out
               and (s.e.slot_images(), s.e.boot_files(), t.read_record()) == before,
               "L6 (g) Install again with the newer set %s: install_again \"newer files not saved\", "
               "refused (exit 3), nothing written" % {
                   "none": "not kept", "damaged": "damaged", "other": "naming another image",
                   "lying": "naming N but holding O's files"}[spoil])
    case("L6 (g)", g)

    # A power cut at every write of Install again.
    def g_cuts():
        def put_backed(name):
            s = updated(name)
            rc, out = put_back(s)
            if rc != 0:
                raise AssertionError("Put back failed: " + out[-300:])
            return s
        s = put_backed("L6gc-count")
        events, undo = cut_before(t, 0)
        try:
            install(s)
        finally:
            undo()
        total = len(events)
        kinds = [os.path.basename(str(x[1])) for x in events]
        extra_at = kinds.index("initramfs-extra") + 1
        bad, mixed, prev_moved = [], [], []
        for k in range(1, total + 1):
            s = put_backed("L6gc-%d" % k)
            events, undo = cut_before(t, k)
            try:
                install(s)
                bad.append("%d: no cut" % k)
            except PowerCut:
                pass
            finally:
                undo()
            # As after the restart a power cut is: a new boot, for the status
            # and for the recovery below.
            t.boot_id = lambda: "after-a-cut"
            st = t.status()
            if k <= extra_at and not starts_consistently(s):
                bad.append("%d (before %s): the next start mixes two sets" % (k, kinds[k - 1]))
            if st.get("safe") and not starts_consistently(s):
                bad.append("%d (before %s): safe, but the next start mixes two sets" % (k, kinds[k - 1]))
            if k == 2 and st.get("safe"):
                bad.append("2: a cut after the first file reads safe")
            if not starts_consistently(s):
                mixed.append("before %s" % kinds[k - 1])
            # Recovery: the commit hook's sync, then Install again.
            quiet(t.main, ["biscuit-boot-update", "sync"])
            rc, out = install(s)
            t.boot_id = lambda: "boot-1"
            if not (s.e.slot_images() == [s.n_img, s.n_img] and s.e.boot_files() == s.n_set):
                bad.append("%d: sync and Install afterwards did not end with N and N's set (rc %s)" % (k, rc))
            with open(t.PREVIOUS, "rb") as fh:
                if fh.read() != s.o_img:
                    prev_moved.append("before %s" % kinds[k - 1])
        for p in bad:
            print("      " + p)
        ok(not bad and total >= 6,
           "L6 (g) a power cut before each of the %d writes of Install again (%s): no cut before the extra "
           "makes the next start mix two sets; not safe after the first file; never safe when the next start "
           "would mix, a standing Put back's record or not; a sync and Install afterwards end with N and N's set"
           % (total, ", ".join(kinds)))
        print("      (cut points whose next start mixes O's stage 1 with N's extra: %s; the status there "
              "is not safe)" % ("; ".join(mixed) or "none"))
        print("      (cut points after which the recovering install kept boot_a's N, which had started, as the "
              "image to put back instead of O: %s)" % ("; ".join(prev_moved) or "none"))

        # The specification's order, the extra first, for comparison.
        s = put_backed("L6gc-spec-order")
        saved_order = t.NEWER_ORDER
        t.NEWER_ORDER = ("initramfs-extra", "initramfs", "boot.img")
        events, undo = cut_before(t, 2)
        try:
            install(s)
        except PowerCut:
            pass
        finally:
            undo()
            t.NEWER_ORDER = saved_order
        st = t.status()
        ok(st.get("safe") is True and not starts_consistently(s),
           "L6 (g) why the extra goes last: with the extra first, a cut after it reads safe while the next "
           "start would pair O's stage 1 with N's extra")
    case("L6 (g) cuts", g_cuts)

    # Every new step under the lock and with termination signals held off.
    def masked():
        s = updated("L6m")
        depth, locks, writes = [0], [], []
        sig, fc = t.signal, t.fcntl
        real_mask, real_flock = sig.pthread_sigmask, fc.flock

        def mask(how, sigs):
            if how == sig.SIG_BLOCK:
                depth[0] += 1
            elif how == sig.SIG_SETMASK:
                depth[0] -= 1
            return set()

        def flock(f, op):
            locks.append(op)
        names = [n for n in ("write_file", "write_slot", "keep_file")]
        inner = {n: getattr(t, n) for n in names}

        def watch(name):
            def w(*a, **kw):
                target = a[1] if name == "keep_file" else a[0]
                writes.append((verb[0], target, depth[0] > 0, bool(locks)))
                return inner[name](*a, **kw)
            return w
        verb = [""]
        sig.pthread_sigmask, fc.flock = mask, flock
        for n in names:
            setattr(t, n, watch(n))
        try:
            for v in ("rollback", "apply"):
                verb[0] = v
                del locks[:]
                rc, out = quiet(t.main, ["biscuit-boot-update", v])
                if rc != 0:
                    raise AssertionError("%s exit %d: %s" % (v, rc, out[-300:]))
        finally:
            sig.pthread_sigmask, fc.flock = real_mask, real_flock
            for n in names:
                setattr(t, n, inner[n])
        outside = ["%s %s" % (v, os.path.basename(str(p))) for v, p, m, l in writes
                   if not (m and l) and p != t.PREVIOUS]
        prev_outside = [v for v, p, m, l in writes if p == t.PREVIOUS and not m]
        for p in outside:
            print("      " + p)
        ok(not outside and len(writes) >= 12 and depth[0] == 0,
           "L6 every write of Put back and Install again (%d) is under the lock with termination signals "
           "held off (boot-previous.img, written by apply before its mask as before L-6: %s)"
           % (len(writes), ", ".join(prev_outside) or "not written"))
    case("L6 lock and mask", masked)

    # The newer set is hard links where the file system allows, else copies.
    def links():
        s = updated("L6k")
        rec = t.read_record()
        quiet(t.save_newer, rec)
        d = newer(s)
        linked = all(os.path.samefile(os.path.join(d, n), os.path.join(t.BOOT_DIR, n)) for n in s.n_set)
        t.drop_good(d)
        real_link = t.os.link

        def no_link(a, b):
            raise OSError(18, "Invalid cross-device link")
        t.os.link = no_link
        try:
            rc, out = quiet(t.save_newer, rec)
        finally:
            t.os.link = real_link
        copies = {}
        for n in s.n_set:
            with open(os.path.join(d, n), "rb") as fh:
                copies[n] = fh.read()
        ok(linked and rc is True and copies == s.n_set
           and not any(os.path.samefile(os.path.join(d, n), os.path.join(t.BOOT_DIR, n)) for n in s.n_set)
           and t.saved_set_for(d, t.sha(s.n_img)) is not None,
           "L6 the newer set is hard-linked where the file system allows it, copied where it does not "
           "(as on the Echo, /boot being its own file system), and whole either way")
    case("L6 links", links)

    # An update after a Put back, and one refused after it.
    def later():
        s = updated("L6u")
        put_back(s)
        rc, out = quiet(t.main, ["biscuit-boot-update", "save-good"])
        s.e.write_boot(kern=kernel(marker=b"n2", release=REL_N2), ramdisk=initramfs(b"n2"),
                       xtra=extra(marker=b"n2"))
        n2_img = t.build()[0]
        rc2, out2 = quiet(t.main, ["biscuit-boot-update", "sync"])
        rec = t.read_record()
        ok(rc == 0 and "a Put back stands" in out and rc2 == 0 and s.e.slot_images() == [n2_img, n2_img]
           and rec.get("previous_sha256") == t.sha(s.o_img)
           and t.read_json(t.GOOD_MANIFEST).get("slot_sha256") == t.sha(s.o_img)
           and not os.path.exists(newer(s)),
           "L6 a newer update after a Put back: the guard keeps O's set, the sync installs N2, O stays the "
           "image to put back, boot-good-newer (N's) is dropped")
        s = updated("L6u2")
        put_back(s)
        s.e.write_boot(kern=kernel(marker=b"n2", release=REL_N2), ramdisk=initramfs(b"n2"),
                       xtra=extra(marker=b"n2"), root_uuid=OTHER_UUID)
        rc, out = quiet(t.main, ["biscuit-boot-update", "sync"])
        st = t.status()
        ok(rc == 0 and t.read_json(t.SYNC_STATE).get("result") == "restored"
           and s.e.boot_files() == s.o_set and s.e.slot_images() == [s.o_img, s.o_img]
           and st["rolled_back"] is True and st["safe"] is True,
           "L6 an update refused after a Put back: the sync puts O's set back and the Put back stands")
    case("L6 later updates", later)

    # E: modules_missing.
    def e1():
        s = updated("L6E1", mods=(REL_N,))
        st = statuses["L6E1"] = (t.status(), v10_status("L6E1"))
        st = st[0]
        rc, out = put_back(s)
        lines = out.splitlines()
        warn = "the previous kernel's modules are not on this Echo: Wi-Fi will not start after the restart"
        ok(st["rollback"].get("modules_missing") is True and rc == 0
           and s.e.slot_images() == [s.o_img, s.o_img] and s.e.boot_files() == s.o_set
           and warn in lines and lines.index(warn) == 0,
           "L6 (E1) modules_missing true when /lib/modules has no set for O's release: Put back says so "
           "first and still completes")
        s = updated("L6E1b", mods=(REL_N,))
        modules(s.e, REL_O, order=False)
        ok(t.status()["rollback"].get("modules_missing") is True,
           "L6 (E1) a directory for O's release without modules.order counts as missing")
    case("L6 (E1)", e1)

    def e2():
        s = updated("L6E2")
        st = statuses["L6E2"] = (t.status(), v10_status("L6E2"))
        rc, out = put_back(s)
        ok(st[0]["rollback"].get("modules_missing") is False and rc == 0
           and "modules are not on this Echo" not in out,
           "L6 (E2) modules_missing false when O's set is in /lib/modules: no warning")
        # The image to put back has no banner, or no image is kept.
        e = Echo(t, os.path.join(tmp, "L6E2-null"))
        bind_mounts(t, e)
        e.write_boot()
        e.set_slots(t.build()[0])
        with open(t.PREVIOUS, "wb") as fh:
            fh.write(t.build()[0])
        st1 = t.status()["rollback"].get("modules_missing", "absent")
        os.remove(t.PREVIOUS)
        st2 = t.status()["rollback"]
        ok(st1 is None and st2.get("modules_missing", "absent") is None and st2["available"] is False,
           "L6 (E2) modules_missing null when the kernel's release cannot be read, and when nothing is kept")
        # A status that is not ok still says it (rollback_info() without a build).
        s = updated("L6E2-err", mods=(REL_N,))
        s.e.write_boot(xtra=zstd_or_fake(gzip.decompress(extra())))
        st = statuses["L6E2-err"] = (t.status(), v10_status("L6E2-err"))
        ok(st[0]["ok"] is False and st[0]["rollback"].get("modules_missing") is True,
           "L6 (E2) a status that is not ok carries modules_missing too")
    case("L6 (E2)", e2)

    def banner():
        def img(payload, mtk=True):
            z = gz(payload)
            k = (struct.pack("<II", MTK_MAGIC, len(z)) + b"KERNEL".ljust(32, b"\0"))
            k = (k + b"\xff" * (512 - len(k)) + z) if mtk else z
            return bootimg(k, initramfs())
        b = b"Linux version 7.3.7-x (user@host) (cc) #1\n"
        split = b"\0" * ((1 << 20) - 10) + b
        cases = [
            ("at the start", img(b), "7.3.7-x"),
            ("without the MediaTek header", img(b, mtk=False), "7.3.7-x"),
            ("split across a 1 MiB step", img(split), "7.3.7-x"),
            ("after a format string", img(b"Linux version %s (%s)\n" + b), "7.3.7-x"),
            ("with a / in the release", img(b"Linux version 7.3/../x (u@h)\n"), None),
            ("absent", img(b"no banner here\n"), None),
            ("not gzip", bootimg(b"\0" * 600, initramfs()), None),
            ("truncated", None, None),
            ("past 64 MiB", img(b"\0" * (65 << 20) + b), None),
        ]
        # 64 KiB that does not compress, then the banner: half the stream
        # ends well before it.
        noise = b"".join(hashlib.sha256(struct.pack("<I", i)).digest() for i in range(2048))
        whole = gz(noise + b)
        cases[7] = ("truncated", bootimg(whole[:len(whole) // 2], initramfs()), None)
        wrong = [n for n, im, want in cases if t.kernel_release(im) != want]
        ok(not wrong, "L6 kernel_release reads the banner: %s%s"
           % (", ".join(n for n, _, _ in cases), (" - wrong: " + ", ".join(wrong)) if wrong else ""))
    case("L6 kernel_release", banner)

    # r350 boot check, finding 1: a restoring Put back stands only while /boot
    # builds the put-back image. Install again's own files in /boot (N's)
    # beside the put-back slots (O's) is a start that mixes two sets.
    def fix1_cuts():
        def put_backed(name):
            s = updated(name)
            rc, out = put_back(s)
            if rc != 0:
                raise AssertionError("Put back failed: " + out[-300:])
            return s
        s = put_backed("L6f1a-count")
        events, undo = cut_before(t, 0)
        try:
            install(s)
        finally:
            undo()
        kinds = [os.path.basename(str(x[1])) for x in events]
        bad, mixed, after_files = [], [], []
        for k in range(1, len(kinds) + 1):
            s = put_backed("L6f1a-%d" % k)
            _events, undo = cut_before(t, k)
            try:
                install(s)
            except PowerCut:
                pass
            finally:
                undo()
            t.boot_id = lambda: "after-a-cut"
            st = t.status()
            rec = t.read_record()
            t.boot_id = lambda: "boot-1"
            print("      (a) cut %d before %s: slots %s /boot %s safe=%r" % (
                k, kinds[k - 1], "ON"[s.e.slot_images()[0] == s.n_img] * 2,
                "NO"[s.e.boot_files() != s.n_set] * 3, st.get("safe")))
            if starts_consistently(s):
                continue
            mixed.append("before %s" % kinds[k - 1])
            # The stale record is the Put back's: the case the fix is about.
            if (rec.get("rolled_back") or {}).get("set_restored") is True and s.e.boot_files() == s.n_set:
                after_files.append(k)
            if st.get("safe") is not False:
                bad.append("%d (before %s): safe=%r while the next start mixes O's stage 1 with N's extra"
                           % (k, kinds[k - 1], st.get("safe")))
        for p in bad:
            print("      " + p)
        ok(not bad and len(after_files) == 2,
           "L6 finding 1 (a) Install again cut after its /boot files and before boot-previous.img or "
           "boot_a (slots O, /boot N, the Put back's record still there; %d cut points, %s): not safe, "
           "not read as a standing Put back" % (len(after_files), "; ".join(mixed) or "none"))
    case("L6 finding 1 (a)", fix1_cuts)

    def fix1_signal():
        s = updated("L6f1b")
        put_back(s)
        real_check = t.check

        def interrupted(image):
            raise KeyboardInterrupt("a signal between the newer set and the slot writes")
        t.check = interrupted
        stopped = False
        try:
            quiet(t.main, ["biscuit-boot-update", "apply"])
        except KeyboardInterrupt:
            stopped = True
        finally:
            t.check = real_check
        st = t.status()
        state = (s.e.slot_images() == [s.o_img, s.o_img] and s.e.boot_files() == s.n_set)
        ok(stopped and state and st.get("safe") is False,
           "L6 finding 1 (b) a stop between put_newer_back's mask and apply's slot mask (slots O, /boot N): "
           "the status is not safe")
        rc, out = quiet(t.main, ["biscuit-boot-update", "sync"])
        ok(rc == 0 and t.read_json(t.SYNC_STATE).get("result") != "rolled-back"
           and s.e.slot_images() == [s.n_img, s.n_img] and s.e.boot_files() == s.n_set,
           "L6 finding 1 (b) the sync after it installs N with N's set, and records no 'rolled-back'")
    case("L6 finding 1 (b)", fix1_signal)

    def fix1_regen():
        s = updated("L6f1c")
        rc, out = put_back(s)
        s.e.write_boot(kern=kernel(marker=b"n", release=REL_N), ramdisk=initramfs(b"n"),
                       xtra=extra(marker=b"n"))
        same = t.build()[0] == s.n_img
        st = t.status()
        ok(rc == 0 and same and s.e.slot_images() == [s.o_img, s.o_img] and st.get("safe") is False,
           "L6 finding 1 (c) /boot rewritten to N after a whole Put back (slots O): the status is not safe")
        rc, out = quiet(t.main, ["biscuit-boot-update", "sync"])
        ok(rc == 0 and t.read_json(t.SYNC_STATE).get("result") != "rolled-back"
           and s.e.slot_images() == [s.n_img, s.n_img] and s.e.boot_files() == s.n_set
           and t.status().get("safe") is True,
           "L6 finding 1 (c) the sync then writes no 'rolled-back' record: it installs N with N's set")
        # A whole Put back that /boot still builds stays standing and safe.
        s = updated("L6f1c2")
        put_back(s)
        st = t.status()
        ok(st.get("rolled_back") is True and st.get("safe") is True,
           "L6 finding 1 a whole Put back, /boot unchanged: still standing and safe")
    case("L6 finding 1 (c)", fix1_regen)

    # Finding 2: the same release, another build. The kernel package keeps no
    # modules when the release does not change, so /lib/modules/<release>
    # holds the newer build's.
    def fix2():
        e = Echo(t, os.path.join(tmp, "L6f2"))
        bind_mounts(t, e)
        modules(e, REL_N)
        e.write_boot(kern=kernel(marker=b"o", release=REL_N))
        o_img = t.build()[0]
        e.set_slots(o_img)
        with open(t.PREVIOUS, "wb") as fh:
            fh.write(o_img)
        e.write_boot(kern=kernel(marker=b"n", release=REL_N), ramdisk=initramfs(b"n"),
                     xtra=extra(marker=b"n"))
        ri = t.status()["rollback"]
        ok(ri.get("kernel_differs") is True and ri.get("modules_missing", "absent") is None,
           "L6 finding 2 same release, other build: kernel_differs true, modules_missing null (not false)")
        # Another release, its modules present: still false; absent: still true.
        s = updated("L6f2b")
        ok(t.status()["rollback"].get("modules_missing") is False,
           "L6 finding 2 another release, its modules present: modules_missing still false")
        s = updated("L6f2c", mods=(REL_N,))
        ok(t.status()["rollback"].get("modules_missing") is True,
           "L6 finding 2 another release, its modules absent: modules_missing still true")
    case("L6 finding 2", fix2)

    # Fix 2, round 5: after a Put back that put the start-up files back,
    # /boot builds the put-back image, so the installed kernel package's
    # kernel comes from the kept newer set, else from the record, else it is
    # unknown (null); modules_missing is never false then when the kernels
    # differ (or may) and the newer release is the put-back kernel's or
    # cannot be read.
    def fix2_standing():
        def after(name, drop_newer=False, **kw):
            s = updated(name, **kw)
            rc, out = put_back(s)
            if rc != 0:
                raise AssertionError("the fixture's Put back failed: " + out[-300:])
            if drop_newer:
                shutil.rmtree(newer(s))
            return s, t.status()
        # Same release, another build; the newer set kept / not kept.
        s, st = after("L6g1", mods=(REL_N,), rel_o=REL_N)
        ri = st["rollback"]
        ok(st["rolled_back"] is True and st["safe"] is True and ri.get("kernel_differs") is True
           and ri.get("modules_missing", "absent") is None,
           "L6 finding 2 (round 5) same release, other build, after a whole Put back (newer set kept): "
           "kernel_differs true, modules_missing null")
        s, st = after("L6g2", drop_newer=True, mods=(REL_N,), rel_o=REL_N)
        ri = st["rollback"]
        ok(st["rolled_back"] is True and st["install_again"] and ri.get("kernel_differs") is True
           and ri.get("modules_missing", "absent") is None,
           "L6 finding 2 (round 5) the same, newer set not kept: kernel_differs from the record, "
           "modules_missing null")
        # Another release: its modules kept (false), removed (true).
        s, st = after("L6g3")
        ri = st["rollback"]
        ok(st["rolled_back"] is True and ri.get("kernel_differs") is True and ri.get("modules_missing") is False,
           "L6 finding 2 (round 5) another release, its modules kept: kernel_differs true, modules_missing false")
        s, st = after("L6g4", mods=(REL_N,))
        ok(st["rollback"].get("kernel_differs") is True and st["rollback"].get("modules_missing") is True,
           "L6 finding 2 (round 5) another release, its modules removed: modules_missing true")
        # Newer set not kept: the record says the kernels differ, the newer
        # release cannot be read, so even with the put-back modules present
        # the answer is unknown, never false.
        s, st = after("L6g5", drop_newer=True)
        ri = st["rollback"]
        ok(ri.get("kernel_differs") is True and ri.get("modules_missing", "absent") is None,
           "L6 finding 2 (round 5) another release, newer set not kept: modules_missing null, not false")
        # No record to compare with (kernel_differs unknown): null as well.
        s, st = after("L6g6", drop_newer=True)
        rec = t.read_record()
        rec.pop("previous_kernel", None)
        with open(t.RECORD, "w") as fh:
            json.dump(rec, fh)
        ri = t.status()["rollback"]
        ok(ri.get("kernel_differs") is None and ri.get("modules_missing", "absent") is None,
           "L6 finding 2 (round 5) no newer set and no previous kernel in the record: both unknown (null)")
        # Unchanged: a Put back that did not put the files back compares with
        # what /boot builds, as before.
        s = updated("L6g7", saved=False)
        put_back(s)
        st = t.status()
        ok(st["rolled_back"] is True and not t.read_record()["rolled_back"].get("set_restored")
           and st["rollback"].get("kernel_differs") is True and st["rollback"].get("modules_missing") is False,
           "L6 finding 2 (round 5) a Put back without the start-up files: the answers are as before")
        # The same with the kept newer set removed: what /boot builds is still
        # the compared kernel, so the answers are as before (not unknown).
        s = updated("L6g7b", saved=False)
        put_back(s)
        if os.path.isdir(newer(s)):
            shutil.rmtree(newer(s))
        st = t.status()
        ok(st["rolled_back"] is True and not t.read_record()["rolled_back"].get("set_restored")
           and st["rollback"].get("kernel_differs") is True and st["rollback"].get("modules_missing") is False,
           "L6 finding 2 (round 5) a Put back without the start-up files, no newer set kept: "
           "modules_missing false, not null")
        # Kernels known equal while a restoring Put back stands: the put-back
        # kernel's modules are the installed ones, so false stays false.
        s, st = after("L6g9", drop_newer=True)
        rec = t.read_record()
        rec["previous_kernel"] = rec["kernel"]
        with open(t.RECORD, "w") as fh:
            json.dump(rec, fh)
        ri = t.status()["rollback"]
        ok(t.read_record()["rolled_back"].get("set_restored") is True
           and ri.get("kernel_differs") is False and ri.get("modules_missing") is False,
           "L6 finding 2 (round 5) a restoring Put back, the record's kernels equal, no newer set: "
           "kernel_differs false, modules_missing false, not null")
        # Before any Put back: unchanged.
        s = updated("L6g8", mods=(REL_N,), rel_o=REL_N)
        ri = t.status()["rollback"]
        ok(ri.get("kernel_differs") is True and ri.get("modules_missing", "absent") is None,
           "L6 finding 2 (round 5) before a Put back, same release: still null")
    case("L6 finding 2 (round 5)", fix2_standing)


# ---------------------------------------------------------------------------
# (j) v1.0's reader
# ---------------------------------------------------------------------------

def load_v10(tmp):
    d = os.path.join(tmp, "v10")
    os.makedirs(d)
    out = {}
    for key, path in (("system", "device/testing/device-amazon-biscuit/biscuit_system.py"),
                      ("tool", "device/testing/device-amazon-biscuit/biscuit-boot-update")):
        local = os.path.join(d, os.path.basename(path))
        with open(local, "wb") as f:
            f.write(git_show(V10_REF, path))
        out[key] = load(local, "v10_" + key.replace("-", "_"))
    return out


def check_v10(v10, statuses, tmp):
    bs = v10["system"]
    run = os.path.join(tmp, "v10-run")
    os.makedirs(run)
    bs.PKG_RUNDIR = run
    bs.BOOT_STATUS = os.path.join(run, "boot-status.json")
    bs.BOOT_RECORD = os.path.join(tmp, "v10-boot-installed.json")
    bs.BOOT_PREVIOUS = os.path.join(tmp, "v10-boot-previous.img")
    problems = []
    for name, (new, old) in sorted(statuses.items()):
        text = json.dumps(new)
        with open(bs.BOOT_STATUS, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        try:
            got = bs.boot_status()
            if not isinstance(got.get("rollback"), dict):
                problems.append("%s: rollback is %r" % (name, got.get("rollback")))
            # The settings server's own reading (biscuit-settings.py about()).
            bool(got.get("ok") and got.get("differs") and not got.get("rolled_back"))
        except Exception as err:                  # noqa: BLE001 - the point of the test
            problems.append("%s: boot_status() raised %r" % (name, err))
        # v1.0's update job: `grep -q '"differs": true'` means "Install".
        if ('"differs": true' in text) != (new.get("differs") is True):
            problems.append("%s: v1.0's job would read differs wrongly" % name)
        # Every key v1.0's tool printed for the same outcome, with its type.
        if new.get("ok") == old.get("ok") and new.get("unsupported") == old.get("unsupported"):
            for k, v in old.items():
                if k not in new:
                    problems.append("%s: key %s missing" % (name, k))
                elif type(new[k]) is not type(v):
                    problems.append("%s: %s is %s, v1.0 printed %s"
                                    % (name, k, type(new[k]).__name__, type(v).__name__))
                elif isinstance(v, dict) and k == "rollback" and set(v) - set(new[k]):
                    problems.append("%s: rollback lacks %s" % (name, set(v) - set(new[k])))
    for p in problems:
        print("      " + p)
    same = sorted(n for n, (new, old) in statuses.items() if new.get("ok") == old.get("ok"))
    newly = sorted(n for n, (new, old) in statuses.items() if new.get("ok") != old.get("ok"))
    ok(not problems,
       "(j) v1.0's boot_status() reads every status (%s) and rollback is a dict; keys and "
       "types are a superset of v1.0's tool where both agree on ok (%s); newly refused "
       "by the checks: %s" % (", ".join(sorted(statuses)), ", ".join(same), ", ".join(newly) or "none"))


if __name__ == "__main__":
    sys.exit(main())
