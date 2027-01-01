#!/bin/sh
# The canary: update a copy of a release image against Alpine edge and the
# feed, as an Echo would, and check what that update leaves (spec 3.13, L-5).
#
#     sh tools/canary/run.sh (--zip INSTALL.zip | --root-tar ROOT.tar)
#          [--route apk-upgrade|sysupdate|update|add|none] [--add-pkgs "PKG..."]
#          [--feed DIR --feed-key KEY.pub] [--repos FILE] [--release NAME]
#          [--out DIR] [--work DIR] [--keep]
#
#   --zip FILE       a release's install zip (the public asset
#                    pmos-amazon-biscuit-vX.Y.zip): payload/pmos.img.xz is
#                    unpacked, its sha256 checked against payload/SHA256SUMS, and
#                    the root (partition 2) and boot (partition 1) copied to a
#                    work tree.
#   --root-tar FILE  instead, a tar of a prepared root, /boot inside it.
#   --route R        what runs the update in the root, as the replay's routes do
#                    (R1 sysupdate, R2 update, R6 add):
#                      apk-upgrade (default)  `apk update` then `apk upgrade`, the
#                                             real ones, never --simulate
#                      sysupdate              biscuit-pkgjob.sh sysupdate
#                      update                 biscuit-pkgjob.sh update device-amazon-biscuit
#                      add                    biscuit-pkgjob.sh add PKG... (--add-pkgs)
#                      none                   no update (the assertions on the image as it is)
#   --feed DIR       a local feed (DIR/aarch64/APKINDEX.tar.gz and the .apk
#                    files), signed by --feed-key's key: bound read-only in the
#                    root and listed first in /etc/apk/repositories. Without it
#                    the public feed line of biscuit-persist.initd is appended,
#                    as the Echo does at every start.
#   --repos FILE     the whole /etc/apk/repositories (a local mirror of edge, for
#                    the first run against a candidate's feed). Without it the
#                    Alpine lines of the image move to edge (/vX.Y/ -> /edge/);
#                    $CANARY_REPO_SED, a sed expression, is applied to every line.
#   --release NAME   the release whose notes the feed holds (assertion 11:
#                    DIR/notes/NAME.md); without --feed and --release it is skipped.
#   --out DIR        where summary.txt, details/ and collected/ go (default ./canary-out)
#   --work DIR       the work folder (default /var/tmp/canary-work); it must not exist
#                    or must be empty, and about 3 GiB free. Removed at the end
#                    unless --keep.
#
# Run it as root (mounts, chroot). Needs qemu-aarch64 registered by binfmt with the F flag
# (Debian and Ubuntu's qemu-user-static does), losetup, xz, unzip, python3. It
# refuses clearly when anything is missing. The only network use is apk's own,
# inside the root, to the repositories listed. Nothing is sent anywhere: the
# result is the exit status (0 all passed, 1 an assertion failed, 2 refused or
# could not run, a route that could not fetch from the network included: it
# prints "NETWORK route-completes: ..." and runs no assertion) and summary.txt: a
# line per assertion and the counts.
# The fake device tree: a tmpfs over /sys/firmware with the Echo's compatible
# string, so the hooks that look for the Echo act as on the unit.
# It never calls sudo, never writes a key, a token or an account anywhere.

HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/lib.sh"

say() { printf '[canary %s] %s\n' "$(date +%H:%M:%S)" "$*"; }
die() { printf '%s: %s\n' "tools/canary/run.sh" "$*" >&2; exit 2; }
usage_text() { sed -n '2,/^# It never calls sudo/p' "$0" | sed 's/^# \{0,1\}//'; }

ZIP="" ROOTTAR="" ROUTE=apk-upgrade ADDPKGS="" FEED="" FEEDKEY="" REPOS="" RELEASE=""
OUT=./canary-out WORK=/var/tmp/canary-work KEEP=""
while [ $# -gt 0 ]; do
	case "$1" in
	-h|--help) usage_text; exit 0 ;;
	--zip|--root-tar|--route|--add-pkgs|--feed|--feed-key|--repos|--release|--out|--work)
		[ $# -ge 2 ] || die "$1 needs a value"
		case "$1" in
		--zip) ZIP=$2 ;; --root-tar) ROOTTAR=$2 ;; --route) ROUTE=$2 ;; --add-pkgs) ADDPKGS=$2 ;;
		--feed) FEED=$2 ;; --feed-key) FEEDKEY=$2 ;; --repos) REPOS=$2 ;; --release) RELEASE=$2 ;;
		--out) OUT=$2 ;; --work) WORK=$2 ;;
		esac
		shift 2 ;;
	--keep) KEEP=1; shift ;;
	*) die "unknown option $1 (--help lists them)" ;;
	esac
done
case "$ROUTE" in apk-upgrade|sysupdate|update|add|none) ;; *) die "bad --route $ROUTE" ;; esac
[ -n "$ZIP$ROOTTAR" ] || die "give --zip or --root-tar"
[ -z "$ZIP" ] || [ -z "$ROOTTAR" ] || die "give --zip or --root-tar, not both"
[ -z "$ZIP" ] || [ -f "$ZIP" ] || die "no such file: $ZIP"
[ -z "$ROOTTAR" ] || [ -f "$ROOTTAR" ] || die "no such file: $ROOTTAR"
[ "$ROUTE" != add ] || [ -n "$ADDPKGS" ] || die "--route add needs --add-pkgs"
if [ -n "$FEED" ]; then
	[ -f "$FEED/aarch64/APKINDEX.tar.gz" ] || die "--feed needs DIR/aarch64/APKINDEX.tar.gz"
	[ -f "$FEEDKEY" ] || die "--feed needs --feed-key KEY.pub, the public key the feed is signed with"
fi
[ -z "$REPOS" ] || [ -f "$REPOS" ] || die "no such file: $REPOS"
case "$RELEASE" in *[!A-Za-z0-9._-]*) die "--release holds a character other than letters, digits . _ -" ;; esac
case "$WORK" in /|/*/..|*/../*|'') die "refusing --work $WORK" ;; esac

[ "$(id -u)" = 0 ] || die "must run as root: it mounts, chroots and registers nothing else (use the CI job, or a root shell on a build host; this tool never calls sudo)"
for c in unzip xz losetup mount umount chroot python3 sha256sum tar cp awk sed find timeout setsid mknod readlink mktemp; do
	command -v "$c" > /dev/null 2>&1 || die "$c is needed and is not installed"
done
BINFMT=/proc/sys/fs/binfmt_misc/qemu-aarch64
[ -r "$BINFMT" ] || die "qemu-aarch64 is not registered in binfmt_misc (install qemu-user-static and binfmt-support)"
grep -q '^enabled' "$BINFMT" || die "the qemu-aarch64 binfmt entry is disabled"
grep -q '^flags:.*F' "$BINFMT" || die "the qemu-aarch64 binfmt entry has no F flag (fix binary): the chroot would need qemu copied in, and that would show in the audit"
case "$OUT" in /*) ;; *) OUT=$(pwd)/$OUT ;; esac
case "$WORK" in /*) ;; *) WORK=$(pwd)/$WORK ;; esac
if [ -e "$WORK" ]; then
	[ -d "$WORK" ] && [ -z "$(ls -A "$WORK")" ] || die "$WORK exists and is not empty"
fi
mkdir -p "$WORK" "$OUT/details" "$OUT/collected" || die "cannot make $WORK or $OUT"
: > "$WORK/.canary-work"            # the sentinel: nothing is removed from a folder without it
ROOT=$WORK/root
MOUNTS=$WORK/mounts                 # what was mounted, in order; teardown unmounts it backwards
LOOPS=$WORK/loops
: > "$MOUNTS"
: > "$LOOPS"

mnt() {   # mnt MOUNT-ARGS... TARGET: mount and remember the target (the last argument)
	for _t; do :; done
	mount "$@" || die "mount failed: $_t (the hooks that look for the Echo would run differently without it)"
	echo "$_t" >> "$MOUNTS"
}

teardown() {
	trap - EXIT INT TERM
	# anything still running with its root inside the work tree
	for p in /proc/[0-9]*; do
		r=$(readlink "$p/root" 2> /dev/null || true)
		case "$r" in "$ROOT"|"$ROOT"/*) kill -9 "${p#/proc/}" 2> /dev/null || true ;; esac
	done
	sleep 1
	if [ -s "$MOUNTS" ]; then
		sed '1!G;h;$!d' "$MOUNTS" | while read -r m; do
			umount "$m" 2> /dev/null || { sleep 2; umount "$m" 2> /dev/null || umount -l "$m" 2> /dev/null || true; }
		done
	fi
	while read -r l; do [ -z "$l" ] || losetup -d "$l" 2> /dev/null || true; done < "$LOOPS"
	if [ -z "$KEEP" ] && [ -f "$WORK/.canary-work" ]; then
		if grep -q " $WORK/" /proc/mounts 2> /dev/null; then
			say "mounts are left under $WORK; not removing it"
		else
			rm -rf "$WORK"
		fi
	fi
}
trap teardown EXIT
trap 'exit 130' INT TERM

SUMMARY=$OUT/summary.txt
PASSED=0 FAILED=0 SKIPPED=0
: > "$SUMMARY"
record() {   # record NAME RC: 0 pass, 1 fail, 3 skip, anything else counts as a failure
	case "$2" in
	0) PASSED=$((PASSED + 1)); echo "PASS $1" >> "$SUMMARY" ;;
	3) SKIPPED=$((SKIPPED + 1)); echo "SKIP $1" >> "$SUMMARY" ;;
	1) FAILED=$((FAILED + 1)); echo "FAIL $1" >> "$SUMMARY" ;;
	*) FAILED=$((FAILED + 1)); echo "FAIL $1 (could not run: exit $2)" >> "$SUMMARY" ;;
	esac
}
# assertion NAME SCRIPT ARGS...: output to details/NAME.txt and the log
assertion() {
	_name=$1
	_script=$2
	shift 2
	_rc=0
	sh "$HERE/$_script" "$@" > "$OUT/details/$_name.txt" 2>&1 || _rc=$?
	sed 's/^/    /' "$OUT/details/$_name.txt"
	record "$_name" "$_rc"
}

# ---- the root ------------------------------------------------------------
mkdir -p "$ROOT"
if [ -n "$ZIP" ]; then
	say "unpacking the image from the zip"
	IMG=$WORK/pmos.img
	want=$(unzip -p "$ZIP" payload/SHA256SUMS | awk '$1 == "pmos.img" { print $2 }')
	[ -n "$want" ] || die "payload/SHA256SUMS of the zip names no pmos.img"
	unzip -p "$ZIP" payload/pmos.img.xz | xz -dc > "$IMG" || die "the image did not unpack"
	[ "$(sha256sum "$IMG" | cut -d' ' -f1)" = "$want" ] || die "the unpacked image does not match payload/SHA256SUMS"
	LOOP=$(losetup -fP --show "$IMG") || die "losetup failed"
	echo "$LOOP" >> "$LOOPS"
	i=0
	while [ ! -b "${LOOP}p2" ] && [ "$i" -lt 20 ]; do sleep 0.5; i=$((i + 1)); done
	[ -b "${LOOP}p2" ] || die "the image's partitions did not appear"
	mkdir "$WORK/m2" "$WORK/m1"
	mnt -o ro "${LOOP}p2" "$WORK/m2"
	cp -a "$WORK/m2/." "$ROOT/" || die "copying the root failed"
	mkdir -p "$ROOT/boot"
	mnt -o ro "${LOOP}p1" "$WORK/m1"
	cp -a "$WORK/m1/." "$ROOT/boot/" || die "copying /boot failed"
	umount "$WORK/m1" "$WORK/m2"
	: > "$MOUNTS"
	rm -f "$IMG"
else
	say "unpacking the root"
	tar -C "$ROOT" --numeric-owner -xpf "$ROOTTAR" || die "the root tar did not unpack"
fi
for d in boot etc tmp proc sys dev run usr; do
	[ ! -L "$ROOT/$d" ] || die "$ROOT/$d is a symlink"
done
[ -f "$ROOT/etc/apk/repositories" ] || die "the root has no /etc/apk/repositories"
[ -x "$ROOT/usr/bin/biscuit-boot-update" ] || die "the root has no biscuit-boot-update: not an Echo image"

# ---- /proc, /sys with the Echo's device tree, /dev, /run -------------------
mnt -t proc proc "$ROOT/proc"
mnt -t sysfs -o ro sysfs "$ROOT/sys"
mnt -t tmpfs -o size=1m,mode=0755 fakedt "$ROOT/sys/firmware"
mkdir -p "$ROOT/sys/firmware/devicetree/base"
printf 'amazon,biscuit\0mediatek,mt8163\0' > "$ROOT/sys/firmware/devicetree/base/compatible"
mnt -t tmpfs -o mode=0755,size=16m devtmp "$ROOT/dev"
for n in "null 1 3" "zero 1 5" "full 1 7" "random 1 8" "urandom 1 9" "tty 5 0"; do
	# shellcheck disable=SC2086
	set -- $n
	mknod -m 0666 "$ROOT/dev/$1" c "$2" "$3"
done
mkdir -p "$ROOT/dev/pts" "$ROOT/dev/shm"
mnt -t devpts -o newinstance,ptmxmode=0666,mode=0620 devpts "$ROOT/dev/pts"
ln -s pts/ptmx "$ROOT/dev/ptmx"
mnt -t tmpfs -o mode=1777,size=16m shm "$ROOT/dev/shm"
ln -s /proc/self/fd "$ROOT/dev/fd"
mnt -t tmpfs -o mode=0755,nosuid,nodev,size=64m run "$ROOT/run"

CH() { chroot "$ROOT" /usr/bin/env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LANG=C.UTF-8 TERM=dumb "$@"; }
say "the chroot runs: $(CH uname -m)"

# ---- the state of an Echo that has run an update ----------------------------
rm -f "$ROOT/etc/resolv.conf"
grep -E '^(nameserver|search|options)' /etc/resolv.conf > "$ROOT/etc/resolv.conf" 2> /dev/null || true
if [ -n "$REPOS" ]; then
	cp "$REPOS" "$ROOT/etc/apk/repositories"
else
	# Alpine's lines move to edge; the pmOS lines stay as the image has them,
	# unless $CANARY_REPO_SED rewrites them.
	sed -e '/alpine/ s#/v[0-9][0-9]*\.[0-9][0-9]*/#/edge/#' \
		-e "${CANARY_REPO_SED:-}" "$ROOT/etc/apk/repositories" > "$WORK/repositories"
	cat "$WORK/repositories" > "$ROOT/etc/apk/repositories"
	rm -f "$WORK/repositories"
	url=$(sed -n 's/^FEED_URL=//p' "$ROOT/etc/init.d/biscuit-persist" 2> /dev/null | sed -n 1p)
	if [ -z "$FEED" ] && [ -n "$url" ]; then
		echo "$url" >> "$ROOT/etc/apk/repositories"      # biscuit-persist adds it at every start
	fi
fi
if [ -n "$FEED" ]; then
	mkdir -p "$ROOT/mnt/biscuit-apk/edge"
	mnt --bind "$FEED" "$ROOT/mnt/biscuit-apk/edge"
	mount -o remount,bind,ro "$ROOT/mnt/biscuit-apk/edge" || die "mount failed: the read-only bind of the feed"
	cp "$FEEDKEY" "$ROOT/etc/apk/keys/$(basename "$FEEDKEY")"
	{ echo /mnt/biscuit-apk/edge; cat "$ROOT/etc/apk/repositories"; } > "$WORK/repositories"
	cat "$WORK/repositories" > "$ROOT/etc/apk/repositories"
	rm -f "$WORK/repositories"
fi
# The unit's world carries python3~X.Y once its first update has run (pin_python).
pym=$(CH python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2> /dev/null || true)
if [ -n "$pym" ]; then
	grep -q '^python3~' "$ROOT/etc/apk/world" || echo "python3~$pym" >> "$ROOT/etc/apk/world"
fi
# Placeholder firmware, as the unit has it imported (build reads the store, and
# the initramfs picks up /lib/firmware): the same bytes in both places.
mkdir -p "$ROOT/opt/persist/biscuit/assets/firmware/mediatek" "$ROOT/lib/firmware/mediatek"
for f in i2s_to_spi_v34.bin mediatek/ROMv2_lm_patch_1_0_hdr.bin mediatek/ROMv2_lm_patch_1_1_hdr.bin; do
	printf 'canary placeholder %s\n' "$f" > "$ROOT/opt/persist/biscuit/assets/firmware/$f"
	cp "$ROOT/opt/persist/biscuit/assets/firmware/$f" "$ROOT/lib/firmware/$f"
done
chmod 0755 "$ROOT/boot" 2> /dev/null || true

# ---- the update --------------------------------------------------------------
JOB_TIMEOUT=${JOB_TIMEOUT:-5400}
RC=0
T0=$(date +%s)
run_in() { timeout "$JOB_TIMEOUT" chroot "$ROOT" /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LANG=C.UTF-8 "$@"; }
case "$ROUTE" in
apk-upgrade)
	say "route: apk update, apk upgrade"
	{ run_in apk update && run_in apk upgrade; } < /dev/null > "$OUT/details/route.log" 2>&1 || RC=$? ;;
sysupdate)
	say "route: biscuit-pkgjob.sh sysupdate"
	run_in setsid /usr/bin/biscuit-pkgjob.sh sysupdate < /dev/null > "$OUT/details/route.log" 2>&1 || RC=$?
	cat "$ROOT/run/biscuit-packages/sysupdate.out" >> "$OUT/details/route.log" 2> /dev/null || true ;;
update)
	say "route: biscuit-pkgjob.sh update device-amazon-biscuit"
	run_in setsid /usr/bin/biscuit-pkgjob.sh update device-amazon-biscuit < /dev/null > "$OUT/details/route.log" 2>&1 || RC=$?
	cat "$ROOT/run/biscuit-packages/ours.out" >> "$OUT/details/route.log" 2> /dev/null || true ;;
add)
	say "route: biscuit-pkgjob.sh add $ADDPKGS"
	# shellcheck disable=SC2086
	BISCUIT_PKGJOB_ORIGIN=setup run_in setsid /usr/bin/biscuit-pkgjob.sh add $ADDPKGS < /dev/null > "$OUT/details/route.log" 2>&1 || RC=$?
	cat "$ROOT/run/biscuit-packages/add.out" >> "$OUT/details/route.log" 2> /dev/null || true ;;
none) ;;
esac
say "route $ROUTE finished: exit $RC after $(($(date +%s) - T0)) s"
{
	echo "route $ROUTE exit $RC"
	[ "$ROUTE" = none ] || echo "a job route that ends with exit 0 may still have failed: its own status file is under details/"
} > "$OUT/details/route.txt"
cp "$ROOT/run/biscuit-packages/status" "$OUT/details/job-status.txt" 2> /dev/null || true
if [ "$RC" -eq 0 ]; then
	record "route-completes" 0
elif net=$(canary_network_failure "$OUT/details/route.log"); then
	# not the update's fault and not an assertion: the night could not be run
	echo "NETWORK route-completes: $net" >> "$SUMMARY"
	echo "canary: could not run (the route could not fetch; no assertion was run)" >> "$SUMMARY"
	say "the route could not fetch from the network: $net"
	exit 2
else
	record "route-completes" 1
fi

# ---- read the result out of the root, then check it ---------------------------
mkdir -p "$ROOT/tmp/canary"
cp "$HERE/collect.sh" "$ROOT/tmp/canary/collect.sh"
CH sh /tmp/canary/collect.sh /tmp/canary/out > "$OUT/details/collect.out" 2>&1 || say "collect.sh exit $?"
cp -r "$ROOT/tmp/canary/out/." "$OUT/collected/"
C=$OUT/collected
[ -f "$C/collect.done" ] || { echo "collect.sh did not finish" >> "$OUT/details/collect.out"; FAILED=$((FAILED + 1)); echo "FAIL collect (did not finish)" >> "$SUMMARY"; }
[ ! -s "$C/collect.log" ] || { sed 's/^/    collect: /' "$C/collect.log"; }

# The paths of text files for the options check: the packages' own files.
awk '$0 !~ / contains:$/ && $0 != ""' "$C/owned.txt" > "$C/owned-paths.txt"

assertion startup-files assert-startup.sh "$ROOT/boot"
assertion boot-image assert-boot-image.sh "$C/boot.img"
# The port's own feed, as the root's repositories name it (assertion 3 lets a newer boot-deploy from there alone stand):
# the bound test feed, and the FEED_URL of the updated root's biscuit-persist.
CANARY_OURS_FEEDS=$(sed -n 's/^FEED_URL=//p' "$ROOT/etc/init.d/biscuit-persist" 2> /dev/null | sed -n 1p)
[ -z "$FEED" ] || CANARY_OURS_FEEDS="/mnt/biscuit-apk/edge $CANARY_OURS_FEEDS"
export CANARY_OURS_FEEDS
assertion boot-deploy assert-boot-deploy.sh "$C/provided.txt" "$C/policy.txt"
unset CANARY_OURS_FEEDS
assertion shared-libraries assert-libs.sh "$C/ldd.txt"
assertion bluealsa-options assert-bluealsa-options.sh "$C/help" "$ROOT" "$C/owned-paths.txt"
assertion apk-new assert-apk-new.sh "$C/apknew.txt" "$C/owned.txt"
assertion python-minor assert-python-minor.sh "$C/pyver.txt" "$C/deps.txt"
assertion no-new-pyc assert-no-pyc.sh "$C/pyc-before.txt" "$C/pyc-after.txt" "$C/owned.txt"
assertion apk-audit assert-audit.sh "$C/audit.txt"
if [ -n "$FEED" ] && [ -n "$RELEASE" ]; then
	assertion release-notes assert-notes.sh "$FEED/notes/$RELEASE.md" "$RELEASE"
else
	echo "release-notes: skipped (needs --feed and --release)"
	record release-notes 3
fi
# The imports run in the root, last: they must not leave anything the audit above could have seen.
CANARY_RUN="chroot $ROOT"
export CANARY_RUN
assertion imports assert-imports.sh

{
	echo "route $ROUTE, root from $( [ -n "$ZIP" ] && echo zip || echo tar )"
	echo "canary: $PASSED pass, $FAILED fail, $SKIPPED skip"
} >> "$SUMMARY"
say "canary: $PASSED pass, $FAILED fail, $SKIPPED skip (summary: $SUMMARY)"
[ "$FAILED" -eq 0 ] || exit 1
exit 0
