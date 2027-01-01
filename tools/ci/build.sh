#!/bin/sh
# Build this port with pmbootstrap, unattended, as BUILDING.md describes.
#
#   BUILD_ROOT=/path/to/a/folder tools/ci/build.sh packages
#       the patched boot-deploy, the kernel and the five device packages,
#       collected in $OUT/apk/
#   BUILD_ROOT=... REPAIR_EXTRA=... tools/ci/build.sh full
#       the same, then the disk and boot image from a fresh root file system,
#       cleaned (tools/ci/image-clean.sh) and checked (tools/ci/image-check.sh),
#       in $OUT/image/, and the TWRP zips in $OUT/zips/ (build_zips.py without
#       --record: recording a release is the owner's step)
#
# Everything it writes is under BUILD_ROOT: the pmbootstrap clone, the
# pmaports tree, pmbootstrap's configuration (XDG_CONFIG_HOME) and work folder,
# the logs, the image check's temporary files (BUILD_ROOT/tmp, its TMPDIR)
# and, unless OUT says otherwise, the results. It never reads or
# writes the account's own pmbootstrap configuration, and it refuses to run
# when BUILD_ROOT, its pmaports or work folder, or OUT is that configuration's
# pmaports tree or work folder (by default ~/.local/var/pmbootstrap), is
# inside one, or holds one (links resolved).
# It never runs "pmbootstrap zap", docker or gh, never seeds pmbootstrap's
# download cache, and reads or copies no private key. The one key it copies is
# the feed's public key from this repository, into the work folder's
# config_apk_keys before the image is made, so that the image trusts it from
# the start, as the v1.0 and v1.0.1 images did. The variables are in
# tools/ci/env.example; BUILD_ENV=FILE reads them from FILE first.
#
# Runs on a Linux x86_64 host as the build account (not root); pmbootstrap and
# the image steps call sudo. BUILD_DRY_RUN=1 prints the commands that would
# change something instead of running them, and runs nothing else.
set -eu

MODE=${1:-}
REPO=$(cd "$(dirname "$0")/../.." && pwd)
PROG=build.sh
. "$REPO/tools/ci/lib.sh"

case $MODE in
packages | full) ;;
*) die "usage: BUILD_ROOT=DIR $0 packages|full" ;;
esac
if [ -n "${BUILD_ENV:-}" ]; then
	[ -f "$BUILD_ENV" ] || die "BUILD_ENV names no file"
	. "$BUILD_ENV"
fi
DRY=${BUILD_DRY_RUN:-0}
real() { [ "$DRY" != 1 ]; }

# --- who and where ------------------------------------------------------------
# The build account's ids, taken here, before anything runs as root: the image
# step gives /etc/fstab, which pmbootstrap writes as this account, to root.
BUILD_UID=$(id -u)
BUILD_GID=$(id -g)
[ "$BUILD_UID" != 0 ] || die "run as the build account, not as root (pmbootstrap calls sudo itself)"
CI_BUILD_USER=${CI_BUILD_USER:-$CI_BUILD_USER_DEFAULT}
if [ "$(id -un)" != "$CI_BUILD_USER" ] && [ "${ALLOW_ANY_BUILD_USER:-0}" != 1 ]; then
	die "this account is not the build account \"$CI_BUILD_USER\": build as that account, set CI_BUILD_USER, or set ALLOW_ANY_BUILD_USER=1"
fi

# resolved PATH: PATH, made absolute, with every link in the part of it that
# exists resolved (pwd -P) and the rest appended as written. Fails on a link
# that leads nowhere.
resolved() {
	case $1 in
	/*) _rv=$1 ;;
	*) _rv=$(pwd -P)/$1 ;;
	esac
	_rv=${_rv%/}
	_rr=
	while [ -n "$_rv" ] && [ ! -d "$_rv" ]; do
		[ ! -L "$_rv" ] || return 1
		_rr=/${_rv##*/}$_rr
		_rv=${_rv%/*}
	done
	_rv=$(cd "${_rv:-/}" 2>/dev/null && pwd -P) || return 1
	_rv=${_rv%/}$_rr
	echo "${_rv:-/}"
}
# nested A B: A and B are the same folder, or one holds the other.
nested() {
	case "$1/" in "$2"/*) return 0 ;; esac
	case "$2/" in "$1"/*) return 0 ;; esac
	return 1
}
REPO_P=$(cd "$REPO" && pwd -P)
# a_folder NAME VALUE: VALUE may be the folder NAME names: absolute, not /, no
# white space, no "." or ".." part (the checks below compare paths as text
# once the existing part is resolved), not inside this repository.
a_folder() {
	case $2 in
	/) die "$1 may not be /" ;;
	/*) ;;
	*) die "$1 must be an absolute path" ;;
	esac
	case $2 in
	*[[:space:]]*) die "$1 may not contain white space" ;;
	esac
	case "$2/" in
	*/./* | */../*) die "$1 may not have a . or .. part" ;;
	esac
	_af=$(resolved "$2") || die "cannot resolve $1 (a link that leads nowhere, or a folder this account cannot enter)"
	case "${2%/}/" in
	"$REPO"/*) die "$1 may not be inside this repository" ;;
	esac
	case "$_af/" in
	"$REPO_P"/*) die "$1 may not be inside this repository" ;;
	esac
}

[ -n "${BUILD_ROOT:-}" ] || die "set BUILD_ROOT to the folder the build may use (see tools/ci/env.example)"
a_folder BUILD_ROOT "$BUILD_ROOT"
BUILD_ROOT=${BUILD_ROOT%/}

# The account's own pmbootstrap configuration, as it is before this script
# points XDG_CONFIG_HOME elsewhere.
HOME_CFG=${XDG_CONFIG_HOME:-$HOME/.config}/pmbootstrap_v3.cfg
export XDG_CONFIG_HOME="$BUILD_ROOT/config"
CFG=$XDG_CONFIG_HOME/pmbootstrap_v3.cfg
PMB_DIR=$BUILD_ROOT/pmbootstrap
APORTS=$BUILD_ROOT/pmaports
WORK=$BUILD_ROOT/work
LOGS=$BUILD_ROOT/logs
# The image check's temporary folder (image-check.sh, run as root, gets it
# as TMPDIR): under BUILD_ROOT, not in the build host's /tmp.
CHECK_TMP=$BUILD_ROOT/tmp
OUT=${OUT:-$BUILD_ROOT/out}
a_folder OUT "$OUT"
OUT=${OUT%/}

if [ "$MODE" = full ]; then
	[ -n "${REPAIR_EXTRA:-}" ] ||
		die "full needs REPAIR_EXTRA: v1.0's /boot/initramfs-extra, which every release's boot repair zip carries (see tools/ci/env.example)"
	real && { [ -f "$REPAIR_EXTRA" ] || die "REPAIR_EXTRA names no file"; }
fi

# same_path A B: the two name the same folder (as written, or once resolved).
same_path() {
	[ "${1%/}" = "${2%/}" ] && return 0
	[ -d "$1" ] && [ -d "$2" ] || return 1
	[ "$(cd "$1" && pwd -P)" = "$(cd "$2" && pwd -P)" ]
}
# cfg_value FILE KEY: KEY's value in a pmbootstrap configuration, "~" expanded.
cfg_value() {
	sed -n "s/^[[:space:]]*$2[[:space:]]*=[[:space:]]*//p" "$1" | tail -n 1 |
		sed "s#^~/#$HOME/#; s#^~\$#$HOME#; s#[[:space:]]*\$##"
}
home_aports=
home_work=$HOME/.local/var/pmbootstrap
if [ -f "$HOME_CFG" ]; then
	home_aports=$(cfg_value "$HOME_CFG" aports)
	w=$(cfg_value "$HOME_CFG" work)
	[ -z "$w" ] || home_work=$w
fi
own_work=$(resolved "$home_work") ||
	die "cannot resolve the account's own pmbootstrap work folder (a link that leads nowhere, or a folder this account cannot enter)"
own_aports=
if [ -n "$home_aports" ]; then
	own_aports=$(resolved "$home_aports") ||
		die "cannot resolve the account's own pmaports tree (a link that leads nowhere, or a folder this account cannot enter)"
fi
# apart NAME PATH CHOICE: PATH is not the account's own work folder or
# pmaports tree, not inside either, and holds neither (links resolved).
apart() {
	_ap=$(resolved "$2") || die "cannot resolve $1 (a link that leads nowhere, or a folder this account cannot enter)"
	if nested "$_ap" "$own_work"; then
		die "$1 is, is inside or holds the account's own pmbootstrap work folder: choose another $3"
	fi
	if [ -n "$own_aports" ] && nested "$_ap" "$own_aports"; then
		die "$1 is, is inside or holds the pmaports tree the account's own pmbootstrap configuration uses: choose another $3"
	fi
}
apart BUILD_ROOT "$BUILD_ROOT" BUILD_ROOT
apart "BUILD_ROOT's pmaports" "$APORTS" BUILD_ROOT
apart "BUILD_ROOT's work folder" "$WORK" BUILD_ROOT
apart OUT "$OUT" OUT
same_path "$CFG" "$HOME_CFG" &&
	die "BUILD_ROOT's configuration is the account's own: choose another BUILD_ROOT"

PMB="$PMB_DIR/pmbootstrap.py"
# Every pmbootstrap call names this configuration and this pmaports tree:
# without -p pmbootstrap silently builds whatever tree it last used.
pmb() { run python3 "$PMB" -c "$CFG" -p "$APORTS" -y "$@"; }

log "build $MODE in $BUILD_ROOT"
run mkdir -p "$BUILD_ROOT" "$XDG_CONFIG_HOME" "$LOGS" "$CHECK_TMP" "$OUT"

# --- pmbootstrap --------------------------------------------------------------
log "pmbootstrap $PMB_TAG ($PMB_COMMIT)"
if [ ! -d "$PMB_DIR/.git" ]; then
	run git clone -q --depth 1 --branch "$PMB_TAG" "$PMB_URL" "$PMB_DIR"
fi
BOOTSIZE_FILE=$PMB_DIR/pmb/install/_install.py
BOOTSIZE_OLD='if int(config.boot_size) >= int(default):'
BOOTSIZE_NEW='if int(config.boot_size) >= 64:'
if real; then
	got=$(git -C "$PMB_DIR" rev-parse HEAD)
	[ "$got" = "$PMB_COMMIT" ] ||
		die "pmbootstrap in $PMB_DIR is at $got, not $PMB_TAG = $PMB_COMMIT (a moved tag or another clone): remove it and run again"
fi
# boot_size = 128 needs pmbootstrap to accept a /boot below its 512 MiB
# default (BUILDING.md section 2). Stop if the line moved.
if real && grep -qF "$BOOTSIZE_NEW" "$BOOTSIZE_FILE"; then
	:
elif ! real || grep -qF "$BOOTSIZE_OLD" "$BOOTSIZE_FILE"; then
	run sed -i "s/if int(config.boot_size) >= int(default):/if int(config.boot_size) >= 64:/" "$BOOTSIZE_FILE"
else
	die "pmbootstrap's boot_size check moved: update build.sh and BUILDING.md section 2"
fi
if real; then
	changed=$(git -C "$PMB_DIR" diff --name-only)
	[ "$changed" = pmb/install/_install.py ] ||
		die "the pmbootstrap clone has other local changes than the boot_size line: remove $PMB_DIR and run again"
fi

# --- pmaports -----------------------------------------------------------------
log "pmaports at $PMAPORTS_BASE plus base-pmaports/"
if [ ! -d "$APORTS/.git" ]; then
	run git clone -q --filter=blob:none --no-checkout "$PMAPORTS_URL" "$APORTS"
	run git -C "$APORTS" checkout -q -b biscuit-base "$PMAPORTS_BASE"
	run git -C "$APORTS" apply --index "$REPO"/base-pmaports/*.patch
	# pmbootstrap reads channels.cfg from origin/main, not from the tree.
	run git -C "$APORTS" fetch -q --depth 1 origin main
fi
if real; then
	[ "$(git -C "$APORTS" remote get-url origin)" = "$PMAPORTS_URL" ] ||
		die "the pmaports clone's origin is not $PMAPORTS_URL (pmbootstrap matches it, BUILDING.md section 1)"
	[ "$(git -C "$APORTS" rev-parse HEAD)" = "$PMAPORTS_BASE" ] ||
		die "the pmaports clone is not at $PMAPORTS_BASE: remove $APORTS and run again"
	git -C "$APORTS" apply --reverse --check "$REPO"/base-pmaports/*.patch ||
		die "the base-pmaports patches are not applied in $APORTS: remove it and run again"
fi
# Read channels.cfg now. The clone is partial, so pmbootstrap's own read would
# download it, and git's "warning: redirecting to ..." (upstream's host
# forwards to its new name, base-pmaports/README.md) would land in the text
# pmbootstrap parses: "Failed to read channels.cfg".
if real; then
	git -C "$APORTS" cat-file -p origin/main:channels.cfg >/dev/null 2>&1 ||
		die "cannot read channels.cfg from origin/main in $APORTS"
else
	run git -C "$APORTS" cat-file -p origin/main:channels.cfg
fi
# The overlay, refreshed every run, so a reused tree builds this commit.
for p in device-amazon-biscuit linux-amazon-biscuit; do
	run rm -rf "$APORTS/device/testing/$p"
	run cp -a "$REPO/device/testing/$p" "$APORTS/device/testing/"
done

# --- pmbootstrap's configuration ------------------------------------------------
log "pmbootstrap configuration ($CFG)"
# service_manager replaces 3.10's "systemd = never": pmbootstrap 3.12 ignores
# that key, and with ui none it would pick systemd and its channel.
write_cfg() {
	cat > "$CFG" <<EOF
[pmbootstrap]
aports = $APORTS
work = $WORK
device = amazon-biscuit
ui = none
service_manager = openrc
extra_packages = none
boot_size = 128
timezone = Etc/UTC
user = user
jobs = $(nproc)
ccache_size = 3G
EOF
}
if real; then write_cfg; else run write_cfg "$CFG"; fi
# A new work folder is made by init, every answer at its default (the file
# above holds the values). A work folder made before is not initialised again.
if real; then
	if [ ! -f "$WORK/version" ]; then
		yes '' 2>/dev/null | python3 "$PMB" -c "$CFG" -p "$APORTS" init > "$LOGS/init.log" 2>&1 ||
			{ tail -n 40 "$LOGS/init.log"; die "pmbootstrap init failed (log: $LOGS/init.log)"; }
	fi
else
	run python3 "$PMB" -c "$CFG" -p "$APORTS" init
fi
# init may rewrite the file, so the values pmbootstrap will use are asked of
# pmbootstrap, not read back from the file.
for kv in device=amazon-biscuit ui=none service_manager=openrc boot_size=128 \
	extra_packages=none timezone=Etc/UTC "aports=$APORTS" "work=$WORK"; do
	k=${kv%%=*}
	if real; then
		got=$(python3 "$PMB" -c "$CFG" -p "$APORTS" config "$k" 2>/dev/null | tail -n 1 |
			sed "s#^~/#$HOME/#")
		[ "$got" = "${kv#*=}" ] || die "pmbootstrap's $k is '$got', not '${kv#*=}'"
	else
		run python3 "$PMB" -c "$CFG" -p "$APORTS" config "$k"
	fi
done

# --- packages -----------------------------------------------------------------
PKG=$WORK/packages/edge/aarch64
DEV_DIR=$REPO/device/testing/device-amazon-biscuit
K_DIR=$REPO/device/testing/linux-amazon-biscuit
DEV_V=$(version_of "$DEV_DIR")
K_V=$(version_of "$K_DIR")
if real; then BD_V=$(version_of "$APORTS/main/boot-deploy"); else BD_V=BOOT-DEPLOY-VERSION; fi

# boot-deploy first: the device package depends on the name only the patched
# build provides (boot-deploy-mtk-dtb).
for p in boot-deploy linux-amazon-biscuit device-amazon-biscuit; do
	log "build $p"
	pmb build --force "$p" --arch aarch64
done

# pmbootstrap exits 0 even when it built something else (BUILDING.md section
# 1): every package must carry the version this tree says.
APKS="boot-deploy-$BD_V.apk linux-amazon-biscuit-$K_V.apk"
for s in "" -voice -sendspin -pulseaudio -nonfree-firmware; do
	APKS="$APKS device-amazon-biscuit$s-$DEV_V.apk"
done
log "collect packages in $OUT/apk"
if real; then
	for a in $APKS; do
		[ -f "$PKG/$a" ] || die "pmbootstrap did not make $a (in $PKG)"
	done
fi
run rm -rf "$OUT/apk"
run mkdir -p "$OUT/apk"
for a in $APKS; do
	run cp "$PKG/$a" "$OUT/apk/"
done
real && ls -l "$OUT/apk"

[ "$MODE" = full ] || { log "done: $OUT/apk"; exit 0; }

# --- the disk image -----------------------------------------------------------
# From a fresh root file system, without "pmbootstrap zap": pmbootstrap is shut
# down, a sentinel file is put in the old rootfs chroot, and only that chroot
# and the folder the image is written to are removed, by a guarded rm. The new
# chroot must not have the sentinel, and image-check.sh counts its name in the
# image too.
log "disk image"
ROOTFS=$WORK/chroot_rootfs_amazon-biscuit
IMGDIR=$WORK/chroot_native/home/pmos/rootfs
SENTINEL=biscuit-ci-sentinel-$(date -u +%Y%m%d%H%M%S)-$$
EXPORT=$BUILD_ROOT/export
guarded_rm() {
	case $1 in
	"$ROOTFS" | "$IMGDIR") ;;
	*) die "refusing to remove $1" ;;
	esac
	case $1 in
	*/../* | */./*) die "refusing to remove $1" ;;
	esac
	case $WORK in
	"$BUILD_ROOT"/?*) ;;
	*) die "refusing to remove under $WORK (not inside BUILD_ROOT)" ;;
	esac
	if real && grep -qF " $1" /proc/mounts; then
		die "something is still mounted under $1"
	fi
	run sudo rm -rf --one-file-system "$1"
}
pmb shutdown
run sudo mkdir -p "$ROOTFS"
run sudo touch "$ROOTFS/$SENTINEL"
guarded_rm "$ROOTFS"
guarded_rm "$IMGDIR"
# pmbootstrap's install copies every key of the work folder's config_apk_keys
# into the image's /etc/apk/keys: its own 19 (pmbootstrap's pmb/data/keys),
# this work folder's pmos@local-* key (image-clean.sh removes it) and, put
# there now as root like the others, the feed's public key. That makes the 20
# keys image-check.sh expects, the set the v1.0 and v1.0.1 images had.
FEED_KEY=$DEV_DIR/biscuit-apk.rsa.pub
APK_KEYS=$WORK/config_apk_keys
if real; then
	[ -d "$APK_KEYS" ] && [ ! -L "$APK_KEYS" ] ||
		die "pmbootstrap made no config_apk_keys folder in the work folder: the image would not trust the feed's key"
fi
run sudo install -m 644 -o 0 -g 0 "$FEED_KEY" "$APK_KEYS/biscuit-apk.rsa.pub"
if real; then
	cmp -s "$FEED_KEY" "$APK_KEYS/biscuit-apk.rsa.pub" ||
		die "the feed's key in config_apk_keys is not the repository's"
fi
pmb install --password "$IMAGE_PASSWORD"
if real && [ -e "$ROOTFS/$SENTINEL" ]; then
	die "the rootfs chroot still holds the sentinel: the image was not made from a fresh root file system"
fi
pmb export "$EXPORT"
run mkdir -p "$OUT/image"
run cp -L "$EXPORT/amazon-biscuit.img" "$OUT/image/pmos.img"
run cp -L "$EXPORT/boot.img" "$OUT/image/boot.img"
pmb shutdown

log "clean the image (tools/ci/image-clean.sh)"
run sudo env "BUILD_UID=$BUILD_UID" "BUILD_GID=$BUILD_GID" \
	sh "$REPO/tools/ci/image-clean.sh" "$OUT/image/pmos.img"

log "check the image (tools/ci/image-check.sh)"
# The values the image must not hold are this host's own: read here, as the
# build account, into a file only this account can read, removed at the end.
PROOF=$LOGS/proof-values
if real; then
	trap 'rm -f "$PROOF"' EXIT
	(umask 077 && proof_values "$SENTINEL" "$BUILD_ROOT" > "$PROOF")
else
	run proof_values "$SENTINEL" "$BUILD_ROOT"
fi
run sudo env "TMPDIR=$CHECK_TMP" "PROOF_VALUES=$PROOF" sh "$REPO/tools/ci/image-check.sh" \
	"$OUT/image/pmos.img" "$OUT/image/boot.img"

log "TWRP zips (no --record)"
run python3 "$REPO/installer/zip/build_zips.py" --image "$OUT/image/pmos.img" \
	--boot "$OUT/image/boot.img" --repair-extra "$REPAIR_EXTRA" --out "$OUT/zips"
real && ls -l "$OUT/zips"
log "done: $OUT"
