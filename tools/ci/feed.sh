#!/bin/sh
# Make the package feed's folder from the packages tools/ci/build.sh collected,
# check it, write the release's notes, and stop before signing (BUILDING.md
# section 7):
#
#     sh tools/ci/feed.sh [--no-notes] APK_DIR FEED_DIR
#
# APK_DIR is build.sh's $OUT/apk. It must hold, at the versions this tree
# names, the device package and its four subpackages (the names check-feed.py
# checks, CORE and SUBS) and the kernel, and one patched boot-deploy; anything
# missing stops it before it writes anything. FEED_DIR, new or empty, gets a
# copy of every package, APKINDEX.tar.gz (made with
# `apk index --rewrite-arch aarch64`, not signed) and notes/<release>.md.
# Then `tools/check-feed.py FEED_DIR --unsigned` must pass, and it prints the
# commands that sign, check and publish the folder, for the owner to run. It
# never reads, makes or asks for a key, and never signs or publishes. It makes
# no temporary file: it writes only FEED_DIR and, in the chroot mode, a
# staging folder inside BUILD_ROOT's native chroot.
#
# The index is made by apk-tools' `apk index`:
#   APK_INDEX=chroot   (the default) in the native chroot of the pmbootstrap
#                      that build.sh set up under BUILD_ROOT (the same
#                      BUILD_ROOT, tools/ci/env.example); calls sudo to copy the
#                      packages in and the index out
#   APK_INDEX=host     the apk of this host (an Alpine host; the tests' stand-in)
# Either way it stops with a clear message when that apk has no `index`
# command (apk-tools 3 keeps it beside `mkndx`; a later release may drop it).
# An apk-tools 3 built without help text (pmbootstrap's apk.static) is accepted
# when it answers `--version`.
#
# The notes: the CHANGELOG.md section whose heading's first word is the
# release (RELEASE, by default _release of the device package's APKBUILD),
# without HTML comments, the version table and every "###" part but "Known
# issues". It refuses a section whose heading says "(draft)" or whose date is
# still a placeholder, before anything is written. CHANGELOG=FILE reads
# another file; --no-notes writes none (the workflow's unsigned artifact).
# It also refuses notes larger than the Echo's cap (NOTES_MAX= in the device's
# biscuit-pkgjob.sh, read from there; refused when that line cannot be read).
#
# BUILD_DRY_RUN=1 prints the commands that would change something instead of
# running them; the checks of APK_DIR and of the notes still run.
set -eu

REPO=$(cd "$(dirname "$0")/../.." && pwd)
PROG=feed.sh
. "$REPO/tools/ci/lib.sh"

DRY=${BUILD_DRY_RUN:-0}
real() { [ "$DRY" != 1 ]; }

NOTES=1
if [ "${1:-}" = --no-notes ]; then
	NOTES=0
	shift
fi
[ $# -eq 2 ] || die "usage: sh $0 [--no-notes] APK_DIR FEED_DIR"
APK_DIR=${1%/}
FEED=${2%/}
[ "$(id -u)" != 0 ] || die "run as the build account, not as root"
[ -d "$APK_DIR" ] || die "APK_DIR names no folder"
case $FEED in
'' | *[[:space:]]*) die "FEED_DIR may not be empty or contain white space" ;;
esac
if [ -e "$FEED" ]; then
	[ -d "$FEED" ] && [ -z "$(ls -A "$FEED")" ] || die "FEED_DIR must be a new or empty folder"
fi

D=$REPO/device/testing/device-amazon-biscuit
K=$REPO/device/testing/linux-amazon-biscuit
CF=$REPO/tools/check-feed.py

# --- what the folder must hold ---------------------------------------------------
# The names check-feed.py checks, read from it (never imported or run here).
CORE=$(sed -n 's/^CORE = "\([^"]*\)"$/\1/p' "$CF")
SUBS=$(sed -n 's/^SUBS = (\(.*\))$/\1/p' "$CF" | tr -d '",')
[ -n "$CORE" ] && [ -n "$SUBS" ] || die "cannot read CORE and SUBS from tools/check-feed.py"
DEV_V=$(version_of "$D")
K_V=$(version_of "$K")
need="$CORE-$DEV_V.apk"
for s in $SUBS; do
	need="$need $CORE$s-$DEV_V.apk"
done
need="$need linux-amazon-biscuit-$K_V.apk"
missing=
for a in $need; do
	[ -f "$APK_DIR/$a" ] || missing="$missing $a"
done
[ -z "$missing" ] || die "APK_DIR lacks the packages this tree builds:$missing"
bd=0
for a in "$APK_DIR"/boot-deploy-[0-9]*.apk; do
	if [ -f "$a" ]; then bd=$((bd + 1)); fi
done
[ "$bd" -eq 1 ] || die "APK_DIR must hold one boot-deploy (the patched one, base-pmaports 0002), not $bd"
n_apk=0
for a in "$APK_DIR"/*.apk; do
	if [ -f "$a" ]; then n_apk=$((n_apk + 1)); fi
done
log "packages: $n_apk in $APK_DIR (device $DEV_V, kernel $K_V)"

# --- where the index is made (checked before anything is written) ---------------
# have_index CMD...: does this apk (CMD is its command line) have `index`?
# `index --help` answering is the proof. An apk-tools 3 built without help text
# (pmbootstrap's apk.static) answers it "This apk-tools has been built without
# help" and exits 1; that is taken as proof only when the same apk also answers
# `--version`, and never when it says index is not a command.
have_index() {
	_hi=$("$@" index --help 2>&1) && return 0
	case $_hi in
	*"not an apk command"* | *"unknown applet"* | *"nknown command"*) return 1 ;;
	*"built without help"*) "$@" --version > /dev/null 2>&1 ;;
	*) return 1 ;;
	esac
}
INDEX_CMD="apk index -q --allow-untrusted --rewrite-arch aarch64 -o APKINDEX.tar.gz"
APK_INDEX=${APK_INDEX:-chroot}
case $APK_INDEX in
host)
	command -v apk > /dev/null || die "APK_INDEX=host, but this host has no apk"
	;;
chroot)
	[ -n "${BUILD_ROOT:-}" ] || die "APK_INDEX=chroot needs the BUILD_ROOT build.sh used"
	case $BUILD_ROOT in
	/ | *[[:space:]]*) die "BUILD_ROOT may not be / or contain white space" ;;
	/*) ;;
	*) die "BUILD_ROOT must be an absolute path" ;;
	esac
	BUILD_ROOT=${BUILD_ROOT%/}
	export XDG_CONFIG_HOME="$BUILD_ROOT/config"
	CFG=$XDG_CONFIG_HOME/pmbootstrap_v3.cfg
	PMB=$BUILD_ROOT/pmbootstrap/pmbootstrap.py
	APORTS=$BUILD_ROOT/pmaports
	WORK=$BUILD_ROOT/work
	if real; then
		[ -f "$PMB" ] && [ -f "$CFG" ] && [ -d "$WORK/chroot_native" ] ||
			die "no pmbootstrap set up under BUILD_ROOT: run tools/ci/build.sh packages first"
	fi
	pmb() { run python3 "$PMB" -c "$CFG" -p "$APORTS" -y "$@"; }
	# A folder of the native chroot's own, under the pmos account's home (not
	# /tmp, which a chroot may mount anew).
	IN=/home/pmos/biscuit-feed
	STAGE=$WORK/chroot_native$IN
	;;
*) die "APK_INDEX must be chroot or host" ;;
esac

# --- the notes, read before anything is written ------------------------------------
REL=
if [ "$NOTES" = 1 ]; then
	REL=${RELEASE:-$(apkbuild_var "$D/APKBUILD" _release)}
	case $REL in
	'' | *[!A-Za-z0-9._-]* | .*) die "the release name \"$REL\" is not a plain file name" ;;
	esac
	CL=${CHANGELOG:-$REPO/CHANGELOG.md}
	[ -f "$CL" ] || die "no $CL"
	# Held in a variable, not a temporary file: feed.sh makes no file outside
	# FEED_DIR (and BUILD_ROOT's pmbootstrap, in the chroot mode).
	rc=0
	NOTES_TEXT=$(changelog_section "$CL" "$REL" notes "Known issues") || rc=$?
	[ "$rc" -eq 0 ] || die "$(changelog_refusal "$rc" "$REL"); no notes, no feed (or --no-notes)"
	[ -n "$NOTES_TEXT" ] || die "the CHANGELOG.md section of $REL is empty"
	# The Echo refuses a notes file over its cap (NOTES_MAX in the package job,
	# read from there so the two cannot drift): fail here, not as an empty
	# "What's new" on the device.
	NOTES_CAP=$(sed -n 's/^NOTES_MAX=\([0-9][0-9]*\)$/\1/p' "$D/biscuit-pkgjob.sh" 2> /dev/null) || NOTES_CAP=
	case $NOTES_CAP in
	'' | *[!0-9]*) die "cannot read NOTES_MAX= from device/testing/device-amazon-biscuit/biscuit-pkgjob.sh; no notes, no feed (or --no-notes)" ;;
	esac
	NOTES_SIZE=$(printf '%s\n' "$NOTES_TEXT" | wc -c | tr -d ' ')
	[ "$NOTES_SIZE" -le "$NOTES_CAP" ] ||
		die "the notes of $REL are $NOTES_SIZE bytes, over the Echo's cap of $NOTES_CAP bytes (NOTES_MAX in biscuit-pkgjob.sh), which it refuses; shorten the CHANGELOG.md section; no notes, no feed (or --no-notes)"
	log "notes: $REL, $(printf '%s\n' "$NOTES_TEXT" | wc -l) lines, $NOTES_SIZE bytes (cap $NOTES_CAP)"
fi

# --- the folder and its index ----------------------------------------------------
run mkdir -p "$FEED"
for a in "$APK_DIR"/*.apk; do
	run cp "$a" "$FEED/"
done
if [ "$APK_INDEX" = host ]; then
	log "index: this host's apk"
	if real; then
		have_index apk ||
			die "this host's apk has no \"index\" command: make the index with an apk-tools that has it"
		(cd "$FEED" && $INDEX_CMD ./*.apk) || die "apk index failed"
	else
		run apk index --help
		run sh -c "cd '$FEED' && $INDEX_CMD ./*.apk"
	fi
else
	log "index: apk in the pmbootstrap native chroot under BUILD_ROOT"
	if real; then
		have_index pmb chroot -- apk ||
			die "the native chroot's apk has no \"index\" command (or pmbootstrap failed): make the index with an apk-tools that has it"
	else
		pmb chroot -- apk index --help
	fi
	run sudo rm -rf --one-file-system "$STAGE"
	run sudo mkdir -p "$STAGE"
	run sudo cp "$FEED"/*.apk "$STAGE/"
	pmb chroot -- sh -c "cd $IN && $INDEX_CMD ./*.apk"
	run sudo cp "$STAGE/APKINDEX.tar.gz" "$FEED/APKINDEX.tar.gz"
	run sudo chown "$(id -u):$(id -g)" "$FEED/APKINDEX.tar.gz"
	run sudo rm -rf --one-file-system "$STAGE"
fi

# --- the check ---------------------------------------------------------------------
if real; then
	[ -f "$FEED/APKINDEX.tar.gz" ] || die "apk index wrote no APKINDEX.tar.gz"
	python3 -I "$CF" "$FEED" --unsigned || die "check-feed.py refused the feed: nothing to sign"
else
	run python3 -I "$CF" "$FEED" --unsigned
fi

if [ "$NOTES" = 1 ]; then
	run mkdir -p "$FEED/notes"
	if real; then
		printf '%s\n' "$NOTES_TEXT" > "$FEED/notes/$REL.md"
	else
		echo "+ write $FEED/notes/$REL.md"
	fi
fi

# --- stop: the owner signs and publishes -------------------------------------------
instructions() {
	cat << EOF

The feed is ready in $FEED, NOT signed and NOT published.
As the owner, on the computer that holds the feed's private key:

  1. sign the index with the feed's key (the public half is
     device/testing/device-amazon-biscuit/biscuit-apk.rsa.pub):
       abuild-sign -k <the feed's private key> -p biscuit-apk.rsa.pub $FEED/APKINDEX.tar.gz
  2. check the signed feed:
       python3 -I tools/check-feed.py $FEED
  3. publish $FEED with the feed repository's tools/publish-feed.sh, as for
     every release (BUILDING.md section 7)${REL:+; notes/$REL.md goes with it}.
EOF
}
instructions
