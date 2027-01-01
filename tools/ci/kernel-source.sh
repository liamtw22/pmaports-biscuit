#!/bin/sh
# Make the kernel's complete corresponding source, the release asset
# linux-amazon-biscuit-r<pkgrel>-source.tar.gz (NOTICE, installer/NOTICE),
# from the kernel package folder and its base tarball alone:
#
#     sh tools/ci/kernel-source.sh BASE_TARBALL KERNEL_APK OUT_DIR
#     sh tools/ci/kernel-source.sh --list
#
# BASE_TARBALL is the kernel tree the APKBUILD downloads (the one source=
# entry with a URL); its sha512 must be the one sha512sums gives. KERNEL_APK is
# the built package, linux-amazon-biscuit-<pkgver>-r<pkgrel>.apk of this tree.
# The bundle, one folder linux-amazon-biscuit-r<pkgrel>-source/, holds:
#   <the base tarball's name in source=>   the base tarball, as downloaded
#   linux-amazon-biscuit/                  the APKBUILD and every local file
#                                          source= names (patches, the MT6625L
#                                          driver and its diff, the install
#                                          scripts, the configuration), each
#                                          checked against sha512sums
#   kernel-config-r<pkgrel>                the configuration read out of the
#                                          built kernel (CONFIG_IKCONFIG)
#   README.txt                             written from package values only
#   SHA256SUMS                             of every file above
# packed with GNU tar (--sort=name, owner and group 0, the APKBUILD's _epoch as
# every time, fixed modes) and gzip with no name and no time, so the same
# inputs give the same bytes.
#
# The APKBUILD is read with sed, never sourced or evaluated: the source= and
# sha512sums= lists, and pkgname, pkgver, pkgrel, arch, url, _repository,
# _tag, _flavor and _epoch. In source=, $pkgname, $pkgver, $_repository,
# $_tag, $_flavor and $CARCH are replaced; any other "$" is refused.
# --list prints the base tarball's name and every local file, checked against
# sha512sums, and stops. KERNEL_PKG_DIR=DIR reads another package folder (the
# tests). Needs python3 and GNU tar (TAR=PATH, else /usr/bin/tar or /bin/tar).
set -eu

REPO=$(cd "$(dirname "$0")/../.." && pwd)
PROG=kernel-source.sh
. "$REPO/tools/ci/lib.sh"

PKG=${KERNEL_PKG_DIR:-$REPO/device/testing/linux-amazon-biscuit}
PKG=${PKG%/}
A=$PKG/APKBUILD
[ -f "$A" ] || die "no $A"

LIST=0
if [ "${1:-}" = --list ]; then
	LIST=1
	[ $# -eq 1 ] || die "usage: sh $0 --list"
else
	[ $# -eq 3 ] || die "usage: sh $0 BASE_TARBALL KERNEL_APK OUT_DIR (or --list)"
	BASE=$1
	APK=$2
	OUT=${3%/}
	[ -f "$BASE" ] || die "BASE_TARBALL names no file"
	[ -f "$APK" ] || die "KERNEL_APK names no file"
fi

# --- the package's values, by sed ------------------------------------------------
# val NAME: a plain value; refused when it holds anything but a plain word.
val() {
	_x=$(apkbuild_var "$A" "$1")
	case $_x in
	'' | *[!A-Za-z0-9._+-]*) die "$1 in the APKBUILD is missing or not a plain value" ;;
	esac
	echo "$_x"
}
pkgname=$(val pkgname)
pkgver=$(val pkgver)
pkgrel=$(sed -n 's/^pkgrel=\([0-9][0-9]*\)$/\1/p' "$A" | head -n 1)
is_uint "$pkgrel" || die "pkgrel in the APKBUILD is not a number"
CARCH=$(val arch)
_repository=$(val _repository)
_tag=$(val _tag)
_flavor=$(val _flavor)
_epoch=$(val _epoch)
is_uint "$_epoch" || die "_epoch in the APKBUILD is not a number"
url=$(sed -n 's/^url="\([^"$]*\)"$/\1/p' "$A" | head -n 1)

# block NAME: the words of NAME="..." (on one line or many), one per line.
block() {
	awk -v n="$1" 'index($0, n "=\"") == 1 { on = 1; $0 = substr($0, length(n) + 3) }
		on { e = sub(/"$/, ""); print; if (e) exit }' "$A" | tr -s ' \t' '\n\n' | sed '/^$/d'
}
SRC=$(block source | sed -e "s/\${\{0,1\}pkgname}\{0,1\}/$pkgname/g" -e "s/\${\{0,1\}pkgver}\{0,1\}/$pkgver/g" \
	-e "s/\${\{0,1\}_repository}\{0,1\}/$_repository/g" -e "s/\${\{0,1\}_tag}\{0,1\}/$_tag/g" \
	-e "s/\${\{0,1\}_flavor}\{0,1\}/$_flavor/g" -e "s/\${\{0,1\}CARCH}\{0,1\}/$CARCH/g")
[ -n "$SRC" ] || die "no source= list in the APKBUILD"
case $SRC in
*'$'*) die "a source= entry uses a variable this script does not replace: $(printf '%s\n' "$SRC" | grep -F '$' | head -n 1)" ;;
esac
SUMS=$(block sha512sums)

# sum_of NAME: the sha512 sha512sums gives NAME.
sum_of() {
	printf '%s\n' "$SUMS" | awk -v n="$1" 'prev != "" && $0 == n { print prev; exit } { prev = ($0 ~ /^[0-9a-f]+$/ && length($0) == 128) ? $0 : "" }'
}
sha512_of() { sha512sum < "$1" | cut -d' ' -f1; }

BASE_NAME=
LOCALS=
n_remote=0
for e in $SRC; do
	case $e in
	*::*://*)
		n_remote=$((n_remote + 1))
		BASE_NAME=${e%%::*}
		;;
	*://*)
		n_remote=$((n_remote + 1))
		BASE_NAME=${e##*/}
		;;
	*/* | .*) die "source= entry \"$e\" is not a plain file name" ;;
	*) LOCALS="$LOCALS $e" ;;
	esac
done
[ "$n_remote" -eq 1 ] || die "source= names $n_remote downloads; this script takes exactly one, the base tarball"
case $BASE_NAME in
'' | *[!A-Za-z0-9._+-]*) die "the base tarball's name \"$BASE_NAME\" is not a plain file name" ;;
esac
BASE_SUM=$(sum_of "$BASE_NAME")
[ -n "$BASE_SUM" ] || die "sha512sums has no line for $BASE_NAME"
n_local=0
n_patch=0
for f in $LOCALS; do
	[ -f "$PKG/$f" ] || die "source= names $f, which the package folder does not have"
	s=$(sum_of "$f")
	[ -n "$s" ] || die "sha512sums has no line for $f"
	[ "$(sha512_of "$PKG/$f")" = "$s" ] || die "$f does not match its sha512 in the APKBUILD"
	n_local=$((n_local + 1))
	case $f in *.patch) n_patch=$((n_patch + 1)) ;; esac
done

if [ "$LIST" = 1 ]; then
	echo "base: $BASE_NAME"
	for f in $LOCALS; do echo "local: $f"; done
	echo "$n_local local files ($n_patch patches), each matching sha512sums"
	exit 0
fi

# --- the inputs --------------------------------------------------------------------
[ "$(sha512_of "$BASE")" = "$BASE_SUM" ] || die "BASE_TARBALL does not match the sha512 of $BASE_NAME in the APKBUILD"
case ${APK##*/} in
"$pkgname-$pkgver-r$pkgrel.apk") ;;
*) die "KERNEL_APK is not $pkgname-$pkgver-r$pkgrel.apk, the package this tree builds" ;;
esac
TAR=${TAR:-}
for t in "$TAR" /usr/bin/tar /bin/tar; do
	[ -n "$t" ] && [ -x "$t" ] && "$t" --version 2> /dev/null | head -n 1 | grep -q 'GNU tar' && {
		TAR=$t
		break
	}
	TAR=
done
[ -n "$TAR" ] || die "GNU tar is needed (TAR=PATH): --sort=name and the owner options make the bundle reproducible"
command -v python3 > /dev/null || die "python3 is needed"

NAME=$pkgname-r$pkgrel-source
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
B=$W/$NAME
mkdir -p "$B/$pkgname"
cp "$BASE" "$B/$BASE_NAME"
cp "$A" "$B/$pkgname/APKBUILD"
for f in $LOCALS; do
	cp "$PKG/$f" "$B/$pkgname/$f"
done

# The configuration, out of the kernel in the package: boot/vmlinuz (gzip,
# with the dtb behind it) holds it between IKCFG_ST and IKCFG_ED, gzip again.
python3 -I - "$APK" "$B/kernel-config-r$pkgrel" << 'EOF'
import gzip, io, sys, tarfile, zlib


def first_gzip(d):
    o = zlib.decompressobj(31)
    r = o.decompress(d)
    if not o.eof:
        sys.exit("kernel-source.sh: a gzip stream is cut short")
    return r


apk, out = sys.argv[1], sys.argv[2]
with open(apk, "rb") as f:
    raw = gzip.decompress(f.read())
kernel = None
with tarfile.open(fileobj=io.BytesIO(raw), mode="r:", ignore_zeros=True) as t:
    names = []
    for m in t:
        if m.isfile() and m.name.startswith("boot/vmlinuz"):
            names.append(m.name)
            if m.name == "boot/vmlinuz" or kernel is None:
                kernel = t.extractfile(m).read()
if kernel is None:
    sys.exit("kernel-source.sh: the kernel package has no boot/vmlinuz")
if kernel[:2] == b"\x1f\x8b":
    kernel = first_gzip(kernel)
i = kernel.find(b"IKCFG_ST")
j = kernel.find(b"IKCFG_ED", i)
if i < 0 or j < 0:
    sys.exit("kernel-source.sh: the kernel has no embedded configuration (CONFIG_IKCONFIG)")
config = first_gzip(kernel[i + 8:j])
if b"CONFIG_" not in config:
    sys.exit("kernel-source.sh: the embedded configuration is not a kernel configuration")
with open(out, "wb") as f:
    f.write(config)
EOF

cat > "$B/README.txt" << EOF
$pkgname r$pkgrel: complete corresponding source
=================================================

The complete corresponding source of the kernel package
$pkgname $pkgver-r$pkgrel (arch $CARCH). The kernel of that package, in the
package feed and in the release's install zip, was built from exactly these
files.

Licence: GPL-2.0-only.
Package source: $url

Contents
--------

$BASE_NAME
    The kernel tree the package is built on (tag $_tag of $_repository), the
    file its APKBUILD downloads, with the sha512 the APKBUILD names.

$pkgname/
    The package folder: the APKBUILD (the build recipe) and the $n_local files
    its source= names, among them $n_patch patches, applied in source= order.

kernel-config-r$pkgrel
    The configuration the kernel was built with, read out of the built kernel
    (CONFIG_IKCONFIG; on a running device, /proc/config.gz).

SHA256SUMS
    The sha256 of every file here.

Building
--------

    sha256sum -c SHA256SUMS

Then build the package folder with abuild (or pmbootstrap) as any Alpine or
postmarketOS package, with $BASE_NAME in the download cache: its prepare()
unpacks the tree, applies the patches in source= order and adds the Wi-Fi
driver; its build() runs the kernel build with the configuration file.
EOF

(cd "$B" && find . -type f ! -name SHA256SUMS | sed 's#^\./##' | LC_ALL=C sort | while IFS= read -r f; do
	sha256sum "$f"
done > SHA256SUMS)

mkdir -p "$OUT"
T_OUT=$OUT/$NAME.tar.gz
"$TAR" --sort=name --owner=0 --group=0 --numeric-owner --mtime="@$_epoch" --format=gnu \
	--mode='u=rwX,go=rX' -C "$W" -cf "$W/bundle.tar" "$NAME"
# gzip with no file name and time 0 in its header.
python3 -I -c 'import gzip, shutil, sys
with open(sys.argv[1], "rb") as i, open(sys.argv[2], "wb") as o:
    with gzip.GzipFile(filename="", mode="wb", compresslevel=9, fileobj=o, mtime=0) as z:
        shutil.copyfileobj(i, z, 1 << 20)' "$W/bundle.tar" "$T_OUT.part"
mv "$T_OUT.part" "$T_OUT"
echo "$T_OUT"
echo "sha256 $(sha256sum < "$T_OUT" | cut -d' ' -f1)"
