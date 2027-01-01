#!/bin/sh
# Host test of the image clean-up, tools/ci/image-clean.sh, and the image
# check, tools/ci/image-check.sh, in their ROOT=dir mode (a made-up tree and
# made-up image files, nothing mounted), and of the raw count of
# tools/ci/lib.sh that the image check uses.
#
#     dash tools/tests/test-image-clean.sh dash
#     busybox sh tools/tests/test-image-clean.sh "busybox sh"
#
# The argument is the shell the scripts are run by. Needs a Linux host (or
# WSL) with python3 (the made-up images, and image-check.sh itself); installs
# nothing; refuses to run as root; never runs sudo. Temporary files go under
# TMPDIR.
#
# The clean-up gives /etc/fstab to root, which an ordinary account cannot do.
# So the cases that clean a tree run in a user namespace of their own
# (`unshare -r`), where the test's account is root and may give its own files
# to that root. The made-up fstab is put in one of the account's other groups
# beforehand (chgrp); inside the namespace that group has no number and shows as
# the overflow group (/proc/sys/kernel/overflowgid), which is then the
# BUILD_GID the clean-up is given. Without user namespaces, or without a second
# group, those cases are reported NOT RUN.
#
# What is checked
#   clean      on a made-up root file system: the release file accepted; apk.log
#              emptied; machine-id removed; the apk cache emptied, hidden files
#              too, the folder kept; resolv.conf one comment line, also where
#              it was a link (the link's target untouched); the build host's
#              pmos@local-* key removed and the other keys kept
#   fstab      only /etc/fstab owned by the build account's ids: given to root,
#              mode 644, every other file's owner unchanged; the same with an
#              `id` first in PATH that says 0, and as the namespace's root
#              (where `id` says 0 too); two files owned by those ids, or every
#              file (BUILD_UID the caller's own): refused with the list, nothing
#              changed; no file owned by them and fstab already 0:0: accepted;
#              none and fstab not 0:0: refused; fstab a link: refused;
#              BUILD_UID or BUILD_GID unset, empty, not a number, 0 or 00:
#              refused before anything changes; the step and its checks never
#              call `id`
#   refusals   speaker.fir in either place it was ever installed; a release file
#              of three lines, with another first line, or none; apk.log or the
#              apk cache a link (their targets untouched); /etc, /etc/apk,
#              /etc/apk/keys, /var, /var/log or /var/cache a link (its target
#              and the tree untouched); no /var/cache
#   modes      the ROOT mode runs no mount, losetup, unshare or zerofree (with
#              dash: the stand-ins first in PATH are not called; BusyBox's own
#              applets would bypass them); the image mode refuses a non-root
#              caller before it does anything; every line that mounts, makes a
#              namespace or a loop device or zeroes carries "# root only";
#              both image scripts mount a tmpfs on /mnt after the loop device
#              and make /mnt/install on it, and no other folder under /mnt
#   image      image-check.sh on a cleaned tree with a made-up GPT image and
#   check      boot image: a good one passes, every proof value counted 0, the
#              generic one skipped, nothing of the values printed; each of these
#              fails, still printing no value: a value in the raw image, a value
#              only inside the gzip kernels (not in the raw bytes), one inside a
#              gzip start-up file; a banner naming another host, or none; p1 of
#              another size; p2 last mounted elsewhere (the path not printed);
#              another bootopt; a boot image naming another p1; p1's boot.img,
#              initramfs or initramfs-extra not matching; a key too many, a
#              pmos@local key, a private key block, another feed key; the feed
#              key missing from /etc/apk/keys, a link there, or another key
#              there;
#              machine-id, an ssh host key, authorized_keys, speaker.fir,
#              apk.log, the apk cache, resolv.conf, root's and the default
#              account's password state; files of an unnamed group and fstab
#              not 0:0; an empty or missing proof file. Values inside longer
#              words are not counted; a printed line holding a value is
#              withheld. The image mode refuses a caller that is not root, and
#              before that a TMPDIR under /mnt; the loop device and mounts are
#              read-only and marked "# root only"; the values file, the boot
#              image and the feed key are copied into its work folder first,
#              and the raw counts read the image through the loop device
#   raw count  a 1 MiB file: a planted value counted, a clean file 0, a whole-word
#              count that ignores the value inside a longer word; it fails
#              closed (exit 2, no count) on a missing or unreadable file, a
#              folder, a read error and a grep error; in the image check a
#              count that fails that way fails its value (with dash only: the
#              grep and tr stand-ins need a shell that looks them up in PATH)
# Prints PASS or FAIL per check; exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
CI=$REPO/tools/ci
for f in "$CI/image-clean.sh" "$CI/image-check.sh" "$CI/lib.sh"; do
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
rc_is() { [ "$RC" = "$1" ]; }
refused() { [ "$RC" != 0 ] && grep -q -F -e "$2" "$1"; }
size0() { [ -f "$1" ] && [ ! -s "$1" ]; }
gone() { [ ! -e "$1" ] && [ ! -L "$1" ]; }

# Does the shell under test run its own applets instead of commands in PATH?
APPLETS=0
case $($SH -c 'command -v mount' 2>/dev/null) in
/*) ;;
*) APPLETS=1 ;;
esac

# The user namespace, a second group of this account, the overflow group.
UNSHARE=$(command -v unshare 2>/dev/null)
NS=0
if [ -n "$UNSHARE" ] && [ "$($UNSHARE -r sh -c 'id -u' 2>/dev/null)" = 0 ]; then
	NS=1
fi
MYGID=$(id -g)
SUPGID=
for g in $(id -G); do
	[ "$g" != "$MYGID" ] && { SUPGID=$g; break; }
done
OVG=$(cat /proc/sys/kernel/overflowgid 2>/dev/null)
[ -n "$SUPGID" ] && [ -n "$OVG" ] || NS=0
[ "$NS" = 1 ] || echo "NOT RUN: the cases that clean a tree (no user namespace or no second group on this host)"

STUB=$T/stub
mkdir -p "$STUB"
for c in sudo mount umount losetup unshare zerofree; do
	printf '#!/bin/sh\necho "%s $*" >> "%s/ran"\nexit 1\n' "$c" "$T" > "$STUB/$c"
	chmod +x "$STUB/$c"
done
PATH=$STUB:$PATH
export PATH
check "the sudo first in PATH is the test's stand-in" [ "$(command -v sudo)" = "$STUB/sudo" ]
check "image-clean.sh reads in $SH" $SH -n "$CI/image-clean.sh"
check "image-clean.sh has no CR" sh -c "[ \"\$(tr -d -c '\r' < '$CI/image-clean.sh' | wc -c)\" -eq 0 ]"

# mktree DIR: a small root file system as pmbootstrap leaves it, with
# /etc/fstab in the account's second group (the build account's, here).
mktree() {
	d=$1
	mkdir -p "$d/usr/share/biscuit" "$d/var/log" "$d/var/cache/apk/sub" "$d/etc/apk/keys" "$d/boot" \
		"$d/lib/apk/db" "$d/home/user"
	printf 'release=v1.1\nbuild=6-r353\n' > "$d/usr/share/biscuit/release"
	printf 'a log line naming a build path\n' > "$d/var/log/apk.log"
	echo 0123456789abcdef > "$d/etc/machine-id"
	: > "$d/var/cache/apk/APKINDEX.1.tar.gz"
	: > "$d/var/cache/apk/.hidden"
	: > "$d/var/cache/apk/sub/x"
	printf 'nameserver 192.0.2.1\nsearch example.test\n' > "$d/etc/resolv.conf"
	for k in key-one.rsa.pub key-two.rsa.pub pmos@local-0a1b2c3d.rsa.pub; do
		printf '%s\n' '-----BEGIN PUBLIC KEY-----' AAAA '-----END PUBLIC KEY-----' > "$d/etc/apk/keys/$k"
	done
	printf 'root:x:0:0:root:/root:/bin/sh\nuser:x:10000:10000::/home/user:/bin/sh\n' > "$d/etc/passwd"
	printf 'root:x:0:\nuser:x:10000:\n' > "$d/etc/group"
	echo echo-test > "$d/etc/hostname"
	echo https://repo.example.test/edge/main > "$d/etc/apk/repositories"
	printf 'P:device-amazon-biscuit\nV:6-r353\n\nP:linux-amazon-biscuit\nV:7.3.7-r250\n\nP:other\nV:1\n' \
		> "$d/lib/apk/db/installed"
	printf '# <file system> <mount point> <type> <options> <dump> <pass>\n' > "$d/etc/fstab"
	chmod 644 "$d/etc/fstab"
	[ -z "$SUPGID" ] || chgrp "$SUPGID" "$d/etc/fstab"
}
# clean DIR OUT [VAR=VALUE...]: run image-clean.sh on DIR in ROOT mode, in a
# user namespace, with the build account's ids as they show there.
clean() {
	_d=$1 _o=$2
	shift 2
	$UNSHARE -r env ROOT="$_d" BUILD_UID=4242 BUILD_GID="$OVG" "$@" $SH "$CI/image-clean.sh" > "$_o" 2>&1
	RC=$?
}
# outside DIR OUT [VAR=VALUE...]: the same, without the namespace.
outside() {
	_d=$1 _o=$2
	shift 2
	env ROOT="$_d" "$@" $SH "$CI/image-clean.sh" > "$_o" 2>&1
	RC=$?
}
# ns_owner FILE: FILE's owner as the namespace sees it.
ns_owner() { $UNSHARE -r stat -c %u:%g "$1"; }
# owners DIR: every path but etc/fstab with its owner, as this account sees it.
owners() { (cd "$1" && find . ! -path ./etc/fstab -exec stat -c '%n %u %g' {} + | LC_ALL=C sort); }

if [ "$NS" = 1 ]; then
# --- clean --------------------------------------------------------------------
R=$T/r1
mktree "$R"
echo outside > "$T/outside"
rm -f "$R/etc/resolv.conf"
ln -s "$T/outside" "$R/etc/resolv.conf"
rm -f "$T/ran"
clean "$R" "$T/c1.out"
check "clean: exits 0" rc_is 0
check "clean: apk.log is empty" size0 "$R/var/log/apk.log"
check "clean: machine-id is gone" gone "$R/etc/machine-id"
check "clean: the apk cache is empty" sh -c "[ -d '$R/var/cache/apk' ] && [ -z \"\$(ls -A '$R/var/cache/apk')\" ]"
check "clean: resolv.conf is one comment line" sh -c "[ ! -L '$R/etc/resolv.conf' ] && [ \"\$(cat '$R/etc/resolv.conf')\" = '# Written by udhcpc when the network comes up.' ]"
check "clean: the old resolv.conf link's target is untouched" sh -c "[ \"\$(cat '$T/outside')\" = outside ]"
check "clean: the pmos@local key is gone" gone "$R/etc/apk/keys/pmos@local-0a1b2c3d.rsa.pub"
check "clean: the other two keys are kept" sh -c "[ \"\$(ls '$R/etc/apk/keys' | wc -l)\" -eq 2 ]"
check "clean: says one key was removed" has "$T/c1.out" "build host package keys removed: 1"
check "clean: prints the release file" has "$T/c1.out" "release file: release=v1.1 build=6-r353"
check "clean: prints the installed device and kernel versions" sh -c "grep -q -F 'installed: device-amazon-biscuit 6-r353' '$T/c1.out' && grep -q -F 'installed: linux-amazon-biscuit 7.3.7-r250' '$T/c1.out' && ! grep -q 'installed: other' '$T/c1.out'"
check "clean: prints the accounts by name" has "$T/c1.out" "accounts: root user"
if [ "$APPLETS" = 0 ]; then
	check "ROOT mode: no mount, losetup, unshare or zerofree was run" [ ! -e "$T/ran" ]
else
	echo "NOT RUN: ROOT mode stand-ins ($SH runs its own applets in place of commands in PATH)"
fi

# --- fstab --------------------------------------------------------------------
check "fstab: given to root (0:0) as the namespace sees it" [ "$(ns_owner "$R/etc/fstab")" = 0:0 ]
check "fstab: out of the build account's group" [ "$(stat -c %g "$R/etc/fstab")" = "$MYGID" ]
check "fstab: mode 644" [ "$(stat -c %a "$R/etc/fstab")" = 644 ]
check "fstab: says so" has "$T/c1.out" "/etc/fstab: given to root (0:0), mode 644"

R=$T/r2
mktree "$R"
owners "$R" > "$T/before"
mkdir -p "$T/idstub"
printf '#!/bin/sh\necho 0\n' > "$T/idstub/id"
chmod +x "$T/idstub/id"
clean "$R" "$T/c2.out" PATH="$T/idstub:$PATH"
check "fstab, with an id first in PATH that says 0: exits 0" rc_is 0
check "fstab, with that id: given to root" [ "$(ns_owner "$R/etc/fstab")" = 0:0 ]
owners "$R" > "$T/after"
# The clean-up removes and rewrites some files; the owners of every path that
# is in both lists must be the same.
check "fstab: no other file's owner changed" sh -c "LC_ALL=C join '$T/before' '$T/after' | awk '\$2 != \$4 || \$3 != \$5 { bad = 1 } END { exit bad }'"

R=$T/two
mktree "$R"
chgrp "$SUPGID" "$R/etc/hostname"
clean "$R" "$T/two.out"
check "fstab: two files owned by the build account's ids are refused" refused "$T/two.out" "must be exactly /etc/fstab"
check "fstab: the refusal counts them" has "$T/two.out" "owned by BUILD_UID or BUILD_GID: 2 (expected"
check "fstab: the refusal lists /etc/fstab" has "$T/two.out" "  /etc/fstab"
check "fstab: the refusal lists /etc/hostname" has "$T/two.out" "  /etc/hostname"
check "fstab: refused, so not given to root" [ "$(stat -c %g "$R/etc/fstab")" = "$SUPGID" ]

R=$T/already
mktree "$R"
chgrp "$MYGID" "$R/etc/fstab"
clean "$R" "$T/al.out" BUILD_GID=4243
check "fstab: nothing owned by the ids and fstab already 0:0: exits 0" rc_is 0
check "fstab: says it was already 0:0" has "$T/al.out" "/etc/fstab: already 0:0"

R=$T/flink
mktree "$R"
echo keep > "$T/outside-fstab"
rm "$R/etc/fstab"
ln -s "$T/outside-fstab" "$R/etc/fstab"
clean "$R" "$T/fl.out"
check "fstab: a link is refused" refused "$T/fl.out" "/etc/fstab is missing or not a plain file"
check "fstab: the link's target is untouched" sh -c "[ \"\$(cat '$T/outside-fstab')\" = keep ]"

# --- refusals -----------------------------------------------------------------
for p in usr/share/biscuit/eq etc/biscuit/eq; do
	R=$T/fir-${p%%/*}
	mktree "$R"
	mkdir -p "$R/$p"
	: > "$R/$p/speaker.fir"
	clean "$R" "$T/r.out"
	check "refused: speaker.fir in /$p" refused "$T/r.out" "speaker.fir must not ship"
	check "the refusal names /$p/speaker.fir" has "$T/r.out" "/$p/speaker.fir"
done
R=$T/rel3
mktree "$R"
printf 'release=v1.1\nbuild=6-r353\nextra=1\n' > "$R/usr/share/biscuit/release"
clean "$R" "$T/r.out"
check "refused: a release file of three lines" refused "$T/r.out" "is not the two lines"
R=$T/relx
mktree "$R"
printf 'name=v1.1\nbuild=6-r353\n' > "$R/usr/share/biscuit/release"
clean "$R" "$T/r.out"
check "refused: a release file with another first line" refused "$T/r.out" "is not the two lines"
R=$T/rel0
mktree "$R"
rm "$R/usr/share/biscuit/release"
clean "$R" "$T/r.out"
check "refused: no release file" refused "$T/r.out" "has no /usr/share/biscuit/release"
R=$T/loglink
mktree "$R"
echo keep > "$T/outside-log"
rm "$R/var/log/apk.log"
ln -s "$T/outside-log" "$R/var/log/apk.log"
clean "$R" "$T/r.out"
check "refused: apk.log is a link" refused "$T/r.out" "apk.log is a link"
check "the link's target is untouched" sh -c "[ \"\$(cat '$T/outside-log')\" = keep ]"
R=$T/cachelink
mktree "$R"
mkdir -p "$T/outside-cache"
: > "$T/outside-cache/keep"
rm -rf "$R/var/cache/apk"
ln -s "$T/outside-cache" "$R/var/cache/apk"
clean "$R" "$T/r.out"
check "refused: the apk cache is a link" refused "$T/r.out" "/var/cache/apk is a link"
check "the cache link's target is untouched" [ -e "$T/outside-cache/keep" ]
# A folder the clean-up writes or deletes through, a link to a copy outside
# the tree: refused before anything changes, the copy untouched.
# snap DIR: every path of DIR, and every file's checksum.
snap() { (cd "$1" && find . | LC_ALL=C sort && find . -type f -exec cksum {} + | LC_ALL=C sort); }
for p in etc etc/apk etc/apk/keys var var/log var/cache; do
	n=$(echo "$p" | tr / -)
	R=$T/plink-$n
	mktree "$R"
	mv "$R/$p" "$T/plink-out-$n"
	ln -s "$T/plink-out-$n" "$R/$p"
	snap "$T/plink-out-$n" > "$T/plink-before"
	snap "$R" > "$T/plink-tree-before"
	clean "$R" "$T/r.out"
	check "refused: /$p a link" refused "$T/r.out" "/$p is a link or not a folder"
	snap "$T/plink-out-$n" > "$T/plink-after"
	check "the /$p link's target is untouched" cmp -s "$T/plink-before" "$T/plink-after"
	snap "$R" > "$T/plink-tree-after"
	check "refused (/$p a link): nothing in the tree changed" cmp -s "$T/plink-tree-before" "$T/plink-tree-after"
done
R=$T/nocache
mktree "$R"
rm -rf "$R/var/cache"
clean "$R" "$T/r.out"
check "refused: no /var/cache folder" refused "$T/r.out" "/var/cache is a link or not a folder"
clean "$T/none" "$T/r.out"
check "refused: ROOT names no folder" refused "$T/r.out" "ROOT names no folder"
fi

# --- fstab, outside a namespace -------------------------------------------------
R=$T/all
mktree "$R"
outside "$R" "$T/all.out" BUILD_UID="$(id -u)" BUILD_GID=4243
check "fstab: BUILD_UID the caller's own (every file matches): refused" refused "$T/all.out" "must be exactly /etc/fstab"
check "fstab: that refusal counts more than two files" sh -c "n=\$(sed -n 's/.*owned by BUILD_UID or BUILD_GID: \([0-9]*\) .*/\1/p' '$T/all.out'); [ \"\${n:-0}\" -gt 2 ]"
R=$T/none0
mktree "$R"
chgrp "$MYGID" "$R/etc/fstab"
outside "$R" "$T/n0.out" BUILD_UID=4242 BUILD_GID=4243
check "fstab: nothing owned by the ids and fstab not 0:0: refused" refused "$T/n0.out" "must be exactly /etc/fstab"
check "fstab: that refusal counts 0" has "$T/n0.out" "owned by BUILD_UID or BUILD_GID: 0 (expected"

R=$T/ids
mktree "$R"
for v in BUILD_UID BUILD_GID; do
	if [ $v = BUILD_UID ]; then other=BUILD_GID=4243; else other=BUILD_UID=4242; fi
	env -u $v ROOT="$R" "$other" $SH "$CI/image-clean.sh" > "$T/r.out" 2>&1
	RC=$?
	check "refused: $v unset" refused "$T/r.out" "$v is not set"
	for bad in "" 12a -1 " 5"; do
		outside "$R" "$T/r.out" "$other" "$v=$bad"
		check "refused: $v='$bad'" refused "$T/r.out" "$v is not a number"
	done
	for bad in 0 00; do
		outside "$R" "$T/r.out" "$other" "$v=$bad"
		check "refused: $v=$bad" refused "$T/r.out" "$v is 0"
	done
done
check "refused ids: nothing in the tree changed" sh -c "[ -s '$R/var/log/apk.log' ] && [ -e '$R/etc/machine-id' ] && [ -e '$R/etc/apk/keys/pmos@local-0a1b2c3d.rsa.pub' ]"

for fn in valid_build_id check_build_ids fix_fstab_owner; do
	check "static: $fn exists" sh -c "[ \"\$(sed -n '/^$fn() {\$/,/^}\$/p' '$CI/image-clean.sh' | wc -l)\" -gt 2 ]"
	check "static: $fn never calls id" sh -c "! sed -n '/^$fn() {\$/,/^}\$/p' '$CI/image-clean.sh' | grep -q -w id"
done
check "static: the step lists the root file system (-xdev) by number" sh -c "sed -n '/^fix_fstab_owner() {\$/,/^}\$/p' '$CI/image-clean.sh' | grep -q -F 'find \"\$f_root\" -xdev -exec stat -c '\\''%u %g %n'\\'' {} +'"
check "static: compared with BUILD_UID and BUILD_GID only" sh -c "sed -n '/^fix_fstab_owner() {\$/,/^}\$/p' '$CI/image-clean.sh' | grep -q -F 'awk -v u=\"\$BUILD_UID\" -v g=\"\$BUILD_GID\" '\\''\$1 == u || \$2 == g {'"
check "static: one chown in the script, -h 0:0 of /etc/fstab" sh -c "[ \"\$(grep -c -E '^[[:space:]]*chown[[:space:]]' '$CI/image-clean.sh')\" = 1 ] && grep -q -x -F '	chown -h 0:0 \"\$f\"' '$CI/image-clean.sh'"

# --- the image mode -----------------------------------------------------------
: > "$T/img"
rm -f "$T/ran"
env -u ROOT BUILD_UID=4242 BUILD_GID=4243 $SH "$CI/image-clean.sh" "$T/img" > "$T/r.out" 2>&1
RC=$?
check "image mode: refused for a caller that is not root" refused "$T/r.out" "run as root"
check "image mode: nothing was run before the refusal" [ ! -e "$T/ran" ]
env -u ROOT BUILD_UID=4242 BUILD_GID=4243 $SH "$CI/image-clean.sh" > "$T/r.out" 2>&1
RC=$?
check "image mode: no image is refused" refused "$T/r.out" "usage"
env -u ROOT -u BUILD_UID BUILD_GID=4243 $SH "$CI/image-clean.sh" "$T/img" > "$T/r.out" 2>&1
RC=$?
check "image mode: refused without BUILD_UID, before the root check" refused "$T/r.out" "BUILD_UID is not set"
unmarked=$(grep -n -E '(^|[[:space:];(])(unshare|mount|umount|losetup|zerofree)[[:space:]]' "$CI/image-clean.sh" |
	grep -v -E '^[0-9]+:[[:space:]]*#' | grep -v -F '# root only' | grep -v -F 'die ' | grep -v -E '^[0-9]+:[[:space:]]*\[' || true)
check "every line that mounts, unshares, makes a loop device or zeroes is marked # root only" [ -z "$unmarked" ]
[ -z "$unmarked" ] || printf '%s\n' "$unmarked"

# Both image scripts make /mnt/install on a tmpfs of their own namespace,
# mounted on /mnt after the loop device: nothing new in the host's /mnt.
# lineno FILE ERE: the number of the first line matching ERE.
lineno() { grep -n -E -e "$2" "$1" | head -n 1 | cut -d: -f1; }
for f in image-clean.sh image-check.sh; do
	l_loop=$(lineno "$CI/$f" '^[[:space:]]*LOOP=\$\(losetup ')
	l_tmpfs=$(lineno "$CI/$f" '^[[:space:]]*mount -t tmpfs -o mode=0755,size=1m tmpfs /mnt # root only$')
	l_mkdir=$(lineno "$CI/$f" '^[[:space:]]*mkdir "\$MNT"$')
	l_p2=$(lineno "$CI/$f" '^[[:space:]]*mount (-o ro )?"\$\{LOOP\}p2" "\$MNT"')
	check "$f: a tmpfs on /mnt, marked # root only, after the loop device" sh -c "[ -n '$l_loop' ] && [ -n '$l_tmpfs' ] && [ '$l_loop' -lt '$l_tmpfs' ]"
	check "$f: /mnt/install made on that tmpfs, before p2 is mounted" sh -c "[ -n '$l_tmpfs' ] && [ -n '$l_mkdir' ] && [ -n '$l_p2' ] && [ '$l_tmpfs' -lt '$l_mkdir' ] && [ '$l_mkdir' -lt '$l_p2' ]"
	check "$f: no other mkdir of /mnt or /mnt/install" [ "$(grep -c -E 'mkdir[^|;]*(/mnt|[$]MNT)' "$CI/$f")" = 1 ]
done

# --- the image check --------------------------------------------------------------
check "image-check.sh reads in $SH" $SH -n "$CI/image-check.sh"
check "image-check.sh has no CR" sh -c "[ \"\$(tr -d -c '\r' < '$CI/image-check.sh' | wc -c)\" -eq 0 ]"

# mkimg.py OUT KEY=VALUE...: a made-up disk image (GPT, two partitions with
# ext superblocks) and boot image, as pmbootstrap and the clean-up leave them.
cat > "$T/mkimg.py" << 'EOF'
import gzip, struct, sys, uuid

out = sys.argv[1]
o = dict(a.split("=", 1) for a in sys.argv[2:])
p1n = int(o.get("p1", "2048"))
u1, u2 = uuid.UUID(int=0x1111), uuid.UUID(int=0x2222)
img = bytearray(5 << 20)
img[512:520] = b"EFI PART"
struct.pack_into("<QII", img, 512 + 72, 2, 128, 128)
p2f = 2048 + p1n
for i, (first, last) in enumerate(((2048, 2048 + p1n - 1), (p2f, (5 << 11) - 40))):
    e = 1024 + i * 128
    img[e:e + 16] = uuid.UUID(int=0xA0 + i).bytes
    struct.pack_into("<QQ", img, e + 32, first, last)
for first, u, label, lm in ((2048, u1, b"pmOS_boot", o.get("lm1", "/mnt/install/boot")),
                            (p2f, u2, b"pmOS_root", o.get("lm2", "/mnt/install"))):
    sb = first * 512 + 1024
    struct.pack_into("<H", img, sb + 0x38, 0xEF53)
    img[sb + 0x68:sb + 0x78] = u.bytes
    img[sb + 0x78:sb + 0x78 + len(label)] = label
    img[sb + 0x88:sb + 0x88 + len(lm)] = lm.encode()
if "plant" in o:
    at = (p2f + 100) * 512
    img[at:at + len(o["plant"])] = o["plant"].encode()
open(out + "/pmos.img", "wb").write(img)

banner = o.get("banner", "pmos@postmarketos")
text = b"\0" * 4096 + b"Linux version 7.3.7 (" + banner.encode() + b") (gcc 15) #1 SMP\n" + o.get("ktext", "").encode() + b"\0" * 4096
if o.get("banner") == "none":
    text = b"\0" * 8192
kgz = gzip.compress(text, mtime=0)
open(out + "/vmlinuz", "wb").write(kgz)
mtk = bytearray(512)
mtk[0:4] = struct.pack("<I", 0x58881688)
struct.pack_into("<I", mtk, 4, len(kgz))
mtk[8:14] = b"KERNEL"
kernel = bytes(mtk) + kgz + b"\xd0\x0d\xfe\xed" + bytes(60)
ramdisk = open(out + "/initramfs", "rb").read()
cmd = "bootopt=%s pmos_boot_uuid=%s pmos_root_uuid=%s" % (
    o.get("bootopt", "64S3,32N2,64N2"), o.get("cu1", str(u1)), u2)
hdr = bytearray(2048)
hdr[0:8] = b"ANDROID!"
struct.pack_into("<IIII", hdr, 8, len(kernel), 0x40080000, len(ramdisk), 0x45000000)
struct.pack_into("<I", hdr, 36, 2048)
hdr[64:64 + len(cmd)] = cmd.encode()


def pad(b):
    return b + bytes(-len(b) % 2048)


open(out + "/boot.img", "wb").write(bytes(hdr) + pad(kernel) + pad(ramdisk))
EOF

# The proof values: one of each kind, and a generic one that is skipped.
printf 'home\t/home/tb-q7z\nuser\ttb-q7z\nhost\tbh-q7z\nfqdn\tbh-q7z.ex-q7z.test\ndomain\tex-q7z.test\naddr\t192.0.2.77\nsentinel\tsent-q7z\ndomain\tlocal\nroot\t/srv/bq-q7z\n' > "$T/proof"
FEEDKEY=$REPO/device/testing/device-amazon-biscuit/biscuit-apk.rsa.pub
# imgcase DIR [KEY=VALUE...]: a cleaned tree in DIR/r, and DIR/pmos.img and
# DIR/boot.img that belong to it.
imgcase() {
	_c=$1
	shift
	mktree "$_c/r"
	clean "$_c/r" "$_c/clean.out"
	[ "$RC" = 0 ] || { echo "imgcase: the clean-up failed" >&2; cat "$_c/clean.out" >&2; }
	printf 'root:*::0:::::\nuser:$6$salt$hash:20000:0:99999:7:::\n' > "$_c/r/etc/shadow"
	cp "$FEEDKEY" "$_c/r/usr/share/biscuit/biscuit-apk.rsa.pub"
	# The feed's key in /etc/apk/keys, as build.sh has pmbootstrap put it there.
	cp "$FEEDKEY" "$_c/r/etc/apk/keys/biscuit-apk.rsa.pub"
	printf 'cpio data\n' | gzip -n > "$_c/initramfs"
	python3 -I "$T/mkimg.py" "$_c" "$@"
	cp "$_c/initramfs" "$_c/r/boot/initramfs"
	printf 'cpio extra\n' | gzip -n > "$_c/r/boot/initramfs-extra"
	cp "$_c/vmlinuz" "$_c/r/boot/vmlinuz"
	cp "$_c/boot.img" "$_c/r/boot/boot.img"
	chmod 644 "$_c/r/etc/apk/keys/"*
}
# icheck DIR OUT [VAR=VALUE...]: image-check.sh on DIR's image in ROOT mode, in
# the user namespace (where this account's files are 0:0).
icheck() {
	_c=$1 _o=$2
	shift 2
	$UNSHARE -r env ROOT="$_c/r" PROOF_VALUES="$T/proof" EXPECT_KEYS=3 EXPECT_P1_SECTORS=2048 "$@" \
		$SH "$CI/image-check.sh" "$_c/pmos.img" "$_c/boot.img" > "$_o" 2>&1
	RC=$?
}
# novalue OUT: no proof value (but the generic one) is anywhere in OUT.
novalue() {
	for v in /home/tb-q7z tb-q7z bh-q7z ex-q7z 192.0.2.77 sent-q7z bq-q7z; do
		grep -q -F -e "$v" "$1" && return 1
	done
	return 0
}
# failed OUT TEXT: the check exited 1, said TEXT on a FAIL line and printed
# no proof value.
failed() { [ "$RC" = 1 ] && grep -q -F -e "FAIL: $2" "$1" && novalue "$1"; }

if [ "$NS" = 1 ]; then
C=$T/ic-good
imgcase "$C"
icheck "$C" "$T/ic.out"
cp "$T/ic.out" "$T/ic-good.out"
check "image check: a good image exits 0" rc_is 0
check "image check: says all passed" has "$T/ic.out" "image check: all passed"
check "image check: no FAIL line" sh -c "! grep -q '^FAIL' '$T/ic.out'"
check "image check: geometry" has "$T/ic.out" "ok: geometry: image 5 MiB; p1 2048 sectors from 2048"
check "image check: both labels and mount paths" sh -c "grep -q -F 'ok: p1: pmOS_boot, last mounted on /mnt/install/boot' '$T/ic.out' && grep -q -F 'ok: p2: pmOS_root, last mounted on /mnt/install' '$T/ic.out'"
check "image check: the banner of the kernel's APKBUILD in both kernels" sh -c "[ \"\$(grep -c 'ok: kernel .*all pmos@postmarketos' '$T/ic.out')\" -eq 2 ]"
check "image check: eight values counted, all 0" sh -c "[ \"\$(grep -c '^ok: proof: value .*: image 0, kernels 0, start-up files 0' '$T/ic.out')\" -eq 8 ]"
check "image check: the generic value is skipped" has "$T/ic.out" "proof: value 8 (domain): skipped, a generic name"
check "image check: prints no proof value" novalue "$T/ic.out"
check "image check: /etc/fstab 0:0 after the clean-up" has "$T/ic.out" "ok: /etc/fstab: 0:0, mode 644"
check "image check: prints the installed versions" has "$T/ic.out" "installed: linux-amazon-biscuit 7.3.7-r250"

C=$T/ic-raw
imgcase "$C" plant=sent-q7z
icheck "$C" "$T/ic.out"
check "image check: a value in the raw image fails" failed "$T/ic.out" "proof: value 7 (sentinel): image 1, kernels 0"
C=$T/ic-root
imgcase "$C" plant=/srv/bq-q7z/work/packages
icheck "$C" "$T/ic.out"
check "image check: a build path under BUILD_ROOT in the raw image fails" failed "$T/ic.out" "proof: value 9 (root): image 1, kernels 0"
C=$T/ic-kern
imgcase "$C" "ktext=built in /home/tb-q7z/src by tb-q7z"
check "image check (fixture): the kernel's value is not in the raw image" sh -c "! grep -q -a -F 'tb-q7z' '$C/pmos.img' '$C/boot.img'"
icheck "$C" "$T/ic.out"
check "image check: a value only inside the gzip kernels fails" failed "$T/ic.out" "proof: value 1 (home): image 0, kernels 2"
check "image check: the account name counted as a word there" failed "$T/ic.out" "proof: value 2 (user): image 0, kernels 2"
C=$T/ic-start
imgcase "$C"
printf 'host bh-q7z\n' | gzip -n > "$C/r/boot/initramfs-extra"
icheck "$C" "$T/ic.out"
check "image check: a value inside a gzip start-up file fails" failed "$T/ic.out" "proof: value 3 (host): image 0, kernels 0, start-up files 1"
C=$T/ic-word
imgcase "$C" "ktext=xtb-q7zx 192.0.2.770"
icheck "$C" "$T/ic.out"
check "image check: the name and address inside longer words are not counted" rc_is 0
C=$T/ic-banner
imgcase "$C" banner=bh-q7z@ex-q7z.test
icheck "$C" "$T/ic.out"
check "image check: a banner naming another host fails, the host not printed" failed "$T/ic.out" "kernel boot.img: 1 of 1 banners name another user or host"
C=$T/ic-nobanner
imgcase "$C" banner=none
icheck "$C" "$T/ic.out"
check "image check: a kernel without a banner fails" failed "$T/ic.out" "kernel boot.img: no Linux version banner"
C=$T/ic-geo
imgcase "$C" p1=4096
icheck "$C" "$T/ic.out"
check "image check: p1 of another size fails" failed "$T/ic.out" "geometry: p1 is 4096 sectors from 2048, not 2048 from 2048"
C=$T/ic-lm
imgcase "$C" lm2=/tmp/tmp.abc123
icheck "$C" "$T/ic.out"
check "image check: p2 last mounted elsewhere fails" failed "$T/ic.out" "p2 is not pmOS_root last mounted on /mnt/install"
check "image check: the other mount path is not printed" sh -c "! grep -q -F /tmp/tmp.abc123 '$T/ic.out'"
C=$T/ic-host
imgcase "$C"
echo bh-q7z > "$C/r/etc/hostname"
icheck "$C" "$T/ic.out"
check "image check: a printed line that holds a value is withheld" sh -c "novalue() { ! grep -q -F bh-q7z \"\$1\"; }; novalue '$T/ic.out' && grep -q -x -F '(a line withheld: it holds a value of PROOF_VALUES)' '$T/ic.out' && ! grep -q '^host name:' '$T/ic.out'"
C=$T/ic-opt
imgcase "$C" bootopt=64S3,32N2,32N2
icheck "$C" "$T/ic.out"
check "image check: another bootopt fails" failed "$T/ic.out" "the boot image's bootopt is not 64S3,32N2,64N2"
C=$T/ic-uuid
imgcase "$C" cu1=00000000-0000-0000-0000-000000009999
icheck "$C" "$T/ic.out"
check "image check: a boot image naming another p1 fails" failed "$T/ic.out" "the boot image's pmos_boot_uuid is not the UUID of p1"
C=$T/ic-files
imgcase "$C"
printf 'other\n' >> "$C/r/boot/boot.img"
printf 'not gzip\n' > "$C/r/boot/initramfs-extra"
printf 'cpio other\n' | gzip -n > "$C/r/boot/initramfs"
icheck "$C" "$T/ic.out"
check "image check: p1's /boot.img not the boot image fails" failed "$T/ic.out" "p1's /boot.img is missing or not the boot image"
check "image check: a ramdisk that is not p1's /initramfs fails" failed "$T/ic.out" "the boot image's ramdisk is not p1's /initramfs"
check "image check: an initramfs-extra that is not gzip fails" failed "$T/ic.out" "p1's /initramfs-extra is missing, not gzip or not whole"
C=$T/ic-keys
imgcase "$C"
cp "$C/r/etc/apk/keys/key-one.rsa.pub" "$C/r/etc/apk/keys/pmos@local-99.rsa.pub"
printf -- '-----BEGIN PRIVATE KEY-----\n' >> "$C/r/etc/apk/keys/key-two.rsa.pub"
printf 'other\n' >> "$C/r/usr/share/biscuit/biscuit-apk.rsa.pub"
icheck "$C" "$T/ic.out"
check "image check: a key count other than EXPECT_KEYS fails" failed "$T/ic.out" "keys: 4 names in /etc/apk/keys, not 3"
check "image check: a pmos@local key fails" failed "$T/ic.out" "keys: 1 named pmos@local-*"
check "image check: a private key block fails" failed "$T/ic.out" "keys: 1 not a plain 644 0:0 public key, or holding a private key"
check "image check: another feed key fails" failed "$T/ic.out" "keys: /usr/share/biscuit/biscuit-apk.rsa.pub is missing or not the repository's"
check "image check: the good image has the feed key in /etc/apk/keys" has "$T/ic-good.out" "ok: keys: /etc/apk/keys/biscuit-apk.rsa.pub is the repository's feed key"
FK=etc/apk/keys/biscuit-apk.rsa.pub
FKBAD="keys: /etc/apk/keys/biscuit-apk.rsa.pub is missing, a link or not the repository's feed key"
C=$T/ic-feed-none
imgcase "$C"
rm "$C/r/$FK"
icheck "$C" "$T/ic.out" EXPECT_KEYS=2
check "image check: no feed key in /etc/apk/keys fails (the count matching)" failed "$T/ic.out" "$FKBAD"
C=$T/ic-feed-link
imgcase "$C"
cp "$FEEDKEY" "$T/feed-key-outside"
rm "$C/r/$FK"
ln -s "$T/feed-key-outside" "$C/r/$FK"
icheck "$C" "$T/ic.out" EXPECT_KEYS=3
check "image check: the feed key in /etc/apk/keys a link fails" failed "$T/ic.out" "$FKBAD"
C=$T/ic-feed-other
imgcase "$C"
cp "$C/r/etc/apk/keys/key-one.rsa.pub" "$C/r/$FK"
icheck "$C" "$T/ic.out"
check "image check: another key named biscuit-apk.rsa.pub in /etc/apk/keys fails" failed "$T/ic.out" "$FKBAD"
C=$T/ic-traces
imgcase "$C"
: > "$C/r/etc/machine-id"
mkdir -p "$C/r/etc/ssh" "$C/r/home/user/.ssh"
: > "$C/r/etc/ssh/ssh_host_ed25519_key"
: > "$C/r/home/user/.ssh/authorized_keys"
: > "$C/r/boot/speaker.fir"
echo line > "$C/r/var/log/apk.log"
: > "$C/r/var/cache/apk/x"
echo '# two' >> "$C/r/etc/resolv.conf"
printf 'root:$6$x$y:1::::::\nuser:!:1::::::\n' > "$C/r/etc/shadow"
icheck "$C" "$T/ic.out"
for t in "/etc/machine-id is in the image" "1 ssh host key files" "1 files named authorized_keys" \
	"1 files named speaker.fir" "/var/log/apk.log is not empty" "/var/cache/apk is not empty" \
	"/etc/resolv.conf is not one comment line" "root is not locked" "the default account has no password hash"; do
	check "image check: fails on: $t" failed "$T/ic.out" "$t"
done
C=$T/ic-owner
imgcase "$C"
chgrp "$SUPGID" "$C/r/etc/hostname" "$C/r/etc/fstab"
icheck "$C" "$T/ic.out"
check "image check: files of an unnamed group fail, listed" sh -c "grep -q -F 'FAIL: owners: 2 files whose account or group the image does not name' '$T/ic.out' && grep -q -x -F '  /etc/hostname' '$T/ic.out'"
check "image check: an /etc/fstab not 0:0 fails" failed "$T/ic.out" "/etc/fstab is not a plain file owned by 0:0 with mode 644"
C=$T/ic-good
: > "$T/proof-empty"
icheck "$C" "$T/ic.out" PROOF_VALUES="$T/proof-empty"
check "image check: a proof file with no value fails" failed "$T/ic.out" "proof: PROOF_VALUES held no value to count"
icheck "$C" "$T/ic.out" PROOF_VALUES="$T/no-such-file"
check "image check: no proof file is refused" refused "$T/ic.out" "PROOF_VALUES must name the file"
if [ "$APPLETS" = 0 ]; then
	# A tr that fails like a read error when raw_count asks it to turn NULs
	# into line ends; any other use runs the real tr.
	mkdir -p "$T/trstub"
	cat > "$T/trstub/tr" << 'EOF'
#!/bin/sh
case $1 in
'\000') echo "tr: read error: Input/output error" >&2; exit 1 ;;
esac
PATH=${PATH#*:}
exec tr "$@"
EOF
	chmod +x "$T/trstub/tr"
	icheck "$C" "$T/ic.out" PATH="$T/trstub:$PATH"
	check "image check: a value whose count fails (a read error) fails, not counted as 0" failed "$T/ic.out" "proof: value 1 (home): not counted (a read or grep error)"
	check "image check: so does every value then" sh -c "[ \"\$(grep -c '^FAIL: proof: value .*: not counted (a read or grep error)' '$T/ic.out')\" -eq 8 ]"
else
	echo "NOT RUN: image check with a failing tr ($SH runs its own tr in place of one in PATH)"
fi
fi

: > "$T/img"
rm -f "$T/ran"
env -u ROOT PROOF_VALUES="$T/proof" $SH "$CI/image-check.sh" "$T/img" "$T/img" > "$T/r.out" 2>&1
RC=$?
check "image check, image mode: refused for a caller that is not root" refused "$T/r.out" "run as root"
check "image check, image mode: nothing was run before the refusal" [ ! -e "$T/ran" ]
env -u ROOT PROOF_VALUES="$T/proof" $SH "$CI/image-check.sh" "$T/img" > "$T/r.out" 2>&1
RC=$?
check "image check: no boot image is refused" refused "$T/r.out" "usage"
if [ -d /mnt ]; then
	# Through a link, so nothing is ever written under /mnt (it is refused
	# before any file is made).
	ln -s /mnt "$T/mnt-link"
	env -u ROOT TMPDIR="$T/mnt-link" PROOF_VALUES="$T/proof" $SH "$CI/image-check.sh" "$T/img" "$T/img" > "$T/r.out" 2>&1
	RC=$?
	check "image check, image mode: a TMPDIR under /mnt is refused, before the root check" refused "$T/r.out" "TMPDIR may not be under /mnt"
else
	echo "NOT RUN: image check with a TMPDIR under /mnt (this host has no /mnt)"
fi
# After the inputs are copied into its work folder, nothing outside the image
# is read by path: the image mode's tmpfs on /mnt would hide it.
check "image check: copies the values file, the boot image and the feed key first" sh -c "grep -q -F '(umask 077 && cat \"\$PROOF_VALUES\" > \"\$W/proof\")' '$CI/image-check.sh' && grep -q -F 'cp \"\$BOOT\" \"\$W/boot.img\"' '$CI/image-check.sh' && grep -q -F 'cp \"\$D/biscuit-apk.rsa.pub\" \"\$W/feed-key\"' '$CI/image-check.sh'"
check "image check: the repository is read by path only before that" [ "$(grep -c -F '"$D/' "$CI/image-check.sh")" = 1 ]
check "image check: in image mode the raw counts read the loop device" sh -c "grep -q -x -F '	IMGRAW=\$LOOP' '$CI/image-check.sh' && grep -q -F 'ni=\$(raw_count \"\$IMGRAW\"' '$CI/image-check.sh'"
unmarked=$(grep -n -E '(^|[[:space:];(])(unshare|mount|umount|losetup|zerofree)[[:space:]]' "$CI/image-check.sh" |
	grep -v -E '^[0-9]+:[[:space:]]*#' | grep -v -F '# root only' | grep -v -F 'die ' | grep -v -E '^[0-9]+:[[:space:]]*\[' || true)
check "image check: every line that mounts, unshares or makes a loop device is marked # root only" [ -z "$unmarked" ]
[ -z "$unmarked" ] || printf '%s\n' "$unmarked"
check "image check: the loop device and both mounts are read-only" sh -c "grep -q -F 'losetup --find --show --read-only --partscan' '$CI/image-check.sh' && [ \"\$(grep -c -E '^[[:space:]]*mount -o ro ' '$CI/image-check.sh')\" -eq 2 ]"

# --- raw count ----------------------------------------------------------------
cat > "$T/raw.sh" <<EOF
set -eu
. "$CI/lib.sh"
raw_count "\$1" "\$2" \${3:-}
EOF
head -c 1048576 /dev/zero > "$T/clean.bin"
cp "$T/clean.bin" "$T/planted.bin"
printf '/home/planted-x/build xplanted-userx\n' | dd of="$T/planted.bin" bs=1 seek=524288 conv=notrunc 2>/dev/null
printf 'planted-user\n' | dd of="$T/planted.bin" bs=1 seek=900000 conv=notrunc 2>/dev/null
rc() { $SH "$T/raw.sh" "$@"; }
check "raw count: a planted path is counted" [ "$(rc "$T/planted.bin" /home/planted-x)" -gt 0 ]
check "raw count: a clean file counts 0" [ "$(rc "$T/clean.bin" /home/planted-x)" -eq 0 ]
check "raw count: whole-word mode on a clean file counts 0" [ "$(rc "$T/clean.bin" planted-user word)" -eq 0 ]
check "raw count: the whole word alone is counted" [ "$(rc "$T/planted.bin" planted-user word)" -eq 1 ]
check "raw count: without word, both places are counted" [ "$(rc "$T/planted.bin" planted-user)" -eq 2 ]
# rc_fails FILE VALUE: raw_count failed closed (exit 2, no count printed).
rc_fails() {
	_o=$($SH "$T/raw.sh" "$@" 2>/dev/null)
	[ $? = 2 ] && [ -z "$_o" ]
}
check "raw count: a missing file is an error (exit 2, no count)" rc_fails "$T/no-such-file" planted-user
cp "$T/planted.bin" "$T/locked.bin"
chmod 000 "$T/locked.bin"
check "raw count: an unreadable file is an error" rc_fails "$T/locked.bin" planted-user
chmod 600 "$T/locked.bin"
check "raw count: a folder is an error" rc_fails "$T" planted-user
if [ -r /proc/self/mem ]; then
	check "raw count: a read error (tr on /proc/self/mem: EIO) is an error" rc_fails /proc/self/mem planted-user
else
	echo "NOT RUN: raw count read error (no readable /proc/self/mem)"
fi
if [ "$APPLETS" = 0 ]; then
	mkdir -p "$T/grepstub"
	printf '#!/bin/sh\necho 0\nexit 2\n' > "$T/grepstub/grep"
	chmod +x "$T/grepstub/grep"
	_o=$(env PATH="$T/grepstub:$PATH" $SH "$T/raw.sh" "$T/planted.bin" planted-user 2>/dev/null)
	RC=$?
	check "raw count: a grep error (exit 2, even with a count printed) is an error" sh -c "[ '$RC' = 2 ] && [ -z '$_o' ]"
else
	echo "NOT RUN: raw count grep error ($SH runs its own grep in place of one in PATH)"
fi

echo "$NCHECK checks, $( [ $FAILED = 0 ] && echo 'all passed' || echo 'SOME FAILED')"
exit $FAILED
