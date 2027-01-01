#!/bin/sh
# Build biscuit-voice-venv.tar.gz from nothing, with linux-voice-assistant v2.2.1
# and the libraries it asks for (voice-venv-requirements.txt).
#
# WHY THIS EXISTS: until 22 November 2026 the voice bundle was a prebuilt
# tarball with no recipe; it was repacked once to carry v1.1.18 and every
# library stayed as it was shipped. This script is the recipe: it makes the
# whole bundle, and it checks what it made.
#
# RUN IT IN A THROWAWAY aarch64 ALPINE CHROOT, as root, not on the host:
#   pmbootstrap -p <aports> chroot -b aarch64 -- sh /path/to/build-voice-venv.sh
# It reads the files beside it (voice-venv-requirements.txt, voice-venv-checks.py,
# voice-licenses/, tflite-aarch64-musl.tar.gz, lva-src/, biscuit-voice-assistant.initd,
# biscuit-earcon-map.py) and writes, outside the tree:
#   /tmp/biscuit-voice-venv.tar.gz           the bundle         (OUT)
#   /tmp/biscuit-voice.requirements.lock     what is inside     (LOCKDIR)
#   /tmp/biscuit-voice.lock.sha256           the three sums the package checks
# Copy the three over their namesakes in this directory, then run
# `pmbootstrap checksum` (the sha512sums= block of the APKBUILD).
# It needs the network: PyPI and GitHub.
#
# EXPECT IT TO TAKE LONG. webrtc-noise-gain compiles the WebRTC audio
# processing code (several hundred C++ files) and pymicro-features a smaller
# library, under qemu emulation; that is most of the wall time.
#
# RUN on the build VM on 22 November 2026 for v1.1.18 (run 6 made that day's
# bundle). The move to v2.0.0 of 2 December 2026 (LVA_COMMIT, INTERNAL_MWW, the
# pins, the wake word copy and its guard) was RUN on the build VM on 5 December
# 2026 (VM-1: build rc 0, checks ALL PASS) and checked on a PC
# (tools/tests/lva/test_voice_recipe.py and `sh -n`). The move to v2.2.1 of
# 18 December 2026 (LVA_COMMIT, the pins aioesphomeapi 46.33.0 and websockets
# 17.4, the dist-info name, the overlay layout) is checked on a PC and still has
# to be RUN on the build VM.
set -eu
umask 022

# The venv is built AT ITS FINAL PATH, for the reason build-sendspin-venv.sh
# gives: the console scripts' shebangs, bin/activate and pyvenv.cfg record the
# path the venv was made in, and the package unpacks the archive into /usr/lib.
# Only run this in a throwaway chroot: it replaces /usr/lib/linux-voice-assistant.
# The path is fixed, not a setting: the end checks run the start script from the
# place the package puts it.
VENV=/usr/lib/linux-voice-assistant
SP=$VENV/lib/python3.15/site-packages
OUT=${OUT:-/tmp/biscuit-voice-venv.tar.gz}
LOCKDIR=${LOCKDIR:-/tmp}
BUILD=/tmp/voice-build
HERE=$(cd "$(dirname "$0")" && pwd)
TFLITE=${TFLITE:-$HERE/tflite-aarch64-musl.tar.gz}
REQ=$HERE/voice-venv-requirements.txt
CHECKS=$HERE/voice-venv-checks.py

# The voice assistant itself: UPSTREAM's release v2.2.1,
# by commit. This is not our fork; the port's changes are the files of lva-src/,
# laid over the bundle by the package, not baked in here.
LVA_REPO=https://github.com/OHF-Voice/linux-voice-assistant
LVA_COMMIT=a9363adc83906b06fe9829e9a89f37b4922293fb
# The microWakeWord models of that commit (the same ten words as at v2.0.0), by name: each has a .json and a
# .tflite in wakewords/internal/microwakeword/, and the bundle holds these and
# nothing else there (check_wakewords). The port needs alexa, okay_nabu and stop.
# A move to another commit updates this list in the same commit as LVA_COMMIT,
# from `git ls-tree --name-only <commit> -- wakewords/internal/microwakeword/`.
INTERNAL_MWW="alexa choo_choo_homie hey_home_assistant hey_jarvis hey_luna hey_morgan hey_mycroft okay_computer okay_nabu stop"

# Four libraries have no wheel for this system on PyPI and are built here from
# their source distribution (name, version, sha256 of the .tar.gz on PyPI; the
# versions must equal the lines of the requirements file, which is checked).
SDISTS="
pymicro-features 2.0.2 0d0bed7843ec78b6ced82d1a2dcddeb4fe5df61b3af80a281d0868c8e279c727
pymicro-wakeword 2.5.0 2355c1cb3fbfe4a59f4eccd6f17bd3eca260f7c6fb701fe3c44ccc98d49dd19e
pyopen-wakeword 1.1.0 080c0bda64d9aa4dd254413ba6fa417bd090c566c0610ebbb571d81f27851602
webrtc-noise-gain 1.3.0 67c96337db3b074a7a5dce0936c98a93886f22a0724e4387198ae86f31914643
"
# webrtc-noise-gain's setup.py subclasses setuptools' UnixCCompiler. The bundle
# it replaces was built with setuptools 73.0.1, which is the one known to work,
# so this one library is built with that version, outside the bundle, in a
# throwaway venv. (setuptools 84 still has the module as a shim; nothing has
# tried the build with it.)
WEBRTC_SETUPTOOLS=73.0.1

die() {
	echo "build-voice-venv: $*" >&2
	exit 1
}

# check_wakewords SITE: refuse the bundle unless SITE/wakewords/internal/microwakeword
# holds exactly the words of INTERNAL_MWW, each with its .json and .tflite, and no
# other file, and unless SITE/wakewords/internal/openwakeword (openWakeWord's
# CC BY-NC-SA 4.0 models) and SITE/local (v1.1.18's download folder) do not exist.
check_wakewords() {
	_mww=$1/wakewords/internal/microwakeword
	[ -d "$_mww" ] || die "wakewords/internal/microwakeword is missing"
	for _w in $INTERNAL_MWW; do
		[ -f "$_mww/$_w.json" ] || die "wakewords/internal/microwakeword/$_w.json is missing"
		[ -f "$_mww/$_w.tflite" ] || die "wakewords/internal/microwakeword/$_w.tflite is missing"
	done
	for _f in "$_mww"/* "$_mww"/.[!.]* "$_mww"/..?*; do
		[ -e "$_f" ] || [ -L "$_f" ] || continue
		_b=${_f##*/}
		case $_b in
		*.json) _w=${_b%.json} ;;
		*.tflite) _w=${_b%.tflite} ;;
		*) _w= ;;
		esac
		case " $INTERNAL_MWW " in
		*" $_w "*) [ -n "$_w" ] && [ -f "$_f" ] && [ ! -L "$_f" ] && continue ;;
		esac
		die "wakewords/internal/microwakeword/$_b is not a file of the words in INTERNAL_MWW"
	done
	[ ! -e "$1/wakewords/internal/openwakeword" ] && [ ! -L "$1/wakewords/internal/openwakeword" ] \
		|| die "wakewords/internal/openwakeword is in the bundle"
	[ ! -e "$1/local" ] && [ ! -L "$1/local" ] || die "local/ is in the bundle"
}

# 0. The place must be the right one.
[ "$(id -u)" = 0 ] || die "run as root, in a throwaway chroot"
[ "$(uname -m)" = aarch64 ] || die "this is $(uname -m), not aarch64"
# (pmbootstrap's build root has no /etc/alpine-release: it is made from apk-tools alone.)
command -v apk > /dev/null || die "this is not Alpine (no apk)"
for _f in "$REQ" "$CHECKS" "$HERE/voice-licenses/README.txt" "$TFLITE" "$HERE/biscuit-voice-assistant.initd" \
	"$HERE/biscuit-earcon-map.py" "$HERE/lva-src/__main__.py"; do
	[ -f "$_f" ] || die "missing $_f"
done
# The TensorFlow Lite archive stays as it is: it is built elsewhere and the
# package pins its sum. Refuse one that is not the one the package pins.
TFLITE_SUM=$(sha256sum "$TFLITE" | cut -d' ' -f1)
if [ -f "$HERE/biscuit-voice.lock.sha256" ]; then
	_want=$(grep ' tflite-aarch64-musl.tar.gz$' "$HERE/biscuit-voice.lock.sha256" | cut -d' ' -f1)
	[ "$_want" = "$TFLITE_SUM" ] || die "tflite-aarch64-musl.tar.gz is not the archive biscuit-voice.lock.sha256 pins"
fi

export PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1

# python3 and python3-dev: the venv and the source builds. py3-pip: the system
# pip the venv starts from. py3-numpy and py3-ifaddr: the two libraries the venv
# takes from Alpine (the voice subpackage's depends= names them), so they must be
# here, or pip would be asked for a numpy it has no wheel of at the version
# soundcard needs. mpv-libs: libmpv, which python-mpv loads when it is imported (the
# voice subpackage depends on it). build-base and git: the source builds and the git install.
# py3-zeroconf, py3-aiohttp and the rest are NOT installed: the venv has its own
# zeroconf, and nothing in it needs aiohttp. Were they here, `--ignore-installed`
# below would still put the venv's own copies in, and the import check at the end
# would still name every module that came from outside.
apk add --quiet python3 python3-dev py3-pip py3-numpy py3-ifaddr build-base linux-headers git ca-certificates tar gzip mpv-libs
# The venv sees the system's site-packages (--system-site-packages), and `pip check` below
# checks the whole set. A build root that has been used for the Sendspin recipe holds
# py3-aiohttp (and the libraries it pulled in); aiohttp 3.14.3 asks for multidict<7 and
# the root has multidict 7.2.1, so `pip check` failed on run 4 of this recipe (23:33 UTC,
# 22 November 2026) for a package nobody here uses. The two packages the comment above says
# are not wanted are removed if they are there; apk says nothing if they are not.
apk del --quiet py3-aiohttp py3-zeroconf 2> /dev/null || true
python3 -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 15) else 1)' \
	|| die "the bundle is Python 3.15 (the package and the start script name python3.15); this is $(python3 -V)"

rm -rf "$VENV" "$BUILD"
mkdir -p "$(dirname "$VENV")" "$BUILD/src" "$BUILD/wheels"

# 1. The four source builds, each into a wheel in $BUILD/wheels. Nothing they
# need to build (setuptools, wheel, pybind11 and the rest) goes into the venv.
/usr/bin/python3 -m venv --system-site-packages "$BUILD/webrtc-tools"
"$BUILD"/webrtc-tools/bin/pip install --quiet "setuptools==$WEBRTC_SETUPTOOLS"

echo "$SDISTS" | while read -r _name _ver _sum; do
	[ -n "$_name" ] || continue
	grep -qix "$_name==$_ver" "$REQ" || die "$_name==$_ver is not a line of voice-venv-requirements.txt"
	python3 -I - "$_name" "$_ver" "$BUILD/src" <<'PY'
import hashlib, json, sys, urllib.request
name, ver, dest = sys.argv[1:4]
meta = json.load(urllib.request.urlopen("https://pypi.org/pypi/%s/%s/json" % (name, ver), timeout=60))
sdists = [u for u in meta["urls"] if u["packagetype"] == "sdist"]
assert len(sdists) == 1, "expected one source distribution of %s %s" % (name, ver)
u = sdists[0]
data = urllib.request.urlopen(u["url"], timeout=300).read()
assert hashlib.sha256(data).hexdigest() == u["digests"]["sha256"], "download differs from the sum PyPI lists"
open("%s/%s" % (dest, u["filename"]), "wb").write(data)
print(u["filename"], u["digests"]["sha256"])
PY
done
for _f in "$BUILD"/src/*.tar.gz; do
	_base=$(basename "$_f")
	_sum=$(sha256sum "$_f" | cut -d' ' -f1)
	echo "$SDISTS" | grep -q " $_sum\$" || die "$_base has sha256 $_sum, which is not one of the sums in SDISTS"
done
[ "$(ls "$BUILD"/src/*.tar.gz | wc -l)" = 4 ] || die "expected four source distributions in $BUILD/src"

# The interpreter is named by its full path. pmbootstrap 3.12.1's build root puts /sbin and
# /usr/sbin before /usr/bin in PATH, and `python3 -m venv` then recorded /usr/sbin/python3
# (bin/python3 -> /usr/sbin/python3, home = /usr/sbin, found by run 1 of the voice recipe's
# own check on 22 November 2026). On a unit that path need not exist; this morning's bundle
# (pmbootstrap 3.10.1) had /usr/bin/python3, which is Alpine's own place for it.
/usr/bin/python3 -m venv --system-site-packages "$VENV"
[ "$(readlink "$VENV/bin/python3")" = /usr/bin/python3 ] || die "bin/python3 is not a link to /usr/bin/python3"
# Only pip is upgraded (see build-sendspin-venv.sh: this line once installed
# setuptools and wheel too, and they shipped).
"$VENV"/bin/pip install --quiet --upgrade pip

for _f in "$BUILD"/src/pymicro_features-*.tar.gz "$BUILD"/src/pymicro_wakeword-*.tar.gz \
	"$BUILD"/src/pyopen_wakeword-*.tar.gz; do
	"$VENV"/bin/pip wheel --quiet --no-deps -w "$BUILD/wheels" "$_f"
done
# webrtc-noise-gain 1.3.0's sources use uint32_t and the like without including <cstdint>;
# GCC 15 (Alpine edge) no longer pulls it in by itself (task_queue_base.h: "'uint32_t' has not
# been declared"). The sources are not edited: every compile gets <stdint.h> first, which
# C and C++ files both accept. Checked on all 290 sources of the extension with -fsyntax-only.
CFLAGS="-include stdint.h" CXXFLAGS="-include stdint.h" "$BUILD"/webrtc-tools/bin/pip wheel --quiet --no-deps --no-build-isolation -w "$BUILD/wheels" "$BUILD"/src/webrtc_noise_gain-*.tar.gz
echo "wheels built:"
ls -l "$BUILD/wheels"
[ "$(ls "$BUILD"/wheels/*.whl | wc -l)" = 4 ] || die "expected four wheels in $BUILD/wheels"

# 2. Everything from the requirements file, and nothing else: --no-deps, so the
# file is the whole list; --ignore-installed, so that a library that Alpine also
# has (zeroconf, cryptography, cffi ...) is installed in the venv anyway;
# --only-binary, so that a library never falls back to a build of its own (the
# four wheels of step 1 are found by --find-links; PyPI's manylinux wheels of the
# two wake engines do not fit a musl system and are not taken).
"$VENV"/bin/pip install --quiet --no-deps --ignore-installed --no-compile --only-binary :all: \
	--find-links "$BUILD/wheels" -r "$REQ"
# The four built here must be the ones built here.
for _d in pymicro_features-2.0.2 pymicro_wakeword-2.5.0 pyopen_wakeword-1.1.0 webrtc_noise_gain-1.3.0; do
	grep -q '^Tag: .*linux_aarch64$' "$SP/$_d.dist-info/WHEEL" || die "$_d is not the wheel built here"
done

# 3. The voice assistant, from its commit. pip builds it in its own isolated
# environment (setuptools>=62.3 and setuptools-scm>=8 from PyPI, which do not
# ship). Since v2.2.1 (#725) pyproject.toml has a [tool.setuptools_scm] table, so
# the version comes from the git tags of pip's clone (v2.2.1 -> 2.2.1) and the
# dist-info is no longer linux_voice_assistant-0.0.0; its name is not assumed:
# there must be exactly one linux_voice_assistant-*.dist-info, and the package's
# check reads its direct_url.json (the commit), never its name.
"$VENV"/bin/pip install --quiet --no-deps --ignore-installed --no-compile "git+$LVA_REPO@$LVA_COMMIT"
[ "$(ls -d "$SP"/linux_voice_assistant-*.dist-info | wc -l)" = 1 ] \
	|| die "expected exactly one linux_voice_assistant-*.dist-info in $SP"
[ -f "$SP"/linux_voice_assistant-*.dist-info/direct_url.json ] \
	|| die "the linux_voice_assistant dist-info has no direct_url.json"
grep -q "$LVA_COMMIT" "$SP"/linux_voice_assistant-*.dist-info/direct_url.json \
	|| die "linux_voice_assistant is not at $LVA_COMMIT"
echo "linux-voice-assistant installed as $(basename "$SP"/linux_voice_assistant-*.dist-info)"

# 4. What upstream's code looks for beside the package (_REPO_DIR is
# site-packages: sounds/ and wakewords/) and pip does not install. The source
# tree comes from a second clone at the same commit. The wake word layout (#591, the
# same at v2.2.1 as at v2.0.0) is wakewords/{internal,downloaded,custom}/{microwakeword,openwakeword}:
# only internal/microwakeword is copied, file by file; downloaded/ and custom/
# are made empty (the assistant saves the words Home Assistant sends in
# downloaded/microwakeword). wakewords/internal/openwakeword/ is NOT copied
# (CC BY-NC-SA 4.0; the package refuses it). There is no local/ any more:
# v2.0.0 and v2.2.1 ignore --download-dir.
git clone --quiet "$LVA_REPO" "$BUILD/lva"
git -C "$BUILD/lva" checkout --quiet --detach "$LVA_COMMIT"
[ "$(git -C "$BUILD/lva" rev-parse HEAD)" = "$LVA_COMMIT" ] || die "the clone is not at $LVA_COMMIT"
cp -R "$BUILD/lva/sounds" "$SP/sounds"
for _d in internal/microwakeword downloaded/microwakeword downloaded/openwakeword \
	custom/microwakeword custom/openwakeword; do mkdir -p "$SP/wakewords/$_d"; done
for _f in "$BUILD"/lva/wakewords/internal/microwakeword/*; do
	[ -f "$_f" ] && cp "$_f" "$SP/wakewords/internal/microwakeword/"
done
find "$SP/sounds" "$SP/wakewords" -type f -exec chmod 644 {} +
check_wakewords "$SP"
[ -f "$SP/sounds/pipeline_ended_low.flac" ] || die "sounds/pipeline_ended_low.flac is missing (the default pipeline-ended sound since v2.0.0)"

# 5. The wake engines and the TensorFlow Lite runtime. Both engines' sdists carry
# an x86-64 glibc libtensorflowlite_c.so that cannot load here. In pymicro_wakeword/lib
# it is replaced by the contents of the TensorFlow Lite archive (the same files
# the package unpacks into /usr/lib/biscuit-tflite; the package then turns the
# two libtensorflowlite_c.so into links to that copy, and the init script puts
# both directories on LD_LIBRARY_PATH). pyopen_wakeword/lib is left empty: the
# package puts its link there.
rm -f "$SP"/pymicro_wakeword/lib/* "$SP"/pyopen_wakeword/lib/*
mkdir -p "$SP/pymicro_wakeword/lib" "$SP/pyopen_wakeword/lib"
tar -xzf "$TFLITE" -C "$SP/pymicro_wakeword/lib" --no-same-owner --exclude=THIRD_PARTY_LICENSES
[ -f "$SP/pymicro_wakeword/lib/libtensorflowlite_c.so" ] || die "the TensorFlow Lite archive has no libtensorflowlite_c.so"
[ -f "$SP/pymicro_wakeword/lib/libtensorflow-lite.so" ] || die "the TensorFlow Lite archive has no libtensorflow-lite.so"
# openWakeWord's pretrained models are CC BY-NC-SA 4.0: only the two feature
# extractors (Apache-2.0) stay in pyopen_wakeword (and nothing uses it by default).
find "$SP/pyopen_wakeword/models" -type f ! -name melspectrogram.tflite ! -name embedding_model.tflite -delete
if find "$VENV" \( -path '*/wakewords/internal/openwakeword*' -o -name '*_v0.1.*' -o -name '*.glibc' \) | grep -q .; then
	die "openWakeWord's models or a glibc TensorFlow Lite library are in the bundle"
fi

# 6. The licence texts that no distribution carries: voice-licenses/ (the
# webrtc-noise-gain components and the GCC runtime library) and the TensorFlow
# Lite archive's own.
mkdir "$VENV/THIRD_PARTY_LICENSES" "$BUILD/tflite-licenses"
cp -R "$HERE"/voice-licenses/. "$VENV/THIRD_PARTY_LICENSES/"
tar -xzf "$TFLITE" -C "$BUILD/tflite-licenses" --no-same-owner ./THIRD_PARTY_LICENSES
cp -R "$BUILD/tflite-licenses/THIRD_PARTY_LICENSES" "$VENV/THIRD_PARTY_LICENSES/tensorflow-lite"
# README.txt names the two bundled copies of libgcc_s by file name. A wheel that
# bundles another build of it has another name: stop, and fix the text.
for _lib in "$SP"/*.libs/libgcc_s-*.so.1; do
	grep -q "$(basename "$_lib")" "$VENV/THIRD_PARTY_LICENSES/README.txt" \
		|| die "$(basename "$_lib") is not named in voice-licenses/README.txt: a wheel bundles another libgcc_s; update the text"
done
for _name in $(grep -o 'libgcc_s-[0-9a-f]*\.so\.1' "$VENV/THIRD_PARTY_LICENSES/README.txt" | sort -u); do
	ls "$SP"/*.libs/"$_name" > /dev/null 2>&1 || die "voice-licenses/README.txt names $_name, which is not in the bundle"
done

# 7. The checks. First the ones that look at the files, then the ones that run it.
# The checks run from a copy of their own, so that no script directory is on sys.path.
mkdir -p "$BUILD/checks"
cp "$CHECKS" "$BUILD/checks/voice-venv-checks.py"
CHECKS=$BUILD/checks/voice-venv-checks.py
CK="$VENV/bin/python -I $CHECKS"
$CK buildtools "$VENV" || die "a build tool is in the bundle"
$CK paths "$VENV" "$BUILD"
$CK elf "$VENV"
"$VENV"/bin/pip check

# Only numpy and ifaddr may come from outside the venv. Their Alpine versions:
"$VENV"/bin/python -I -c 'import importlib.metadata as m; print("from Alpine: numpy", m.version("numpy"), "ifaddr", m.version("ifaddr"))'

# A stand-in for the sound library: soundcard connects to the sound server while
# it is imported (and fails without one), and reads sys.argv[1] to do it. Only
# this module is replaced. The port's own files (lva-src/) are laid over a copy
# of the package, as the APKBUILD lays them over the installed one, so that the
# port's code is checked against the libraries it has just been given.
# Upstream's peripheral_api/ package (#614) goes first, as the APKBUILD deletes
# it: a package of that name would shadow the port's single peripheral_api.py,
# and the check would import upstream's version 2 code instead of the port's.
# The file names of lva-src/ are flat; where they land inside the package is the
# table below (the same as the APKBUILD's: pipeline_standard.py and
# pipeline_wake_word_verification.py go into pipeline/, wake_word_download.py
# into wake_word/ as download.py, libmpv.py into player/).
mkdir -p "$BUILD/stub" "$BUILD/overlay"
cat > "$BUILD/stub/soundcard.py" <<'PY'
def __getattr__(name):
    return lambda *args, **kwargs: []
PY
cp -R "$SP/linux_voice_assistant" "$BUILD/overlay/linux_voice_assistant"
rm -rf "$BUILD/overlay/linux_voice_assistant/peripheral_api"
for _f in "$HERE"/lva-src/*.py; do
	case $(basename "$_f") in
	libmpv.py) cp "$_f" "$BUILD/overlay/linux_voice_assistant/player/libmpv.py" ;;
	pipeline_standard.py) cp "$_f" "$BUILD/overlay/linux_voice_assistant/pipeline/standard.py" ;;
	pipeline_wake_word_verification.py) cp "$_f" "$BUILD/overlay/linux_voice_assistant/pipeline/wake_word_verification.py" ;;
	wake_word_download.py) cp "$_f" "$BUILD/overlay/linux_voice_assistant/wake_word/download.py" ;;
	*) cp "$_f" "$BUILD/overlay/linux_voice_assistant/$(basename "$_f")" ;;
	esac
done

cd /tmp
# Upstream's package as it is, then the port's files over it: every module and
# every library the port's code uses imports, and only numpy and ifaddr come from
# outside the venv.
PYTHONPATH="$BUILD/stub" "$VENV"/bin/python -B "$CHECKS" imports "$VENV"
PYTHONPATH="$BUILD/overlay:$BUILD/stub" "$VENV"/bin/python -B "$CHECKS" imports "$VENV"
# The start script, from the place the package unpacks the archive to, as the
# init script starts the assistant (but the unpatched one: PYTHONPATH keeps only
# the stand-in in front).
PYTHONPATH="$BUILD/stub" "$VENV"/bin/linux-voice-assistant --help > /dev/null
# The port's --help defines every option the init script and the earcon table pass.
PYTHONPATH="$BUILD/overlay:$BUILD/stub" "$VENV"/bin/python -B -m linux_voice_assistant --help > "$BUILD/help.txt"
"$VENV"/bin/python -I "$CHECKS" options "$BUILD/help.txt" "$HERE/biscuit-voice-assistant.initd" "$HERE/biscuit-earcon-map.py"
# The wake-word engine loads the TensorFlow Lite runtime of the archive and a
# model, and runs on silence; webrtc-noise-gain runs on a frame.
LD_LIBRARY_PATH="$SP/pymicro_wakeword/lib" "$VENV"/bin/python -I "$CHECKS" engine "$VENV"
# The copy of the runtime in the bundle is the archive's, file for file.
for _f in "$SP"/pymicro_wakeword/lib/*; do
	_dir=$(mktemp -d)
	tar -xzf "$TFLITE" -C "$_dir" --no-same-owner "./$(basename "$_f")"
	cmp -s "$_f" "$_dir/$(basename "$_f")" || die "$_f differs from the TensorFlow Lite archive"
	rm -rf "$_dir"
done

# 8. Pack. No compiled Python files (the checks wrote none; this is belt and
# braces: the archive must not depend on when it was made), the lock the package
# reads, and a reproducible archive: sorted names, root-owned with no names
# stored, one fixed mtime and no gzip timestamp.
find "$VENV" -name __pycache__ -prune -exec rm -rf {} +
"$VENV"/bin/python -I -B "$CHECKS" lock "$VENV" "$LOCKDIR/biscuit-voice.requirements.lock" "$LVA_COMMIT"
MTIME=${SOURCE_DATE_EPOCH:-1790640000}
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime="@$MTIME" \
	--format=gnu -C "$(dirname "$VENV")" -cf - "$(basename "$VENV")" \
	| gzip -n -9 > "$OUT"
# The pipeline hides a tar failure from set -e; a truncated archive fails here.
tar -tzf "$OUT" > /dev/null
if tar -tzf "$OUT" | grep -q -e '__pycache__' -e '\.pyc$'; then
	die "the archive holds compiled Python files"
fi
# The three sums the package checks (sha256sum -c in package()): the bundle, the
# TensorFlow Lite archive (unchanged) and the lock.
{
	printf '%s  %s\n' "$(sha256sum "$OUT" | cut -d' ' -f1)" biscuit-voice-venv.tar.gz
	printf '%s  %s\n' "$TFLITE_SUM" tflite-aarch64-musl.tar.gz
	printf '%s  %s\n' "$(sha256sum "$LOCKDIR/biscuit-voice.requirements.lock" | cut -d' ' -f1)" biscuit-voice.requirements.lock
} > "$LOCKDIR/biscuit-voice.lock.sha256"
echo "wrote $OUT ($(stat -c%s "$OUT") bytes), $LOCKDIR/biscuit-voice.requirements.lock, $LOCKDIR/biscuit-voice.lock.sha256"
