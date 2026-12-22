#!/usr/bin/env python3
"""Host test of biscuit-boot-update: status, sync and save-good. Not packaged.

    python3 -I tools/test_boot_update.py [V10_REF]

Run from anywhere inside the repository. Needs git and Python 3; installs
nothing and touches nothing outside a temporary directory.

Each case builds a small /boot set (boot.img, initramfs, initramfs-extra), two
boot "partitions" as plain files, a firmware store and a state directory in a
temporary directory, points the tool's paths at them, and calls the tool's own
functions. The images are made the way mkinitfs and boot-deploy make them on
the Echo, only small: a kernel with the MediaTek header, a gzip newc initramfs
with init, and an Android boot image whose ramdisk is that initramfs.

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
TOOL = os.path.join(DEV, "biscuit-boot-update")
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


def kernel(mtk=True, marker=b"1"):
    payload = gz(b"kernel image " + marker + b"\n" * 300)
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
            with open(os.path.join(self.boot, name), "wb") as f:
                f.write(data)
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
    tmp = tempfile.mkdtemp(prefix="biscuit-boot-update-test-")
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
        # finds the Put back standing and clears the mark.
        e = fresh("l")
        older = e.slot_images()[0]
        with open(t.PREVIOUS, "wb") as f:
            f.write(older)
        e.write_boot(ramdisk=initramfs(b"2"), xtra=extra(marker=b"2"))
        newer = t.build()[0]
        e.set_slots(newer)                  # what the failed install left
        with open(t.RECORD, "w") as f:
            json.dump({"sha256": t.sha(newer), "when": 1, "boot_id": "x",
                       "damaged": {"sha256": t.sha(newer), "when": 1, "error": "boot_b: test"}}, f)
        t.mark_unsafe("A boot partition may be damaged: boot_b: test")
        rc, out = quiet(t.main, ["biscuit-boot-update", "rollback"])
        rc2, out2 = quiet(t.main, ["biscuit-boot-update", "sync"])
        st = t.status()
        ok(rc == 0 and rc2 == 0 and e.slot_images() == [older, older]
           and t.read_json(t.SYNC_STATE).get("result") == "rolled-back"
           and not e.exists("state", "boot-unsafe") and not e.exists("run", "boot-unsafe")
           and not e.exists("run", "boot-damaged")
           and st["rolled_back"] is True and st["safe"] is True,
           "after a damaged install and a Put back, sync clears the unsafe mark")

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

        check_v10(v10, statuses, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("%d check(s) failed" % len(failed) if failed else "all checks passed")
    return 1 if failed else 0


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
