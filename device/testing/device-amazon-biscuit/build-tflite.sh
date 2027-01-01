#!/bin/sh
# build-tflite.sh: build tflite-aarch64-musl.tar.gz (TensorFlow Lite C library, TensorFlow v2.22.0)
# for the Echo Dot 2 voice bundle. First run: the wakecheck lane's VM round, 2026-12-18 (report
# r350.wakecheck.vmA.md); step 5b was added after that run and applied to its output (r350.wakecheck.vmB.md).
#
# Run as root inside the aarch64 pmbootstrap/Alpine chroot (qemu-user is fine), with network:
#   apk add cmake g++ make git python3 linux-headers tar binutils ca-certificates wget
#   TF_SHA256=<sha256 of the v2.22.0 archive> JOBS=4 sh build-tflite.sh
#
# Output: $OUT/tflite-aarch64-musl.tar.gz, $OUT/tflite-aarch64-musl.tar.gz.sha256, $OUT/BUILD-COMMITS.txt,
#         $OUT/build.log is written by the caller (run with `2>&1 | tee`).
#
# Needs from outside: LICENSES_README (a file: the new THIRD_PARTY_LICENSES/README.txt the lane wrote).
#
# Using LiteRT v2.5.0 instead of TensorFlow would change three things only: TF_VERSION/URL (the LiteRT
# tag archive), the cmake source folder (<LiteRT>/tflite/c) and no -DTENSORFLOW_SOURCE_DIR; the licence
# lookup of the "tensorflow" folder (LiteRT's LICENSE). Not recommended (report section 5).
set -eu

TF_VERSION=${TF_VERSION:-2.22.0}
TF_URL=${TF_URL:-https://github.com/tensorflow/tensorflow/archive/refs/tags/v$TF_VERSION.tar.gz}
TF_SHA256=${TF_SHA256:-}
JOBS=${JOBS:-4}
WORK=${WORK:-/tmp/tflite-build}
OUT=${OUT:-$WORK/out}
LICENSES_README=${LICENSES_README:-}
# One fixed mtime like voice-venv's recipe (default 2026-09-28 20:00 UTC; the coordinator may pass another).
MTIME=${SOURCE_DATE_EPOCH:-1790640000}

die() { echo "build-tflite.sh: $*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run as root in the chroot"
[ "$(uname -m)" = aarch64 ] || die "this is not an aarch64 machine ($(uname -m))"
case "$TF_SHA256" in
	'') die "TF_SHA256 is empty: the coordinator fills the sha256 of $TF_URL" ;;
	__*) die "TF_SHA256 is still a placeholder" ;;
esac
[ ${#TF_SHA256} -eq 64 ] || die "TF_SHA256 is not 64 hex characters"
[ -n "$LICENSES_README" ] && [ -f "$LICENSES_README" ] || die "LICENSES_README must name the lane's THIRD_PARTY_LICENSES/README.txt"
for _t in cmake g++ make git python3 tar gzip sha256sum readelf nm wget; do
	command -v "$_t" > /dev/null 2>&1 || die "$_t is missing (apk add cmake g++ make git python3 linux-headers tar binutils ca-certificates wget)"
done
tar --version 2>&1 | grep -q 'GNU tar' || die "GNU tar is needed for --sort=name (apk add tar)"
[ -e /usr/include/linux/limits.h ] || die "linux-headers is missing"

# The chroot's tools, recorded next to the output.
mkdir -p "$WORK" "$OUT"
SRC=$WORK/tensorflow-$TF_VERSION
BUILD=$WORK/tfbuild
[ ! -e "$SRC" ] || die "$SRC exists: use an empty WORK"
[ ! -e "$BUILD" ] || die "$BUILD exists: use an empty WORK"
{
	echo "tensorflow $TF_VERSION"
	echo "url $TF_URL"
	echo "sha256 $TF_SHA256"
	echo "gcc $(g++ -dumpfullversion 2>/dev/null || g++ --version | head -n1)"
	echo "cmake $(cmake --version | head -n1)"
	echo "jobs $JOBS"
	echo "date $(date -u +%Y-%m-%dT%H:%M:%SZ)"
} > "$OUT/BUILD-COMMITS.txt"

# 1. The source archive, checked before anything is unpacked.
# VM round change: TF_ARCHIVE names an already downloaded and commit-checked archive (used instead of fetching).
if [ -n "${TF_ARCHIVE:-}" ]; then
	echo "== using $TF_ARCHIVE"
	cp "$TF_ARCHIVE" "$WORK/tf.tar.gz"
else
	echo "== fetch $TF_URL"
	wget -q -O "$WORK/tf.tar.gz" "$TF_URL"
fi
_got=$(sha256sum "$WORK/tf.tar.gz" | cut -d' ' -f1)
[ "$_got" = "$TF_SHA256" ] || die "archive sha256 is $_got, expected $TF_SHA256"
echo "archive bytes: $(wc -c < "$WORK/tf.tar.gz")" >> "$OUT/BUILD-COMMITS.txt"
tar -xzf "$WORK/tf.tar.gz" -C "$WORK"
[ -f "$SRC/tensorflow/lite/c/CMakeLists.txt" ] || die "the archive has no tensorflow/lite/c/CMakeLists.txt in $SRC"
rm -f "$WORK/tf.tar.gz"

# 2. Configure. TENSORFLOW_SOURCE_DIR must be given: v2.22.0's tensorflow/lite/CMakeLists.txt otherwise
# clones TensorFlow v2.21.0-rc0 from git. RPATH: the build-tree RUNPATH of the old archive named
# /tmp/tfbuild; $ORIGIN is what the libraries need (they sit side by side).
# CMAKE_POLICY_VERSION_MINIMUM: a dependency's old cmake_minimum_required under a CMake 4.
mkdir -p "$BUILD"
cd "$BUILD"
echo "== configure"
cmake "$SRC/tensorflow/lite/c" \
	-DTENSORFLOW_SOURCE_DIR="$SRC" \
	-DCMAKE_BUILD_TYPE=Release \
	-DTFLITE_ENABLE_XNNPACK=OFF -DTFLITE_ENABLE_RUY=ON \
	-DTFLITE_ENABLE_GPU=OFF -DBUILD_SHARED_LIBS=ON \
	-DCMAKE_SKIP_BUILD_RPATH=OFF -DCMAKE_BUILD_WITH_INSTALL_RPATH=ON \
	-DCMAKE_INSTALL_RPATH='$ORIGIN' \
	-DCMAKE_POLICY_VERSION_MINIMUM=3.5 \
	2>&1 | tee "$WORK/configure.log"
if grep -q "Downloading TensorFlow repository" "$WORK/configure.log"; then
	die "CMake fetched its own TensorFlow: TENSORFLOW_SOURCE_DIR was not honoured"
fi

# 3. The musl patch: flatbuffers enables strtoll_l/strtoull_l when _XOPEN_VERSION >= 700, which musl
# sets but cannot provide. At v25.9.23 (and e6463926, the 2.17.0 pin) the switch is one line in
# include/flatbuffers/base.h. Every copy of the header in the build tree is patched (the flatc
# ExternalProject builds from the same source folder). Done after configure, which fetches it.
_patched=0
for _h in $(find "$BUILD" -path '*flatbuffers/include/flatbuffers/base.h' -type f); do
	_n=$(grep -c '^[[:space:]]*#define FLATBUFFERS_LOCALE_INDEPENDENT 1$' "$_h" || true)
	[ "$_n" = 1 ] || die "$_h: expected exactly one '#define FLATBUFFERS_LOCALE_INDEPENDENT 1' line, found $_n (flatbuffers changed: check the musl patch)"
	sed -i 's/^\([[:space:]]*#define FLATBUFFERS_LOCALE_INDEPENDENT\) 1$/\1 0/' "$_h"
	grep -q '^[[:space:]]*#define FLATBUFFERS_LOCALE_INDEPENDENT 0$' "$_h" || die "$_h: patch did not apply"
	_patched=$((_patched + 1))
	echo "patched $_h" >> "$OUT/BUILD-COMMITS.txt"
done
[ "$_patched" -ge 1 ] || die "no flatbuffers/include/flatbuffers/base.h found in the build tree"

# 4. Build.
echo "== make -j$JOBS tensorflowlite_c"
make -j"$JOBS" tensorflowlite_c 2>&1 | tee "$WORK/make.log"
[ -f "$BUILD/libtensorflowlite_c.so" ] || [ -n "$(find "$BUILD" -name libtensorflowlite_c.so -type f | head -n1)" ] || die "no libtensorflowlite_c.so was built"

# 5. Collect every shared library of the build (the tree's own layout does not matter), refuse
# versioned names (the old archive has plain names; a versioned library needs a look first).
STAGE=$WORK/stage
mkdir -p "$STAGE"
for _so in $(find "$BUILD" -name '*.so' -type f | sort); do
	_b=$(basename "$_so")
	[ ! -e "$STAGE/$_b" ] || die "two libraries named $_b in the build tree"
	cp "$_so" "$STAGE/$_b"
done
if [ -n "$(find "$BUILD" \( -name '*.so.*' \) \( -type f -o -type l \) | head -n1)" ]; then
	die "versioned shared libraries in the build tree: look before packing: $(find "$BUILD" -name '*.so.*' | head)"
fi
[ -f "$STAGE/libtensorflowlite_c.so" ] || die "libtensorflowlite_c.so is not in the stage folder"
[ -f "$STAGE/libtensorflow-lite.so" ] || die "libtensorflow-lite.so is not in the stage folder"
chmod 755 "$STAGE"/*.so

# 5b. Keep only what libtensorflowlite_c.so loads. The build also makes Abseil's flags, log and demangle
# libraries and gemmlowp's legacy libeight_bit_int_gemm.so, which no library of the archive needs
# (measured on the 2026-12-18 build: 22 of 71 libraries, 2.1 MB unpacked, 0.25 MB packed; the package
# and the voice bundle each carry a copy). The closure follows NEEDED from libtensorflowlite_c.so; the
# C API opens no library by name (no delegates, XNNPACK off), and the VM round loads the result with
# LD_LIBRARY_PATH unset.
_keep=" libtensorflowlite_c.so "
_todo=libtensorflowlite_c.so
while [ -n "$_todo" ]; do
	_next=
	for _l in $_todo; do
		for _n in $(readelf -d "$STAGE/$_l" | sed -n 's/.*(NEEDED).*\[\(.*\)\]$/\1/p'); do
			case "$_keep" in *" $_n "*) continue ;; esac
			[ -f "$STAGE/$_n" ] || continue  # a system library: libc, libstdc++, libgcc_s
			_keep="$_keep$_n "
			_next="$_next $_n"
		done
	done
	_todo=$_next
done
for _f in "$STAGE"/*.so; do
	_b=$(basename "$_f")
	case "$_keep" in *" $_b "*) ;; *) echo "not packed, nothing loads it: $_b"; rm -f "$_f" ;; esac
done
[ -f "$STAGE/libtensorflow-lite.so" ] || die "libtensorflow-lite.so is not loaded by libtensorflowlite_c.so (layout changed)"

# VM round change: nm prints the exported names with a version suffix (TfLiteX@@VERS_1.0, from version_script.lds), so the pattern allows it.
# 6. In-script checks (the VM round's CHECKS.md repeats and extends them).
for _f in "$STAGE"/*.so; do
	readelf -h "$_f" | grep -q 'Machine:[[:space:]]*AArch64' || die "$_f is not an aarch64 ELF file"
	if readelf -d "$_f" | grep -E 'RPATH|RUNPATH' | grep -q -e '/tmp' -e "$WORK" -e "$BUILD"; then
		die "$_f has a RUNPATH naming the build folder: $(readelf -d "$_f" | grep -E 'RPATH|RUNPATH')"
	fi
done
for _sym in TfLiteModelCreateFromFile TfLiteInterpreterCreate TfLiteInterpreterAllocateTensors \
	TfLiteInterpreterInvoke TfLiteInterpreterGetInputTensor TfLiteInterpreterGetOutputTensor \
	TfLiteTensorByteSize TfLiteTensorNumDims TfLiteTensorDim TfLiteTensorType \
	TfLiteTensorQuantizationParams TfLiteInterpreterResizeInputTensor TfLiteTensorCopyFromBuffer \
	TfLiteTensorCopyToBuffer TfLiteInterpreterDelete TfLiteModelDelete; do
	nm -D --defined-only "$STAGE/libtensorflowlite_c.so" | grep -q " T $_sym\(@@VERS_[0-9.]*\)\?\$" || die "libtensorflowlite_c.so does not export $_sym"
done
readelf -d "$STAGE/libtensorflowlite_c.so" | grep -q 'NEEDED.*libtensorflow-lite.so' || die "libtensorflowlite_c.so does not need libtensorflow-lite.so (layout changed)"
if nm -D "$STAGE/libtensorflow-lite.so" | grep -q ' xnn_'; then die "XNNPACK code is in libtensorflow-lite.so"; fi

# 7. Licences: the lane's README plus each component's licence text, taken from the sources this
# build used. The folder names in the build tree are looked up, never guessed: a missing one stops here.
LIC=$STAGE/THIRD_PARTY_LICENSES
mkdir -p "$LIC"
cp "$LICENSES_README" "$LIC/README.txt"

find_src() { # name: print the checkout folder of a dependency
	for _d in "$BUILD/_deps/$1-src" "$BUILD/$1" "$BUILD/$1-source" "$BUILD/_deps/$1-source"; do
		[ -d "$_d" ] && { echo "$_d"; return 0; }
	done
	return 1
}
put() { # component dir file...: copy licence files of a dependency
	_comp=$1; shift
	_dir=$(find_src "$_comp") || die "no source folder for $_comp in the build tree"
	mkdir -p "$LIC/$_comp"
	for _lf in "$@"; do
		[ -f "$_dir/$_lf" ] || die "$_comp: $_lf not found in $_dir"
		cp "$_dir/$_lf" "$LIC/$_comp/$(basename "$_lf")"
	done
	if [ -d "$_dir/.git" ]; then
		echo "$_comp $(git -C "$_dir" rev-parse HEAD)" >> "$OUT/BUILD-COMMITS.txt"
	fi
}
mkdir -p "$LIC/tensorflow"
cp "$SRC/LICENSE" "$LIC/tensorflow/LICENSE"
put abseil-cpp LICENSE
put flatbuffers LICENSE
put ruy LICENSE
put gemmlowp LICENSE
put eigen COPYING.MPL2 COPYING.README
put farmhash COPYING
put cpuinfo LICENSE
put ml_dtypes LICENSE
put fft2d readme.txt readme2d.txt
chmod -R u=rwX,go=rX "$LIC"
find "$LIC" -type f -exec chmod 644 {} +
# What the old archive had and this one does not (pthreadpool, FXdiv) must not come back by accident.
[ ! -e "$STAGE/libpthreadpool.so" ] || echo "note: libpthreadpool.so was built (XNNPACK block active?): the licence list needs pthreadpool and FXdiv" >&2

# 8. Pack, reproducibly: sorted names, root-owned, numeric ids, one mtime, no gzip timestamp, ./ prefix.
(cd "$STAGE" && tar --sort=name --owner=0 --group=0 --numeric-owner --mtime="@$MTIME" --format=gnu -cf - .) \
	| gzip -n -9 > "$OUT/tflite-aarch64-musl.tar.gz"
tar -tzf "$OUT/tflite-aarch64-musl.tar.gz" > "$WORK/listing.txt"
[ "$(sed -n 1p "$WORK/listing.txt")" = ./ ] || die "the archive's first entry is not ./"
grep -q '^\./libtensorflowlite_c.so$' "$WORK/listing.txt" || die "the archive lacks ./libtensorflowlite_c.so"
(cd "$OUT" && sha256sum tflite-aarch64-musl.tar.gz > tflite-aarch64-musl.tar.gz.sha256)
{
	echo "output $(wc -c < "$OUT/tflite-aarch64-musl.tar.gz") bytes"
	cat "$OUT/tflite-aarch64-musl.tar.gz.sha256"
	echo "members:"; sed 's/^/  /' "$WORK/listing.txt"
} >> "$OUT/BUILD-COMMITS.txt"
cp "$WORK/configure.log" "$WORK/listing.txt" "$OUT/"
echo "wrote $OUT/tflite-aarch64-musl.tar.gz ($(wc -c < "$OUT/tflite-aarch64-musl.tar.gz") bytes)"
cat "$OUT/tflite-aarch64-musl.tar.gz.sha256"
