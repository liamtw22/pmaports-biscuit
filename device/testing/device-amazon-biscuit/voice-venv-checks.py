#!/usr/bin/env python3
"""The checks that build-voice-venv.sh runs on the bundle it has built.

Kept in a file of its own, not in heredocs, so that tools/tests/lva/
test_voice_recipe.py can run them on the PC against a made-up tree and against
today's bundle. Every check prints what it found and exits 1 on a failure.
Run it with the venv's own python and -I (isolated: the environment cannot
change which libraries are imported), for example:

    /usr/lib/linux-voice-assistant/bin/python -I voice-venv-checks.py buildtools VENV

Commands:
  buildtools VENV              no setuptools, wheel, packaging or pybind11 in the
                               venv, and nothing in it requires one of them
  paths VENV BUILDDIR [FINAL]  every script in bin/ and pyvenv.cfg name VENV;
                               no file of the venv names BUILDDIR
  elf VENV                     every compiled library is an aarch64 ELF file
  lock VENV OUTFILE COMMIT     write the requirements lock the package reads
  imports VENV [--borrow N,..] import every module of the package, and the
                               modules the port's code takes from libraries;
                               name every module that came from outside the venv
  options HELP INITD EARCONMAP every option the start script and the earcon
                               table pass is defined in the --help text
  engine VENV                  the wake-word engine loads TFLite, a model, and
                               runs on one second of silence; webrtc runs a frame;
                               soundcard's C declarations parse (cffi, pycparser)
"""
import importlib.metadata as md
import json
import os
import re
import subprocess
import sys

try:
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name as canon
except ImportError:  # the venv has no packaging: use pip's copy
    from pip._vendor.packaging.requirements import Requirement
    from pip._vendor.packaging.utils import canonicalize_name as canon

TOOLS = {"setuptools", "wheel", "packaging", "pybind11"}
TOOL_DIRS = ("setuptools", "pkg_resources", "_distutils_hack", "wheel", "packaging", "pybind11")
# What the venv is meant to take from Alpine, as top-level module names.
BORROWED = {"numpy", "ifaddr"}
# What the port's own code takes from libraries, beyond what the package's modules import
# (lva-src/*.py and biscuit-va-leds.py, step 2 of the report): each must import.
PORT_IMPORTS = [
    "aioesphomeapi._frame_helper.packets", "aioesphomeapi.api_pb2", "aioesphomeapi.core",
    "aioesphomeapi.model", "google.protobuf.message", "pymicro_wakeword", "pyopen_wakeword",
    "mpv", "webrtc_noise_gain", "websockets.legacy.server", "websockets.legacy.client",
    "zeroconf.asyncio", "getmac", "netifaces", "numpy", "cryptography", "noise",
]


def read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def purelib(venv):
    out = []
    for root, dirs, _files in os.walk(os.path.join(venv, "lib")):
        if os.path.basename(root) == "site-packages":
            out.append(root)
            dirs[:] = []
    if len(out) != 1:
        raise SystemExit("expected one site-packages under %s/lib, found %r" % (venv, out))
    return out[0]


def dists(site):
    return {canon(d.metadata["Name"]): d for d in md.distributions(path=[site])}


def fail(lines):
    for line in lines:
        print("voice-venv-checks: " + line, file=sys.stderr)
    return 1 if lines else 0


def cmd_buildtools(venv):
    site = purelib(venv)
    found = dists(site)
    asked = {}
    for d in found.values():
        for line in d.requires or []:
            req = Requirement(line)
            asked.setdefault(canon(req.name), set()).update(req.extras)
    bad = ["%s %s is in the venv" % (n, found[n].version) for n in sorted(TOOLS & set(found))]
    for name, d in sorted(found.items()):
        if name in TOOLS:
            continue
        for line in d.requires or []:
            req = Requirement(line)
            if canon(req.name) in TOOLS and (req.marker is None or any(
                    req.marker.evaluate({"extra": e}) for e in [""] + sorted(asked.get(name, ())))):
                bad.append("%s requires %s" % (name, line))
    for name in TOOL_DIRS:
        if os.path.exists(os.path.join(site, name)):
            bad.append("%s/ is in site-packages" % name)
    if os.path.exists(os.path.join(site, "distutils-precedence.pth")):
        bad.append("distutils-precedence.pth is in site-packages (setuptools')")
    if not bad:
        print("buildtools: %d distributions, no build tool in the bundle" % len(found))
    return fail(["build tool in the bundle: " + b for b in bad])


def text_files(venv):
    for root, _dirs, files in os.walk(venv):
        for name in files:
            full = os.path.join(root, name)
            if os.path.islink(full):
                continue
            yield full


def cmd_paths(venv, builddir, final=None):
    final = final or venv   # where the bundle is meant to live (a test unpacks it elsewhere)
    bad = []
    seen = 0
    want_first = {("#!%s/bin/python3" % final), ("#!%s/bin/python" % final)}
    for name in sorted(os.listdir(os.path.join(venv, "bin"))):
        full = os.path.join(venv, "bin", name)
        if os.path.islink(full) or not os.path.isfile(full):
            continue
        with open(full, "rb") as handle:
            head = handle.read(4096)
        if head.startswith(b"#!"):
            seen += 1
            first = head.split(b"\n", 1)[0].decode("utf-8", "replace").strip()
            if first not in want_first:
                bad.append("bin/%s starts with %r, not the bundle's own interpreter" % (name, first))
    cfg = read(os.path.join(venv, "pyvenv.cfg"))
    if "command = /usr/bin/python3 -m venv --system-site-packages %s\n" % final not in cfg + "\n":
        bad.append("pyvenv.cfg does not record `-m venv --system-site-packages %s`" % final)
    if "include-system-site-packages = true" not in cfg:
        bad.append("pyvenv.cfg: include-system-site-packages is not true")
    needle = builddir.encode()
    for full in text_files(venv):
        try:
            with open(full, "rb") as handle:
                if needle in handle.read():
                    bad.append("%s names the build directory %s" % (os.path.relpath(full, venv), builddir))
        except OSError as err:
            bad.append("%s unreadable: %s" % (full, err))
    if seen == 0:
        bad.append("no script with a #! line in bin/ (is this the venv?)")
    if not bad:
        print("paths: %d scripts name %s/bin/python; nothing names %s" % (seen, final, builddir))
    return fail(bad)


def cmd_elf(venv):
    bad = []
    n = 0
    for full in text_files(venv):
        name = os.path.basename(full)
        if not (name.endswith(".so") or ".so." in name):
            continue
        with open(full, "rb") as handle:
            head = handle.read(20)
        n += 1
        if head[:4] != b"\x7fELF":
            bad.append("%s is not an ELF file" % os.path.relpath(full, venv))
        elif head[4] != 2 or head[5] != 1 or int.from_bytes(head[18:20], "little") != 183:
            bad.append("%s is not a 64-bit little-endian aarch64 ELF file" % os.path.relpath(full, venv))
    if not bad:
        print("elf: %d compiled libraries, all aarch64" % n)
    return fail(bad)


def cmd_lock(venv, outfile, commit):
    site = purelib(venv)
    rows = []
    for name, d in sorted(dists(site).items(), key=lambda kv: kv[0]):
        if name == "linux-voice-assistant":
            url = json.loads(d.read_text("direct_url.json"))
            got = url["vcs_info"]["commit_id"]
            if got != commit:
                return fail(["linux-voice-assistant is at %s, not %s" % (got, commit)])
            rows.append("linux-voice-assistant @ git+%s@%s" % (url["url"], got))
        else:
            rows.append("%s==%s" % (d.metadata["Name"], d.version))
    header = [
        "# The distributions inside biscuit-voice-venv.tar.gz, written by build-voice-venv.sh from the",
        "# finished venv (importlib.metadata over its site-packages), one line each. It is the whole",
        "# list: the bundle holds nothing else. numpy and ifaddr are not in the bundle; the voice",
        "# package depends on Alpine's py3-numpy and py3-ifaddr (build-voice-venv.sh names the versions",
        "# it built against in its log). pymicro-features, pymicro-wakeword, pyopen-wakeword and",
        "# webrtc-noise-gain were built from their source distributions for aarch64 musl",
        "# (voice-venv-requirements.txt).",
    ]
    with open(outfile, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(header + rows) + "\n")
    print("lock: %d distributions written to %s" % (len(rows), outfile))
    return 0


def cmd_imports(venv, borrow):
    import importlib
    import pkgutil
    site = purelib(venv)
    bad = []
    names = []
    import linux_voice_assistant
    for info in pkgutil.walk_packages(linux_voice_assistant.__path__, "linux_voice_assistant."):
        names.append(info.name)
    names += PORT_IMPORTS
    for name in names:
        try:
            importlib.import_module(name)
        except BaseException as err:  # noqa: BLE001 - report every failure, not the first
            bad.append("import %s: %s: %s" % (name, type(err).__name__, err))
    outside = {}
    for modname, mod in list(sys.modules.items()):
        top = modname.split(".")[0]
        path = getattr(mod, "__file__", None)
        if not path or top in outside or "site-packages" not in path:
            continue
        if not os.path.realpath(path).startswith(os.path.realpath(venv) + os.sep):
            outside[top] = path
    unexpected = sorted(set(outside) - borrow)
    for top in unexpected:
        bad.append("module %s came from outside the venv (%s): name the Alpine package in "
                   "depends= or put the distribution into the requirements" % (top, outside[top]))
    print("imports: %d modules imported; taken from outside the venv: %s" % (
        len(names), ", ".join("%s (%s)" % (k, outside[k]) for k in sorted(outside)) or "none"))
    return fail(bad)


def cmd_options(help_file, initd, earcon):
    help_text = read(help_file)
    defined = set(re.findall(r"(?<![\w-])--[a-z0-9][a-z0-9-]*", help_text))
    passed = {}
    for line in read(initd).splitlines():
        if line.lstrip().startswith("#"):
            continue
        if line.startswith("command_args=") or line.startswith("case ") or "_va_bind" in line or "_va_enc" in line:
            for opt in re.findall(r"(?<![\w$-])--[a-z0-9][a-z0-9-]*", line):
                passed.setdefault(opt, "start script")
    for opt in re.findall(r"\"(--[a-z0-9][a-z0-9-]*)\"", read(earcon)):
        passed.setdefault(opt, "biscuit-earcon-map.py")
    bad = ["%s (passed by the %s) is not an option of the assistant" % (o, who)
           for o, who in sorted(passed.items()) if o not in defined]
    if len(passed) < 10:
        bad.append("found only %d options in the start script and the earcon table: parse error" % len(passed))
    print("options: %d options defined by --help; %d passed by the start script and the earcon table"
          % (len(defined), len(passed)))
    return fail(bad)


def cmd_engine(venv):
    import pymicro_wakeword
    from pymicro_wakeword import MicroWakeWord, MicroWakeWordFeatures
    site = purelib(venv)
    config = os.path.join(site, "wakewords", "internal", "microwakeword", "alexa.json")
    word = MicroWakeWord.from_config(config_path=config)
    feats = MicroWakeWordFeatures()
    windows = 0
    detected = False
    for _ in range(100):  # 100 x 10 ms of silence
        for window in feats.process_streaming(bytes(320)):
            windows += 1
            if word.process_streaming(window):
                detected = True
    bad = []
    if windows < 10:
        bad.append("only %d feature windows from one second of audio" % windows)
    if detected:
        bad.append("the wake word was detected in silence")
    from webrtc_noise_gain import AudioProcessor
    out = AudioProcessor(2, 1).Process10ms(bytes(320))
    if len(out.audio) != 320:
        bad.append("webrtc_noise_gain returned %d bytes for 320" % len(out.audio))
    # soundcard parses its C declarations with cffi (and so with pycparser) when
    # it is imported, before it connects to the sound server. No server here, so
    # the import is expected to fail IN the connection (pulseaudio.py), not in
    # the parser; an import that works is fine too.
    import traceback
    try:
        import soundcard  # noqa: F401
    except BaseException as err:  # noqa: BLE001
        names = [f.filename.replace("\\", "/") for f in traceback.extract_tb(err.__traceback__)]
        if any("/cffi/" in n or "/pycparser/" in n for n in names):
            bad.append("soundcard's declarations failed in cffi or pycparser: %s: %s" % (type(err).__name__, err))
        elif not any(n.endswith("soundcard/pulseaudio.py") for n in names):
            bad.append("soundcard failed to import somewhere else than its connection: %s: %s" % (type(err).__name__, err))
    print("engine: pymicro_wakeword %s loaded %s; %d windows, nothing detected in silence; webrtc ran"
          % (md.version("pymicro-wakeword"), os.path.basename(config), windows))
    return fail(bad)


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd, args = argv[1], argv[2:]
    if cmd == "buildtools":
        return cmd_buildtools(*args)
    if cmd == "paths":
        return cmd_paths(*args)
    if cmd == "elf":
        return cmd_elf(*args)
    if cmd == "lock":
        return cmd_lock(*args)
    if cmd == "imports":
        borrow = set(BORROWED)
        if "--borrow" in args:
            i = args.index("--borrow")
            borrow = set(filter(None, args[i + 1].split(",")))
            args = args[:i] + args[i + 2:]
        return cmd_imports(args[0], borrow)
    if cmd == "options":
        return cmd_options(*args)
    if cmd == "engine":
        return cmd_engine(*args)
    print("unknown command %s" % cmd)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
