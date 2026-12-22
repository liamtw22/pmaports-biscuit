#!/usr/bin/env python3
"""The SSH password lockout's PAM stack (device-amazon-biscuit
biscuit-pam-sshd), run through the host's own libpam and pam_faillock, as a
normal user, with no sshd and no root.

What is real here: libpam's handling of the stack's control flags and
pam_faillock's preauth, authfail and account phases, with the shipped file's
lines. What is replaced: pam_unix (which as a normal user can check only the
caller's own password) by pam_exec running a checker against a test password;
base-account, base-password and base-session by pam_permit; the tally
directory by a temporary one; unlock_time=600 and fail_interval=900 by 20 and
60, as in the chroot test. A key login is modelled as what sshd does for one:
pam_acct_mgmt without pam_authenticate (sshd's setcred and session calls are
left out; pam_faillock has no session module and its setcred does nothing).

This is not the key-login check (a key login while locked needs sshd
itself: case 2 of test-pam-faillock-chroot.sh). It shows the stack's flags do what the file's
comments say, and that a fault in pam_faillock never refuses a right password.

Linux with Linux-PAM 1.4 or later (pam_start_confdir), pam_faillock and
pam_exec. Standard library only. Run from the repository root:

    python3 -I tools/tests/test_pam_stack.py -v

Takes about four minutes: pam_faillock waits about 2 s after each failure,
and one case waits for the lock to end.
"""

import ctypes
import ctypes.util
import getpass
import os
import re
import shutil
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SHIPPED = REPO / "device" / "testing" / "device-amazon-biscuit" / "biscuit-pam-sshd"
TEST_PW = "right-test-pass-1"
WRONG_PW = "wrong-test-pass-1"
UNLOCK_S = 20

PAM_SUCCESS = 0
PAM_PROMPT_ECHO_OFF = 1
PAM_PROMPT_ECHO_ON = 2
PAM_RHOST = 4
TALLY_RECORD = struct.Struct("=52sHHQ")   # pam_faillock's struct tally
TALLY_STATUS_VALID = 0x1


class PamMessage(ctypes.Structure):
    _fields_ = [("msg_style", ctypes.c_int), ("msg", ctypes.c_char_p)]


class PamResponse(ctypes.Structure):
    _fields_ = [("resp", ctypes.c_void_p), ("resp_retcode", ctypes.c_int)]


CONV_FUNC = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int,
                             ctypes.POINTER(ctypes.POINTER(PamMessage)),
                             ctypes.POINTER(ctypes.POINTER(PamResponse)),
                             ctypes.c_void_p)


class PamConv(ctypes.Structure):
    _fields_ = [("conv", CONV_FUNC), ("appdata_ptr", ctypes.c_void_p)]


_LIB = {}


def libs():
    if not _LIB:
        if not sys.platform.startswith("linux"):
            raise unittest.SkipTest("Linux-PAM only")
        name = ctypes.util.find_library("pam")
        if not name:
            raise unittest.SkipTest("no libpam")
        pam = ctypes.CDLL(name)
        if not hasattr(pam, "pam_start_confdir"):
            raise unittest.SkipTest("libpam without pam_start_confdir")
        libc = ctypes.CDLL(ctypes.util.find_library("c"))
        libc.calloc.restype = ctypes.c_void_p
        libc.calloc.argtypes = [ctypes.c_size_t, ctypes.c_size_t]
        libc.strdup.restype = ctypes.c_void_p
        libc.strdup.argtypes = [ctypes.c_char_p]
        pam.pam_start_confdir.argtypes = [
            ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(PamConv),
            ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)]
        pam.pam_authenticate.argtypes = [ctypes.c_void_p, ctypes.c_int]
        pam.pam_acct_mgmt.argtypes = [ctypes.c_void_p, ctypes.c_int]
        pam.pam_set_item.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        pam.pam_end.argtypes = [ctypes.c_void_p, ctypes.c_int]
        _LIB.update(pam=pam, libc=libc)
    return _LIB["pam"], _LIB["libc"]


def module_dir():
    for d in ("/usr/lib/x86_64-linux-gnu/security", "/usr/lib/aarch64-linux-gnu/security",
              "/lib/x86_64-linux-gnu/security", "/usr/lib64/security",
              "/usr/lib/security", "/lib/security"):
        if os.path.exists(os.path.join(d, "pam_faillock.so")):
            return d
    return None


class Stack:
    """A PAM configuration directory holding the shipped stack as adapted
    above, and a way to run one login against it."""

    def __init__(self, root, faillock="pam_faillock.so", tally_dir=None):
        self.root = Path(root)
        self.confdir = self.root / "pam.d"
        self.confdir.mkdir(parents=True, exist_ok=True)
        self.tally = Path(tally_dir) if tally_dir else self.root / "faillock"
        pwfile = self.root / "pw"
        pwfile.write_text(TEST_PW)
        checker = self.root / "checkpw.py"
        checker.write_text(
            "import sys\n"
            "got = sys.stdin.buffer.read().split(b'\\0')[0]\n"
            "sys.exit(0 if got == open(sys.argv[1], 'rb').read() else 1)\n")
        text = SHIPPED.read_text(encoding="utf-8")

        def sub(old, new, count):
            nonlocal text
            self_count = text.count(old)
            if self_count != count:
                raise AssertionError("expected %d of %r in the shipped file, found %d"
                                     % (count, old, self_count))
            text = text.replace(old, new)

        sub("pam_unix.so nullok",
            "pam_exec.so quiet expose_authtok %s -I %s %s"
            % (sys.executable, checker, pwfile), 1)
        sub("unlock_time=600", "unlock_time=%d" % UNLOCK_S, 2)
        sub("fail_interval=900", "fail_interval=60", 2)
        text = re.sub(r"pam_faillock\.so(\s|$)",
                      lambda m: "%s dir=%s%s" % (faillock, self.tally, m.group(1)),
                      text, flags=re.M)
        if text.count(" dir=%s" % self.tally) != 3:
            raise AssertionError("expected three pam_faillock lines")
        (self.confdir / "sshd").write_text(text)
        for name, kind in (("base-account", "account"), ("base-password", "password"),
                           ("base-session", "session")):
            (self.confdir / name).write_text("%s required pam_permit.so\n" % kind)

    def _run(self, user, password, authenticate=True, account=True):
        pam, libc = libs()

        def conv(n, msgs, resp, _data):
            arr = libc.calloc(n, ctypes.sizeof(PamResponse))
            if not arr:
                return 5   # PAM_BUF_ERR
            out = ctypes.cast(arr, ctypes.POINTER(PamResponse))
            for i in range(n):
                if msgs[i].contents.msg_style in (PAM_PROMPT_ECHO_OFF, PAM_PROMPT_ECHO_ON):
                    out[i].resp = libc.strdup(password.encode())
            resp[0] = out
            return PAM_SUCCESS

        cb = CONV_FUNC(conv)
        pc = PamConv(cb, None)
        handle = ctypes.c_void_p()
        rc = pam.pam_start_confdir(b"sshd", user.encode(), ctypes.byref(pc),
                                   str(self.confdir).encode(), ctypes.byref(handle))
        if rc != PAM_SUCCESS:
            raise AssertionError("pam_start_confdir: %d" % rc)
        rhost = ctypes.c_char_p(b"192.0.2.7")
        pam.pam_set_item(handle, PAM_RHOST, ctypes.cast(rhost, ctypes.c_void_p))
        try:
            if authenticate:
                rc = pam.pam_authenticate(handle, 0)
                if rc != PAM_SUCCESS:
                    return rc
            if account:
                rc = pam.pam_acct_mgmt(handle, 0)
            return rc
        finally:
            pam.pam_end(handle, rc)

    def password(self, user, password):
        """A password login: authenticate, then the account phase."""
        return self._run(user, password)

    def key(self, user):
        """What sshd does for a key login: the account phase only."""
        return self._run(user, "", authenticate=False)

    def count(self, user):
        path = self.tally / user
        if not path.exists():
            return 0
        data = path.read_bytes()
        n = 0
        for off in range(0, len(data) - TALLY_RECORD.size + 1, TALLY_RECORD.size):
            _src, _res, status, _t = TALLY_RECORD.unpack_from(data, off)
            n += bool(status & TALLY_STATUS_VALID)
        return n


class Lockout(unittest.TestCase):
    user = None

    @classmethod
    def setUpClass(cls):
        libs()
        if not module_dir():
            raise unittest.SkipTest("no pam_faillock.so")
        cls.user = getpass.getuser()

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pamstack-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.s = Stack(self.tmp)

    def fail_n(self, n, user=None):
        for _ in range(n):
            self.assertNotEqual(self.s.password(user or self.user, WRONG_PW), PAM_SUCCESS)

    def test_01_ten_wrong_lock_the_right_password(self):
        self.assertFalse(self.s.tally.exists(), "tally directory starts absent")
        self.fail_n(10)
        self.assertTrue(self.s.tally.is_dir(), "pam_faillock created its directory")
        self.assertEqual(self.s.count(self.user), 10)
        self.assertNotEqual(self.s.password(self.user, TEST_PW), PAM_SUCCESS)

    def test_02_key_login_while_locked(self):
        self.fail_n(10)
        self.assertNotEqual(self.s.password(self.user, TEST_PW), PAM_SUCCESS)
        self.assertEqual(self.s.key(self.user), PAM_SUCCESS)
        self.assertEqual(self.s.key(self.user), PAM_SUCCESS)

    def test_03_after_a_key_login(self):
        """Whether a key login clears the count depends on the Linux-PAM
        build: some skip the reset when no authentication ran in the same
        session (Ubuntu's 1.7.0-5ubuntu3.2 does, LP #2164901). Either way the
        state must be consistent: cleared and the password works, or kept and
        the password stays locked until unlock_time."""
        self.fail_n(10)
        self.assertEqual(self.s.key(self.user), PAM_SUCCESS)
        left = self.s.count(self.user)
        if left == 0:
            print("\n  [this libpam: a key login clears the count]", end=" ", flush=True)
            self.assertEqual(self.s.password(self.user, TEST_PW), PAM_SUCCESS)
        else:
            print("\n  [this libpam: a key login keeps the count (%d)]" % left,
                  end=" ", flush=True)
            self.assertEqual(left, 10)
            self.assertNotEqual(self.s.password(self.user, TEST_PW), PAM_SUCCESS)

    def test_03b_key_login_below_the_limit(self):
        """Below the limit the password keeps working after a key login,
        whatever the build does with the count."""
        self.fail_n(9)
        self.assertEqual(self.s.key(self.user), PAM_SUCCESS)
        self.assertEqual(self.s.password(self.user, TEST_PW), PAM_SUCCESS)
        self.assertEqual(self.s.count(self.user), 0)

    def test_04_lock_ends(self):
        self.fail_n(10)
        self.assertNotEqual(self.s.password(self.user, TEST_PW), PAM_SUCCESS)
        time.sleep(UNLOCK_S + 1)
        self.assertEqual(self.s.password(self.user, TEST_PW), PAM_SUCCESS)

    def test_05_unknown_user_leaves_no_file(self):
        nobody = "biscuit-no-such-user"
        self.fail_n(12, nobody)
        self.assertFalse((self.s.tally / nobody).exists())
        self.assertEqual(self.s.password(self.user, TEST_PW), PAM_SUCCESS)

    def test_06_one_wrong_is_counted(self):
        self.fail_n(1)
        self.assertEqual(self.s.count(self.user), 1)

    def test_07_nine_wrong_then_right(self):
        self.fail_n(9)
        self.assertEqual(self.s.password(self.user, TEST_PW), PAM_SUCCESS)
        self.assertEqual(self.s.count(self.user), 0)
        self.fail_n(9)
        self.assertEqual(self.s.password(self.user, TEST_PW), PAM_SUCCESS)

    def test_wrong_password_alone_never_succeeds(self):
        """No path through the flags lets a wrong password in: fresh, at 9,
        at 10, and locked."""
        for _ in range(12):
            self.assertNotEqual(self.s.password(self.user, WRONG_PW), PAM_SUCCESS)
        self.assertNotEqual(self.s.password(self.user, ""), PAM_SUCCESS)


class FailSafe(unittest.TestCase):
    """A fault in the lock module never refuses a right password, and never
    lets a wrong one in."""

    @classmethod
    def setUpClass(cls):
        libs()
        if not module_dir():
            raise unittest.SkipTest("no pam_faillock.so")
        cls.user = getpass.getuser()

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pamstack-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def check(self, s):
        self.assertNotEqual(s.password(self.user, WRONG_PW), PAM_SUCCESS)
        self.assertEqual(s.password(self.user, TEST_PW), PAM_SUCCESS)
        self.assertEqual(s.key(self.user), PAM_SUCCESS)

    def test_module_missing(self):
        self.check(Stack(self.tmp, faillock="pam_faillock_absent_for_test.so"))

    def test_tally_directory_cannot_be_made(self):
        self.check(Stack(self.tmp, tally_dir="/proc/biscuit-test-no-such-dir"))

    def test_tally_file_unreadable(self):
        s = Stack(self.tmp)
        s.tally.mkdir()
        (s.tally / self.user).write_bytes(b"")
        (s.tally / self.user).chmod(0)
        if os.access(s.tally / self.user, os.R_OK):
            self.skipTest("running as root")
        self.check(s)


if __name__ == "__main__":
    unittest.main()
