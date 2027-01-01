#!/bin/sh
# Rebuild biscuit-sendspin-venv.tar.gz.
#
# WHY THIS EXISTS: the venv shipped as a prebuilt 30 MB tarball with no recipe
# anywhere in this tree. Nobody could reproduce it, audit what was in it, or
# rebuild it after a dependency changed. This script is that recipe, written
# from the shipped venv's own metadata on 2026-09-20.
#
# RUN IT IN AN aarch64 CHROOT, not on the host:
#   pmbootstrap -p <aports> chroot -b aarch64 -- sh /path/to/build-sendspin-venv.sh
# The result is /tmp/biscuit-sendspin-venv.tar.gz, to be copied over the copy
# in this directory and re-checksummed with `pmbootstrap checksum`.
#
# EXPECT IT TO TAKE ABOUT AN HOUR. Building av from source compiles roughly a
# hundred Cython modules under qemu emulation; that single step is most of the
# wall time.
set -eu
# pip must not reuse a wheel from an earlier build in this root (av takes about an hour to
# compile and is the point of this recipe): no cache.
export PIP_NO_CACHE_DIR=1

# The venv is built AT ITS FINAL PATH: the console scripts' shebangs (bin/sendspin
# starts with #!<this path>/bin/python3), bin/activate, pyvenv.cfg and the
# compiled .pyc files all record the path the venv was made in, and the package
# unpacks the archive into /usr/lib. Built under /tmp, bin/sendspin pointed at an
# interpreter that does not exist on the unit and the player did not start (found
# by running `sendspin daemon --help` in the installed root, 22 November 2026).
# Only run this in a throwaway chroot: it replaces /usr/lib/sendspin there.
# The path is fixed, not a setting: the end check below runs the start script
# from this place, which is the place the package puts it.
VENV=/usr/lib/sendspin
OUT=${OUT:-/tmp/biscuit-sendspin-venv.tar.gz}
HERE=$(cd "$(dirname "$0")" && pwd)

# The upstream CLI, pinned to the commit of release 9.1.0 (before it: 7.5.0,
# commit 22b9ff308afe, which the shipped venv recorded in its direct_url.json).
# This is UPSTREAM, not our fork: our changes are applied
# afterwards by the .diff files in the APKBUILD's source=, not baked in here.
SENDSPIN_REPO=https://github.com/Sendspin/sendspin-cli
SENDSPIN_COMMIT=b4ea1942aac0716ad27a14693fa20d279fce3464

# tar is GNU tar: busybox tar has no --sort/--owner/--mtime for the
# reproducible archive at the end.
# py3-zeroconf, py3-numpy, py3-aiohttp and py3-typing-extensions are the four
# distributions the venv borrows from the system directly (the subpackage's
# depends= names them; typing_extensions is what mashumaro imports): they must
# be installed here, or pip would put its own copies into the venv.
# ffmpeg-dev: Alpine's current FFmpeg (9.1 on 18 December 2026; 9.0.2 on
# 22 November, whose pkg-config files say libavcodec 63, libavutil 61,
# libavformat 63, libavfilter 12, libavdevice 63, libswscale 10,
# libswresample 7; a minor FFmpeg release keeps those majors, and the check
# after the install stops a build that is not on libavcodec 63). av 19.1.0 supports FFmpeg 9.x
# and links those libraries; the package declares them from the ELF headers
# (so:libavcodec.so.63 and the rest, provided by ffmpeg-libavcodec and its
# siblings). Until 22 November this said ffmpeg8-dev, for av 18.1.0, which
# supports FFmpeg 8 only. A chroot that still has ffmpeg8-dev installed must
# lose it first ("apk del ffmpeg8-dev"): both put a libavcodec.pc on the
# pkg-config path and av would be built against whichever pkgconf finds first;
# the check after the install refuses a build that is not against FFmpeg 9.
apk add --quiet python3 python3-dev py3-pip py3-zeroconf py3-numpy py3-aiohttp \
	py3-typing-extensions build-base pkgconf linux-headers ffmpeg-dev git tar gzip

rm -rf "$VENV"
mkdir -p "$(dirname "$VENV")"
# --system-site-packages, matching the shipped venv: several imports resolve
# to the system python rather than the venv, py3-zeroconf among them.
# The interpreter is named by its full path. pmbootstrap 3.12.1's build root puts /sbin and
# /usr/sbin before /usr/bin in PATH, and `python3 -m venv` then recorded /usr/sbin/python3
# (bin/python3 -> /usr/sbin/python3, home = /usr/sbin, found by run 1 of the voice recipe's
# own check on 22 November 2026). On a unit that path need not exist; this morning's bundle
# (pmbootstrap 3.10.1) had /usr/bin/python3, which is Alpine's own place for it.
/usr/bin/python3 -m venv --system-site-packages "$VENV"
[ "$(readlink "$VENV/bin/python3")" = /usr/bin/python3 ] \
	|| { echo "build-sendspin-venv: bin/python3 is not a link to /usr/bin/python3" >&2; exit 1; }
# Only pip is upgraded. setuptools and wheel are NOT installed into the venv:
# pip builds av and sendspin from source in its own isolated build
# environments, nothing needs them at run time, and whatever is installed here
# ships. This line used to read "pip setuptools wheel"; wheel requires
# packaging, and setuptools vendors a dozen distributions of its own, one of
# them LGPL, so the bundle grew by three distributions (and about 10 MB) that
# the 7.5.0 bundle never had. The guard further down keeps them out.
"$VENV"/bin/pip install --quiet --upgrade pip

# av FIRST and FROM SOURCE. The PyPI wheel bundles its own FFmpeg built
# --enable-gpl with libx264 and libx265, which would make this package a
# redistributor of GPL binaries with no corresponding source - for three audio
# codecs (flac in, flac out, opus out). Built from source it links the distro
# libraries instead, which Alpine already ships here for mpv. Installing it
# first means a later resolver pass cannot quietly swap the wheel back in.
"$VENV"/bin/pip install --no-binary av "av==19.1.0"

"$VENV"/bin/pip install -r "$HERE/sendspin-venv-requirements.txt"
"$VENV"/bin/pip install "git+$SENDSPIN_REPO@$SENDSPIN_COMMIT"

# av must have been built against FFmpeg 9 (libavcodec major 63), the libraries
# the package declares; a build against FFmpeg 8 (62) would load on a unit only
# while the compatibility packages stay installed. av.library_versions maps each
# library to a (major, minor, micro) value (av/_core.py, av 19.0.2 and 19.1.0).
"$VENV"/bin/python -c 'import av,sys; v=av.library_versions["libavcodec"]; print("av", av.__version__, "on libavcodec", v, "FFmpeg", av.ffmpeg_version_info); sys.exit(0 if v[0] == 63 else "av was not built against FFmpeg 9 (libavcodec 63)")'

# Refuse to ship what this whole exercise removed.
if [ -d "$VENV/lib/python3.15/site-packages/av.libs" ]; then
	echo "build-sendspin-venv: av.libs present - the wheel was used, not source" >&2
	exit 1
fi
if find "$VENV" -iname '*x264*' -o -iname '*x265*' | grep -q .; then
	echo "build-sendspin-venv: GPL x264/x265 present, refusing to package" >&2
	exit 1
fi

# Build tools must not ship. Fails if setuptools, wheel or packaging is in the
# venv, or if a distribution in the venv requires one of them: then it is a
# run-time dependency, not a build tool, and somebody has to decide (and name
# it in sendspin-venv-requirements.txt). An extra counts when another
# distribution in the venv asks for it. pip must also find the whole set
# consistent, system packages included.
"$VENV"/bin/python -I - <<'PY'
import importlib.metadata as md, sys, sysconfig
from pip._vendor.packaging.requirements import Requirement
from pip._vendor.packaging.utils import canonicalize_name as canon

tools = {"setuptools", "wheel", "packaging"}
dists = {canon(d.metadata["Name"]): d for d in md.distributions(path=[sysconfig.get_paths()["purelib"]])}
asked = {}
for d in dists.values():
    for line in d.requires or []:
        req = Requirement(line)
        asked.setdefault(canon(req.name), set()).update(req.extras)
bad = ["%s %s is in the venv" % (n, dists[n].version) for n in sorted(tools & set(dists))]
for name, d in sorted(dists.items()):
    if name in tools:
        continue
    for line in d.requires or []:
        req = Requirement(line)
        if canon(req.name) in tools and (req.marker is None or any(
                req.marker.evaluate({"extra": e}) for e in [""] + sorted(asked.get(name, ())))):
            bad.append("%s requires %s" % (name, line))
for line in bad:
    print("build-sendspin-venv: build tool in the bundle: " + line, file=sys.stderr)
sys.exit(1 if bad else 0)
PY
"$VENV"/bin/pip check

"$VENV"/bin/python -c 'import av; [av.CodecContext.create(c,m) for c,m in (("flac","r"),("flac","w"),("libopus","w"))]'
# What aiosendspin 10.2.2's own codec code asks of av (aiosendspin/audio/codecs.py):
# the opus check opens both directions of libopus, the encoders are made with
# AudioCodecContext and opened under av.logging.Capture.
"$VENV"/bin/python -c 'import av; av.codec.Codec("libopus","w"); av.codec.Codec("libopus","r"); av.codec.Codec("flac","w"); av.AudioCodecContext.create("flac","w"); av.logging.Capture; av.AudioResampler'
# The new sendspin and its network stack must import before anything is packed
# (this is the check that would have caught a missing cryptography or noiseprotocol).
# (The noiseprotocol distribution installs the module `noise`.)
"$VENV"/bin/python -c 'import aiosendspin, aiosendspin.client, aiosendspin.noise, aiosendspin.server, sendspin.cli, cryptography, cpace, noise'
# The start script must run from the place the package unpacks the archive to
# (the init script starts /usr/lib/sendspin/bin/sendspin). The imports above go
# through bin/python and pass wherever the venv was made; this line is the one
# that fails when the scripts name an interpreter that is not there.
/usr/lib/sendspin/bin/sendspin daemon --help > /dev/null

# No compiled Python files in the archive (the checks above ran the code and
# wrote some): the package compiles them itself, after its patches, in
# checked-hash form (APKBUILD, package()), and a file made here would be
# for the wrong bytes the moment a patch touches it. The same two steps as the
# voice bundle's pack stage (build-voice-venv.sh).
find "$VENV" -name __pycache__ -prune -exec rm -rf {} +

# Reproducible archive: sorted names, root-owned with no names stored, one
# fixed mtime and no gzip timestamp, so the same tree always packs to the
# same bytes and nothing about the build machine or its account leaks in.
# abuild resets every packaged file's mtime to SOURCE_DATE_EPOCH anyway, so
# the fixed mtime here changes nothing on the device.
MTIME=${SOURCE_DATE_EPOCH:-1790640000}
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime="@$MTIME" \
	--format=gnu -C "$(dirname "$VENV")" -cf - "$(basename "$VENV")" \
	| gzip -n -9 > "$OUT"
# The pipeline hides a tar failure from set -e; a truncated archive fails here.
tar -tzf "$OUT" > /dev/null
if tar -tzf "$OUT" | grep -q -e '__pycache__' -e '\.pyc$'; then
	echo "build-sendspin-venv: the archive holds compiled Python files" >&2
	exit 1
fi
echo "wrote $OUT ($(stat -c%s "$OUT") bytes)"
