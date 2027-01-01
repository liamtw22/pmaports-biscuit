#!/bin/sh
# Host test of the module keep in linux-amazon-biscuit.pre-upgrade and
# linux-amazon-biscuit.post-upgrade.
#
#   SHELL module-keep-test.sh SHELL [busybox]
#
# for example `dash module-keep-test.sh dash` and
# `busybox sh module-keep-test.sh "busybox sh" busybox`. The first argument is
# the shell the two package scripts run under; with "busybox" the commands they
# call (cp, mv, rm, du, df, grep, awk, ...) are busybox applets, as on the
# device. Needs a Linux host; writes only under a mktemp -d directory.
#
# Each case builds a scratch root (lib -> usr/lib, as on the device), runs the
# scripts with BISCUIT_KMOD_ROOT pointing at it and replays one upgrade in apk's
# order: pre-upgrade; the files replaced as apk does (the new package's files
# written, the old package's files that the new one lacks removed, then its
# directories that are left empty); post-upgrade; then kmod's trigger, modelled
# from its text (kmod-34.2-r1 .trigger), for the two release directories; then
# apk's database written. uname, logger, df and cp are stubbed (PATH, and shell
# functions defined before the script is read, for a busybox shell that runs
# its applets first); mv, rm and mkdir are shell functions in the scripts' shell
# only, which fail (with a message on stderr, as a read-only directory would
# make them) while $STUB/fail-mv, fail-rm or fail-mkdir exists.
set -u
TSH=${1:-sh}
MODE=${2:-host}
HERE=$(cd "$(dirname "$0")" && pwd)
PRE=$HERE/linux-amazon-biscuit.pre-upgrade
POST=$HERE/linux-amazon-biscuit.post-upgrade

if grep -q ' /boot ' /proc/mounts 2>/dev/null; then
	echo "this host has /boot mounted; the pre-upgrade script would remount it: not run" >&2
	exit 2
fi

T=$(cd -P "$(mktemp -d)" && pwd -P)
trap 'rm -rf "$T"' EXIT
trap 'exit 1' INT TERM HUP
STUB=$T/stub
mkdir -p "$STUB" "$T/state"
if [ "$MODE" = busybox ]; then
	mkdir -p "$T/bb"
	for a in $(busybox --list); do ln -s "$(command -v busybox)" "$T/bb/$a"; done
	PATH=$T/bb:$PATH
fi
# the file a name runs from PATH (a busybox shell's command -v may answer
# with the bare applet name)
inpath() {
	_IFS=$IFS
	IFS=:
	for _p in $PATH; do
		if [ -x "$_p/$1" ] && [ ! -d "$_p/$1" ]; then
			IFS=$_IFS
			echo "$_p/$1"
			return 0
		fi
	done
	IFS=$_IFS
	return 1
}
REAL_CP=$(inpath cp) && REAL_DF=$(inpath df) || { echo "no cp or df in PATH" >&2; exit 2; }
export STUB REAL_CP REAL_DF

cat > "$STUB/uname" <<'EOF'
#!/bin/sh
[ "${1-}" = -r ] && exec cat "$STUB/uname-r"
exit 1
EOF
cat > "$STUB/logger" <<'EOF'
#!/bin/sh
echo "$*" >> "$STUB/syslog"
EOF
cat > "$STUB/cp" <<'EOF'
#!/bin/sh
case " $* " in
*" -al "*|*" -l "*)
	if [ -e "$STUB/nolink" ]; then
		if [ -e "$STUB/nolink-partial" ]; then
			eval "last=\${$#}"
			mkdir -p "$last/kernel" && echo partial > "$last/partial"
		fi
		echo "cp: cannot create hard link" >&2
		exit 1
	fi ;;
esac
exec "$REAL_CP" "$@"
EOF
cat > "$STUB/df" <<'EOF'
#!/bin/sh
if [ -e "$STUB/df-avail" ]; then
	echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
	echo "/dev/fake 1000000 900000 $(cat "$STUB/df-avail") 90% /"
	exit 0
fi
exec "$REAL_DF" "$@"
EOF
chmod +x "$STUB"/*
PATH=$STUB:$PATH
# A busybox shell may run its own applets before it looks at PATH, so the
# scripts are run with these four as functions too.
cat > "$T/stubs.sh" <<'EOF'
uname() { "$STUB/uname" "$@"; }
logger() { "$STUB/logger" "$@"; }
cp() { "$STUB/cp" "$@"; }
df() { "$STUB/df" "$@"; }
mv() { if [ -e "$STUB/fail-mv" ]; then echo "mv: can't rename: Read-only file system" >&2; return 1; fi; command mv "$@"; }
rm() { if [ -e "$STUB/fail-rm" ]; then echo "rm: can't remove: Read-only file system" >&2; return 1; fi; command rm "$@"; }
mkdir() { if [ -e "$STUB/fail-mkdir" ]; then echo "mkdir: can't create directory: Read-only file system" >&2; return 1; fi; command mkdir "$@"; }
EOF

pass=0
fail=0
check() {
	_d=$1
	shift
	if "$@"; then
		pass=$((pass + 1))
		echo "PASS $CASE: $_d"
	else
		fail=$((fail + 1))
		echo "FAIL $CASE: $_d"
	fi
}
not() { ! "$@"; }

KOS="kernel/drivers/net/wireless/mediatek/mt6625l/wlan_mt6625l.ko kernel/net/netfilter/nf_tables.ko kernel/fs/fuse/fuse.ko"
DEPFILES="modules.alias modules.alias.bin modules.builtin.alias.bin modules.builtin.bin modules.dep modules.dep.bin modules.devname modules.softdep modules.symbols modules.symbols.bin modules.weakdep"
KEEPNAME=.linux-amazon-biscuit-keep

# --- the scratch root ---------------------------------------------------------
# layout std: lib -> usr/lib (the device). layout linkdir: lib is a directory,
# lib/modules -> ../usr/lib/modules.
fresh_root() {
	root=$T/root
	rm -rf "$root" "$T/state" "$T/outside"
	mkdir -p "$root/usr/lib/modules" "$root/usr/share/kernel/amazon-biscuit" "$root/boot" "$T/state"
	case ${1:-std} in
	std)
		ln -s usr/lib "$root/lib"
		mkdir -p "$root/usr/lib/apk/db" ;;
	linkdir)
		mkdir -p "$root/lib/apk/db"
		ln -s ../usr/lib/modules "$root/lib/modules" ;;
	esac
	M=$root/usr/lib/modules
	K=$M/$KEEPNAME
	: > "$T/state/extra-db"
	rm -f "$STUB/nolink" "$STUB/nolink-partial" "$STUB/df-avail" "$STUB/syslog" \
		"$STUB/fail-mv" "$STUB/fail-rm" "$STUB/fail-mkdir"
	: > "$STUB/syslog"
	echo 7.0.0-rc6 > "$STUB/uname-r"
	BAD=0
}
running() { echo "$1" > "$STUB/uname-r"; }

# the files depmod writes; modules.dep names every .ko under the directory
write_depfiles() {
	(
		cd "$1" || exit 1
		for f in $DEPFILES; do
			rm -f "$f.tmp"
			if [ "$f" = modules.dep ]; then
				find kernel -name '*.ko' | LC_ALL=C sort | sed 's/$/:/' > "$f.tmp"
			else
				echo "$2 $f" > "$f.tmp"
			fi
			mv -f "$f.tmp" "$f"
		done
	)
}

# pkg_files RELEASE SHIPS_DEPFILES: the package's files under the modules directory
pkg_files() {
	for f in modules.order modules.builtin modules.builtin.modinfo build $KOS; do echo "$1/$f"; done
	if [ "$2" = yes ]; then for f in $DEPFILES; do echo "$1/$f"; done; fi
}

parents() {
	while read -r p; do
		while :; do
			case $p in */*) p=${p%/*}; echo "$p" ;; *) break ;; esac
		done
	done | LC_ALL=C sort -u
}

db_write() {
	{
		echo "P:linux-amazon-biscuit"
		echo "V:$(cat "$T/state/ver")"
		echo "F:boot"
		echo "F:lib"
		echo "F:lib/modules"
		parents < "$T/state/manifest" | sed 's|^|F:lib/modules/|'
		echo
		echo "P:busybox"
		echo "F:usr/lib/modules-load.d"
		echo
		cat "$T/state/extra-db"
	} > "$root/lib/apk/db/installed"
}

# write_pkg VERSION RELEASE SHIPS BUILD: the new package's files, as apk puts them
# in place (every file a new inode)
write_pkg() {
	pkg_files "$2" "$3" > "$T/state/new-manifest"
	while read -r p; do
		case $p in
		*/modules.dep|*/modules.alias|*/modules.*.bin|*/modules.devname|*/modules.softdep|*/modules.symbols|*/modules.alias.bin|*/modules.weakdep) continue ;;
		esac
		mkdir -p "$M/${p%/*}"
		rm -f "$M/$p"
		case $p in
		*/build) ln -s /home/pmos/build/src/out "$M/$p" ;;
		*) echo "$4 $p" > "$M/$p" ;;
		esac
	done < "$T/state/new-manifest"
	[ "$3" = yes ] && write_depfiles "$M/$2" "pkg-$4"
	rm -f "$root/usr/share/kernel/amazon-biscuit/kernel.release"
	echo "$2" > "$root/usr/share/kernel/amazon-biscuit/kernel.release"
	echo "$4 vmlinuz" > "$root/boot/vmlinuz"
}

# install_kernel VERSION RELEASE SHIPS BUILD: the state before a test (no scripts)
install_kernel() {
	write_pkg "$@"
	cp "$T/state/new-manifest" "$T/state/manifest"
	echo "$1" > "$T/state/ver"
	echo "$2" > "$T/state/rel"
	db_write
}

# apk_files: replace the files as apk does: the new ones in place, then the
# old package's files the new one lacks removed, then its directories that are
# empty and that the new package does not have
apk_files() {
	write_pkg "$@"
	LC_ALL=C sort -u "$T/state/new-manifest" > "$T/state/n.sorted"
	LC_ALL=C sort -u "$T/state/manifest" > "$T/state/o.sorted"
	LC_ALL=C comm -23 "$T/state/o.sorted" "$T/state/n.sorted" | while read -r p; do
		rm -f "$M/$p"
	done
	parents < "$T/state/manifest" > "$T/state/od"
	parents < "$T/state/new-manifest" > "$T/state/nd"
	LC_ALL=C comm -23 "$T/state/od" "$T/state/nd" | awk '{ print length($0), $0 }' | sort -rn | cut -d' ' -f2- |
		while read -r d; do rmdir "$M/$d" 2>/dev/null; done
}

# kmod's trigger, from its text
kmod_trigger() {
	for i in "$@"; do
		if [ -e "$i"/modules.order ]; then
			write_depfiles "$i" "depmod-model-${i#*/lib/modules/}"
		elif [ -d "$i" ]; then
			for f in $DEPFILES; do rm -f "$i/$f"; done
			rmdir "$i" 2>/dev/null || :
		fi
	done
}

db_commit() {
	cp "$T/state/new-manifest" "$T/state/manifest"
	echo "$1" > "$T/state/ver"
	echo "$2" > "$T/state/rel"
	db_write
}

run() {
	_s=$1
	shift
	_o=$(BISCUIT_KMOD_ROOT=$root $TSH -c '_f=$1; shift; . "$0"; . "$_f"' "$T/stubs.sh" "$_s" "$@" 2>&1)
	_rc=$?
	if [ "$_rc" -ne 0 ] || [ -n "$_o" ]; then
		BAD=$((BAD + 1))
		echo "  ${_s##*/} $*: rc=$_rc output: $_o"
	fi
}

# upgrade VERSION RELEASE SHIPS BUILD [pre|files]: one upgrade, apk's order;
# stops after the named stage (an interrupted upgrade)
upgrade() {
	_ov=$(cat "$T/state/ver")
	_or=$(cat "$T/state/rel")
	run "$PRE" "$1" "$_ov"
	[ "${5-}" = pre ] && return 0
	apk_files "$1" "$2" "$3" "$4"
	[ "${5-}" = files ] && return 0
	DEP_BEFORE_TRIGGER=no
	[ -e "$M/$2/modules.dep" ] && DEP_BEFORE_TRIGGER=yes
	run "$POST" "$1" "$_ov"
	if [ "$_or" = "$2" ]; then
		kmod_trigger "$root/lib/modules/$2"
	else
		kmod_trigger "$root/lib/modules/$_or" "$root/lib/modules/$2"
	fi
	db_commit "$1" "$2"
}

# the r245 behaviour (no module keep): the files replaced and the trigger, no scripts
upgrade_noscripts() {
	_or=$(cat "$T/state/rel")
	apk_files "$1" "$2" "$3" "$4"
	kmod_trigger "$root/lib/modules/$_or" "$root/lib/modules/$2"
	db_commit "$1" "$2"
}

# v1.0's root: r243 installed, depmod's files made when the image was built
v10_root() {
	fresh_root "$@"
	install_kernel 7.0.0_rc6-r243 7.0.0-rc6 no b243
	write_depfiles "$M/7.0.0-rc6" image
}

# --- assertions -----------------------------------------------------------------
# complete RELEASE BUILD: every package file of that build there, modules.order,
# and a modules.dep that names the Wi-Fi module
complete() {
	for f in modules.order modules.builtin modules.builtin.modinfo $KOS; do
		[ -f "$M/$1/$f" ] && [ "$(cat "$M/$1/$f")" = "$2 $1/$f" ] || return 1
	done
	[ -h "$M/$1/build" ] || return 1
	grep -q 'wlan_mt6625l\.ko:' "$M/$1/modules.dep" 2>/dev/null
}
absent() { [ ! -e "$M/$1" ] && [ ! -h "$M/$1" ]; }
nokeep() { [ ! -e "$K" ]; }
syslog_lines() { [ "$(grep -c . "$STUB/syslog")" -eq "$1" ]; }
scripts_ok() { [ "$BAD" -eq 0 ]; }
releases() { (cd "$M" && ls -A | LC_ALL=C sort | tr '\n' ' '); }
same_inode() { [ "$1" -ef "$2" ]; }
depmod_ran() { grep -q "^depmod-model-$1 " "$M/$1/modules.alias" 2>/dev/null; }
WLAN=kernel/drivers/net/wireless/mediatek/mt6625l/wlan_mt6625l.ko

# --- cases ------------------------------------------------------------------------
CASE=c0-model
v10_root
upgrade_noscripts 7.3.4-r246 7.3.4 yes b246
check "without the scripts the update removes 7.0.0-rc6 entirely (the replay's finding)" absent 7.0.0-rc6
check "without the scripts 7.3.4 is complete" complete 7.3.4 b246

CASE=c1-first-update
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246 pre
check "pre-upgrade set 7.0.0-rc6 aside" test -f "$K/7.0.0-rc6/$WLAN"
check "the set-aside copy is hard links" same_inode "$K/7.0.0-rc6/$WLAN" "$M/7.0.0-rc6/$WLAN"
check "the set-aside copy has modules.order and the image's modules.dep" test -f "$K/7.0.0-rc6/modules.order" -a -f "$K/7.0.0-rc6/modules.dep"
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246
check "the shipped modules.dep is there before kmod's trigger (what mkinitfs needs)" test "$DEP_BEFORE_TRIGGER" = yes
check "7.0.0-rc6 kept, complete" complete 7.0.0-rc6 b243
check "kmod's trigger ran depmod for 7.0.0-rc6 instead of cleaning it" depmod_ran 7.0.0-rc6
check "7.3.4 complete" complete 7.3.4 b246
check "no keep directory left" nokeep
check "release directories: 7.0.0-rc6 7.3.4" test "$(releases)" = "7.0.0-rc6 7.3.4 "
check "nothing in the system log" syslog_lines 0
check "scripts exit 0 and print nothing" scripts_ok

CASE=c2-pkgrel-only
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246
running 7.3.4
mkdir -p "$M/6.6.6/kernel" && echo x > "$M/6.6.6/modules.order"
ln -f "$M/7.0.0-rc6/$WLAN" "$T/state/wlan-link"
upgrade 7.3.4-r247 7.3.4 yes b247 pre
check "same release: pre-upgrade makes no keep directory" nokeep
check "same release: the stray 6.6.6 stays" test -f "$M/6.6.6/modules.order"
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246
running 7.3.4
mkdir -p "$M/6.6.6/kernel" && echo x > "$M/6.6.6/modules.order"
ln -f "$M/7.0.0-rc6/$WLAN" "$T/state/wlan-link"
upgrade 7.3.4-r247 7.3.4 yes b247
check "7.3.4 is the r247 build" complete 7.3.4 b247
check "7.0.0-rc6 untouched (same inode, still complete)" same_inode "$M/7.0.0-rc6/$WLAN" "$T/state/wlan-link"
check "7.0.0-rc6 still complete" complete 7.0.0-rc6 b243
check "the stray 6.6.6 stays" test -f "$M/6.6.6/modules.order"
check "no keep directory" nokeep
check "nothing in the system log" syslog_lines 0
check "scripts exit 0 and print nothing" scripts_ok

CASE=c3-reinstall-same-version
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246
upgrade 7.3.4-r246 7.3.4 yes b246
check "7.3.4 complete" complete 7.3.4 b246
check "7.0.0-rc6 still kept" complete 7.0.0-rc6 b243
check "no keep directory" nokeep
check "scripts exit 0 and print nothing" scripts_ok

CASE=c4-second-update
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246
running 7.3.4
mkdir -p "$M/6.6.6/kernel" && echo x > "$M/6.6.6/modules.order"
mkdir -p "$M/6.1.0-other/kernel" && echo x > "$M/6.1.0-other/modules.order"
printf 'P:linux-other\nF:lib/modules/6.1.0-other\n\nP:decoy\nF:lib/modules/6.6.6/extra\nF:lib/modules/6.6.6x\n\n' > "$T/state/extra-db"
db_write
upgrade 7.4.1-r250 7.4.1 yes b250
check "the older kept set 7.0.0-rc6 removed" absent 7.0.0-rc6
check "an unowned stray (6.6.6, only a subdirectory or a longer name in the database) removed" absent 6.6.6
check "a directory another package owns stays" test -f "$M/6.1.0-other/modules.order"
check "7.3.4 kept, complete" complete 7.3.4 b246
check "kmod's trigger ran depmod for 7.3.4" depmod_ran 7.3.4
check "7.4.1 complete" complete 7.4.1 b250
check "release directories: 6.1.0-other 7.3.4 7.4.1" test "$(releases)" = "6.1.0-other 7.3.4 7.4.1 "
check "no keep directory" nokeep
check "scripts exit 0 and print nothing" scripts_ok

CASE=c5-second-update-no-restart
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246
upgrade 7.4.1-r250 7.4.1 yes b250
check "the running kernel's 7.0.0-rc6 stays" complete 7.0.0-rc6 b243
check "7.3.4 kept, complete" complete 7.3.4 b246
check "7.4.1 complete" complete 7.4.1 b250
check "no keep directory" nokeep
check "scripts exit 0 and print nothing" scripts_ok

CASE=c6-downgrade
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246
running 7.3.4
upgrade 7.0.0_rc6-r248 7.0.0-rc6 yes b248
check "7.3.4 kept, complete" complete 7.3.4 b246
check "7.0.0-rc6 is the r248 package's" complete 7.0.0-rc6 b248
check "release directories: 7.0.0-rc6 7.3.4" test "$(releases)" = "7.0.0-rc6 7.3.4 "
check "no keep directory" nokeep
check "scripts exit 0 and print nothing" scripts_ok

CASE=c6b-downgrade-running-old
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246
upgrade 7.0.0_rc6-r248 7.0.0-rc6 yes b248
check "7.3.4 kept, complete" complete 7.3.4 b246
check "7.0.0-rc6 is the r248 package's" complete 7.0.0-rc6 b248
check "no keep directory" nokeep
check "scripts exit 0 and print nothing" scripts_ok

CASE=c7-interrupted-before-files
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246 pre
check "the copy is left behind" test -d "$K/7.0.0-rc6"
upgrade 7.3.4-r246 7.3.4 yes b246
check "the next run: 7.0.0-rc6 kept, complete" complete 7.0.0-rc6 b243
check "the next run: 7.3.4 complete" complete 7.3.4 b246
check "no keep directory" nokeep
check "scripts exit 0 and print nothing" scripts_ok

CASE=c8-interrupted-after-files
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246 files
check "the old files are gone, the copy holds them" test -f "$K/7.0.0-rc6/$WLAN" -a ! -e "$M/7.0.0-rc6/$WLAN"
# the database was not written: apk still sees r243 and does the upgrade again
upgrade 7.3.4-r246 7.3.4 yes b246
check "the next run: 7.0.0-rc6 kept, complete" complete 7.0.0-rc6 b243
check "the next run: 7.3.4 complete" complete 7.3.4 b246
check "no keep directory" nokeep
check "scripts exit 0 and print nothing" scripts_ok

CASE=c8b-interrupted-then-same-release
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246 files
db_commit 7.3.4-r246 7.3.4
upgrade 7.3.4-r247 7.3.4 yes b247
check "a same-release upgrade puts the leftover back" complete 7.0.0-rc6 b243
check "7.3.4 complete" complete 7.3.4 b247
check "no keep directory" nokeep
check "scripts exit 0 and print nothing" scripts_ok

CASE=c8c-interrupted-inside-put-back
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246 files
mv "$M/7.0.0-rc6" "$K/.stale"
run "$POST" 7.3.4-r246 7.0.0_rc6-r243
check "post-upgrade puts the copy back" test -f "$M/7.0.0-rc6/modules.order" -a -f "$M/7.0.0-rc6/$WLAN"
check "and removes the half-moved leftover and the keep directory" nokeep
check "scripts exit 0 and print nothing" scripts_ok

CASE=c9-copy-while-owned
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246
# a stale copy (another build of the same release) must not replace the owned files
stale_copy() {
	mkdir -p "$K" && "$REAL_CP" -a "$M/7.3.4" "$K/7.3.4" &&
		for f in modules.order $KOS; do echo "b245 7.3.4/$f" > "$K/7.3.4/$f"; done
}
stale_copy
ln -f "$M/7.3.4/$WLAN" "$T/state/wlan-link"
run "$POST" 7.3.4-r246 7.3.4-r246
check "post-upgrade: a copy of a release whose directory has its files is dropped" nokeep
check "the owned directory is untouched (same inode)" same_inode "$M/7.3.4/$WLAN" "$T/state/wlan-link"
check "and still the r246 build" complete 7.3.4 b246
stale_copy
run "$PRE" 7.3.4-r246 7.3.4-r246
check "pre-upgrade: the same (same version, apk fix)" nokeep
check "the owned directory still the r246 build" complete 7.3.4 b246
stale_copy
upgrade 7.3.4-r247 7.3.4 yes b247
check "pre-upgrade: the same, then a same-release upgrade" nokeep
check "7.3.4 complete" complete 7.3.4 b247
check "7.0.0-rc6 still kept" complete 7.0.0-rc6 b243
check "scripts exit 0 and print nothing" scripts_ok

CASE=c10-no-hard-links-room
v10_root
touch "$STUB/nolink"
upgrade 7.3.4-r246 7.3.4 yes b246 pre
check "a plain copy was made" test -f "$K/7.0.0-rc6/$WLAN"
check "it is not hard links" not same_inode "$K/7.0.0-rc6/$WLAN" "$M/7.0.0-rc6/$WLAN"
v10_root
touch "$STUB/nolink" "$STUB/nolink-partial"
upgrade 7.3.4-r246 7.3.4 yes b246
check "after a half-made hard-link copy: 7.0.0-rc6 kept, complete" complete 7.0.0-rc6 b243
check "no trace of the half-made copy" test ! -e "$M/7.0.0-rc6/partial"
check "7.3.4 complete" complete 7.3.4 b246
check "no keep directory" nokeep
check "nothing in the system log" syslog_lines 0
check "scripts exit 0 and print nothing" scripts_ok

CASE=c11-no-hard-links-no-room
v10_root
touch "$STUB/nolink"
echo 100 > "$STUB/df-avail"
upgrade 7.3.4-r246 7.3.4 yes b246 pre
check "no copy" nokeep
v10_root
touch "$STUB/nolink"
echo 100 > "$STUB/df-avail"
upgrade 7.3.4-r246 7.3.4 yes b246
check "7.0.0-rc6 not kept (as without the scripts)" absent 7.0.0-rc6
check "7.3.4 complete" complete 7.3.4 b246
check "one line in the system log" syslog_lines 1
check "it names the release" grep -q '7.0.0-rc6 were not kept' "$STUB/syslog"
check "scripts exit 0 and print nothing (quiet)" scripts_ok

CASE=c12-layout-linked-modules-dir
v10_root linkdir
upgrade 7.3.4-r246 7.3.4 yes b246 pre
check "the copy is in the real directory" test -f "$root/usr/lib/modules/$KEEPNAME/7.0.0-rc6/$WLAN"
v10_root linkdir
upgrade 7.3.4-r246 7.3.4 yes b246
check "7.0.0-rc6 kept, complete" complete 7.0.0-rc6 b243
check "7.3.4 complete" complete 7.3.4 b246
check "lib/modules is still the link" test -h "$root/lib/modules"
check "no keep directory" nokeep
check "scripts exit 0 and print nothing" scripts_ok

CASE=c13-never-fail
fresh_root
rm -rf "$root/usr/lib/modules"
run "$PRE" 7.3.4-r246 7.0.0_rc6-r243
run "$POST" 7.3.4-r246 7.0.0_rc6-r243
check "no modules directory: exit 0, nothing printed" scripts_ok
check "and nothing made" test ! -e "$root/usr/lib/modules"
v10_root
run "$PRE"
run "$POST"
check "no arguments: exit 0, nothing printed" scripts_ok
check "and nothing done" nokeep
check "7.0.0-rc6 untouched" complete 7.0.0-rc6 b243
v10_root
mkdir -p "$M/6.6.6/kernel" && echo x > "$M/6.6.6/modules.order"
rm -f "$root/lib/apk/db/installed"
running 7.3.4
run "$PRE" 7.3.4-r246 7.0.0_rc6-r243
check "no database: nothing removed" test -f "$M/6.6.6/modules.order"
check "no database: the set is still set aside" test -f "$K/7.0.0-rc6/$WLAN"
check "no database: exit 0, nothing printed" scripts_ok
v10_root
rm -f "$M/7.0.0-rc6/modules.order"
run "$PRE" 7.3.4-r246 7.0.0_rc6-r243
check "an old directory without modules.order: nothing set aside" nokeep
check "exit 0, nothing printed" scripts_ok
v10_root
mkdir -p "$T/outside/lib/modules/6.6.6" "$T/outside/lib/modules/7.0.0-rc6" &&
	echo x > "$T/outside/lib/modules/6.6.6/modules.order" &&
	echo x > "$T/outside/lib/modules/7.0.0-rc6/modules.order"
rm "$root/lib" && mkdir -p "$root/lib/apk/db" && ln -s "$T/outside/lib/modules" "$root/lib/modules"
: > "$root/lib/apk/db/installed"
running 7.3.4
run "$PRE" 7.3.4-r246 7.0.0_rc6-r243
check "a modules link that leaves the root: pre-upgrade touches nothing there" test -f "$T/outside/lib/modules/6.6.6/modules.order" -a ! -e "$T/outside/lib/modules/$KEEPNAME"
mkdir -p "$T/outside/lib/modules/$KEEPNAME/6.5.0"
run "$POST" 7.3.4-r246 7.0.0_rc6-r243
check "post-upgrade touches nothing there" test -d "$T/outside/lib/modules/$KEEPNAME/6.5.0" -a ! -e "$T/outside/lib/modules/6.5.0"
check "exit 0, nothing printed" scripts_ok

CASE=c14-scripts
check "the shared block is the same in both scripts" test "$(awk '/^# >>> shared with/ { f = 1; next } /^# <<< shared/ { exit } f' "$PRE")" = "$(awk '/^# >>> shared with/ { f = 1; next } /^# <<< shared/ { exit } f' "$POST")"
check "pre-upgrade ends with exit 0" test "$(tail -n 1 "$PRE")" = "exit 0"
check "post-upgrade ends with exit 0" test "$(tail -n 1 "$POST")" = "exit 0"
check "no CR in either script or this test" test "$(cat "$PRE" "$POST" "$0" | tr -cd '\r' | wc -c)" -eq 0
for v in 7.0.0_rc6-r243:7.0.0-rc6 7.3.4-r246:7.3.4 7.4.1:7.4.1 7.5.0_rc1-r300:7.5.0-rc1; do
	got=$($TSH -c "$(awk '/^keep_release\(\)/,/^}/' "$PRE")"'
keep_release "$1"' x "${v%%:*}")
	check "release of ${v%%:*} is ${v#*:}" test "$got" = "${v#*:}"
done

# --- after review (k246.review-tests.md, k246.review-semantics.md) ---------------
CASE=c15-put-back-fails
# mv fails in the post-upgrade (a read-only modules directory): the upgrade goes
# on, the copy waits, the next upgrade's pre-upgrade puts it back
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246 files
touch "$STUB/fail-mv"
run "$POST" 7.3.4-r246 7.0.0_rc6-r243
rm -f "$STUB/fail-mv"
check "post-upgrade with mv failing: exit 0, nothing printed" scripts_ok
check "the copy is left" test -f "$K/7.0.0-rc6/$WLAN"
check "one line in the system log" syslog_lines 1
kmod_trigger "$root/lib/modules/7.0.0-rc6" "$root/lib/modules/7.3.4"
db_commit 7.3.4-r246 7.3.4
upgrade 7.3.4-r247 7.3.4 yes b247
check "the next upgrade puts 7.0.0-rc6 back, complete" complete 7.0.0-rc6 b243
check "7.3.4 complete" complete 7.3.4 b247
check "no keep directory" nokeep
check "scripts exit 0 and print nothing" scripts_ok

CASE=c16-no-keep-directory
# mkdir fails in the pre-upgrade: nothing kept, one log line, the update goes on
v10_root
touch "$STUB/fail-mkdir"
run "$PRE" 7.3.4-r246 7.0.0_rc6-r243
rm -f "$STUB/fail-mkdir"
check "pre-upgrade with mkdir failing: exit 0, nothing printed" scripts_ok
check "no copy" nokeep
check "one line in the system log, naming the release" grep -q '7.0.0-rc6 were not kept (no keep directory)' "$STUB/syslog"

CASE=c17-rm-fails
# rm fails everywhere in the pre-upgrade and the post-upgrade (clean-up, stale
# copies, leftovers): exit 0 and nothing printed
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246
running 7.3.4
mkdir -p "$M/6.6.6/kernel" && echo x > "$M/6.6.6/modules.order"
mkdir -p "$K/.stale/x" "$K/7.3.4" && echo x > "$K/7.3.4/modules.order"
touch "$STUB/fail-rm"
run "$PRE" 7.4.1-r250 7.3.4-r246
run "$POST" 7.4.1-r250 7.3.4-r246
rm -f "$STUB/fail-rm"
check "rm failing: exit 0, nothing printed" scripts_ok
check "7.3.4 untouched" complete 7.3.4 b246

CASE=c18-owned-usr-lib-form
# a database line in the usr/lib form counts as owning
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246
running 7.3.4
mkdir -p "$M/6.1.0-usr/kernel" && echo x > "$M/6.1.0-usr/modules.order"
printf 'P:linux-usr\nF:usr/lib/modules/6.1.0-usr\n\n' > "$T/state/extra-db"
db_write
upgrade 7.4.1-r250 7.4.1 yes b250
check "a directory owned in the usr/lib form stays" test -f "$M/6.1.0-usr/modules.order"
check "the older kept set 7.0.0-rc6 removed" absent 7.0.0-rc6
check "scripts exit 0 and print nothing" scripts_ok

CASE=c19-room-boundary
# no hard links: a plain copy needs free space of twice the set plus 16 MiB
v10_root
touch "$STUB/nolink"
need=$(du -sk "$M/7.0.0-rc6" | awk '{ print $1 }')
echo $((2 * need + 16384)) > "$STUB/df-avail"
run "$PRE" 7.3.4-r246 7.0.0_rc6-r243
check "exactly enough room: a plain copy" test -f "$K/7.0.0-rc6/$WLAN"
check "no log line" syslog_lines 0
v10_root
touch "$STUB/nolink"
echo $((2 * need + 16383)) > "$STUB/df-avail"
run "$PRE" 7.3.4-r246 7.0.0_rc6-r243
check "1 KiB short: no copy" nokeep
check "one log line" syslog_lines 1
check "scripts exit 0 and print nothing" scripts_ok

CASE=c20-uname-empty
# uname -r prints nothing: the running kernel is unknown, so nothing is removed;
# the release being replaced is still kept
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246
: > "$STUB/uname-r"
mkdir -p "$M/6.6.6/kernel" && echo x > "$M/6.6.6/modules.order"
upgrade 7.4.1-r250 7.4.1 yes b250
check "the unowned 7.0.0-rc6 stays (it may be the running kernel's)" complete 7.0.0-rc6 b243
check "the unowned stray 6.6.6 stays" test -f "$M/6.6.6/modules.order"
check "7.3.4 kept, complete" complete 7.3.4 b246
check "7.4.1 complete" complete 7.4.1 b250
check "no keep directory" nokeep
check "scripts exit 0 and print nothing" scripts_ok

CASE=c21-links-in-modules-dir
# a link in the modules directory is neither removed nor followed by the clean-up
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246
running 7.3.4
mkdir -p "$T/outside/6.0.0/kernel" && echo x > "$T/outside/6.0.0/modules.order"
ln -s "$T/outside/6.0.0" "$M/6.0.0"
ln -s 7.0.0-rc6 "$M/old"
upgrade 7.4.1-r250 7.4.1 yes b250
check "the link 6.0.0 stays" test -h "$M/6.0.0"
check "and what it points to is untouched" test -f "$T/outside/6.0.0/modules.order"
check "the link old stays (it now dangles: 7.0.0-rc6 was removed)" test -h "$M/old"
check "7.3.4 kept, complete" complete 7.3.4 b246
check "scripts exit 0 and print nothing" scripts_ok

CASE=c22-second-update-fails-after-pre
# by the ruling the older kept set goes at the start of an update that changes
# the release; if that update stops after the pre-upgrade, 7.0.0-rc6 is gone and
# 7.3.4 (still installed) is untouched; the next run is a normal upgrade
v10_root
upgrade 7.3.4-r246 7.3.4 yes b246
running 7.3.4
upgrade 7.4.1-r250 7.4.1 yes b250 pre
check "7.0.0-rc6 removed by the pre-upgrade (ruling)" absent 7.0.0-rc6
check "7.3.4, still installed, complete" complete 7.3.4 b246
upgrade 7.4.1-r250 7.4.1 yes b250
check "the next run: 7.3.4 kept, complete" complete 7.3.4 b246
check "the next run: 7.4.1 complete" complete 7.4.1 b250
check "no keep directory" nokeep
check "scripts exit 0 and print nothing" scripts_ok

CASE=c23-7.3.5-to-7.3.7
# r249 (7.3.5) to r250 (7.3.7) on a unit restarted into 7.3.5: the set of
# 7.3.5 is kept, the older kept set goes; first from v1.0 by way of r249, then
# by way of r248 and r249 (the path of a unit that ran r248)
v10_root
upgrade 7.3.5-r249 7.3.5 yes b249
running 7.3.5
upgrade 7.3.7-r250 7.3.7 yes b250
check "the older kept set 7.0.0-rc6 removed" absent 7.0.0-rc6
check "7.3.5 kept, complete" complete 7.3.5 b249
check "kmod's trigger ran depmod for 7.3.5" depmod_ran 7.3.5
check "7.3.7 complete" complete 7.3.7 b250
check "release directories: 7.3.5 7.3.7" test "$(releases)" = "7.3.5 7.3.7 "
check "no keep directory" nokeep
check "nothing in the system log" syslog_lines 0
check "scripts exit 0 and print nothing" scripts_ok
v10_root
upgrade 7.3.4-r248 7.3.4 yes b248
running 7.3.4
upgrade 7.3.5-r249 7.3.5 yes b249
running 7.3.5
upgrade 7.3.7-r250 7.3.7 yes b250
check "by way of r248: the older kept set 7.3.4 removed" absent 7.3.4
check "by way of r248: 7.0.0-rc6 removed" absent 7.0.0-rc6
check "by way of r248: 7.3.5 kept, complete" complete 7.3.5 b249
check "by way of r248: 7.3.7 complete" complete 7.3.7 b250
check "by way of r248: release directories: 7.3.5 7.3.7" test "$(releases)" = "7.3.5 7.3.7 "
check "by way of r248: no keep directory" nokeep
check "by way of r248: nothing in the system log" syslog_lines 0
check "by way of r248: scripts exit 0 and print nothing" scripts_ok

CASE=c24-7.3.7-to-7.3.9
# r250 (7.3.7) to r251 (7.3.9) on a unit restarted into 7.3.7: the set of
# 7.3.7 is kept, the older kept set goes; first from v1.0 by way of r250, then
# by way of r249 and r250 (the path of a unit that ran r249)
v10_root
upgrade 7.3.7-r250 7.3.7 yes b250
running 7.3.7
upgrade 7.3.9-r251 7.3.9 yes b251
check "the older kept set 7.0.0-rc6 removed" absent 7.0.0-rc6
check "7.3.7 kept, complete" complete 7.3.7 b250
check "kmod's trigger ran depmod for 7.3.7" depmod_ran 7.3.7
check "7.3.9 complete" complete 7.3.9 b251
check "release directories: 7.3.7 7.3.9" test "$(releases)" = "7.3.7 7.3.9 "
check "no keep directory" nokeep
check "nothing in the system log" syslog_lines 0
check "scripts exit 0 and print nothing" scripts_ok
v10_root
upgrade 7.3.5-r249 7.3.5 yes b249
running 7.3.5
upgrade 7.3.7-r250 7.3.7 yes b250
running 7.3.7
upgrade 7.3.9-r251 7.3.9 yes b251
check "by way of r249: the older kept set 7.3.5 removed" absent 7.3.5
check "by way of r249: 7.0.0-rc6 removed" absent 7.0.0-rc6
check "by way of r249: 7.3.7 kept, complete" complete 7.3.7 b250
check "by way of r249: 7.3.9 complete" complete 7.3.9 b251
check "by way of r249: release directories: 7.3.7 7.3.9" test "$(releases)" = "7.3.7 7.3.9 "
check "by way of r249: no keep directory" nokeep
check "by way of r249: nothing in the system log" syslog_lines 0
check "by way of r249: scripts exit 0 and print nothing" scripts_ok

CASE=c25-7.3.9-to-7.3.10
# r251 (7.3.9) to r252 (7.3.10) on a unit restarted into 7.3.9: as c24, and the
# first step where the names do not sort as the versions do ("7.3.10" comes
# before "7.3.9" as text); from v1.0's kernel by way of r251 (the test unit's
# path), then straight from it (every other unit's)
v10_root
upgrade 7.3.9-r251 7.3.9 yes b251
running 7.3.9
upgrade 7.3.10-r252 7.3.10 yes b252
check "the older kept set 7.0.0-rc6 removed" absent 7.0.0-rc6
check "7.3.9 kept, complete" complete 7.3.9 b251
check "kmod's trigger ran depmod for 7.3.9" depmod_ran 7.3.9
check "7.3.10 complete" complete 7.3.10 b252
check "release directories: 7.3.10 7.3.9" test "$(releases)" = "7.3.10 7.3.9 "
check "no keep directory" nokeep
check "nothing in the system log" syslog_lines 0
check "scripts exit 0 and print nothing" scripts_ok
v10_root
upgrade 7.3.10-r252 7.3.10 yes b252
check "straight from v1.0's kernel: 7.0.0-rc6 kept, complete" complete 7.0.0-rc6 b243
check "straight from v1.0's kernel: 7.3.10 complete" complete 7.3.10 b252
check "straight from v1.0's kernel: no keep directory" nokeep
check "straight from v1.0's kernel: scripts exit 0 and print nothing" scripts_ok

echo "module-keep-test ($TSH, $MODE): PASS $pass FAIL $fail"
[ "$fail" -eq 0 ]
