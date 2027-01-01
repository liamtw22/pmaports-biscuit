#!/bin/sh
# Clean the disk image pmbootstrap made, before anything is built from it
# (BUILDING.md section 5). tools/ci/build.sh runs it as
#
#     sudo env BUILD_UID=<id -u> BUILD_GID=<id -g> sh tools/ci/image-clean.sh IMAGE
#
# and by hand it is the same, as root, with the build account's ids. It mounts
# the image's root partition (p2) at /mnt/install and its boot partition (p1)
# at /mnt/install/boot in a mount namespace of its own: those are the paths
# pmbootstrap's own install wrote into the two file systems ("last mounted
# on"), so the clean-up adds no path of the build host to them, and the mounts
# are never seen outside. /mnt/install itself is made on a tmpfs mounted on
# /mnt in that namespace, so the build host's own /mnt gets no new folder.
# Then, in the root file system:
#   - /etc, /etc/apk, /etc/apk/keys, /var, /var/log and /var/cache, the
#     folders it writes or deletes through, must be real folders, not links
#     (checked before anything is changed);
#   - /usr/share/biscuit/release must be the two lines release= and build=;
#   - /var/log/apk.log is emptied (it names the build host's paths);
#   - /etc/machine-id is removed (dbus makes a new one on the first start);
#   - /var/cache/apk is emptied;
#   - /etc/resolv.conf becomes one comment line (it held the build host's
#     search domains);
#   - /etc/apk/keys/pmos@local-*.rsa.pub, the build host's own package key, is
#     removed (the feed does not need it);
#   - no file named speaker.fir may be anywhere;
#   - /etc/fstab is given to root (0:0), its mode staying 644. pmbootstrap
#     writes it from the build host's side, so it belongs to the build account
#     (1001:1002 in the v1.0 and v1.0.1 images, ids no account in the image
#     has). That account's ids come in as BUILD_UID and BUILD_GID, numbers other
#     than 0; this step never asks `id`, because it runs as root, where `id`
#     says 0. Every file of the root file system whose owner or group is one
#     of those numbers is listed, and the list must be /etc/fstab alone:
#     anything else stops the clean-up with the list printed. (An empty list
#     is accepted only when /etc/fstab is already 0:0.)
#   - the repositories, the host name, the accounts and the installed device
#     and kernel package versions are printed.
# Then both file systems are unmounted and their free blocks zeroed (zerofree,
# p2 then p1), because the installer copies the image byte for byte and a
# removed file's old bytes would still be in it.
#
#     ROOT=DIR BUILD_UID=N BUILD_GID=N sh tools/ci/image-clean.sh
#
# runs the same steps on the tree DIR (with its /boot inside it) and nothing
# else: no mount, no namespace, no zerofree, no root needed. That is what
# tools/tests/test-image-clean.sh runs. The lines that only the image mode
# runs carry the mark "# root only".
set -eu

REPO=$(cd "$(dirname "$0")/../.." && pwd)
PROG=image-clean.sh
. "$REPO/tools/ci/lib.sh"

MNT=/mnt/install

# valid_build_id NAME VALUE ISSET: BUILD_UID and BUILD_GID must be set, a
# number, and not 0.
valid_build_id() {
	[ "$3" = set ] || die "$1 is not set: give the build account's number (build.sh passes its own; by hand, use SUDO_UID and SUDO_GID)"
	is_uint "$2" || die "$1 is not a number"
	[ "$2" -ne 0 ] || die "$1 is 0: that is root's, not the build account's"
}
check_build_ids() {
	valid_build_id BUILD_UID "${BUILD_UID-}" "${BUILD_UID+set}"
	valid_build_id BUILD_GID "${BUILD_GID-}" "${BUILD_GID+set}"
}

# fix_fstab_owner ROOT: the step described above.
fix_fstab_owner() {
	f_root=$1
	check_build_ids
	# Every file of the root file system (-xdev: not the boot partition) with
	# its owner's numbers, compared as numbers: BusyBox find has no -uid or
	# -gid, and -user and -group look the number up as a name first.
	f_list=$(find "$f_root" -xdev -exec stat -c '%u %g %n' {} + |
		awk -v u="$BUILD_UID" -v g="$BUILD_GID" '$1 == u || $2 == g { sub(/^[0-9]+ [0-9]+ /, ""); print }')
	f=$f_root/etc/fstab
	[ -f "$f" ] && [ ! -L "$f" ] || die "/etc/fstab is missing or not a plain file"
	if [ -z "$f_list" ] && [ "$(stat -c %u:%g "$f")" = 0:0 ]; then
		echo "/etc/fstab: already 0:0, mode $(stat -c %a "$f")"
		return 0
	fi
	if [ "$f_list" != "$f" ]; then
		f_n=$(printf '%s\n' "$f_list" | grep -c . || true)
		echo "files of the image owned by BUILD_UID or BUILD_GID: $f_n (expected: /etc/fstab alone)" >&2
		printf '%s\n' "$f_list" | head -n 50 | while IFS= read -r p; do
			if [ -n "$p" ]; then echo "  /${p#"$f_root"/}" >&2; fi
		done
		die "the files owned by the build account must be exactly /etc/fstab"
	fi
	chown -h 0:0 "$f"
	[ "$(stat -c %u:%g "$f")" = 0:0 ] || die "/etc/fstab is not 0:0 after chown"
	[ "$(stat -c %a "$f")" = 644 ] || die "/etc/fstab's mode is $(stat -c %a "$f"), not 644"
	echo "/etc/fstab: given to root (0:0), mode 644"
}

clean_tree() {
	r=$1

	# Every folder the clean-up writes or deletes through must be a real
	# folder of the image: a link there (an absolute one resolves on the
	# build host, not in the image) would send a removal or a write outside.
	for p in etc etc/apk etc/apk/keys var var/log var/cache; do
		[ -d "$r/$p" ] && [ ! -L "$r/$p" ] ||
			die "/$p is a link or not a folder: the clean-up writes only inside the image"
	done

	rel=$r/usr/share/biscuit/release
	[ -f "$rel" ] && [ ! -L "$rel" ] || die "the image has no /usr/share/biscuit/release"
	[ "$(wc -l < "$rel")" -eq 2 ] && sed -n 1p "$rel" | grep -q '^release=[^[:space:]]' &&
		sed -n 2p "$rel" | grep -q '^build=[^[:space:]]' ||
		die "/usr/share/biscuit/release is not the two lines release= and build="
	echo "release file: $(tr '\n' ' ' < "$rel")"

	if [ -L "$r/var/log/apk.log" ]; then
		die "/var/log/apk.log is a link"
	elif [ -e "$r/var/log/apk.log" ]; then
		: > "$r/var/log/apk.log"
	fi
	rm -f "$r/etc/machine-id"

	c=$r/var/cache/apk
	[ ! -L "$c" ] || die "/var/cache/apk is a link"
	if [ -d "$c" ]; then
		for f in "$c"/* "$c"/.[!.]* "$c"/..?*; do
			[ -e "$f" ] || [ -L "$f" ] || continue
			rm -rf "$f"
		done
	fi

	rm -f "$r/etc/resolv.conf"
	printf '# Written by udhcpc when the network comes up.\n' > "$r/etc/resolv.conf"

	n=0
	for k in "$r"/etc/apk/keys/pmos@local-*.rsa.pub; do
		[ -e "$k" ] || [ -L "$k" ] || continue
		rm -f "$k"
		n=$((n + 1))
	done
	echo "build host package keys removed: $n"

	fir=$(find "$r" "$r/boot" -xdev -name speaker.fir 2>/dev/null | sort -u)
	[ -z "$fir" ] || {
		printf '%s\n' "$fir" | while IFS= read -r p; do echo "  /${p#"$r"/}" >&2; done
		die "speaker.fir must not ship (the owner imports it)"
	}

	fix_fstab_owner "$r"

	echo "repositories: $(tr '\n' ' ' < "$r/etc/apk/repositories" 2>/dev/null)"
	echo "host name: $(cat "$r/etc/hostname" 2>/dev/null)"
	echo "accounts: $(cut -d: -f1 "$r/etc/passwd" 2>/dev/null | tr '\n' ' ')"
	awk '/^P:/ { p = substr($0, 3) } /^V:/ && (p ~ /^device-amazon-biscuit/ || p == "linux-amazon-biscuit") {
		print "installed: " p " " substr($0, 3) }' "$r/lib/apk/db/installed" 2>/dev/null || true
}

check_build_ids
if [ -n "${ROOT:-}" ]; then
	[ -d "$ROOT" ] || die "ROOT names no folder"
	clean_tree "${ROOT%/}"
	echo "cleaned the tree (ROOT mode: nothing mounted, nothing zeroed)"
	exit 0
fi

IMG=${1:-}
[ -n "$IMG" ] && [ -f "$IMG" ] || die "usage: sudo env BUILD_UID=N BUILD_GID=N sh $0 IMAGE"
[ "$(id -u)" = 0 ] || die "run as root: the namespace, the loop device and the mounts need it"
if [ "${IMAGE_CLEAN_NS:-}" != 1 ]; then
	export IMAGE_CLEAN_NS=1
	exec unshare -m sh "$0" "$@" # root only
fi
mount --make-rprivate / # root only
LOOP=$(losetup --find --show --partscan "$IMG") # root only
cleanup() {
	umount "$MNT/boot" 2>/dev/null || true # root only
	umount "$MNT" 2>/dev/null || true      # root only
	losetup -d "$LOOP" 2>/dev/null || true # root only
}
trap cleanup EXIT
# /mnt/install is made on a small tmpfs mounted on /mnt in this namespace
# only, so nothing is made or left in the build host's own /mnt. It comes
# after the loop device, which keeps an image under /mnt readable; the tmpfs
# goes with the namespace.
[ -d /mnt ] || die "/mnt is missing: the clean-up mounts its own tmpfs there"
mount -t tmpfs -o mode=0755,size=1m tmpfs /mnt # root only
mkdir "$MNT"
i=0
while [ ! -b "${LOOP}p2" ] && [ $i -lt 10 ]; do
	sleep 1
	i=$((i + 1))
done
[ -b "${LOOP}p1" ] && [ -b "${LOOP}p2" ] || die "no partitions on $LOOP"
mount "${LOOP}p2" "$MNT"      # root only
mount "${LOOP}p1" "$MNT/boot" # root only
clean_tree "$MNT"
umount "$MNT/boot" # root only
umount "$MNT"      # root only
zerofree "${LOOP}p2" # root only
zerofree "${LOOP}p1" # root only
echo "cleaned and zeroed $IMG"
