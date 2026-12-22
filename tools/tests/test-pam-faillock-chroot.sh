#!/bin/sh
# The SSH password lockout and per-source limits, run for real: Alpine's own
# sshd.pam, linux-pam and pam_faillock in an Alpine chroot, with this
# package's 40-biscuit.conf and biscuit-pam-sshd (installed into the chroot by
# the real apply_pam_lockout from biscuit-firstboot.initd). Cases 1 to 11
# (case 11's corner cases are in test-pam-lockout.sh). Not packaged.
#
# THE KEY-LOGIN CHECK is case 2: a key login works while password logins are
# locked. If it fails, the password lockout must not be released.
#
#     sudo sh tools/tests/test-pam-faillock-chroot.sh MINIROOTFS.tar.gz [WORKDIR]
#
# MINIROOTFS is an Alpine minirootfs tarball for this host's architecture
# (alpine-minirootfs-*-x86_64.tar.gz from the releases directory of the Alpine
# branch the device uses). Packages come from $ALPINE_MIRROR/$ALPINE_BRANCH
# main and community, by default https://dl-cdn.alpinelinux.org/alpine and
# edge, as on the device; the versions used are printed (expected
# openssh-server-pam 10.5_p1 or later, linux-pam 1.7.1). Where the chroot's
# layout differs from the device's (/lib/security, the stock PAM file's
# place), the setup stage makes it as on the device and says so. WORKDIR (default
# ~/biscuit-pam-test of the invoking user, about 30 MB) must not exist
# yet; it is removed at the end unless KEEP=1.
#
# Root on a Linux host with util-linux unshare and iproute2 ip. Two stages,
# each in its own private mount namespace, so nothing stays mounted on the
# host: "setup" unpacks the tarball and installs the packages into it (with
# the host's network), "run" runs the cases in a private network namespace as
# well. There sshd listens on 127.0.0.1 and 192.0.2.1; the clients come from
# documentation addresses on that namespace's own loopback (192.0.2.10 is on
# the exempt list, as the USB link is on the device; 198.51.100.x are not).
# Nothing is reachable from, or changed on, the host's network. The test
# user, password and keys are made for this run only (WORKDIR/fixture) and
# never reused.
#
# Test settings: 40-biscuit.conf with max:30 and the exempt list
# 192.0.2.0/24, authfail kept at the shipped 30. (Not authfail:5: sshd
# enforces a penalty only once it exceeds min, 15 s by default, and a 5 s
# penalty runs out before the next connection of six wrong passwords ends,
# so no number of them in a row is ever refused; sshd's log says "deferred
# penalty" each time. The shipped 30 s exceeds min, so one failed connection
# shuts the address out, which is what case 10 checks.) The PAM file with
# unlock_time=20 fail_interval=60;
# /run a fresh tmpfs, so /run/faillock does not exist at the start. The
# shipped 40-biscuit.conf is also parsed as it is, and its per-source values
# read back.
#
# Prints PASS, FAIL or RECORD per check, and the sshd log when something
# failed. Exit 0 when everything passed, 2 when the key-login check failed, 1 when
# another check failed, 3 on a setup error.

set -u
HERE=$(cd "$(dirname "$0")" && pwd)
PKG=$HERE/../../device/testing/device-amazon-biscuit
SELF=$HERE/$(basename "$0")
PKGS="openssh-server-pam openssh-client linux-pam busybox"

die() { echo "SETUP ERROR: $*" >&2; exit 3; }

mount_root() {
	mount -t proc proc "$R/proc" || die "mount proc"
	mount --bind /dev "$R/dev" || die "bind /dev"
	mount -t tmpfs -o mode=755 tmpfs "$R/run" || die "tmpfs /run"
	mount -t tmpfs -o mode=1777 tmpfs "$R/tmp" || die "tmpfs /tmp"
}

case "${BISCUIT_CHROOT_STAGE:-}" in
"")
	# --- on the host ------------------------------------------------------
	[ "$(id -u)" = 0 ] || die "needs root (a chroot and a network namespace)"
	[ $# -ge 1 ] && [ -f "$1" ] || { echo "usage: $0 MINIROOTFS.tar.gz [WORKDIR]" >&2; exit 3; }
	for f in biscuit-sshd.conf biscuit-pam-sshd biscuit-firstboot.initd; do
		[ -f "$PKG/$f" ] || die "no $PKG/$f"
	done
	for t in unshare ip chroot mount tar getent sha256sum; do
		command -v "$t" >/dev/null 2>&1 || die "no $t on this host"
	done
	home=$HOME
	[ -n "${SUDO_USER:-}" ] && home=$(getent passwd "$SUDO_USER" | cut -d: -f6)
	W=${2:-$home/biscuit-pam-test}
	case "$W" in /*) ;; *) W=$(pwd)/$W ;; esac
	[ -e "$W" ] && die "$W exists; give a new WORKDIR"
	mkdir -p "$W/root" "$W/fixture" || die "mkdir $W"
	tar -xzf "$1" -C "$W/root" || die "cannot unpack $1"
	export W
	BISCUIT_CHROOT_STAGE=setup unshare --mount --propagation private -- /bin/sh "$SELF"
	rc=$?
	if [ "$rc" = 0 ]; then
		BISCUIT_CHROOT_STAGE=run unshare --net --mount --propagation private -- /bin/sh "$SELF"
		rc=$?
	fi
	# The namespaces' mounts ended with them. Never remove a tree that still
	# has something mounted below it (a bound /dev above all).
	if grep -q " $W/" /proc/mounts; then
		echo "something is still mounted under $W; not removing it" >&2
		exit 3
	fi
	if [ "${KEEP:-0}" = 1 ]; then
		echo "kept $W"
	else
		rm -rf "$W"
	fi
	exit "$rc"
	;;
setup)
	R=$W/root
	MIRROR=${ALPINE_MIRROR:-https://dl-cdn.alpinelinux.org/alpine}
	BRANCH=${ALPINE_BRANCH:-edge}
	mount_root
	cp /etc/resolv.conf "$R/etc/resolv.conf" || die "resolv.conf"
	printf '%s/%s/main\n%s/%s/community\n' "$MIRROR" "$BRANCH" "$MIRROR" "$BRANCH" \
		> "$R/etc/apk/repositories"
	# shellcheck disable=SC2086
	chroot "$R" /sbin/apk add --no-cache --quiet $PKGS || die "apk add failed"
	echo "versions:"
	chroot "$R" /sbin/apk info -v 2>/dev/null |
		grep -E '^(openssh-server-pam|openssh-client[a-z-]*|openssh-server-common|openssh-keygen|linux-pam|busybox)-[0-9]' |
		sed 's/^/  /'
	# The device's layout, where the minirootfs or newer packages differ:
	# - /lib is a link to usr/lib on the device (postmarketOS merges /usr), so
	#   apply_pam_lockout finds /lib/security/pam_faillock.so there; here /lib
	#   may be a directory, with linux-pam's modules in /usr/lib/security only.
	# - the device's openssh-server-pam (10.5_p1) ships the stock PAM file as
	#   /etc/pam.d/sshd; from 10.6_p2 it is /usr/lib/pam.d/sshd, same content.
	#   Case 11 replaces the stock file as the device has it.
	if [ ! -e "$R/lib/security" ] && [ -d "$R/usr/lib/security" ]; then
		ln -s ../usr/lib/security "$R/lib/security" || die "link /lib/security"
		echo "layout: /lib/security -> ../usr/lib/security (on the device /lib -> usr/lib)"
	fi
	[ -e "$R/lib/security/pam_faillock.so" ] || die "no /lib/security/pam_faillock.so in the chroot"
	if [ ! -e "$R/etc/pam.d/sshd" ] && [ -f "$R/usr/lib/pam.d/sshd" ]; then
		mkdir -p "$R/etc/pam.d" && cp -p "$R/usr/lib/pam.d/sshd" "$R/etc/pam.d/sshd" ||
			die "copy /usr/lib/pam.d/sshd to /etc/pam.d/sshd"
		echo "layout: /etc/pam.d/sshd from /usr/lib/pam.d/sshd (where the device's openssh-server-pam has it)"
	fi
	[ -f "$R/etc/pam.d/sshd" ] || die "no stock PAM file for sshd in the chroot"
	echo "stock /etc/pam.d/sshd: sha256 $(sha256sum < "$R/etc/pam.d/sshd" | cut -d' ' -f1)"
	exit 0
	;;
run) ;;
*) die "unknown stage" ;;
esac

# --- the cases, in private mount and network namespaces ----------------------
R=$W/root
FX=$W/fixture
fails=0
gate=FAIL
pass() { echo "PASS $1"; }
fail() { echo "FAIL $1"; fails=$((fails + 1)); }
record() { echo "RECORD $1"; }
in_root() { chroot "$R" /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root "$@"; }

mount_root
ip link set lo up || die "lo up"
for a in 192.0.2.1 192.0.2.10 198.51.100.10 198.51.100.11 198.51.100.12; do
	ip addr add "$a/32" dev lo || die "address $a"
done

# The package's files, with the test settings.
CONF=$R/etc/ssh/sshd_config.d/40-biscuit.conf
mkdir -p "$R/etc/ssh/sshd_config.d"
sed -e 's/ max:1800$/ max:30/' \
	-e 's#^PerSourcePenaltyExemptList .*#PerSourcePenaltyExemptList 192.0.2.0/24#' \
	"$PKG/biscuit-sshd.conf" > "$CONF"
grep -qx 'PerSourcePenalties authfail:30 invaliduser:60 max:30' "$CONF" &&
	grep -qx 'PerSourcePenaltyExemptList 192.0.2.0/24' "$CONF" ||
	die "40-biscuit.conf did not take the test settings"
# As postmarketOS's 50-postmarketos-ui-policy.conf on the device.
printf 'UsePAM yes\n' > "$R/etc/ssh/sshd_config.d/50-postmarketos-ui-policy.conf"
grep -q '^Include /etc/ssh/sshd_config.d/\*.conf' "$R/etc/ssh/sshd_config" ||
	die "the chroot's sshd_config does not include sshd_config.d first"
mkdir -p "$R/root/fx"
sed -e 's/unlock_time=600/unlock_time=20/' -e 's/fail_interval=900/fail_interval=60/' \
	"$PKG/biscuit-pam-sshd" > "$R/root/fx/pam-sshd"
[ "$(grep -c 'fail_interval=60 unlock_time=20$' "$R/root/fx/pam-sshd")" = 2 ] ||
	die "the PAM file did not take the test settings"
cp "$PKG/biscuit-firstboot.initd" "$R/root/fx/biscuit-firstboot.initd"

# Case 11 on the real stock file: install the lockout as the device does.
cp "$R/etc/pam.d/sshd" "$FX/pam-sshd.stock" || die "no stock /etc/pam.d/sshd in the chroot"
cat > "$R/root/fx/install.sh" <<'EOF'
. /root/fx/biscuit-firstboot.initd
_log() { echo "log: $*"; }
PAM_SSHD_NEW=/root/fx/pam-sshd
set -e
apply_pam_lockout
EOF
in_root /bin/sh /root/fx/install.sh > "$FX/install.out" 2>&1
irc=$?
if [ "$irc" = 0 ] && cmp -s "$R/etc/pam.d/sshd" "$R/root/fx/pam-sshd" &&
   cmp -s "$R/etc/pam.d/sshd.biscuit-orig" "$FX/pam-sshd.stock" &&
   grep -q 'lockout installed' "$FX/install.out"; then
	pass "11 apply_pam_lockout replaced Alpine's stock /etc/pam.d/sshd and kept it as .biscuit-orig"
else
	fail "11 apply_pam_lockout on Alpine's stock file (rc $irc): $(cat "$FX/install.out")"
fi

# Accounts. The password is made here and kept only in the fixture.
PW=$(tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 20)
[ ${#PW} = 20 ] || die "no test password"
printf '%s' "$PW" > "$R/root/fx/pw.right"
printf '%s' "not-$PW" > "$R/root/fx/pw.wrong"
: > "$R/root/fx/pw.empty"
cp "$R/root/fx/pw.right" "$FX/password"
in_root adduser -D -s /bin/sh tuser >/dev/null 2>&1 || die "adduser tuser"
in_root adduser -D -s /bin/sh euser >/dev/null 2>&1 || die "adduser euser"
printf 'tuser:%s\nroot:%s\n' "$PW" "$PW" | in_root chpasswd >/dev/null 2>&1 || die "chpasswd"
in_root passwd -d euser >/dev/null 2>&1 || die "passwd -d euser"
in_root ssh-keygen -q -A || die "host keys"
for k in key bad1 bad2 bad3 bad4 bad5 bad6; do
	in_root ssh-keygen -q -t ed25519 -N '' -C "biscuit-test-$k" -f "/root/fx/$k" || die "key $k"
done
mkdir -p "$R/home/tuser/.ssh"
cp "$R/root/fx/key.pub" "$R/home/tuser/.ssh/authorized_keys"
in_root chown -R tuser:tuser /home/tuser/.ssh
chmod 700 "$R/home/tuser/.ssh"
chmod 600 "$R/home/tuser/.ssh/authorized_keys"
cp "$R/root/fx/key" "$R/root/fx/key.pub" "$FX/"
printf '#!/bin/sh\ncat "$TEST_PWFILE"\n' > "$R/root/fx/askpass"
chmod 755 "$R/root/fx/askpass"

[ ! -e "$R/run/faillock" ] && pass "/run/faillock absent at the start" ||
	fail "/run/faillock exists at the start"
if in_root /usr/sbin/sshd.pam -t > "$FX/sshd-t.out" 2>&1; then
	pass "sshd.pam -t accepts the configuration"
else
	fail "sshd.pam -t: $(cat "$FX/sshd-t.out")"
fi
# The shipped 40-biscuit.conf as it is: parsed, and its per-source values in
# effect. Then back to the test settings for the cases.
cp "$CONF" "$FX/40-biscuit.conf.test"
cp "$PKG/biscuit-sshd.conf" "$CONF"
if in_root /usr/sbin/sshd.pam -t > "$FX/sshd-t-shipped.out" 2>&1; then
	pass "sshd.pam -t accepts the shipped 40-biscuit.conf unchanged"
else
	fail "sshd.pam -t on the shipped 40-biscuit.conf: $(cat "$FX/sshd-t-shipped.out")"
fi
shipped=$(in_root /usr/sbin/sshd.pam -T -C user=tuser,host=h,addr=198.51.100.10,laddr=192.0.2.1 2>/dev/null |
	grep -i '^persource')
record "shipped per-source settings: $(echo "$shipped" | tr '\n' ';')"
echo "$shipped" | grep -iq '^persourcepenalties .*authfail:30' &&
	echo "$shipped" | grep -iq '^persourcemaxstartups 8' &&
	pass "the shipped per-source values are in effect" ||
	fail "the shipped per-source values are not in effect"
cp "$FX/40-biscuit.conf.test" "$CONF"
in_root /usr/sbin/sshd.pam -T -C user=tuser,host=h,addr=198.51.100.10,laddr=192.0.2.1 2>/dev/null |
	grep -i '^persource' | sed 's/^/  /'

# Started with chroot itself in the background, not through in_root: a
# function in the background is a subshell, $! would be that subshell, and
# sshd would outlive the test (and keep this namespace's mounts alive).
# chroot and env exec, so $! is sshd.
chroot "$R" /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root \
	/usr/sbin/sshd.pam -D -p 2222 -o ListenAddress=127.0.0.1 -o ListenAddress=192.0.2.1 \
	-E /tmp/sshd.log &
SSHD=$!
stop_sshd() { kill "$SSHD" 2>/dev/null; wait "$SSHD" 2>/dev/null; }
trap stop_sshd EXIT

# --- clients -------------------------------------------------------------
COMMON="-n -p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5"

# pw SRC DEST USER PWFILE PROMPTS: a password login; status in $?, the
# client's messages in $FX/err.
pw() {
	# shellcheck disable=SC2086
	chroot "$R" /usr/bin/env -i PATH=/usr/bin:/bin HOME=/root TEST_PWFILE="/root/fx/$4" \
		SSH_ASKPASS=/root/fx/askpass SSH_ASKPASS_REQUIRE=force DISPLAY=:0 \
		/usr/bin/ssh $COMMON -b "$1" -o PreferredAuthentications=password \
		-o PubkeyAuthentication=no -o NumberOfPasswordPrompts="$5" "$3@$2" true \
		< /dev/null > /dev/null 2> "$FX/err"
}
# key SRC DEST [KEYS...]: a key login (the right key by default).
key() {
	_src=$1 _dst=$2
	shift 2
	[ $# -eq 0 ] && set -- key
	_ids=""
	for _k in "$@"; do _ids="$_ids -i /root/fx/$_k"; done
	# shellcheck disable=SC2086
	chroot "$R" /usr/bin/env -i PATH=/usr/bin:/bin HOME=/root \
		/usr/bin/ssh $COMMON -b "$_src" -o BatchMode=yes -o IdentitiesOnly=yes \
		-o PreferredAuthentications=publickey $_ids "tuser@$_dst" true \
		< /dev/null > /dev/null 2> "$FX/err"
}
denied() { grep -q 'Permission denied' "$FX/err"; }
refused() { grep -qiE 'kex_exchange_identification|connection closed|connection reset|banner exchange' "$FX/err"; }
reset_count() { in_root faillock --user tuser --reset >/dev/null 2>&1; }
count() { in_root faillock --user tuser 2>/dev/null | grep -c ' V$'; }
EX=192.0.2.10     # on the exempt list
SV=192.0.2.1      # sshd's address on the namespace's loopback

i=0
while ! key "$EX" "$SV"; do
	i=$((i + 1))
	[ "$i" -ge 20 ] && die "sshd did not come up: $(cat "$FX/err"; tail -5 "$R/tmp/sshd.log")"
	sleep 0.5
done
reset_count

# 1. Ten wrong passwords over five connections; then the right one fails.
ok=1
for c in 1 2 3 4 5; do
	if pw "$EX" "$SV" tuser pw.wrong 2 || ! denied; then ok=0; fi
done
[ "$ok" = 1 ] && pass "1a ten wrong passwords over five connections refused" ||
	fail "1a wrong passwords not refused as expected: $(cat "$FX/err")"
record "1 faillock after ten: $(count) valid failures"
if pw "$EX" "$SV" tuser pw.right 1; then
	fail "1 the right password works after ten failures (no lock)"
else
	pass "1 the right password is refused after ten failures"
fi
[ -d "$R/run/faillock" ] && pass "/run/faillock created by the module" ||
	fail "/run/faillock not created"

# 2. THE KEY-LOGIN CHECK: a key login while locked.
if key "$EX" "$SV"; then
	gate=PASS
	pass "2 KEY-LOGIN CHECK: key login works while password logins are locked"
else
	fail "2 KEY-LOGIN CHECK: key login refused while locked: $(cat "$FX/err")"
fi

# 3. After the key login, the right password. Whether a key login clears the
#    count depends on the Linux-PAM build (some skip the reset when no
#    authentication ran in the same session): recorded, and checked only for
#    consistency with what faillock says.
left=$(count)
if pw "$EX" "$SV" tuser pw.right 1; then
	record "3 after the key login the right password works (count was $left)"
	[ "$left" = 0 ] && pass "3 consistent: count cleared, password works" ||
		fail "3 password works although faillock still shows $left failures"
else
	record "3 after the key login the right password is still refused (count $left): the key login did not clear the count"
	[ "$left" -ge 10 ] && pass "3 consistent: count kept, password locked until unlock_time" ||
		fail "3 password refused although faillock shows only $left failures"
fi

# 4. After 20 s with no failures, the right password works.
sleep 22
if pw "$EX" "$SV" tuser pw.right 1; then
	pass "4 the right password works after unlock_time"
else
	fail "4 the right password still refused after unlock_time"
fi

# 5. Wrong passwords for a user that does not exist: no file for that name;
#    the real user's right password still works.
reset_count
for c in 1 2 3 4 5 6; do pw "$EX" "$SV" nosuchuser pw.wrong 2; done
[ ! -e "$R/run/faillock/nosuchuser" ] && pass "5 no tally file for an unknown user" ||
	fail "5 a tally file exists for an unknown user"
record "5 /run/faillock holds: $(ls "$R/run/faillock" | tr '\n' ' ')"
pw "$EX" "$SV" tuser pw.right 1 && pass "5 the real user's right password still works" ||
	fail "5 the real user's right password refused after unknown-user failures"

# 6. One wrong password on a clean state is counted.
reset_count
pw "$EX" "$SV" tuser pw.wrong 1
[ "$(count)" = 1 ] && pass "6 one wrong password counted (faillock shows 1)" ||
	fail "6 faillock shows $(count) after one wrong password"

# 7. Nine wrong, then right: works, count reset.
reset_count
for c in 1 2 3; do pw "$EX" "$SV" tuser pw.wrong 3; done
record "7 count after nine: $(count)"
if pw "$EX" "$SV" tuser pw.right 1; then
	pass "7 nine wrong then right: works"
	[ "$(count)" = 0 ] && pass "7 count reset after the right password" ||
		fail "7 count $(count) after the right password"
else
	fail "7 nine wrong then right: refused"
fi

# 8. root with its password: refused (PermitRootLogin prohibit-password).
pw "$EX" "$SV" root pw.right 1 && fail "8 root signed in with a password" ||
	pass "8 root with its password refused"

# 9. A user with an empty password, with our file and with the stock one.
pw "$EX" "$SV" euser pw.empty 1
r_ours=$?
cp "$FX/pam-sshd.stock" "$R/etc/pam.d/sshd"
pw "$EX" "$SV" euser pw.empty 1
r_stock=$?
cp "$R/root/fx/pam-sshd" "$R/etc/pam.d/sshd"
record "9 empty password: exit $r_ours with our file, $r_stock with the stock file (0 = signed in)"
[ "$r_ours" = "$r_stock" ] && pass "9 empty password behaves as with the stock file" ||
	fail "9 empty password: ours $r_ours, stock $r_stock"

# 10. Per-source limits. a) 127.0.0.1 is not exempt: connections of six wrong
#     passwords until the next one is refused (authfail:30 against the default
#     min:15: after the first; sshd has no exemption for loopback).
reset_count
n=0
refused_after=""
while [ "$n" -lt 6 ]; do
	pw 127.0.0.1 127.0.0.1 tuser pw.wrong 6
	if refused; then refused_after=$n; break; fi
	n=$((n + 1))
done
reset_count
if [ -n "$refused_after" ]; then
	pass "10a 127.0.0.1 refused after $refused_after failed connection(s) of six wrong passwords"
	pw 127.0.0.1 127.0.0.1 tuser pw.right 1
	refused && pass "10a refused within 5 s even with the right password" ||
		record "10a the next connection was not refused (penalty already over?)"
else
	fail "10a 127.0.0.1 never refused after six failed connections"
fi
# The exempt address, after all the failures above, is never refused.
key "$EX" "$SV" && pass "10a the exempt address is still accepted" ||
	fail "10a the exempt address was refused: $(cat "$FX/err")"

# b) 6 and 12 parallel key logins from one address. Six must all succeed.
#    PerSourceMaxStartups 8 lets at most 8 connections from one address be
#    unauthenticated at a time, so of 12 started together some may be
#    refused: recorded, not failed.
for n in 6 12; do
	rm -f "$FX"/par.*
	j=0
	while [ "$j" -lt "$n" ]; do
		( key 198.51.100.10 "$SV" 2>/dev/null; echo "$?" > "$FX/par.$j" ) &
		j=$((j + 1))
	done
	wait_for=0
	while [ "$(ls "$FX"/par.* 2>/dev/null | wc -l)" -lt "$n" ] && [ "$wait_for" -lt 60 ]; do
		sleep 1
		wait_for=$((wait_for + 1))
	done
	okn=$(cat "$FX"/par.* 2>/dev/null | grep -cx 0)
	if [ "$okn" = "$n" ]; then
		pass "10b $n parallel key logins from one address all succeed"
	elif [ "$n" -gt 8 ]; then
		record "10b $okn of $n parallel key logins succeeded (PerSourceMaxStartups 8)"
	else
		fail "10b only $okn of $n parallel key logins succeeded"
	fi
done

# c) Seven keys whose last is right: record how long the address is
#    refused after "Too many authentication failures".
key 198.51.100.11 "$SV" bad1 bad2 bad3 bad4 bad5 bad6 key
r7=$?
record "10c seven keys, last right: exit $r7, client said: $(tr '\n' ' ' < "$FX/err")"
t=0
while ! key 198.51.100.11 "$SV"; do
	t=$((t + 1))
	[ "$t" -ge 60 ] && break
	sleep 1
done
record "10c afterwards the address was refused for about $t s (cap 60 s; test max:30)"

# --- summary ---------------------------------------------------------------
stop_sshd
trap - EXIT
echo
echo "KEY-LOGIN CHECK (case 2): $gate"
if [ "$fails" -gt 0 ]; then
	echo "$fails check(s) FAILED. sshd log, last lines:"
	tail -40 "$R/tmp/sshd.log" | sed 's/^/  /'
fi
[ "$gate" = PASS ] || exit 2
[ "$fails" = 0 ] || exit 1
exit 0
