#!/bin/sh
# Host test of how biscuit-firstboot installs the SSH password lockout
# (apply_pam_lockout in biscuit-firstboot.initd, the file biscuit-pam-sshd):
# it replaces /etc/pam.d/sshd only while that is openssh-server-pam's stock
# file or an earlier copy of ours, keeps the stock file as .biscuit-orig, keeps
# an owner's own edit, does nothing without pam_faillock, and never fails.
# Case 11 of test-pam-faillock-chroot.sh, in more corners. Not packaged.
#
#     busybox sh tools/tests/test-pam-lockout.sh
#     dash tools/tests/test-pam-lockout.sh dash
#
# The argument is the shell the init script's functions run under (the shell
# running this file by default: busybox ash when started with busybox, else
# sh). The functions are sourced from the init script with _log replaced and
# the three paths pointed into a temporary directory. Needs a Linux host (or
# WSL); installs nothing and refuses to run as root.
#
# That the PAM stack itself behaves (password locked, key still accepted) is
# tested in a chroot by test-pam-faillock-chroot.sh, not here.
# Prints PASS or FAIL per check; exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
PKG=$HERE/../../device/testing/device-amazon-biscuit
INITD=$PKG/biscuit-firstboot.initd
OURS=$PKG/biscuit-pam-sshd
for f in "$INITD" "$OURS"; do
	[ -f "$f" ] || { echo "no $f" >&2; exit 2; }
done
[ "$(id -u)" = 0 ] && { echo "refusing to run as root" >&2; exit 2; }

if [ -n "${1:-}" ]; then
	JOB_SH=$1
elif [ -n "${BB_ASH_VERSION:-}" ] || case "$(readlink /proc/$$/exe 2>/dev/null)" in *busybox*) true ;; *) false ;; esac; then
	JOB_SH="busybox sh"
else
	JOB_SH=sh
fi

T=$(mktemp -d)
mkdir -p "$T/fx"
trap 'rm -rf "$T"' EXIT
fails=0
pass() { echo "PASS $1"; }
fail() { echo "FAIL $1"; fails=$((fails + 1)); }
check() { # description command...
	_d=$1
	shift
	if "$@"; then pass "$_d"; else fail "$_d"; fi
}

# openssh-server-pam's /etc/pam.d/sshd, as on the Echo (10.5_p1-r1).
cat > "$T/fx/stock" <<'EOF'
#%PAM-1.0

auth      include   base-auth
account   include   base-account
password  include   base-password
session   include   base-session
EOF
# An owner's own edit: no base-auth include, not ours.
cat > "$T/fx/edited" <<'EOF'
#%PAM-1.0
auth      required  pam_unix.so
account   include   base-account
password  include   base-password
session   include   base-session
EOF
# An earlier release of ours: the marker line, different content.
{ sed -n '1,3p' "$OURS"; echo "auth required pam_unix.so"; } > "$T/fx/older"

# The runner: the init script's functions, _log into the case's log, the
# paths into the case's tree, then apply_pam_lockout under set -e.
cat > "$T/run.sh" <<'EOF'
. "$INITD"
_log() { echo "$*" >> "$C/log"; }
PAM_SSHD_NEW=$C/usr/share/biscuit/pam-sshd
PAM_SSHD=$C/etc/pam.d/sshd
PAM_FAILLOCK=$C/lib/security/pam_faillock.so
set -e
apply_pam_lockout
echo "returned $?" >> "$C/out"
EOF

# new_case NAME [STOCKFILE|-] [module|nomodule] [ours|noours]
new_case() {
	C=$T/$1
	mkdir -p "$C/etc/pam.d" "$C/usr/share/biscuit" "$C/lib/security"
	[ "${2:--}" != - ] && cp "$2" "$C/etc/pam.d/sshd" && chmod 644 "$C/etc/pam.d/sshd"
	[ "${3:-module}" = module ] && : > "$C/lib/security/pam_faillock.so"
	[ "${4:-ours}" = ours ] && cp "$OURS" "$C/usr/share/biscuit/pam-sshd"
	: > "$C/log"
	: > "$C/out"
}
run_case() {
	INITD=$INITD C=$C $JOB_SH "$T/run.sh"
	echo "$?" > "$C/rc"
}
rc0() { [ "$(cat "$C/rc")" = 0 ] && grep -qx 'returned 0' "$C/out"; }
same() { cmp -s "$1" "$2"; }
loglines() { [ "$(wc -l < "$C/log" | tr -d ' ')" = "$1" ]; }
mode644() { [ "$(ls -l "$1" | cut -c1-10)" = "-rw-r--r--" ]; }

# 1. The stock file: replaced, kept as .biscuit-orig.
new_case stock "$T/fx/stock"
run_case
check "stock: exit 0 under set -e" rc0
check "stock: replaced by ours" same "$C/etc/pam.d/sshd" "$OURS"
check "stock: mode 644" mode644 "$C/etc/pam.d/sshd"
check "stock: kept as .biscuit-orig" same "$C/etc/pam.d/sshd.biscuit-orig" "$T/fx/stock"
check "stock: one log line, installed" loglines 1
check "stock: log says installed" grep -q 'lockout installed' "$C/log"
check "stock: no .tmp left" test ! -e "$C/etc/pam.d/sshd.tmp"
# Again, as at the next boot: nothing to do.
: > "$C/log"
: > "$C/out"
run_case
check "stock, second run: exit 0" rc0
check "stock, second run: unchanged" same "$C/etc/pam.d/sshd" "$OURS"
check "stock, second run: .biscuit-orig still the stock file" same "$C/etc/pam.d/sshd.biscuit-orig" "$T/fx/stock"
check "stock, second run: no log line" loglines 0

# 2. Ours already: unchanged, no backup made, nothing logged.
new_case ours "$OURS"
run_case
check "ours: exit 0 under set -e" rc0
check "ours: unchanged" same "$C/etc/pam.d/sshd" "$OURS"
check "ours: no .biscuit-orig" test ! -e "$C/etc/pam.d/sshd.biscuit-orig"
check "ours: no log line" loglines 0

# 3. Edited by hand: unchanged, one log line.
new_case edited "$T/fx/edited"
run_case
check "edited: exit 0 under set -e" rc0
check "edited: unchanged" same "$C/etc/pam.d/sshd" "$T/fx/edited"
check "edited: no .biscuit-orig" test ! -e "$C/etc/pam.d/sshd.biscuit-orig"
check "edited: one log line" loglines 1
check "edited: log says changed by hand" grep -q 'changed by hand' "$C/log"

# 4. Missing: created, no backup.
new_case missing -
run_case
check "missing: exit 0 under set -e" rc0
check "missing: created as ours" same "$C/etc/pam.d/sshd" "$OURS"
check "missing: mode 644" mode644 "$C/etc/pam.d/sshd"
check "missing: no .biscuit-orig" test ! -e "$C/etc/pam.d/sshd.biscuit-orig"
check "missing: one log line" loglines 1

# 5. No pam_faillock.so: unchanged, nothing logged.
new_case nomodule "$T/fx/stock" nomodule
run_case
check "no module: exit 0 under set -e" rc0
check "no module: unchanged" same "$C/etc/pam.d/sshd" "$T/fx/stock"
check "no module: no .biscuit-orig" test ! -e "$C/etc/pam.d/sshd.biscuit-orig"
check "no module: no log line" loglines 0

# 6. The package's copy missing: unchanged.
new_case noours "$T/fx/stock" module noours
run_case
check "no package copy: exit 0 under set -e" rc0
check "no package copy: unchanged" same "$C/etc/pam.d/sshd" "$T/fx/stock"
check "no package copy: no log line" loglines 0

# 7. An earlier copy of ours: replaced; an existing .biscuit-orig is kept.
new_case older "$T/fx/older"
cp "$T/fx/stock" "$C/etc/pam.d/sshd.biscuit-orig"
run_case
check "older ours: exit 0 under set -e" rc0
check "older ours: replaced by ours" same "$C/etc/pam.d/sshd" "$OURS"
check "older ours: .biscuit-orig still the stock file" same "$C/etc/pam.d/sshd.biscuit-orig" "$T/fx/stock"

# 8. /etc/pam.d not writable: unchanged, FAILED logged, still returns 0
#    (run without set -e here: the backup copy is the last command of its
#    list and fails too, which set -e would turn into an exit).
new_case readonly "$T/fx/stock"
chmod 555 "$C/etc/pam.d"
sed 's/^set -e$//' "$T/run.sh" > "$T/run-noe.sh"
INITD=$INITD C=$C $JOB_SH "$T/run-noe.sh"
echo "$?" > "$C/rc"
chmod 755 "$C/etc/pam.d"
check "not writable: returns 0" rc0
check "not writable: unchanged" same "$C/etc/pam.d/sshd" "$T/fx/stock"
check "not writable: FAILED logged" grep -q 'FAILED to install' "$C/log"
check "not writable: no .tmp left" test ! -e "$C/etc/pam.d/sshd.tmp"

# 9. Called first, at boot and by sshpolicy (which setup, the settings page
#    and the post-upgrade run).
cat > "$T/order.sh" <<'EOF'
. "$INITD"
apply_pam_lockout() { printf 'pam '; }
retire_default_account() { printf 'retire '; }
apply_ssh_policy() { printf 'ssh '; }
start; echo
sshpolicy; echo
EOF
INITD=$INITD $JOB_SH "$T/order.sh" > "$T/order.out"
check "start: lockout first" grep -qx 'pam retire ssh ' "$T/order.out"
check "sshpolicy: lockout first" grep -qx 'pam ssh ' "$T/order.out"

# 10. The shipped file: our marker (so an update can replace it), no base-auth
#     include (so it is never taken for the stock file), and the stack.
check "ours: marker line" grep -q '^# Installed by device-amazon-biscuit' "$OURS"
check "ours: no base-auth include" sh -c "! grep -q '^auth[[:space:]]*include[[:space:]]*base-auth' '$OURS'"
check "ours: preauth fail-safe" grep -qx 'auth      \[success=ok auth_err=die default=ignore\]  pam_faillock.so preauth deny=10 fail_interval=900 unlock_time=600' "$OURS"
check "ours: pam_unix sufficient" grep -qx 'auth      sufficient                                pam_unix.so nullok' "$OURS"
check "ours: authfail" grep -qx 'auth      \[default=die\]                             pam_faillock.so authfail deny=10 fail_interval=900 unlock_time=600' "$OURS"
check "ours: account fail-safe" grep -qx 'account   \[success=ok default=ignore\]               pam_faillock.so' "$OURS"
check "ours: LF only" sh -c "! grep -q \"\$(printf '\\r')\" '$OURS'"

echo
if [ "$fails" -gt 0 ]; then
	echo "$fails check(s) FAILED (shell: $JOB_SH)"
	exit 1
fi
echo "all checks passed (shell: $JOB_SH)"
