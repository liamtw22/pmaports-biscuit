#!/bin/sh
# Build biscuit-call-dsp for the PC level tests, against a SpeexDSP you point at.
#
#   SPEEXDSP_PREFIX=/path/to/prefix sh build-call-dsp.sh [OUTDIR]
#
# SPEEXDSP_PREFIX is a directory with include/speex/speex_echo.h,
# include/speex/speex_preprocess.h and libspeexdsp.{a,so} in lib, lib64 or
# lib/<multiarch>: an extracted speexdsp-dev package (dpkg-deb -x, apk extract)
# or a local install. Nothing is downloaded here. Without it this exits 3 with a
# message, and the test skips.
#
# Writes OUTDIR/biscuit-call-dsp. OUTDIR defaults to
# ${BISCUIT_TEST_TMP:-/tmp}/call-level-build.
#
# CALL_SRC  directory holding biscuit-call-dsp.c and biscuit-echo-reference.c
#           (default: the device directory of this checkout). Pointing it at a
#           copy with one constant changed builds that variant, which is how a
#           proposed gain change is measured without touching the tree.
# EXTRA     further compiler arguments.
#
# The compiler line is the APKBUILD's for biscuit-call-dsp:
#   ${CC:-gcc} $CFLAGS $LDFLAGS -O2 -I"$srcdir" -o biscuit-call-dsp \
#       biscuit-call-dsp.c biscuit-echo-reference.c -lspeexdsp -lm
# plus the include and library directories of SPEEXDSP_PREFIX (and an rpath, so a
# shared libspeexdsp from the prefix is found at run time).
set -eu

here=$(cd "$(dirname "$0")" && pwd)
out=${1:-${BISCUIT_TEST_TMP:-/tmp}/call-level-build}
src=${CALL_SRC:-$here/../../../../device/testing/device-amazon-biscuit}

if [ -z "${SPEEXDSP_PREFIX:-}" ]; then
	echo "SPEEXDSP_PREFIX is not set (a directory with include/speex and lib/libspeexdsp)" >&2
	exit 3
fi
if [ ! -f "$SPEEXDSP_PREFIX/include/speex/speex_preprocess.h" ] ||
   [ ! -f "$SPEEXDSP_PREFIX/include/speex/speex_echo.h" ]; then
	echo "no speex_preprocess.h / speex_echo.h under $SPEEXDSP_PREFIX/include/speex" >&2
	exit 3
fi
# lib, lib64, or a multiarch directory (an extracted Debian or Ubuntu package).
libdir=
for d in lib lib64 lib/x86_64-linux-gnu lib/aarch64-linux-gnu; do
	if ls "$SPEEXDSP_PREFIX/$d"/libspeexdsp.* >/dev/null 2>&1; then
		libdir=$SPEEXDSP_PREFIX/$d
		break
	fi
done
if [ -z "$libdir" ]; then
	echo "no libspeexdsp.{a,so} under $SPEEXDSP_PREFIX/{lib,lib64,lib/*-linux-gnu}" >&2
	exit 3
fi

# Debian's and Ubuntu's libspeexdsp-dev 1.2~rc1.2 includes <speex/speex_types.h>
# and does not ship it (libspeex-dev does): a stand-in with the same four
# typedefs, from this folder, is added then. The library is not changed.
shim=
if grep -q '"speex/speex_types.h"' "$SPEEXDSP_PREFIX/include/speex/speex_echo.h" &&
   [ ! -f "$SPEEXDSP_PREFIX/include/speex/speex_types.h" ]; then
	shim="-I$here/shim"
fi

mkdir -p "$out"
# shellcheck disable=SC2086
${CC:-gcc} ${CFLAGS:-} ${LDFLAGS:-} -O2 ${EXTRA:-} \
	-I"$src" -I"$SPEEXDSP_PREFIX/include" $shim \
	-o "$out/biscuit-call-dsp" \
	"$src/biscuit-call-dsp.c" "$src/biscuit-echo-reference.c" \
	-L"$libdir" -Wl,-rpath,"$libdir" -lspeexdsp -lm
echo "built $out/biscuit-call-dsp"
