#!/bin/sh
# Host test of biscuit-antenna, the Wi-Fi antenna switch helper: the choice
# and its default, the chip found by its label, the hold by one gpioset
# process and the record of it, a second apply that requests nothing while
# the holder lives and requests again once it has gone, every failure (tools
# missing, no chip, gpioset failing or hanging, an unknown word) ending 0 with
# one line in time, gpioget only for "off", status that requests nothing, the
# boot guard (counted once per boot, one boot-ok watcher, not selected at 3),
# and try, keep, revert and the timed revert with a fake clock, refused while
# a Wi-Fi change runs or waits; the setting auto: biscuit-antenna-auto started
# once, ended with what it runs before anything else moves the switch, its
# record in status, and one run of the real script with made-up signals that
# follow the pads (its rules: test-antenna-auto.sh). Not packaged.
#
#     dash tools/tests/test-antenna.sh dash
#     busybox sh tools/tests/test-antenna.sh "busybox sh"
#
# The argument is the shell the helper runs under (sh by default). The helper
# is copied with its paths moved into a temporary directory per case (sed) and
# its time limits shortened; gpiodetect, gpioset, gpioget and gpioinfo are
# fakes that act like libgpiod 2 on one pin controller (a held line is busy for
# a second request; gpioset -z leaves a holder process named gpioset), and
# timeout, setsid, sleep and sync are fakes that log what they are asked
# (timeout then runs the real one). The holder search reads the host's real
# /proc. Needs a Linux host (or WSL); installs nothing, refuses to run as root,
# never calls sudo. Prints PASS or FAIL per check; exits 1 if any failed.

HERE=$(cd "$(dirname "$0")" && pwd)
PKG=$HERE/../../device/testing/device-amazon-biscuit
ANT=$PKG/biscuit-antenna
[ -f "$ANT" ] || { echo "no $ANT" >&2; exit 2; }
[ "$(id -u)" = 0 ] && { echo "refusing to run as root" >&2; exit 2; }
JOB_SH=${1:-sh}
for t in gpiodetect gpioset gpioget gpioinfo; do
	command -v "$t" >/dev/null 2>&1 && { echo "this host has a real $t; refusing" >&2; exit 2; }
done

T=$(mktemp -d)
T_ALL=$T
cleanup() {
	for f in "$T"/holders.all "$T"/watchers.all "$T"/others.all; do
		[ -f "$f" ] || continue
		while read -r p; do kill "$p" 2>/dev/null; done < "$f"
	done
	rm -rf "$T"
}
trap cleanup EXIT
fails=0
passes=0
pass() { echo "PASS $1"; passes=$((passes + 1)); }
fail() { echo "FAIL $1"; fails=$((fails + 1)); }
check() { # DESCRIPTION COMMAND...
	_d=$1
	shift
	if "$@"; then pass "$_d"; else fail "$_d"; fi
}
nogrep() { ! grep "$@"; } # (check cannot run "!" itself)

case "$JOB_SH" in
busybox*)
	BB=""
	for d in $(printf '%s' "$PATH" | tr ':' ' '); do
		[ -x "$d/busybox" ] && { BB=$d/busybox; break; }
	done
	[ -n "$BB" ] || { echo "no busybox" >&2; exit 2; }
	mkdir -p "$T/bb"
	for t in cat grep mv rm tr flock; do
		# (Some busybox builds have no flock applet: the host's then.)
		"$BB" --list 2>/dev/null | grep -qx "$t" && ln -s "$BB" "$T/bb/$t"
	done
	BBPATH=$T/bb:
	REAL_SETSID="$BB setsid"
	REAL_TIMEOUT="$BB timeout" ;;
*)
	BBPATH=""
	REAL_SETSID=$(command -v setsid) || { echo "no setsid" >&2; exit 2; }
	REAL_TIMEOUT=$(command -v timeout) || { echo "no timeout" >&2; exit 2; } ;;
esac
SYSPATH=$PATH
export T_ALL REAL_TIMEOUT REAL_SETSID

# --- the fakes ---------------------------------------------------------------
# $FAKE is the case's state: calls (every call, with "yes" when it ran under
# the fake timeout), levels (what the pads were set to), held (the live
# holder's pid), detect (gpiodetect's answer), and flags that make a tool
# fail or hang.
mkdir -p "$T/bin"
cat > "$T/bin/gpiodetect" <<'EOF'
#!/bin/sh
echo "gpiodetect ${UNDER_TIMEOUT:-no} $*" >> "$FAKE/calls"
[ -f "$FAKE/slow_gpiodetect" ] && /bin/sleep "$(cat "$FAKE/slow_gpiodetect")"
[ -f "$FAKE/hang_gpiodetect" ] && exec /bin/sleep 60
[ -f "$FAKE/fail_gpiodetect" ] && exit 1
cat "$FAKE/detect"
EOF
cat > "$T/bin/gpioset" <<'EOF'
#!/bin/sh
echo "gpioset ${UNDER_TIMEOUT:-no} $*" >> "$FAKE/calls"
[ -f "$FAKE/hang_gpioset" ] && exec /bin/sleep 60
[ -f "$FAKE/fail_gpioset" ] && exit 1
if [ -f "$FAKE/held" ] && kill -0 "$(cat "$FAKE/held")" 2>/dev/null; then
	echo "BUSY gpioset" >> "$FAKE/calls"
	echo "gpioset: unable to request lines: Device or resource busy" >&2
	exit 1
fi
case " $* " in
*" -z "*) ;;
*) echo "NOT-DAEMON gpioset" >> "$FAKE/calls"; exit 1 ;;
esac
for a in "$@"; do
	case "$a" in 85=*|86=*) printf '%s ' "$a" ;; esac
done > "$FAKE/levels"
# The holder: a process named gpioset, as gpioset -z leaves one.
( while :; do /bin/sleep 0.2; done ) </dev/null >/dev/null 2>&1 &
echo $! > "$FAKE/held"
echo $! >> "$T_ALL/holders.all"
exit 0
EOF
cat > "$T/bin/gpioget" <<'EOF'
#!/bin/sh
echo "gpioget ${UNDER_TIMEOUT:-no} $*" >> "$FAKE/calls"
[ -f "$FAKE/hang_gpioget" ] && exec /bin/sleep 60
[ -f "$FAKE/fail_gpioget" ] && exit 1
if [ -f "$FAKE/held" ] && kill -0 "$(cat "$FAKE/held")" 2>/dev/null; then
	echo "BUSY gpioget" >> "$FAKE/calls"
	exit 1
fi
echo "input" > "$FAKE/levels"
echo '"85"=active "86"=active'
EOF
cat > "$T/bin/gpioinfo" <<'EOF'
#!/bin/sh
echo "gpioinfo ${UNDER_TIMEOUT:-no} $*" >> "$FAKE/calls"
if [ -f "$FAKE/held" ] && kill -0 "$(cat "$FAKE/held")" 2>/dev/null; then
	printf 'gpiochip0 85\tunnamed\toutput consumer="biscuit-antenna"\n'
	printf 'gpiochip0 86\tunnamed\toutput consumer="biscuit-antenna"\n'
else
	printf 'gpiochip0 85\tunnamed\tinput\ngpiochip0 86\tunnamed\tinput\n'
fi
EOF
cat > "$T/bin/timeout" <<'EOF'
#!/bin/sh
echo "timeout $*" >> "$FAKE/calls"
UNDER_TIMEOUT=yes
export UNDER_TIMEOUT
exec $REAL_TIMEOUT "$@"
EOF
cat > "$T/bin/setsid" <<'EOF'
#!/bin/sh
echo "setsid $*" >> "$FAKE/calls"
case "$*" in
*trial-watch*)
	if [ -f "$FAKE/run_watchers" ]; then
		echo $$ >> "$T_ALL/watchers.all"
		exec "$@"
	fi ;;
*boot-ok*)
	[ -f "$FAKE/run_bootok" ] && exec "$@" ;;
*biscuit-antenna-auto*)
	# For real: it leads a process group of its own, which its end needs.
	echo $$ >> "$T_ALL/others.all"
	exec $REAL_SETSID "$@" ;;
esac
exit 0
EOF
cat > "$T/bin/sleep" <<'EOF'
#!/bin/sh
echo "$*" >> "$FAKE/sleeps"
/bin/sleep 0.02
EOF
cat > "$T/bin/sync" <<'EOF'
#!/bin/sh
echo "sync" >> "$FAKE/calls"
EOF
chmod +x "$T"/bin/*

# --- the helper, its paths moved ------------------------------------------------
# mkcopy NAME [SED-EXPR...]: $T/NAME, with the case's tree (${FX}) for its
# files, the fake clock, the wrapper as SELF and short limits.
mkcopy() {
	_name=$1
	shift
	sed \
		-e 's#=/opt/persist/#=${FX}/persist/#' \
		-e 's#=/run/#=${FX}/run/#' \
		-e 's#=/etc/wpa_supplicant/#=${FX}/etc/wpa_supplicant/#' \
		-e 's#^UPTIME=/proc/uptime$#UPTIME=${FX}/proc/uptime#' \
		-e 's#^ROAM_PARAM=/proc/net/wlan/roam_param$#ROAM_PARAM=${FX}/proc/roam_param#' \
		-e 's#^SELF=.*#SELF=${ANTW}#' \
		-e 's#^AUTO=.*#AUTO=${FX}/libexec/biscuit-antenna-auto#' \
		-e 's#^CALL_LIMIT=10$#CALL_LIMIT=2#' \
		-e 's#^POLL_S=1$#POLL_S=0.05#' \
		"$@" "$ANT" > "$T/$_name"
	if grep -E '^[A-Z_0-9]+=/(opt|run|etc)/' "$T/$_name" >/dev/null; then
		echo "the copy $_name still names a real path" >&2
		exit 2
	fi
	for p in 'CHOICE_FILE=${FX}/persist/antenna' 'STARTING=${FX}/persist/antenna.starting' \
		'STATE=${FX}/run/biscuit-antenna.state' 'TRIAL=${FX}/run/biscuit-antenna.trial' \
		'COUNTED=${FX}/run/biscuit-antenna.counted' 'SELF=${ANTW}' \
		'AUTO_PID=${FX}/run/biscuit-antenna.auto.pid' 'AUTO_STATE=${FX}/run/biscuit-antenna.auto' \
		'AUTO_LOST=${FX}/persist/antenna.auto' \
		'WIFI_RUNDIR=${FX}/run/biscuit-wifi' 'SETUP_LOCK=${FX}/run/biscuit-setup.lock' \
		'WIFI_TRIAL_MARK=${FX}/persist/wifi-trial'; do
		grep -qxF "$p" "$T/$_name" || { echo "copy $_name: missing $p" >&2; exit 2; }
	done
	grep -qE '^CALL_LIMIT=[23]$' "$T/$_name" || { echo "copy $_name: CALL_LIMIT not shortened" >&2; exit 2; }
}
mkcopy antenna
# On the host's real clock, for the time budget.
mkcopy antenna-clock -e 's#^UPTIME=${FX}/proc/uptime$#UPTIME=/proc/uptime#' \
	-e 's#^CALL_LIMIT=2$#CALL_LIMIT=3#' -e 's#^APPLY_LIMIT=18$#APPLY_LIMIT=4#'
grep -qx 'UPTIME=/proc/uptime' "$T/antenna-clock" || { echo "clock copy wrong" >&2; exit 2; }

# The wrapper: the copy under the shell being tested.
WRAP=no
cat > "$T/wrap" <<EOF
#!/bin/sh
if [ "\$WRAP" = yes ]; then
	exec $JOB_SH -c ". '\$FX/fakefns.sh'; . '$T/\$ANTCOPY'" biscuit-antenna "\$@"
fi
exec $JOB_SH "$T/\$ANTCOPY" "\$@"
EOF
chmod +x "$T/wrap"
ANTW=$T/wrap
export ANTW

# --- cases ----------------------------------------------------------------------
N=0
DETECT_DEFAULT='gpiochip0 [1000b000.pinctrl] (155 lines)
gpiochip1 [0-0018] (8 lines)
gpiochip2 [2-0018] (8 lines)'
newcase() {
	N=$((N + 1))
	FX=$T/case$N
	FAKE=$FX/fake
	mkdir -p "$FAKE" "$FX/persist" "$FX/run" "$FX/proc" "$FX/etc/wpa_supplicant" "$FX/bin"
	cp "$T"/bin/* "$FX/bin/"
	printf '%s\n' "$DETECT_DEFAULT" > "$FAKE/detect"
	echo "100.25 50.00" > "$FX/proc/uptime"
	printf 'rssiRangeHi:-60\nrssiRangeMed:-67\nrssiRangeLo:-70\npref5GhzHi:20\npref5GhzMed:15\npref5GhzLow:3\nroaming_enable: true\nRcpiAdjustStep: 10\n' \
		> "$FX/proc/roam_param"
	: > "$FAKE/calls"
	: > "$FAKE/sleeps"
	ANTCOPY=antenna
	export FX FAKE ANTCOPY
}
# A fresh boot: /run empty, every holder of the case gone (the pads keep
# their level, as on the Echo).
reboot_case() {
	stop_holder
	rm -rf "$FX/run"
	mkdir -p "$FX/run"
}
stop_holder() {
	if [ -f "$FAKE/held" ]; then
		kill "$(cat "$FAKE/held")" 2>/dev/null
		rm -f "$FAKE/held"
	fi
}
fakefns() {
	for f in "$FX"/bin/*; do
		case "${f##*/}" in
		# (Only ever started with "&": its pid must be the program's.)
		setsid) echo "setsid() { exec \"$f\" \"\$@\"; }" ;;
		*) echo "${f##*/}() { \"$f\" \"\$@\"; }" ;;
		esac
	done > "$FX/fakefns.sh"
}
# ant VERB [ARG]: the helper, its output in $FX/out, its status in RC, its
# time in centiseconds in CS.
cs_now() {
	read -r _u _r < /proc/uptime
	echo "${_u%.*}${_u#*.}"
}
ant() {
	[ "$WRAP" = yes ] && fakefns
	_t0=$(cs_now)
	env PATH="$FX/bin:$BBPATH$SYSPATH" WRAP="$WRAP" "$ANTW" "$@" > "$FX/out" 2> "$FX/err"
	RC=$?
	CS=$(($(cs_now) - _t0))
}
out_is() { [ "$(cat "$FX/out")" = "$1" ]; }
one_line() { [ "$(wc -l < "$FX/out" | tr -d ' ')" = 1 ]; }
calls() { grep -c -- "^$1 " "$FAKE/calls"; }
called_with() { grep -qF -- "$1" "$FAKE/calls"; }
not_called() { ! grep -q -- "^$1 " "$FAKE/calls"; }
levels_are() { [ "$(cat "$FAKE/levels" 2>/dev/null)" = "$1" ]; }
state_has() { grep -qx -- "$1" "$FX/run/biscuit-antenna.state"; }
absent() { [ ! -e "$1" ]; }
file_is() { [ "$(cat "$1" 2>/dev/null)" = "$2" ]; }
all_under_timeout() { ! grep -qE '^gpio[a-z]+ no ' "$FAKE/calls"; }
no_long_sleep() { # no sleep in the case's log longer than 0.2 s
	! grep -vxE '0(\.[0-9]+)?' "$FAKE/sleeps" | grep -q . &&
		! awk '$1 > 0.2 { bad = 1 } END { exit !bad }' "$FAKE/sleeps"
}
limits_ok() { # every timeout given at most $1 seconds
	! awk -v m="$1" '$1 == "timeout" && $2 + 0 > m + 0 { bad = 1 } END { exit !bad }' "$FAKE/calls"
}
holder_alive() { [ -f "$FAKE/held" ] && kill -0 "$(cat "$FAKE/held")" 2>/dev/null; }
pid_is_holder() {
	_sp=$(sed -n 's/^pid=//p' "$FX/run/biscuit-antenna.state")
	[ -n "$_sp" ] && [ "$_sp" = "$(cat "$FAKE/held")" ]
}
wait_for() { # SECONDS COMMAND...: true once COMMAND is, polling
	_w=$(($1 * 20))
	shift
	while [ "$_w" -gt 0 ]; do
		"$@" && return 0
		/bin/sleep 0.05
		_w=$((_w - 1))
	done
	return 1
}

# Does the shell under test find the fakes, or its own applets?
newcase
_found=$(env PATH="$FX/bin:$BBPATH$SYSPATH" $JOB_SH -c 'command -v timeout; command -v setsid; command -v sleep; command -v sync' | tr '\n' ' ')
if [ "$_found" != "$FX/bin/timeout $FX/bin/setsid $FX/bin/sleep $FX/bin/sync " ]; then
	case "$JOB_SH" in
	busybox*) ;;
	*) echo "the shell under test does not find the fakes first" >&2; exit 2 ;;
	esac
	WRAP=yes
	echo "note: $JOB_SH prefers its own applets; the fakes are shell functions here"
fi

# --- 0. the file itself ------------------------------------------------------------
check "syntax ($JOB_SH -n)" $JOB_SH -n "$ANT"
check "no CR bytes in the helper" [ "$(tr -cd '\r' < "$ANT" | wc -c | tr -d ' ')" = 0 ]
check "no CR bytes in this test" [ "$(tr -cd '\r' < "$0" | wc -c | tr -d ' ')" = 0 ]
check "shipped: every call at most 10 s (CALL_LIMIT=10)" grep -qx 'CALL_LIMIT=10' "$ANT"
check "shipped: apply's budget under 20 s with the clock's second (APPLY_LIMIT=18)" grep -qx 'APPLY_LIMIT=18' "$ANT"
check "shipped: three starts, five minutes, 90 s trial" sh -c \
	'grep -qx GUARD_LIMIT=3 "$1" && grep -qx BOOT_OK_S=300 "$1" && grep -qx TRIAL_S=90 "$1"' _ "$ANT"
check "shipped: the chip by its label, lines 85 and 86, consumer biscuit-antenna" sh -c \
	'grep -qx CHIP_LABEL=1000b000.pinctrl "$1" && grep -qx LINE_1=85 "$1" && grep -qx LINE_2=86 "$1" && grep -qx CONSUMER=biscuit-antenna "$1"' _ "$ANT"
check "every gpio tool is run through tcall" sh -c \
	'! grep -v "^[[:space:]]*#" "$1" | grep -E "(^|[;&|(]|then|else|do)[[:space:]]*gpio(detect|set|get|info) " | grep -q .' _ "$ANT"
check "gpioget appears in exactly one call (off)" [ "$(grep -v '^[[:space:]]*#' "$ANT" | grep -c 'tcall gpioget')" = 1 ]
check "a call nothing reads has its output sent to /dev/null (mv, rm, sync, sleep 0.1)" sh -c \
	'! grep -v "^[[:space:]]*#" "$1" | grep -E "tcall (mv|rm|sync) |^[[:space:]]+sleep 0\.1 " | grep -v ">/dev/null 2>&1" | grep -q .' _ "$ANT"
check "no sudo" sh -c '! grep -v "^[[:space:]]*#" "$1" | grep -qw sudo' _ "$ANT"
check "no sleep longer than 0.2 s outside the detached waits" sh -c \
	'! grep -v "^[[:space:]]*#" "$1" | grep -oE "sleep [0-9.\$\"A-Z_]+" | grep -vxE "sleep 0\.1|sleep \"\\\$POLL_S\"|sleep \\\$BOOT_OK_S" | grep -q .' _ "$ANT"

# --- 1. the default: Automatic, Antenna A first --------------------------------------------------
newcase
ant apply
check "1: exit 0" [ "$RC" = 0 ]
check "1: one line: applied a" out_is "antenna: applied a (automatic)"
check "1: nothing on stderr" [ ! -s "$FX/err" ]
check "1: gpioset once" [ "$(calls gpioset)" = 1 ]
check "1: on the chip with the label, consumer biscuit-antenna, held, 85 high and 86 low" \
	called_with "gpioset yes -c gpiochip0 -C biscuit-antenna -z 85=1 86=0"
check "1: the pads" levels_are "85=1 86=0 "
check "1: no gpioget" not_called gpioget
check "1: every gpio call under timeout" all_under_timeout
check "1: no timeout over the limit" limits_ok 2
check "1: the record: choice a, chip, a time" sh -c \
	'grep -qx choice=a "$1" && grep -qx chip=gpiochip0 "$1" && grep -qx "time=100" "$1"' _ "$FX/run/biscuit-antenna.state"
check "1: the record names the live holder" pid_is_holder
check "1: the holder lives" holder_alive
check "1: the start is counted" file_is "$FX/persist/antenna.starting" 1
check "1: one boot-ok watcher, detached, after 300 s" [ "$(grep -c '^setsid sh -c sleep 300; exec .* boot-ok$' "$FAKE/calls")" = 1 ]
check "1: the persist file is not written" absent "$FX/persist/antenna"
check "1: no sleep over 0.2 s" no_long_sleep

# --- 2. apply again in the same boot: one hold ----------------------------------------
ant apply
ant apply
check "2: applied a again, twice" out_is "antenna: applied a (automatic)"
check "2: exit 0" [ "$RC" = 0 ]
check "2: still one gpioset in three applies" [ "$(calls gpioset)" = 1 ]
check "2: counted once in three applies" file_is "$FX/persist/antenna.starting" 1
check "2: one boot-ok watcher in three applies" [ "$(grep -c 'boot-ok$' "$FAKE/calls")" = 1 ]
check "2: no gpiodetect on the re-apply" [ "$(calls gpiodetect)" = 1 ]

# --- 3. a dead holder is requested again -----------------------------------------------
stop_holder
ant apply
check "3: applied a" out_is "antenna: applied a (automatic)"
check "3: gpioset a second time" [ "$(calls gpioset)" = 2 ]
check "3: the record names the new holder" pid_is_holder
check "3: still counted once" file_is "$FX/persist/antenna.starting" 1

# --- 3b. a record whose pid is not a live gpioset is not a hold ------------------------------
# The fast path asks holder_ok: the process is named gpioset, alive, and not a
# zombie. A pid that was reused by another process, or a holder that has
# ended and is not yet reaped, must be requested again.
newcase
ant apply
stop_holder
/bin/sleep 30 </dev/null >/dev/null 2>&1 &
_other=$!
echo "$_other" >> "$T/others.all"
sed "s/^pid=.*/pid=$_other/" "$FX/run/biscuit-antenna.state" > "$FX/state.new" &&
	cat "$FX/state.new" > "$FX/run/biscuit-antenna.state"
check "3b: the record names a live process that is not gpioset" sh -c \
	'kill -0 "$1" && [ "$(cat /proc/$1/comm)" != gpioset ]' _ "$_other"
ant apply
check "3b: another process's pid: applied a" out_is "antenna: applied a (automatic)"
check "3b: another process's pid: gpioset requested again" [ "$(calls gpioset)" = 2 ]
check "3b: another process's pid: the record names the new holder" pid_is_holder
check "3b: another process's pid: that process is left alone" kill -0 "$_other"
newcase
ant apply
stop_holder
mkdir -p "$FX/zbin"
cat > "$FX/zbin/gpioset" <<'EOF'
#!/bin/sh
( : ) &
echo $! > "$1"
exec /bin/sleep 30
EOF
chmod +x "$FX/zbin/gpioset"
"$FX/zbin/gpioset" "$FX/zpid" </dev/null >/dev/null 2>&1 &
echo $! >> "$T/others.all"
wait_for 3 test -s "$FX/zpid"
_z=$(cat "$FX/zpid" 2>/dev/null)
check "3b: a gpioset that has ended and is not reaped (zombie, comm gpioset)" \
	wait_for 3 sh -c 'grep -q ") Z " "/proc/$1/stat" && [ "$(cat /proc/$1/comm)" = gpioset ]' _ "$_z"
sed "s/^pid=.*/pid=$_z/" "$FX/run/biscuit-antenna.state" > "$FX/state.new" &&
	cat "$FX/state.new" > "$FX/run/biscuit-antenna.state"
check "3b: kill -0 still says the zombie is there" kill -0 "$_z"
ant apply
check "3b: a zombie holder: applied a" out_is "antenna: applied a (automatic)"
check "3b: a zombie holder: gpioset requested again" [ "$(calls gpioset)" = 2 ]
check "3b: a zombie holder: the record names the new holder" pid_is_holder

# --- 4. Antenna B, and the words ---------------------------------------------------------
newcase
echo b > "$FX/persist/antenna"
ant apply
check "4: applied b" out_is "antenna: applied b"
check "4: 85 low, 86 high" called_with "-C biscuit-antenna -z 85=0 86=1"
for w in "B" "  b	" "OFF" " Off " "a" "A"; do
	newcase
	printf '%s\r\n' "$w" > "$FX/persist/antenna"
	ant apply
	case "$w" in
	*[bB]*) want="antenna: applied b" ;;
	*[oO]*) want="antenna: not selected (off)" ;;
	*) want="antenna: applied a" ;;
	esac
	check "4: the word '$w' (blanks, case and a CR ignored): $want" out_is "$want"
done
newcase
echo "antenna-b" > "$FX/persist/antenna"
ant apply
check "4: an unknown word: A, said once" out_is "antenna: applied a (unknown setting, default used)"
check "4: an unknown word: 85 high" called_with "-z 85=1 86=0"
check "4: the word is not repeated" nogrep -q antenna-b "$FX/out"
newcase
: > "$FX/persist/antenna"
ant apply
check "4: an empty file: A, said once" out_is "antenna: applied a (empty setting, default used)"
newcase
printf '\nb\n' > "$FX/persist/antenna"
ant apply
check "4: only the first line counts" out_is "antenna: applied a (empty setting, default used)"

# --- 5. off: one request as inputs, gpioget only here --------------------------------------
newcase
echo off > "$FX/persist/antenna"
ant apply
check "5: not selected (off)" out_is "antenna: not selected (off)"
check "5: exit 0" [ "$RC" = 0 ]
check "5: gpioget once, the two lines" [ "$(calls gpioget)" = 1 ]
check "5: gpioget on the chip with the label" called_with "gpioget yes -c gpiochip0 -C biscuit-antenna 85 86"
check "5: no gpioset" not_called gpioset
check "5: the record: off" state_has choice=off
ant apply
check "5: again: no second gpioget" [ "$(calls gpioget)" = 1 ]
check "5: again: the same line" out_is "antenna: not selected (off)"

# --- 6. the chip by its label --------------------------------------------------------------
newcase
printf 'gpiochip0 [0-0018] (8 lines)\ngpiochip1 [2-0018] (8 lines)\ngpiochip3 [1000b000.pinctrl] (155 lines)\n' > "$FAKE/detect"
ant apply
check "6: the chip is the labelled one (gpiochip3)" called_with "gpioset yes -c gpiochip3 "
check "6: applied a" out_is "antenna: applied a (automatic)"
newcase
printf 'gpiochip0 [0-0018] (155 lines)\ngpiochip1 [mt8163-pinctrl] (155 lines)\n' > "$FAKE/detect"
ant apply
check "6: no chip with the label: the line" out_is "antenna: pin controller not found, switch left as found"
check "6: no chip with the label: exit 0" [ "$RC" = 0 ]
check "6: no chip with the label: no gpioset, never gpiochip0 by default" not_called gpioset
check "6: no chip with the label: no record" absent "$FX/run/biscuit-antenna.state"
newcase
printf 'gpiochip0 [1000b000.pinctrl] (80 lines)\n' > "$FAKE/detect"
ant apply
check "6: the label with 80 lines is refused" out_is "antenna: pin controller not found, switch left as found"
check "6: and nothing is set" not_called gpioset
newcase
printf 'gpiochip0 [1000b000.pinctrl] (86 lines)\ngpiochip5 [1000b000.pinctrl] (87 lines)\n' > "$FAKE/detect"
ant apply
check "6: 86 lines are too few, 87 are enough" called_with "gpioset yes -c gpiochip5 "

# --- 7. tools missing ------------------------------------------------------------------
for t in gpiodetect gpioset; do
	newcase
	rm "$FX/bin/$t"
	ant apply
	check "7: $t missing: the line" out_is "antenna: not selected (gpio tools missing)"
	check "7: $t missing: exit 0" [ "$RC" = 0 ]
	check "7: $t missing: no gpio call" [ "$(grep -c '^gpio' "$FAKE/calls")" = 0 ]
	check "7: $t missing: not 'pin controller not found'" nogrep -q "pin controller" "$FX/out"
done
newcase
echo off > "$FX/persist/antenna"
rm "$FX/bin/gpioget"
ant apply
check "7: gpioget missing for off: the line" out_is "antenna: not selected (gpio tools missing)"

# --- 8. failures and hangs: exit 0, one line, in time --------------------------------------
newcase
: > "$FAKE/fail_gpioset"
ant apply
check "8: gpioset fails: the line" out_is "antenna: not selected (gpioset failed, status 1)"
check "8: gpioset fails: exit 0" [ "$RC" = 0 ]
check "8: gpioset fails: no record" absent "$FX/run/biscuit-antenna.state"
newcase
: > "$FAKE/fail_gpiodetect"
ant apply
check "8: gpiodetect fails: the line" out_is "antenna: not selected (gpiodetect failed, status 1)"
check "8: gpiodetect fails: no gpioset" not_called gpioset
newcase
: > "$FAKE/hang_gpioset"
ant apply
check "8: gpioset hangs: the line" out_is "antenna: not selected (gpioset timed out)"
check "8: gpioset hangs: exit 0" [ "$RC" = 0 ]
check "8: gpioset hangs: ended by its limit (2 s), within 4 s" [ "$CS" -lt 400 ]
check "8: gpioset hangs: one line" one_line
newcase
: > "$FAKE/hang_gpiodetect"
ant apply
check "8: gpiodetect hangs: the line" out_is "antenna: not selected (gpiodetect timed out)"
check "8: gpiodetect hangs: within 4 s" [ "$CS" -lt 400 ]
newcase
echo off > "$FX/persist/antenna"
: > "$FAKE/hang_gpioget"
ant apply
check "8: gpioget hangs: the line" out_is "antenna: not selected (gpioget timed out)"
check "8: gpioget hangs: exit 0" [ "$RC" = 0 ]
# A call that ignores TERM (a sync stuck on slow storage) must not hold the
# pipe wifi.start reads the helper's line from, once the caller's timeout has
# ended the helper: the line is read through a pipe, here "| cat", with an
# outer 3 s limit as wifi.start's `timeout 20`. (With the host's own timeout:
# busybox's runs its own sync applet, not the stand-in below.)
_ST_TIMEOUT=$REAL_TIMEOUT
for _d in $(printf '%s' "$SYSPATH" | tr ':' ' '); do
	[ -x "$_d/timeout" ] && [ ! -L "$_d/timeout" ] && { REAL_TIMEOUT=$_d/timeout; break; }
done
export REAL_TIMEOUT
newcase
cat > "$FX/bin/sync" <<'EOF'
#!/bin/sh
trap '' TERM
echo "sync" >> "$FAKE/calls"
/bin/sleep 8
EOF
[ "$WRAP" = yes ] && fakefns
_t0=$(cs_now)
env PATH="$FX/bin:$BBPATH$SYSPATH" WRAP="$WRAP" $REAL_TIMEOUT 3 "$ANTW" apply 2> "$FX/err" | cat > "$FX/out"
CS=$(($(cs_now) - _t0))
REAL_TIMEOUT=$_ST_TIMEOUT
export REAL_TIMEOUT
check "8: a sync that ignores TERM: the stand-in ran (its own line in the log)" [ "$(grep -c '^sync$' "$FAKE/calls")" -ge 1 ]
check "8: a sync that ignores TERM: the pipe is free once the caller's limit (3 s) has ended the helper" [ "$CS" -lt 600 ]
# The budget, on the real clock: a slow first call shortens the next one's
# limit, and apply ends within its budget and the clock's second.
newcase
ANTCOPY=antenna-clock
echo 2.5 > "$FAKE/slow_gpiodetect"
: > "$FAKE/hang_gpioset"
ant apply
check "8: budget: gpioset's limit shortened below 3 s" sh -c \
	'grep "^timeout [0-9]* gpioset" "$1" | awk "{ exit !(\$2 < 3) }"' _ "$FAKE/calls"
check "8: budget: apply ends within APPLY_LIMIT (4 s) and a second" [ "$CS" -lt 500 ]
check "8: budget: the line" out_is "antenna: not selected (gpioset timed out)"
ANTCOPY=antenna

# --- 9. a to b, and back to off, with the holder alive ---------------------------------------
newcase
ant apply
_first=$(cat "$FAKE/held")
ant set b
check "9: set b: applied b" out_is "antenna: applied b"
check "9: set b: exit 0" [ "$RC" = 0 ]
check "9: set b: the old holder is stopped first (no busy request)" nogrep -q '^BUSY' "$FAKE/calls"
check "9: set b: the old holder is gone" sh -c '! kill -0 "$1" 2>/dev/null' _ "$_first"
check "9: set b: no gpioget between" not_called gpioget
check "9: set b: the pads" levels_are "85=0 86=1 "
check "9: set b: saved" file_is "$FX/persist/antenna" b
check "9: set b: the record" state_has choice=b
ant set off
check "9: set off: not selected (off)" out_is "antenna: not selected (off)"
check "9: set off: gpioget once, after the holder went" sh -c \
	'[ "$(grep -c "^gpioget " "$1")" = 1 ] && ! grep -q "^BUSY" "$1"' _ "$FAKE/calls"
check "9: set off: the pads as inputs" levels_are "input"
check "9: set off: saved" file_is "$FX/persist/antenna" off
ant set x
check "9: set x: usage, exit 2" [ "$RC" = 2 ]
check "9: set x: nothing saved" file_is "$FX/persist/antenna" off
check "9: set and try never touch the count" file_is "$FX/persist/antenna.starting" 1

# --- 10. status: requests nothing ------------------------------------------------------------
newcase
ant apply
: > "$FAKE/calls"
ant status
check "10: status: exit 0" [ "$RC" = 0 ]
check "10: status: no gpioset, no gpioget" sh -c '! grep -qE "^gpio(set|get) " "$1"' _ "$FAKE/calls"
for kv in setting=auto setting_file=none applied=a chip=gpiochip0 holder=running held=yes trial=none \
	boot_count=1 boot_limit=3 tools=ok "last=antenna: applied a (automatic)" "roam_5g=-60,-67,-70,20,15,3" applied_at=100; do
	check "10: status: $kv" grep -qxF -- "$kv" "$FX/out"
done
check "10: status: gpioinfo under timeout" called_with "gpioinfo yes -c gpiochip0 85 86"
stop_holder
ant status
check "10: status after the holder ended: holder=ended, held=no" sh -c \
	'grep -qx holder=ended "$1" && grep -qx held=no "$1"' _ "$FX/out"
printf 'rssiRangeHi: -65\nrssiRangeMed:\t-72 \nrssiRangeLo :-78\npref5GhzHi: 25\npref5GhzMed:20\npref5GhzLow:20\n' \
	> "$FX/proc/roam_param"
ant status
check "10: status: the roam values with blanks around the colon" grep -qx "roam_5g=-65,-72,-78,25,20,20" "$FX/out"
newcase
rm "$FX/proc/roam_param" "$FX/bin/gpioinfo"
ant status
check "10: status, nothing applied: applied=none, held=unknown, roam unreadable, tools missing" sh -c \
	'grep -qx applied=none "$1" && grep -qx held=unknown "$1" && grep -qx roam_5g=unreadable "$1" && grep -qx tools=missing "$1"' _ "$FX/out"
check "10: status, nothing applied: no gpio call at all" [ "$(grep -c '^gpio' "$FAKE/calls")" = 0 ]
check "10: status counts nothing" absent "$FX/persist/antenna.starting"

# --- 11. the boot guard -------------------------------------------------------------------------
newcase
ant apply
check "11: start 1: applied, count 1" sh -c '[ "$(cat "$1")" = "antenna: applied a (automatic)" ] && [ "$(cat "$2")" = 1 ]' \
	_ "$FX/out" "$FX/persist/antenna.starting"
reboot_case
ant apply
check "11: start 2 within five minutes: applied, count 2" sh -c \
	'[ "$(cat "$1")" = "antenna: applied a (automatic)" ] && [ "$(cat "$2")" = 2 ]' _ "$FX/out" "$FX/persist/antenna.starting"
reboot_case
: > "$FAKE/calls"
ant apply
check "11: start 3: not selected, said so" out_is "antenna: not selected (boot guard: the last 2 starts ended within five minutes)"
check "11: start 3: exit 0" [ "$RC" = 0 ]
check "11: start 3: count 3" file_is "$FX/persist/antenna.starting" 3
check "11: start 3: no gpio request" sh -c '! grep -qE "^gpio(set|get) " "$1"' _ "$FAKE/calls"
check "11: start 3: its boot-ok is still started" [ "$(grep -c 'boot-ok$' "$FAKE/calls")" = 1 ]
ant apply
check "11: start 3, a reload: the same line, not counted again" sh -c \
	'grep -q "boot guard" "$1" && [ "$(cat "$2")" = 3 ]' _ "$FX/out" "$FX/persist/antenna.starting"
check "11: start 3, a reload: says it briefly, the full line only once" out_is "antenna: not selected (boot guard)"
check "11: start 3, a reload: no gpio request" sh -c '! grep -qE "^gpio(set|get) " "$1"' _ "$FAKE/calls"
# boot-ok at 300 s clears the count, not the decision of this boot.
ant boot-ok
check "11: start 3, after boot-ok in the same boot: the count is gone" absent "$FX/persist/antenna.starting"
ant apply
check "11: start 3, after boot-ok in the same boot: still not selected" out_is "antenna: not selected (boot guard)"
check "11: start 3, after boot-ok in the same boot: no gpio request" sh -c '! grep -qE "^gpio(set|get) " "$1"' _ "$FAKE/calls"
check "11: start 3, after boot-ok in the same boot: not counted again" absent "$FX/persist/antenna.starting"
check "11: start 3: the pads were never held in this boot" absent "$FAKE/held"
# (The next start finds the count as the first three starts left it.)
echo 3 > "$FX/persist/antenna.starting"
# The start that stays up five minutes: boot-ok clears the count.
: > "$FAKE/run_bootok"
reboot_case
: > "$FAKE/calls"
ant apply
check "11: start 4: still not selected (count 4)" sh -c 'grep -q "boot guard: the last 3 starts" "$1"' _ "$FX/out"
check "11: start 4: its boot-ok clears the count" wait_for 5 absent "$FX/persist/antenna.starting"
rm -f "$FAKE/run_bootok"
reboot_case
: > "$FAKE/calls"
ant apply
check "11: start 5, after a start that stayed up: applied again, count 1" sh -c \
	'[ "$(cat "$1")" = "antenna: applied a (automatic)" ] && [ "$(cat "$2")" = 1 ]' _ "$FX/out" "$FX/persist/antenna.starting"
ant boot-ok
check "11: boot-ok by hand: exit 0, count gone" sh -c '[ "$1" = 0 ] && [ ! -e "$2" ]' _ "$RC" "$FX/persist/antenna.starting"
newcase
echo garbage > "$FX/persist/antenna.starting"
ant apply
check "11: an unreadable count starts again at 1" file_is "$FX/persist/antenna.starting" 1

# --- 12. try, keep, revert -----------------------------------------------------------------
newcase
ant apply
ant try b
check "12: try b: exit 0" [ "$RC" = 0 ]
check "12: try b: the line" out_is "antenna: trying b for 90 s; back to auto unless kept"
check "12: try b: applied now" levels_are "85=0 86=1 "
check "12: try b: the trial is recorded" sh -c \
	'grep -qx choice=b "$1" && grep -qx previous=auto "$1" && grep -qx deadline=190 "$1"' _ "$FX/run/biscuit-antenna.trial"
check "12: try b: the persist file is not written" absent "$FX/persist/antenna"
check "12: try b: one watcher, detached" [ "$(grep -c '^setsid .* trial-watch ' "$FAKE/calls")" = 1 ]
ant apply
check "12: a reload during the trial keeps b" out_is "antenna: applied b (on trial)"
check "12: and requests nothing" [ "$(calls gpioset)" = 2 ]
ant status
check "12: status during the trial" sh -c \
	'grep -qx trial=b "$1" && grep -qx trial_previous=auto "$1" && grep -qx trial_left=90 "$1"' _ "$FX/out"
ant keep
check "12: keep: exit 0, the line" sh -c '[ "$1" = 0 ] && [ "$(cat "$2")" = "antenna: kept b" ]' _ "$RC" "$FX/out"
check "12: keep: saved" file_is "$FX/persist/antenna" b
check "12: keep: the trial is gone" absent "$FX/run/biscuit-antenna.trial"
check "12: keep: no new request" [ "$(calls gpioset)" = 2 ]
ant keep
check "12: keep again: no trial, exit 1" sh -c '[ "$1" = 1 ] && [ "$(cat "$2")" = "antenna: no trial to keep" ]' _ "$RC" "$FX/out"
check "12: the count is not touched by try or keep" file_is "$FX/persist/antenna.starting" 1

newcase
ant apply
ant try off
check "12: try off: gpioget once" [ "$(calls gpioget)" = 1 ]
check "12: try off: the pads as inputs" levels_are "input"
ant revert
check "12: revert: back to auto" out_is "antenna: back to auto"
check "12: revert: exit 0" [ "$RC" = 0 ]
check "12: revert: the pads" levels_are "85=1 86=0 "
check "12: revert: the trial is gone" absent "$FX/run/biscuit-antenna.trial"
check "12: revert: nothing saved" absent "$FX/persist/antenna"
ant revert
check "12: revert again: no trial, exit 1" sh -c '[ "$1" = 1 ] && [ "$(cat "$2")" = "antenna: no trial to undo" ]' _ "$RC" "$FX/out"
ant try z
check "12: try z: usage, exit 2, no trial" sh -c '[ "$1" = 2 ] && [ ! -e "$2" ]' _ "$RC" "$FX/run/biscuit-antenna.trial"

newcase
ant apply
: > "$FAKE/fail_gpioset"
ant try b
check "12: try b with gpioset failing: exit 1" [ "$RC" = 1 ]
check "12: try b with gpioset failing: the line (going back failed too)" \
	out_is "antenna: not changed (gpioset failed, status 1); back to auto failed (gpioset failed, status 1)"
check "12: try b with gpioset failing: no trial left" absent "$FX/run/biscuit-antenna.trial"
rm -f "$FAKE/fail_gpioset"

# A restart in the middle of a trial: the saved choice.
newcase
ant apply
ant try b
reboot_case
: > "$FAKE/calls"
ant apply
check "12: a fresh /run after a trial: applied a" out_is "antenna: applied a (automatic)"
check "12: a fresh /run after a trial: the pads back at A" levels_are "85=1 86=0 "

# set during a trial ends it.
newcase
ant apply
ant try b
ant set b
check "12: set during a trial: applied b, saved, the trial gone" sh -c \
	'[ "$(cat "$1")" = "antenna: applied b" ] && [ "$(cat "$2")" = b ] && [ ! -e "$3" ]' \
	_ "$FX/out" "$FX/persist/antenna" "$FX/run/biscuit-antenna.trial"

# --- 13. the timed revert, on the fake clock ---------------------------------------------------
newcase
: > "$FAKE/run_watchers"
ant apply
ant try b
/bin/sleep 0.5
check "13: before the deadline: still on trial" sh -c '[ -e "$1" ] && [ "$(cat "$2")" = "85=0 86=1 " ]' \
	_ "$FX/run/biscuit-antenna.trial" "$FAKE/levels"
echo "189.99 1.00" > "$FX/proc/uptime"
/bin/sleep 0.3
check "13: one second before the deadline: still on trial" [ -e "$FX/run/biscuit-antenna.trial" ]
echo "190.00 1.00" > "$FX/proc/uptime"
check "13: at the deadline: the trial ends" wait_for 5 absent "$FX/run/biscuit-antenna.trial"
check "13: back at A" wait_for 3 levels_are "85=1 86=0 "
check "13: nothing saved" absent "$FX/persist/antenna"
check "13: the last line says so" wait_for 3 grep -qx "antenna: back to auto (the trial ended without keep)" "$FX/run/biscuit-antenna.last"

newcase
: > "$FAKE/run_watchers"
echo b > "$FX/persist/antenna"
ant apply
ant try a
/bin/sleep 0.3
ant keep
check "13: kept before the deadline: exit 0" [ "$RC" = 0 ]
echo "500.00 1.00" > "$FX/proc/uptime"
/bin/sleep 1
check "13: kept: the deadline passes and nothing changes" sh -c \
	'[ "$(cat "$1")" = "85=1 86=0 " ] && [ "$(cat "$2")" = a ]' _ "$FAKE/levels" "$FX/persist/antenna"
check "13: kept: the watcher has ended" sh -c \
	'for p in $(cat "$1"); do kill -0 "$p" 2>/dev/null && exit 1; done; exit 0' _ "$T/watchers.all"

# A newer trial is not ended by the older one's watcher.
newcase
: > "$FAKE/run_watchers"
ant apply
ant try b
echo "150.00 1.00" > "$FX/proc/uptime"
ant try off
echo "195.00 1.00" > "$FX/proc/uptime"
/bin/sleep 1
check "13: a second try: the first watcher leaves it" sh -c \
	'[ -e "$1" ] && grep -qx choice=off "$1" && [ "$(cat "$2")" = input ]' _ "$FX/run/biscuit-antenna.trial" "$FAKE/levels"
echo "240.00 1.00" > "$FX/proc/uptime"
check "13: a second try: its own watcher ends it at its own deadline" wait_for 5 absent "$FX/run/biscuit-antenna.trial"
check "13: back at A" wait_for 3 levels_are "85=1 86=0 "

# --- 14. try refused while a Wi-Fi change runs or waits -----------------------------------------
refused_with() { # DESCRIPTION SETUP (evaluated after newcase, so $FX is the case's)
	_rd=$1
	newcase
	ant apply
	eval "$2"
	: > "$FAKE/calls"
	ant try b
	check "14: $_rd: exit 3" [ "$RC" = 3 ]
	check "14: $_rd: the line" out_is "antenna: refused (a Wi-Fi change is running or waiting)"
	check "14: $_rd: no request, no watcher" sh -c '! grep -qE "^(gpio(set|get)|setsid) " "$1"' _ "$FAKE/calls"
	check "14: $_rd: no trial left" absent "$FX/run/biscuit-antenna.trial"
	check "14: $_rd: still A" levels_are "85=1 86=0 "
}
refused_with "set-up running" 'mkdir "$FX/run/biscuit-setup.lock"'
refused_with "a kept network file (change pending)" 'touch "$FX/etc/wpa_supplicant/wpa_supplicant.conf.prev"'
refused_with "a change waiting for the restart" 'printf "page\naction=join\n" > "$FX/persist/wifi-trial"'
refused_with "a failed trial's restart on its way" 'touch "$FX/run/wifi-trial.restart"'
refused_with "a restart needed" 'echo "the network did not come back" > "$FX/run/wifi-restart-needed"'
refused_with "the page's change job running" \
	'mkdir -p "$FX/run/biscuit-wifi" && echo "{\"id\": \"x\", \"state\": \"running\"}" > "$FX/run/biscuit-wifi/change"'
start_lock() {
	mkdir -p "$FX/run/biscuit-wifi"
	: > "$FX/run/biscuit-wifi/lock"
	flock -x "$FX/run/biscuit-wifi/lock" /bin/sleep 20 &
	echo $! >> "$T/others.all"
	echo $! > "$FAKE/lockpid"
	/bin/sleep 0.3
}
refused_with "the change lock held" start_lock
[ -f "$FAKE/lockpid" ] && kill "$(cat "$FAKE/lockpid")" 2>/dev/null
start_guard() {
	sh -c '/bin/sleep 20; :' wifi.start &
	echo $! >> "$T/others.all"
	echo $! > "$FX/run/wifi-trial.active"
	/bin/sleep 0.2
}
refused_with "wifi.start trying a network" start_guard
newcase
ant apply
sh -c '/bin/sleep 20; :' other &
echo $! >> "$T/others.all"
echo $! > "$FX/run/wifi-trial.active"
mkdir -p "$FX/run/biscuit-wifi"
echo '{"id": "x", "state": "done"}' > "$FX/run/biscuit-wifi/change"
: > "$FX/run/biscuit-wifi/lock"
ant try b
check "14: a guard of another process, a finished job, a free lock: not refused" [ "$RC" = 0 ]
ant revert
# A flock that cannot run counts as none; one that answers 1 as a held lock.
printf '#!/bin/sh\necho "flock $*" >> "$FAKE/calls"\nexit 127\n' > "$FX/bin/flock"
chmod +x "$FX/bin/flock"
ant try b
check "14: flock cannot run (127): not refused" [ "$RC" = 0 ]
ant revert
printf '#!/bin/sh\necho "flock $*" >> "$FAKE/calls"\nexit 1\n' > "$FX/bin/flock"
ant try b
check "14: flock answers 1: refused" [ "$RC" = 3 ]
rm -f "$FX/bin/flock"

# --- 16. the setting auto: who starts and ends biscuit-antenna-auto --------------------------------
# A stand-in that records its start and end and a child of its own.
standin() {
	mkdir -p "$FX/libexec"
	cat > "$FX/libexec/biscuit-antenna-auto" <<'EOF'
#!/bin/sh
echo start >> "$FAKE/auto"
trap 'echo end >> "$FAKE/auto"; exit 0' TERM
printf 'state=watching\nantenna=a\nsignal=-73\nhold=sound\nlooks=2\nchanges=1\nresult=no_gain\nresult_at=40\nnext_at=160\nlost=1\n' \
	> "$FX/run/biscuit-antenna.auto"
/bin/sleep 60 &
echo $! > "$FAKE/autochild"
: > "$FAKE/autoready"
while :; do /bin/sleep 0.05; done
EOF
	chmod +x "$FX/libexec/biscuit-antenna-auto"
}
auto_events() { [ "$(tr '\n' ' ' < "$FAKE/auto" 2>/dev/null)" = "$1" ]; }
auto_pid() { cat "$FX/run/biscuit-antenna.auto.pid" 2>/dev/null; }
auto_runs() { kill -0 "$(auto_pid)" 2>/dev/null; }
auto_up() { wait_for 5 test -e "$FAKE/autoready" && rm -f "$FAKE/autoready"; }
newcase
standin
echo auto > "$FX/persist/antenna"
ant apply
check "16: apply with auto: Antenna A, the line" out_is "antenna: applied a (automatic)"
check "16: the pads" levels_are "85=1 86=0 "
check "16: started, detached" sh -c 'grep -q "^setsid .*/biscuit-antenna-auto$" "$1"' _ "$FAKE/calls"
auto_up
check "16: its pid is recorded, and it leads its own process group" sh -c \
	'[ -n "$1" ] && [ "$(sed "s/.*) //" "/proc/$1/stat" | cut -d" " -f3)" = "$1" ]' _ "$(auto_pid)"
ant status
for kv in setting=auto setting_file=ok applied=a auto=watching auto_signal=-73 auto_hold=sound auto_looks=2 \
	auto_changes=1 auto_lost=1 auto_result=no_gain auto_ago=60 auto_next=60; do
	check "16: status: $kv" grep -qxF -- "$kv" "$FX/out"
done
_child=$(cat "$FAKE/autochild")
ant apply
check "16: a second apply: one end, a new start" wait_for 5 auto_events "start end start "
check "16: a second apply: what the first one ran is ended with it" sh -c '! kill -0 "$1" 2>/dev/null' _ "$_child"
check "16: a second apply: the switch is not requested again" [ "$(calls gpioset)" = 1 ]
auto_up
ant pick b
check "16: pick b: selected, not saved, still running" sh -c \
	'[ "$1" = 0 ] && [ "$(cat "$2")" = "85=0 86=1 " ] && [ "$(cat "$3")" = auto ]' _ "$RC" "$FAKE/levels" "$FX/persist/antenna"
check "16: pick b: it still runs" auto_runs
ant apply
check "16: a driver reload while on B: Antenna A again" levels_are "85=1 86=0 "
auto_up
ant pick off
check "16: pick off: usage, exit 2" [ "$RC" = 2 ]
ant wifi-busy
check "16: wifi-busy: 1 with no change" [ "$RC" = 1 ]
mkdir "$FX/run/biscuit-setup.lock"
ant wifi-busy
check "16: wifi-busy: 0 during set-up" [ "$RC" = 0 ]
: > "$FAKE/auto"
ant try b
check "16: a refused trial leaves it running" sh -c '[ "$1" = 3 ] && [ ! -s "$2" ]' _ "$RC" "$FAKE/auto"
rmdir "$FX/run/biscuit-setup.lock"
ant try b
check "16: try b: the line" out_is "antenna: trying b for 90 s; back to auto unless kept"
check "16: try b: it is ended first" auto_events "end "
ant pick a
check "16: pick during a trial: refused, nothing moved" sh -c '[ "$1" = 3 ] && [ "$(cat "$2")" = "85=0 86=1 " ]' _ "$RC" "$FAKE/levels"
ant apply
check "16: a driver reload during the trial: b, and not started" sh -c \
	'[ "$(cat "$1")" = "antenna: applied b (on trial)" ] && [ "$(cat "$2")" = end ]' _ "$FX/out" "$FAKE/auto"
ant status
check "16: status during the trial: previous auto, not running" sh -c \
	'grep -qx trial_previous=auto "$1" && grep -qx auto=none "$1"' _ "$FX/out"
ant revert
check "16: revert: the line, Antenna A, started again" sh -c \
	'[ "$(cat "$1")" = "antenna: back to auto" ] && [ "$(cat "$2")" = "85=1 86=0 " ]' _ "$FX/out" "$FAKE/levels"
check "16: revert: started again" wait_for 5 auto_events "end start "
auto_up
ant try b
ant keep
check "16: keep: b is the setting, nothing runs" sh -c '[ "$(cat "$1")" = b ] && [ ! -e "$2" ]' _ \
	"$FX/persist/antenna" "$FX/run/biscuit-antenna.auto.pid"
echo lost=3 > "$FX/persist/antenna.auto"
: > "$FAKE/auto"
ant set auto
check "16: set auto: the line, saved, Antenna A" sh -c \
	'[ "$(cat "$1")" = "antenna: applied a (automatic)" ] && [ "$(cat "$2")" = auto ] && [ "$(cat "$3")" = "85=1 86=0 " ]' \
	_ "$FX/out" "$FX/persist/antenna" "$FAKE/levels"
check "16: set auto: the losses counted before are forgotten" absent "$FX/persist/antenna.auto"
check "16: set auto: started" wait_for 5 auto_events "start "
auto_up
kill -9 "$(auto_pid)" 2>/dev/null
/bin/sleep 0.2
ant status
check "16: status when it was killed: auto=ended" grep -qx auto=ended "$FX/out"
printf 'state=stopped\nlost=3\nresult=lost\nresult_at=$(reboot)\nsignal=canary\nhold=canary\n' > "$FX/run/biscuit-antenna.auto"
ant status
check "16: status when it has stopped, and nothing unknown passed on" sh -c \
	'grep -qx auto=stopped "$1" && grep -qx auto_lost=3 "$1" && ! grep -qE "canary|reboot|auto_ago|auto_hold|auto_signal" "$1"' _ "$FX/out"
ant set off
check "16: set off: nothing of it left" sh -c '[ ! -e "$1.pid" ] && [ ! -e "$1" ] && [ "$(cat "$2")" = input ]' _ \
	"$FX/run/biscuit-antenna.auto" "$FAKE/levels"
# The default: nothing chosen, an empty file, an unknown word. A chosen A is
# only A.
for w in "" "empty" "antenna-b"; do
	newcase
	standin
	case "$w" in
	"") ;;
	empty) : > "$FX/persist/antenna" ;;
	*) echo "$w" > "$FX/persist/antenna" ;;
	esac
	ant apply
	check "16: the default ('$w'): Antenna A selected" levels_are "85=1 86=0 "
	check "16: the default ('$w'): and started" wait_for 5 auto_events "start "
	auto_up
	ant status
	check "16: the default ('$w'): status says auto, watching" sh -c \
		'grep -qx setting=auto "$1" && grep -qx auto=watching "$1"' _ "$FX/out"
	ant set off
done
newcase
standin
echo a > "$FX/persist/antenna"
ant apply
/bin/sleep 0.3
check "16: a chosen A: not started" sh -c '[ "$(cat "$1")" = "antenna: applied a" ] && [ ! -e "$2" ] && [ ! -e "$3" ]' _ \
	"$FX/out" "$FAKE/auto" "$FX/run/biscuit-antenna.auto.pid"
ant status
check "16: a chosen A: status says a" sh -c 'grep -qx setting=a "$1" && ! grep -q "^auto" "$1"' _ "$FX/out"
# Not in a boot the guard has left not selected, nor without the switch.
newcase
standin
echo AUTO > "$FX/persist/antenna"
echo 2 > "$FX/persist/antenna.starting"
ant apply
check "16: boot guard: not selected, not started" sh -c 'grep -q "boot guard" "$1" && [ ! -e "$2" ]' _ "$FX/out" "$FX/run/biscuit-antenna.auto.pid"
newcase
standin
echo auto > "$FX/persist/antenna"
: > "$FAKE/fail_gpioset"
ant apply
check "16: gpioset fails: not started" sh -c 'grep -q "gpioset failed" "$1" && [ ! -e "$2" ]' _ "$FX/out" "$FX/run/biscuit-antenna.auto.pid"
# A pid of another process is never ended.
newcase
standin
echo a > "$FX/persist/antenna"
ant apply
/bin/sleep 20 &
_other=$!
echo "$_other" >> "$T/others.all"
echo "$_other" > "$FX/run/biscuit-antenna.auto.pid"
ant set b
check "16: another process under the recorded pid is left alone" kill -0 "$_other"

# --- 17. the real biscuit-antenna-auto with this helper --------------------------------------------
# The host's clock, short times; the signal follows the pads.
newcase
mkdir -p "$FX/libexec" "$FX/net"
sed -e 's#=/run/#=${FX}/run/#' -e 's#=/opt/persist/#=${FX}/persist/#' \
	-e 's#^LOG=.*#LOG=${FX}/log#' -e 's#^NET=.*#NET=${FX}/net#' -e 's#^HELPER=.*#HELPER=${ANTW}#' \
	-e 's#^FIRST_LOOK=.*#FIRST_LOOK=0#' -e 's#^POLL=.*#POLL=0.1#' -e 's#^WINDOW=.*#WINDOW=2#' \
	-e 's#^READS=.*#READS=2#' -e 's#^READ_GAP=.*#READ_GAP=1#' -e 's#^SETTLE=.*#SETTLE=1#' \
	-e 's#^TICK=.*#TICK=0.1#' -e 's#^CONFIRM_S=.*#CONFIRM_S=2#' -e 's#^CONFIRM_TICK=.*#CONFIRM_TICK=0.1#' \
	-e 's#^CONFIRM_READS=.*#CONFIRM_READS=2#' -e 's#^IDLE_RATE=.*#IDLE_RATE=999999#' \
	"$PKG/biscuit-antenna-auto" > "$FX/libexec/biscuit-antenna-auto"
chmod +x "$FX/libexec/biscuit-antenna-auto"
if grep -E '^[A-Z_0-9]+=/(opt|run|etc|usr|var|sys)/' "$FX/libexec/biscuit-antenna-auto" >/dev/null; then
	echo "the copy of biscuit-antenna-auto still names a real path" >&2
	exit 2
fi
rm "$FX/bin/sleep"
cat > "$FX/bin/iw" <<'EOF'
#!/bin/sh
s=-76
[ "$(cat "$FAKE/levels")" = "85=0 86=1 " ] && s=-60
printf 'Connected to 02:00:00:00:00:01 (on wlan0)\n\tSSID: canary\n\tsignal: %s dBm\n' "$s"
EOF
printf '#!/bin/sh\nexit 0\n' > "$FX/bin/pactl"
printf '#!/bin/sh\nexit 0\n' > "$FX/bin/ip"
printf '#!/bin/sh\nexit 0\n' > "$FX/bin/wpa_cli"
chmod +x "$FX"/bin/*
ant set auto
check "17: starts on Antenna A" out_is "antenna: applied a (automatic)"
check "17: changes to the stronger B by itself" wait_for 20 levels_are "85=0 86=1 "
check "17: and says so in the log" wait_for 5 grep -q "Antenna a -76 dBm, Antenna b -60 dBm: changed to Antenna b" "$FX/log"
check "17: confirms it" wait_for 20 grep -q "Antenna b stays" "$FX/log"
ant status
check "17: status: B in use, the setting still auto" sh -c \
	'grep -qx setting=auto "$1" && grep -qx applied=b "$1" && grep -qx auto_result=changed "$1" && grep -qx auto_changes=1 "$1"' _ "$FX/out"
check "17: no request ever found the lines held" nogrep -q '^BUSY' "$FAKE/calls"
_ap=$(auto_pid)
ant set a
check "17: set a: Antenna A, it has ended" sh -c '[ "$(cat "$1")" = "85=1 86=0 " ] && ! kill -0 "$2" 2>/dev/null' _ "$FAKE/levels" "$_ap"
/bin/sleep 1
check "17: and A stays" levels_are "85=1 86=0 "

# --- 15. no address or name in any line ----------------------------------------------------------
check "15: no output line holds an address-shaped value" sh -c \
	'! cat "$@" 2>/dev/null | grep -qE "([0-9]{1,3}\.){3}[0-9]{1,3}|([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}"' _ "$T"/case*/out

echo
echo "$passes passed, $fails failed ($JOB_SH)"
[ "$fails" -eq 0 ] || exit 1
exit 0
