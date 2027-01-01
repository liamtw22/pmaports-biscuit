#!/bin/sh
# Host test of start_pre() in biscuit-dsp.initd: every step of it is bounded in
# time, and the EQ and Level derivation (biscuit_eq.py --apply) can neither hang
# it nor fail it. Not packaged.
#
#     dash tools/tests/test-dsp-initd.sh dash
#     busybox sh tools/tests/test-dsp-initd.sh "busybox sh"
#
# The argument is the shell the init script is read by. Needs a Linux host (or
# WSL); installs nothing; refuses to run as root; runs no sudo. DSP_INITD=<path>
# runs the cases against another copy of the init script (for example the one at
# the cut point, where the apply has no time limit and the hung case does not
# end). Why it matters: biscuit-voice-assistant needs biscuit-dsp, OpenRC starts
# "local" after that service, and the Wi-Fi start is a local.d script, so a
# start_pre that never returns would hold the Wi-Fi back.
#
# The installed script has its paths written in, and a time limit of 20 s, so
# the test reads a copy made by sed that swaps the apply script and the
# snd-aloop directory for paths in a temporary tree and the limit for one
# second (the same copy trick as test-als-initd.sh). Stubs, first in PATH and
# checked before every case: python3 (a shell script whose behaviour comes from
# $MODE) and checkpath, and sleep (a shell function, so the 10 s snd-aloop wait
# is counted, not waited); modprobe is also stubbed, but busybox sh runs its own
# applet first, which as a non-root user only fails. ewarn and eerror write to a file.
# The cases:
#   the apply succeeds                  no warning, start_pre returns 0
#   the apply fails (exit 1)            one warning, start_pre returns 0
#   the apply never returns             cut after the limit, one warning,
#                                       start_pre returns 0 within a few seconds
#   the apply script is missing         not called, no warning, returns 0
#   snd-aloop never loads               ten waits at most, an error, returns 1
#   the time limit                      is 20 s in the shipped script, and only
#                                       the apply call has it
# and, when a busybox with a timeout applet is installed, the hung case again
# with that applet as the timeout command (the Echo's own).
# Prints PASS or FAIL per check; exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
PKG=$HERE/../../device/testing/device-amazon-biscuit
INITD=${DSP_INITD:-$PKG/biscuit-dsp.initd}
[ -f "$INITD" ] || { echo "no $INITD" >&2; exit 2; }
[ "$(id -u)" = 0 ] && { echo "refusing to run as root" >&2; exit 2; }
SH=${1:-sh}

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
trap 'exit 130' INT TERM

FAILED=0
check() {
	# check DESCRIPTION CONDITION-COMMAND...
	_d=$1
	shift
	if "$@"; then
		echo "PASS: $_d"
	else
		echo "FAIL: $_d"
		FAILED=1
	fi
}

mkdir "$T/bin"

# The copy with its paths moved and the limit cut to one second.
sed -e "s|/usr/bin/biscuit_eq.py|$T/apply/biscuit_eq.py|g" \
	-e "s|/proc/asound/Loopback|$T/loopback|g" \
	-e "s|timeout 20 |timeout 1 |" "$INITD" > "$T/initd"

no_real_paths() {
	! grep -e '/usr/bin/biscuit_eq.py' -e '/proc/asound' "$T/initd" >/dev/null
}
check "no installed path is left in the copy" no_real_paths

shipped_limit() { grep -q 'timeout 20 python3 /usr/bin/biscuit_eq.py --apply' "$INITD"; }
check "the shipped apply call has a 20 s limit" shipped_limit

one_timeout() { [ "$(grep -c 'timeout ' "$INITD")" -ge 1 ] && grep 'timeout ' "$INITD" | grep -q 'biscuit_eq.py'; }
check "the limit is on the apply call" one_timeout

# The stubs.
cat > "$T/bin/python3" <<'EOF'
#!/bin/sh
echo "called $*" >> "$STUB_LOG"
case "$MODE" in
ok) exit 0 ;;
fail) exit 1 ;;
hang) exec sleep 60 ;;
esac
exit 3
EOF
cat > "$T/bin/checkpath" <<'EOF'
#!/bin/sh
exit 0
EOF
cat > "$T/bin/modprobe" <<'EOF'
#!/bin/sh
echo "modprobe $*" >> "$STUB_LOG"
exit 0
EOF
chmod +x "$T/bin/python3" "$T/bin/checkpath" "$T/bin/modprobe"

# The runner the shell under test reads.
cat > "$T/run.sh" <<EOF
ewarn() { echo "WARN: \$*" >> "$T/out"; }
eerror() { echo "ERROR: \$*" >> "$T/out"; }
sleep() { echo "sleep \$*" >> "$T/out"; }
. "$T/initd"
start_pre
echo "rc=\$?" >> "$T/out"
EOF

syntax_ok() { $SH -n "$1"; }
check "the init script reads in $SH" syntax_ok "$INITD"
check "the moved copy reads in $SH" syntax_ok "$T/initd"

resolves() {
	# resolves NAME PATH-DIR: NAME is found in PATH-DIR first
	[ "$( PATH="$2:$PATH"; command -v "$1" )" = "$2/$1" ]
}
# modprobe is left out: busybox sh runs its own applet before it looks in PATH
# (as it does for timeout), and an unprivileged modprobe applet only fails.
stubs_first() {
	resolves python3 "$T/bin" && resolves checkpath "$T/bin"
}
check "the stubs come first in PATH" stubs_first

fresh() {
	rm -rf "$T/apply" "$T/loopback" "$T/out" "$T/log"
	mkdir "$T/apply" "$T/loopback"
	: > "$T/apply/biscuit_eq.py"
	: > "$T/out"
	: > "$T/log"
}
START=0
run() {
	# run MODE [PATH-PREFIX]
	START=$(date +%s)
	MODE=$1 STUB_LOG="$T/log" PATH="${2:+$2:}$T/bin:$PATH" $SH "$T/run.sh" 2>"$T/err"
	STOP=$(date +%s)
}
count() { grep -c "^$1" "$T/out"; }
called() { grep -q '^called ' "$T/log"; }
not_called() { ! called; }
none_of() { [ "$(count "$1")" = 0 ]; }
one_of() { [ "$(count "$1")" = 1 ]; }
returned() { grep -q "^rc=$1\$" "$T/out"; }
quick() { [ $((STOP - START)) -le "$1" ]; }

fresh
run ok
check "apply ok: it is called with --apply" grep -q '^called .*--apply$' "$T/log"
check "apply ok: no warning" none_of WARN
check "apply ok: start_pre returns 0" returned 0

fresh
run fail
check "apply fails: one warning" one_of WARN
check "apply fails: start_pre returns 0" returned 0

fresh
run hang
check "apply hangs: it was called" called
check "apply hangs: start_pre returns within 8 s" quick 8
check "apply hangs: one warning" one_of WARN
check "apply hangs: start_pre returns 0" returned 0

fresh
rm -f "$T/apply/biscuit_eq.py"
run hang
check "apply script missing: not called" not_called
check "apply script missing: no warning" none_of WARN
check "apply script missing: start_pre returns 0" returned 0
check "apply script missing: quick" quick 3

fresh
rmdir "$T/loopback"
run ok
check "snd-aloop never loads: the wait is ten steps at most" \
	test "$(grep -c '^sleep' "$T/out")" -le 10
check "snd-aloop never loads: an error" one_of ERROR
check "snd-aloop never loads: start_pre returns 1" returned 1
check "snd-aloop never loads: the apply is not reached" not_called

# The Echo's timeout is busybox's. Use that applet when this host has it.
if command -v busybox >/dev/null 2>&1 && busybox --list 2>/dev/null | grep -qx timeout; then
	mkdir "$T/bb"
	ln -s "$(command -v busybox)" "$T/bb/timeout"
	fresh
	run hang "$T/bb"
	is_busybox_timeout() { ( PATH="$T/bb:$PATH"; timeout --help 2>&1 | grep -q BusyBox ); }
	check "the timeout used is busybox's" is_busybox_timeout
	check "busybox timeout: the hung apply was called" called
	check "busybox timeout: start_pre returns within 8 s" quick 8
	check "busybox timeout: one warning" one_of WARN
	check "busybox timeout: start_pre returns 0" returned 0
else
	echo "SKIP: no busybox with a timeout applet"
fi

[ "$FAILED" = 0 ] && echo "all checks passed" || echo "SOME CHECKS FAILED"
exit "$FAILED"
