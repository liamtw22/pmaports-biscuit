#!/bin/sh
# Host test of tools/ci/kernel-source.sh, the kernel's complete source bundle.
#
#     dash tools/tests/test-kernel-source.sh dash
#     busybox sh tools/tests/test-kernel-source.sh "busybox sh"
#
# The argument is the shell the script is run by. Needs a Linux host (or WSL)
# with python3 and GNU tar; installs nothing; refuses to run as root.
# Temporary files go under TMPDIR. Nothing is downloaded: the cases use a
# made-up package folder (KERNEL_PKG_DIR), base tarball and kernel package
# whose kernel embeds a made-up configuration the way CONFIG_IKCONFIG does.
#
# What is checked
#   real tree  --list on the real kernel package: one download, every local
#              file present and matching sha512sums, the patch count of the
#              folder
#   layout     the bundle's one folder; the base tarball under its source=
#              name; the package folder (APKBUILD and every source= file,
#              variables replaced); kernel-config-r<pkgrel> equal to the
#              embedded configuration; README.txt from package values only (no
#              path of this host); SHA256SUMS of every other file, and
#              `sha256sum -c` passes
#   bytes      tar members sorted, owner and group 0 with no names, every time
#              the APKBUILD's _epoch, modes 644 and 755; the gzip header without
#              a name and with time 0; two runs give the same bytes (cmp), also
#              after the inputs' times change
#   refusals   a base tarball of other bytes; a local file missing, or not
#              matching its sha512; a source= variable the script does not
#              replace; two downloads; a kernel package of another name; one
#              without boot/vmlinuz, or without an embedded configuration
#   static     the APKBUILD is never sourced or evaluated
# Prints PASS or FAIL per check; exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
CI=$REPO/tools/ci
KS=$CI/kernel-source.sh
for f in "$KS" "$CI/lib.sh"; do
	[ -f "$f" ] || { echo "no $f" >&2; exit 2; }
done
[ "$(id -u)" = 0 ] && { echo "refusing to run as root" >&2; exit 2; }
SH=${1:-sh}

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
trap 'exit 130' INT TERM

FAILED=0
NCHECK=0
check() {
	_d=$1
	shift
	NCHECK=$((NCHECK + 1))
	if "$@"; then
		echo "PASS: $_d"
	else
		echo "FAIL: $_d"
		FAILED=1
	fi
}
has() { grep -q -F -e "$2" "$1"; }
hasnt() { ! grep -q -F -e "$2" "$1"; }
rc_is() { [ "$RC" = "$1" ]; }
refused() { [ "$RC" != 0 ] && grep -q -F -e "$2" "$1"; }

check "kernel-source.sh reads in $SH" $SH -n "$KS"
check "kernel-source.sh has no CR" sh -c "[ \"\$(tr -d -c '\r' < '$KS' | wc -c)\" -eq 0 ]"
check "static: the APKBUILD is never sourced or evaluated" sh -c "! grep -n -E '(^|[;&|[:space:]])(eval|\\.|source)[[:space:]]+[^#]*APKBUILD' '$KS'"

# --- the real package folder ------------------------------------------------------
KP=$REPO/device/testing/linux-amazon-biscuit
$SH "$KS" --list > "$T/list.out" 2>&1
RC=$?
check "real tree: --list exits 0" rc_is 0
check "real tree: one download, the base tarball" sh -c "[ \"\$(grep -c '^base: ' '$T/list.out')\" -eq 1 ]"
check "real tree: the patch count is the folder's" sh -c "n=\$(ls '$KP' | grep -c '\.patch\$'); grep -q \"local files (\$n patches), each matching sha512sums\" '$T/list.out'"
check "real tree: every local file is in the folder" sh -c "sed -n 's/^local: //p' '$T/list.out' | while read -r f; do [ -f '$KP'/\"\$f\" ] || exit 1; done"

# --- a made-up package ------------------------------------------------------------
P=$T/pkg
mkdir -p "$P"
printf 'From: x\n--- a/f\n+++ b/f\n' > "$P/0001-one.patch"
printf 'From: y\n--- a/g\n+++ b/g\n' > "$P/0002-two.patch"
printf '#!/bin/sh\nexit 0\n' > "$P/kpkg.post-upgrade"
printf 'CONFIG_FILE_A=y\n' > "$P/config-fl.aarch64"
printf 'base tree bytes\n' > "$T/base.tar.gz"
sum() { sha512sum < "$1" | cut -d' ' -f1; }
# mkpkg [EXTRA_SOURCE]: the APKBUILD, with its sums.
mkpkg() {
	cat > "$P/APKBUILD" << EOF
pkgname=kpkg
pkgver=7.3.7
pkgrel=250
arch="aarch64"
url="https://example.test/kpkg"
_repository="ktree"
_tag="base-7.3.7"
_flavor="fl"
_epoch=1790683311
source="
	\$pkgname-\$_tag.tar.gz::https://example.test/\$_repository/releases/download/\$_tag/\$_repository-\$_tag.tar.gz
	0001-one.patch
	0002-two.patch
	\$pkgname.post-upgrade
	config-\$_flavor.\$CARCH${1:+
	$1}
"
build() {
	echo not run
}
sha512sums="
$(sum "$T/base.tar.gz")  kpkg-base-7.3.7.tar.gz
$(sum "$P/0001-one.patch")  0001-one.patch
$(sum "$P/0002-two.patch")  0002-two.patch
$(sum "$P/kpkg.post-upgrade")  kpkg.post-upgrade
$(sum "$P/config-fl.aarch64")  config-fl.aarch64
"
EOF
}
mkpkg
# mkapk OUT [none|noconfig]: a kernel package whose boot/vmlinuz is gzip, with
# a dtb behind it, and embeds the configuration between IKCFG_ST and IKCFG_ED.
cat > "$T/mkapk.py" << 'EOF'
import gzip, io, sys, tarfile

out, mode = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else "")
config = b"CONFIG_IKCONFIG=y\nCONFIG_EMBEDDED_ONLY=y\n"
image = b"\0" * 1000 + b"IKCFG_ST" + gzip.compress(config, mtime=0) + b"IKCFG_ED" + b"\0" * 1000
if mode == "noconfig":
    image = b"\0" * 3000
vmlinuz = gzip.compress(image, mtime=0) + b"\xd0\x0d\xfe\xed" + bytes(60)


def segment(members, end):
    b = io.BytesIO()
    t = tarfile.open(fileobj=b, mode="w", format=tarfile.USTAR_FORMAT)
    for name, data in members:
        ti = tarfile.TarInfo(name)
        ti.size = len(data)
        t.addfile(ti, io.BytesIO(data))
    t.close()
    data = b.getvalue()
    # apk's segments but the last end without tar's end-of-archive blocks.
    cut = sum(512 + -(-len(d) // 512) * 512 for _n, d in members)
    return gzip.compress(data if end else data[:cut], mtime=0)


files = [("boot/config", b"x")] if mode == "none" else [("boot/vmlinuz", vmlinuz)]
open(out, "wb").write(segment([(".SIGN.RSA.x.rsa.pub", b"sig")], False) +
                      segment([(".PKGINFO", b"pkgname = kpkg\n")], False) + segment(files, True))
if len(sys.argv) > 3:
    open(sys.argv[3], "wb").write(config)
EOF
python3 -I "$T/mkapk.py" "$T/kpkg-7.3.7-r250.apk" "" "$T/config.want"
# ks OUT ARGS...: the script on the made-up package.
ks() {
	_o=$1
	shift
	KERNEL_PKG_DIR="$P" $SH "$KS" "$@" > "$_o" 2>&1
	RC=$?
}

ks "$T/k1.out" "$T/base.tar.gz" "$T/kpkg-7.3.7-r250.apk" "$T/out1"
B=$T/out1/kpkg-r250-source.tar.gz
check "bundle: exits 0" rc_is 0
check "bundle: written as kpkg-r250-source.tar.gz" [ -s "$B" ]
check "bundle: prints its path and sha256" sh -c "grep -q -x -F '$B' '$T/k1.out' && grep -q '^sha256 [0-9a-f]\{64\}\$' '$T/k1.out'"
mkdir -p "$T/x1"
tar -xzf "$B" -C "$T/x1"
R=$T/x1/kpkg-r250-source
check "layout: one folder, kpkg-r250-source" [ "$(ls "$T/x1")" = kpkg-r250-source ]
check "layout: the files" sh -c "[ \"\$(cd '$R' && find . -type f | LC_ALL=C sort | tr '\n' ' ')\" = './README.txt ./SHA256SUMS ./kernel-config-r250 ./kpkg-base-7.3.7.tar.gz ./kpkg/0001-one.patch ./kpkg/0002-two.patch ./kpkg/APKBUILD ./kpkg/config-fl.aarch64 ./kpkg/kpkg.post-upgrade ' ]"
check "layout: the base tarball under its source= name, the same bytes" cmp -s "$R/kpkg-base-7.3.7.tar.gz" "$T/base.tar.gz"
check "layout: the APKBUILD as it is" cmp -s "$R/kpkg/APKBUILD" "$P/APKBUILD"
check "layout: the configuration equals the embedded one" cmp -s "$R/kernel-config-r250" "$T/config.want"
check "layout: SHA256SUMS lists every other file" sh -c "[ \"\$(wc -l < '$R/SHA256SUMS')\" -eq 8 ] && ! grep -q SHA256SUMS '$R/SHA256SUMS'"
check "layout: sha256sum -c passes" sh -c "cd '$R' && sha256sum -c SHA256SUMS > /dev/null 2>&1"
check "README: names the package, the version and the base" sh -c "grep -q -F 'kpkg 7.3.7-r250 (arch aarch64)' '$R/README.txt' && grep -q -F 'tag base-7.3.7 of ktree' '$R/README.txt' && grep -q -F 'among them 2 patches' '$R/README.txt'"
check "README: no path of this host" sh -c "! grep -q -F -e '$T' -e '$HOME' -e '$REPO' '$R/README.txt'"

python3 -I - "$B" > "$T/members.out" << 'EOF'
import gzip, sys, tarfile
raw = open(sys.argv[1], "rb").read()
flags, mtime = raw[3], int.from_bytes(raw[4:8], "little")
print("gzip flags %d mtime %d" % (flags, mtime))
with tarfile.open(sys.argv[1], "r:gz") as t:
    ms = t.getmembers()
names = [m.name for m in ms]
# --sort=name: the entries of each folder in name order, folder by folder.
groups = {}
for n in names:
    groups.setdefault(n.rpartition("/")[0], []).append(n.rpartition("/")[2])
print("sorted %s" % all(g == sorted(g) for g in groups.values()))
print("owners %s" % sorted({(m.uid, m.gid, m.uname, m.gname) for m in ms}))
print("times %s" % sorted({m.mtime for m in ms}))
print("modes %s" % sorted({oct(m.mode) for m in ms}))
EOF
check "bytes: gzip header without a name, time 0" has "$T/members.out" "gzip flags 0 mtime 0"
check "bytes: members sorted by name" has "$T/members.out" "sorted True"
check "bytes: owner and group 0, no names" has "$T/members.out" "owners [(0, 0, '', '')]"
check "bytes: every time is the APKBUILD's _epoch" has "$T/members.out" "times [1790683311]"
check "bytes: modes 644 and 755" sh -c "grep -q -x -F \"modes ['0o644', '0o755']\" '$T/members.out'"
touch -d '2001-02-03 04:05:06' "$P"/* "$T/base.tar.gz" "$T/kpkg-7.3.7-r250.apk"
ks "$T/k2.out" "$T/base.tar.gz" "$T/kpkg-7.3.7-r250.apk" "$T/out2"
check "bytes: a second run, other input times, the same bytes" cmp -s "$B" "$T/out2/kpkg-r250-source.tar.gz"

# --- refusals ---------------------------------------------------------------------
printf 'other\n' > "$T/other.tar.gz"
ks "$T/r.out" "$T/other.tar.gz" "$T/kpkg-7.3.7-r250.apk" "$T/outr"
check "refused: a base tarball of other bytes" refused "$T/r.out" "BASE_TARBALL does not match the sha512 of kpkg-base-7.3.7.tar.gz"
check "refused: nothing written" [ ! -e "$T/outr" ]
mv "$P/0002-two.patch" "$T/held"
ks "$T/r.out" "$T/base.tar.gz" "$T/kpkg-7.3.7-r250.apk" "$T/outr"
check "refused: a source file missing" refused "$T/r.out" "source= names 0002-two.patch, which the package folder does not have"
mv "$T/held" "$P/0002-two.patch"
cp "$P/0001-one.patch" "$T/held"
echo changed >> "$P/0001-one.patch"
ks "$T/r.out" "$T/base.tar.gz" "$T/kpkg-7.3.7-r250.apk" "$T/outr"
check "refused: a source file not matching its sha512" refused "$T/r.out" "0001-one.patch does not match its sha512"
cp "$T/held" "$P/0001-one.patch"
mkpkg '$_unknown.patch'
ks "$T/r.out" --list
check "refused: a source= variable the script does not replace" refused "$T/r.out" "uses a variable this script does not replace"
mkpkg 'second.tar.gz::https://example.test/second.tar.gz'
ks "$T/r.out" --list
check "refused: two downloads" refused "$T/r.out" "source= names 2 downloads"
mkpkg
cp "$T/kpkg-7.3.7-r250.apk" "$T/kpkg-7.3.7-r249.apk"
ks "$T/r.out" "$T/base.tar.gz" "$T/kpkg-7.3.7-r249.apk" "$T/outr"
check "refused: a kernel package of another version" refused "$T/r.out" "KERNEL_APK is not kpkg-7.3.7-r250.apk"
mkdir -p "$T/none" "$T/nocfg"
python3 -I "$T/mkapk.py" "$T/none/kpkg-7.3.7-r250.apk" none
python3 -I "$T/mkapk.py" "$T/nocfg/kpkg-7.3.7-r250.apk" noconfig
ks "$T/r.out" "$T/base.tar.gz" "$T/none/kpkg-7.3.7-r250.apk" "$T/outr"
check "refused: a kernel package without boot/vmlinuz" refused "$T/r.out" "has no boot/vmlinuz"
ks "$T/r.out" "$T/base.tar.gz" "$T/nocfg/kpkg-7.3.7-r250.apk" "$T/outr"
check "refused: a kernel without an embedded configuration" refused "$T/r.out" "no embedded configuration"
check "refused: no bundle written by any refusal" sh -c "[ ! -e '$T/outr/kpkg-r250-source.tar.gz' ]"
ks "$T/r.out" "$T/base.tar.gz"
check "refused: too few arguments" refused "$T/r.out" "usage"

echo "$NCHECK checks, $( [ $FAILED = 0 ] && echo 'all passed' || echo 'SOME FAILED')"
exit $FAILED
