#!/bin/sh
# Build biscuit-dsp for the PC tests, with a stub <alsa/asoundlib.h>.
#
#   sh build.sh [OUTDIR [probe]]
#
# Writes OUTDIR/curve.cfg (make_curve.py), OUTDIR/clip.raw (make_clip.py) and
# OUTDIR/dsp. OUTDIR defaults to ${BISCUIT_TEST_TMP:-/tmp}/dsp-build.
# With "probe" it builds OUTDIR/probe from probe.c instead of OUTDIR/dsp; that
# fails to compile on a tree that lacks a field the probe reads, which is how a
# test of a later change fails on an earlier tree.
#
# DSP_SRC   directory holding biscuit-dsp.c and biscuit-echo-reference.c
#           (default: the device directory of this checkout). Pointing it at a
#           copy of an older tree builds that tree, which is how a test is shown
#           to fail on the cut point.
# STUB_C    the stub that defines the ALSA symbols (default alsa_stub.c).
#           alsa_loop_stub.c (with EXTRA=-DNOW_HOOK=loop_now) lets the daemon loop run.
# EXTRA     further compiler arguments, for example -DPROBE_VOL_SLEW (see probe.c).
#
# The compiler line is the APKBUILD's (-O2 -ffast-math), with the stub include
# path in front, and -lm -lpthread in place of -lasound.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
out=${1:-${BISCUIT_TEST_TMP:-/tmp}/dsp-build}
src=${DSP_SRC:-$here/../../../device/testing/device-amazon-biscuit}
stub=${STUB_C:-$here/alsa_stub.c}
py=${PYTHON:-python3}

mkdir -p "$out"
"$py" -I -B "$here/make_curve.py" "$out/curve.cfg"
"$py" -I -B "$here/make_clip.py" "$out/clip.raw"

if [ "${2:-}" = probe ]; then
	# shellcheck disable=SC2086
	${CC:-gcc} -O2 -ffast-math \
		-DEQ_FACTORY_CURVE="\"$out/curve.cfg\"" ${EXTRA:-} \
		-I"$here" -I"$src" \
		-o "$out/probe" \
		"$here/probe.c" "$src/biscuit-echo-reference.c" "$stub" \
		-lm -lpthread
	echo "built $out/probe"
	exit 0
fi

# shellcheck disable=SC2086
${CC:-gcc} -O2 -ffast-math \
	-DEQ_FACTORY_CURVE="\"$out/curve.cfg\"" ${EXTRA:-} \
	-I"$here" -I"$src" \
	-o "$out/dsp" \
	"$src/biscuit-dsp.c" "$src/biscuit-echo-reference.c" "$stub" \
	-lm -lpthread
echo "built $out/dsp"
