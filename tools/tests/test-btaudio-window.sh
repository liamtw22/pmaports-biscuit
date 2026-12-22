#!/bin/sh
# Host test of the pairing window: biscuit-btaudio.sh (pairing closed whenever no
# window is open, an untrusted bond removed when it is seen on two passes with no
# window open, trust given only to bonds new since the window opened, trust read
# from BlueZ's store) and pair-session.sh (the list of bonds that exist when a
# window opens, the marker written before pairing opens, the window's trust
# loop). Not packaged.
#
#     busybox sh tools/tests/test-btaudio-window.sh
#     dash tools/tests/test-btaudio-window.sh dash
#     sh tools/tests/test-btaudio-window.sh "busybox sh"
#
# The argument is the shell the scripts under test run under (the shell running
# this file by default: busybox ash when started with busybox, else sh). Under
# busybox the scripts also get busybox's grep, sed, awk and the other tools they
# call, as on the Echo. Needs a Linux host (or WSL); installs nothing and
# refuses to run as root.
#
# The scripts run for real, in a temporary directory: sed rewrites their paths
# (and shortens pair-session's window to 6 s), and a fake bluetoothctl stands in
# for BlueZ. It keeps the adapter and the bonds in files: pairable and
# discoverable, one file per paired device holding the name it chose (verbatim,
# newlines included, as `devices Paired` prints it), and a store as BlueZ keeps
# it (store/<adapter>/<address>/info with [General], Name= with newlines
# escaped, and Trusted=). Reading `agent` or `default-agent` on its standard
# input sets pairable, as BlueZ does when an agent registers. `sleep 15` in
# biscuit-btaudio and `sleep 1` in pair-session's window are the passes: the fake
# sleep writes a snapshot of the adapter after each, runs the case's hook for
# that pass (a device arriving, the settings page trusting one, the window
# closing), and ends the run after the case's last pass. Every call the fake
# receives is written to $FAKE/calls (with the pass it came in), and every line
# read from its standard input to $FAKE/stdin.log.
# Prints PASS or FAIL per check; exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
PKG=$HERE/../../device/testing/device-amazon-biscuit
BTAUDIO=$PKG/biscuit-btaudio.sh
PAIRSESSION=$PKG/pair-session.sh
for f in "$BTAUDIO" "$PAIRSESSION"; do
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
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin"
fails=0
pass() { echo "PASS $1"; }
fail() { echo "FAIL $1"; fails=$((fails + 1)); }
check() { # description command...
	_d=$1
	shift
	if "$@"; then pass "$_d"; else fail "$_d"; fi
}

# Under busybox: its applets ahead of the host's tools, for the scripts only.
BBPATH=""
case "$JOB_SH" in
busybox*)
	BB=$(command -v busybox) || { echo "no busybox" >&2; exit 2; }
	mkdir -p "$T/bb"
	for t in awk cat chmod cp cut date grep head id ln ls mkdir mv rm sed sort tail tr wc; do
		ln -s "$BB" "$T/bb/$t"
	done
	BBPATH=$T/bb: ;;
esac
RUNPATH=$T/bin:$BBPATH$PATH

# --- the fake adapter ------------------------------------------------------
# Shared by the fake bluetoothctl, the fake sleep (its hooks and snapshots) and
# this file. ADAPTER, FAKE and FX come from the environment.

ADAPTER=02:00:00:00:00:01
cat > "$T/btlib.sh" <<'EOF'
# bt_add ADDR NAME TRUSTED(yes|no): a bond. NAME may hold newlines.
bt_add() {
	mkdir -p "$FAKE/paired" "$FX/store/$ADAPTER/$1"
	printf '%s' "$2" > "$FAKE/paired/$1"
	_sname=$(printf '%s' "$2" | awk 'NR > 1 { printf "\\n" } { printf "%s", $0 }')
	_t=false
	[ "$3" = yes ] && _t=true
	printf '[General]\nName=%s\nTrusted=%s\nBlocked=false\n' "$_sname" "$_t" > "$FX/store/$ADAPTER/$1/info"
}
# bt_set_trusted ADDR: BlueZ stores Trusted=true (what the settings page's own
# `trust` does; not recorded as a call).
bt_set_trusted() {
	_i=$FX/store/$ADAPTER/$1/info
	sed 's/^Trusted=.*/Trusted=true/' "$_i" > "$_i.new" && mv -f "$_i.new" "$_i"
}
bt_event() { echo "$*" >> "$FAKE/events"; }
bt_tick() { cat "$FAKE/tick" 2>/dev/null || echo 0; }
bt_trust() {
	if [ -e "$FAKE/paired/$1" ]; then
		bt_set_trusted "$1"
		echo "trust $1 tick=$(bt_tick)" >> "$FAKE/calls"
	else
		echo "trust $1 unavailable" >> "$FAKE/calls"
	fi
}
bt_remove() {
	echo "remove $1 tick=$(bt_tick)" >> "$FAKE/calls"
	rm -f "$FAKE/paired/$1"
	rm -rf "$FX/store/$ADAPTER/$1"
}
bt_devices() {
	for _f in "$FAKE"/paired/*; do
		[ -e "$_f" ] || continue
		printf 'Device %s ' "${_f##*/}"
		cat "$_f"
		echo
	done
}
# The adapter as it is now, one key per line.
bt_snapshot() {
	echo "pairable=$(cat "$FAKE/pairable")"
	echo "discoverable=$(cat "$FAKE/discoverable")"
	_p=""
	_t=""
	for _f in "$FAKE"/paired/*; do
		[ -e "$_f" ] || continue
		_a=${_f##*/}
		_p="$_p $_a"
		grep -qx 'Trusted=true' "$FX/store/$ADAPTER/$_a/info" 2>/dev/null && _t="$_t $_a"
	done
	echo "paired=$_p"
	echo "trusted=$_t"
}
EOF
. "$T/btlib.sh"

cat > "$T/bin/bluetoothctl" <<'EOF'
#!/bin/sh
. "$BTLIB"
onoff() { [ "$1" = on ] && echo yes || echo no; }
do_cmd() { # a command, as arguments or as a line from standard input
	case "${1:-}" in
	default-agent)
		echo yes > "$FAKE/pairable"
		bt_event "default-agent: pairable yes"
		: > "$FAKE/agent_registered" ;;
	pairable)
		onoff "$2" > "$FAKE/pairable"
		bt_event "pairable $2" ;;
	discoverable)
		onoff "$2" > "$FAKE/discoverable"
		bt_event "discoverable $2" ;;
	trust) bt_trust "$2" ;;
	remove) bt_remove "$2" ;;
	esac
}
case "${1:-}" in
""|-*)
	# A session on standard input: the agent btaudio keeps open, and the window's.
	set -f
	while IFS= read -r line; do
		do_cmd $line
		m=no
		b=no
		bl=""
		[ -e "$FX/run/biscuit-pairing" ] && m=yes
		if [ -e "$FX/run/biscuit-pairing.before" ]; then
			b=yes
			bl=$(tr '\n' ' ' < "$FX/run/biscuit-pairing.before")
		fi
		echo "$line | marker=$m before=$b beforelist=$bl" >> "$FAKE/stdin.log"
	done
	: > "$FAKE/stdin_done" ;;
show)
	printf 'Controller %s (public)\n\tName: echo\n\tPairable: %s\n\tDiscoverable: %s\n' \
		"$ADAPTER" "$(cat "$FAKE/pairable")" "$(cat "$FAKE/discoverable")" ;;
devices)
	# $FAKE/devices_fail: BlueZ does not answer (bluetoothd down, a timeout)
	[ -f "$FAKE/devices_fail" ] && exit 1
	bt_devices ;;
info)
	[ -e "$FAKE/paired/$2" ] || { echo "Device $2 not available"; exit 1; }
	printf 'Device %s (public)\n\tName: ' "$2"
	cat "$FAKE/paired/$2"
	printf '\n\tPaired: yes\n'
	if grep -qx 'Trusted=true' "$FX/store/$ADAPTER/$2/info"; then echo "	Trusted: yes"; else echo "	Trusted: no"; fi ;;
*)
	do_cmd "$@" ;;
esac
exit 0
EOF

# timeout, as a plain pass-through
cat > "$T/bin/timeout" <<'EOF'
#!/bin/sh
shift
exec "$@"
EOF

cat > "$T/bin/pidof" <<'EOF'
#!/bin/sh
[ -f "$FAKE/running.${1:-}" ]
EOF

for n in pkill rc-service start-stop-daemon; do
	cat > "$T/bin/$n" <<'EOF'
#!/bin/sh
echo "FAKE ${0##*/} $*" >> "$FAKE/other.log"
exit 0
EOF
done

# setsid runs pair-session's window loop (which the script backgrounds): here it
# runs in the foreground of that background job, and says when it has finished.
cat > "$T/bin/setsid" <<'EOF'
#!/bin/sh
"$@"
: > "$FAKE/watcher_done"
EOF

# probe is called by the rewritten pair-session just before it writes the first
# lines of its window to bluetoothctl: what exists at that moment, in order.
cat > "$T/bin/probe" <<'EOF'
#!/bin/sh
m=no
b=no
bl=""
[ -e "$FX/run/biscuit-pairing" ] && m=yes
if [ -e "$FX/run/biscuit-pairing.before" ]; then
	b=yes
	bl=$(tr '\n' ' ' < "$FX/run/biscuit-pairing.before")
fi
echo "$1 marker=$m before=$b beforelist=$bl" >> "$FAKE/order"
EOF

# sleep: instant, except for what the cases need. The pass sleep (tick_arg) takes
# a snapshot, runs the case's hook for that pass and ends the run after the last
# pass. The second `sleep 2` of pair-session and the first of btaudio wait for the
# fake's standard input to have read what was just sent (wait_for), as the real
# one's seconds allow.
cat > "$T/bin/sleep" <<'EOF'
#!/bin/sh
. "$BTLIB"
a=${1:-}
if [ "$a" = "$(cat "$FAKE/tick_arg" 2>/dev/null)" ]; then
	t=$(( $(bt_tick) + 1 ))
	echo "$t" > "$FAKE/tick"
	bt_snapshot > "$FAKE/snap.$t"
	[ -f "$FAKE/hook.$t" ] && . "$FAKE/hook.$t"
	if [ "$t" -ge "$(cat "$FAKE/ticks_max" 2>/dev/null || echo 999999)" ]; then
		: > "$FAKE/done"
		kill -TERM "$PPID"
	fi
	exit 0
fi
case "$a" in
2)
	k=$(( $(cat "$FAKE/sleep2" 2>/dev/null || echo 0) + 1 ))
	echo "$k" > "$FAKE/sleep2"
	if [ "$k" = "$(cat "$FAKE/wait_k" 2>/dev/null)" ]; then
		w=$(cat "$FAKE/wait_for")
		n=0
		while [ "$n" -lt 100 ]; do
			grep -qF -- "$w" "$FAKE/stdin.log" 2>/dev/null && break
			/bin/sleep 0.05
			n=$((n + 1))
		done
	fi ;;
3600)
	# the agent's keep-alive loop: ends when the run has
	[ -f "$FAKE/done" ] && kill -TERM "$PPID"
	exec /bin/sleep 0.2 ;;
esac
exit 0
EOF
chmod +x "$T"/bin/*

# --- the scripts under test, with their paths moved --------------------------

rewrite() { # IN OUT
	sed \
		-e 's#\([^r]\)/run/#\1${FX}/run/#g' \
		-e 's#/var/log/#${FX}/var/log/#g' \
		-e 's#/var/lib/bluetooth#${FX}/store#g' \
		-e 's#/opt/persist#${FX}/persist#g' \
		-e 's#/usr/bin/biscuit-#${FX}/bin/biscuit-#g' \
		-e 's#/sys/class/bluetooth/hci0#${FX}/hci0#g' \
		-e 's#\([ =]\)/etc/#\1${FX}/etc/#g' \
		-e 's#^PATH=.*#PATH=$FXPATH#' \
		-e 's#^WINDOW_S=180#WINDOW_S=6#' \
		-e 's#^\tprintf .power on#\t"$FXBIN"/probe power-on; &#' \
		-e 's#^\tprintf .pairable on#\t"$FXBIN"/probe pairable-on; &#' \
		-e 's#sleep 3600 > \$PIPE#/bin/sleep 3 > $PIPE#' \
		-e 's#^\t\tsleep 1$#\t\t"$FXBIN"/sleep 1#' \
		"$1" > "$2"
	# Nothing it writes may be outside the case's tree.
	if grep -v '^[[:space:]]*#' "$2" |
		grep -E '(>|>>|mv|cp|rm|mkdir|ln|chmod|tee|sed -i|mkfifo)[^#|]* /(etc|run|opt|var|usr/bin|sys|proc)/' >/dev/null; then
		echo "$2 still names a real path" >&2
		exit 2
	fi
}
rewrite "$BTAUDIO" "$T/btaudio.sh"
rewrite "$PAIRSESSION" "$T/pair-session.sh"
grep -q 'FXPATH' "$T/btaudio.sh" || { echo "PATH rewrite missing" >&2; exit 2; }
grep -q 'WINDOW_S=6' "$T/pair-session.sh" || { echo "WINDOW_S rewrite missing" >&2; exit 2; }
grep -q '"$FXBIN"/sleep 1' "$T/pair-session.sh" || { echo "window sleep rewrite missing" >&2; exit 2; }
grep -q '/probe power-on' "$T/pair-session.sh" || { echo "probe rewrite missing" >&2; exit 2; }
grep -q '/probe pairable-on' "$T/pair-session.sh" || { echo "probe rewrite missing" >&2; exit 2; }
grep -q '/bin/sleep 3 > $PIPE' "$T/pair-session.sh" || { echo "pipe holder rewrite missing" >&2; exit 2; }

# --- running a script with the fakes in front ----------------------------------
# A busybox built to run its own applets in preference to PATH (Ubuntu's, in WSL)
# would run the real sleep, pkill and pidof; Alpine's, on the Echo and the build
# VM, does not. When the shell prefers applets the fakes are put in front of it as
# shell functions instead, and the script under test is sourced after them.
WRAP=no
runsh() { # SCRIPT ARGS...
	_s=$1
	shift
	_to=""
	command -v timeout >/dev/null 2>&1 && _to="timeout 120"
	if [ "$WRAP" = yes ]; then
		env PATH="$RUNPATH" $_to $JOB_SH -c ". '$T/fakefns.sh'; . '$_s'" sh "$@"
	else
		env PATH="$RUNPATH" $_to $JOB_SH "$_s" "$@"
	fi
}
fakes_first() {
	_found=$(env PATH="$RUNPATH" $JOB_SH -c 'command -v pkill; command -v pidof; command -v sleep' | tr '\n' ' ')
	[ "$_found" = "$T/bin/pkill $T/bin/pidof $T/bin/sleep " ]
}
if ! fakes_first; then
	case "$JOB_SH" in
	busybox*) ;;
	*) echo "the shell under test does not find the fakes first" >&2; exit 2 ;;
	esac
	WRAP=yes
	# (A name with a hyphen cannot be a function here; none of those is an applet
	# that matters: the cases keep bluealsa-aplay "running".)
	for f in "$T"/bin/*; do
		case "${f##*/}" in
		*-*) ;;
		*) echo "${f##*/}() { \"$f\" \"\$@\"; }" ;;
		esac
	done > "$T/fakefns.sh"
	_t=$(env PATH="$RUNPATH" $JOB_SH -c ". '$T/fakefns.sh'; type sleep; type pidof; type pkill; type timeout")
	case "$_t" in
	*"sleep is a function"*"pidof is a function"*"pkill is a function"*"timeout is a function"*) ;;
	*) echo "could not put the fakes in front of $JOB_SH: $_t" >&2; exit 2 ;;
	esac
	echo "note: $JOB_SH prefers its own applets; the fakes are shell functions here"
fi

# --- case helpers --------------------------------------------------------------

A_PHONE=AA:AA:AA:AA:AA:01
A_OLD=AA:AA:AA:AA:AA:02
A_NEW=AA:AA:AA:AA:AA:03
A_TRUSTYNAME=AA:AA:AA:AA:AA:04
A_TWOLINES=AA:AA:AA:AA:AA:05
A_SPEAKER=AA:AA:AA:AA:AA:06
A_INNAME=11:22:33:44:55:66

N=0
# newcase NAME: a fresh tree with an adapter that is not pairable or discoverable.
newcase() {
	N=$((N + 1))
	CASE=$1
	FX=$T/case$N
	FAKE=$FX/fake
	mkdir -p "$FAKE/paired" "$FX/run" "$FX/hci0" "$FX/etc" "$FX/var/log" "$FX/persist" \
		"$FX/store/$ADAPTER" "$FX/bin"
	echo no > "$FAKE/pairable"
	echo no > "$FAKE/discoverable"
	printf 'Class = 0x240414\n' > "$FX/etc/main.conf"
	: > "$FAKE/running.bluealsa-aplay"
	: > "$FAKE/stdin.log"
	: > "$FAKE/calls"
	: > "$FAKE/events"
	LOGF=$FX/var/log/biscuit-btaudio.log
	: > "$LOGF"
	# btaudio: the agent is read from standard input on the first `sleep 2`.
	echo 15 > "$FAKE/tick_arg"
	echo 1 > "$FAKE/wait_k"
	echo default-agent > "$FAKE/wait_for"
}
hook() { # PASS 'shell text': what happens when that pass has ended
	printf '%s\n' "$2" > "$FAKE/hook.$1"
}
runbt() { # script args...: run it; the case's ticks_max ends it
	FX=$FX FAKE=$FAKE ADAPTER=$ADAPTER BTLIB=$T/btlib.sh FXPATH=$RUNPATH FXBIN=$T/bin
	export FX FAKE ADAPTER BTLIB FXPATH FXBIN
	runsh "$@" > "$FX/out" 2>&1
	RC=$?
	# the standard-input session ends when the agent loop does
	_n=0
	while [ ! -f "$FAKE/stdin_done" ] && [ "$_n" -lt 100 ]; do
		/bin/sleep 0.1
		_n=$((_n + 1))
	done
}
snap() { sed -n "s/^$2=//p" "$FAKE/snap.$1"; }
listed() { case " $1 " in *" $2 "*) return 0 ;; esac; return 1; }
in_snap() { # PASS KEY ADDR
	listed "$(snap "$1" "$2")" "$3"
}
not_in_snap() { ! in_snap "$@"; }
calls() { grep -c -- "$1" "$FAKE/calls"; }
nocall() { ! grep -q -- "$1" "$FAKE/calls"; }
haslog() { grep -qF -- "$1" "$LOGF"; }
logn() { grep -cF -- "$1" "$LOGF"; }
eq() { [ "$1" = "$2" ]; }

# --- syntax and line ends --------------------------------------------------------

for f in "$BTAUDIO" "$PAIRSESSION"; do
	b=${f##*/}
	check "$b: syntax ($JOB_SH -n)" $JOB_SH -n "$f"
	check "$b: no CR bytes" [ "$(grep -c "$(printf '\r')" "$f")" = 0 ]
done

# --- biscuit-btaudio.sh -----------------------------------------------------------

newcase "1 pairable is off after start"
echo 2 > "$FAKE/ticks_max"
runbt "$T/btaudio.sh"
check "1: the agent registered (and made the adapter pairable), then pairing was closed" \
	sh -c "grep -qF 'default-agent: pairable yes' '$FAKE/events' && [ \"\$(tail -1 '$FAKE/events')\" = 'pairable off' ]"
check "1: pairable is no after the first pass" eq "$(snap 1 pairable)" no
check "1: pairable is no after the second pass" eq "$(snap 2 pairable)" no
check "1: nothing was logged about pairing being open" [ "$(logn 'pairing was open')" = 0 ]

newcase "2 re-opening with no window"
echo 7 > "$FAKE/ticks_max"
for p in 1 2 3 4 6; do hook $p "echo yes > \"\$FAKE/pairable\""; done
runbt "$T/btaudio.sh"
for p in 1 2 3 4 5 6 7; do
	check "2: pairable is no after pass $p" eq "$(snap $p pairable)" no
done
# Pass 2 to 5 find it open (one line between them); pass 6 finds it shut, pass 7 open again.
check "2: one log line for each run of re-openings (two runs)" eq "$(logn 'pairing was open with no window; closed it')" 2

newcase "3 a bond that appears with no window"
echo 5 > "$FAKE/ticks_max"
hook 1 "bt_add $A_PHONE 'Some Phone' no"
runbt "$T/btaudio.sh"
check "3: kept when first seen (pass 2)" in_snap 2 paired "$A_PHONE"
check "3: removed on the second sighting (pass 3)" not_in_snap 3 paired "$A_PHONE"
check "3: the removal is logged" haslog "removed $A_PHONE: it paired while no pairing window was open"
check "3: never trusted" nocall "trust $A_PHONE"

newcase "4 untrusted on one pass, trusted before the next (the settings page)"
echo 5 > "$FAKE/ticks_max"
bt_add "$A_SPEAKER" "Speaker" no
hook 1 "bt_set_trusted $A_SPEAKER"
runbt "$T/btaudio.sh"
check "4: untrusted on pass 1" not_in_snap 1 trusted "$A_SPEAKER"
check "4: still paired on pass 1" in_snap 1 paired "$A_SPEAKER"
check "4: trusted after the settings page's second step" in_snap 2 trusted "$A_SPEAKER"
check "4: kept on every later pass" in_snap 5 paired "$A_SPEAKER"
check "4: never removed" nocall "remove $A_SPEAKER"
check "4: btaudio never trusted it either" nocall "trust $A_SPEAKER"

newcase "5 a window: only bonds new since it opened"
echo 6 > "$FAKE/ticks_max"
: > "$FX/run/biscuit-pairing"
echo "$A_OLD" > "$FX/run/biscuit-pairing.before"
bt_add "$A_OLD" "Old Phone" no
hook 1 "bt_add $A_NEW 'New Phone' no"
hook 2 "rm -f \"\$FX/run/biscuit-pairing\""
runbt "$T/btaudio.sh"
check "5: the new bond is not trusted before it exists (pass 1)" not_in_snap 1 paired "$A_NEW"
check "5: the new bond is trusted in the window (pass 2)" in_snap 2 trusted "$A_NEW"
check "5: the bond listed in before is not trusted (pass 2)" not_in_snap 2 trusted "$A_OLD"
check "5: it is kept while the window is open" in_snap 2 paired "$A_OLD"
check "5: the window keeps the adapter discoverable" eq "$(snap 1 discoverable)" yes
check "5: the trust is logged" haslog "trusted $A_NEW (paired in a window)"
check "5: btaudio never trusted the old bond" nocall "trust $A_OLD"
check "5: seen once after the window closed (pass 3): kept" in_snap 3 paired "$A_OLD"
check "5: removed two passes after the window closed (pass 4)" not_in_snap 4 paired "$A_OLD"
check "5: the new, trusted bond stays" in_snap 6 trusted "$A_NEW"

newcase "6 an untrusted bond present at start"
echo 4 > "$FAKE/ticks_max"
bt_add "$A_OLD" "Left Behind" no
runbt "$T/btaudio.sh"
check "6: kept after pass 1" in_snap 1 paired "$A_OLD"
check "6: removed after pass 2" not_in_snap 2 paired "$A_OLD"
check "6: never trusted" nocall "trust $A_OLD"

NAME2LINES=$(printf 'x\nDevice %s y' "$A_INNAME")
newcase "7a names that look like store or list lines, no window"
echo 4 > "$FAKE/ticks_max"
bt_add "$A_TRUSTYNAME" "Trusted: yes" no
bt_add "$A_TWOLINES" "$NAME2LINES" no
runbt "$T/btaudio.sh"
check "7a: a device named 'Trusted: yes' is still untrusted, so removed" not_in_snap 2 paired "$A_TRUSTYNAME"
check "7a: so is the device that names a second line" not_in_snap 2 paired "$A_TWOLINES"
check "7a: nothing was trusted" nocall "trust "
check "7a: the address inside the name is not a bond" sh -c "[ ! -e '$FAKE/paired/$A_INNAME' ] && [ ! -e '$FX/store/$ADAPTER/$A_INNAME' ]"

newcase "7b the same names inside a window"
echo 2 > "$FAKE/ticks_max"
: > "$FX/run/biscuit-pairing"
: > "$FX/run/biscuit-pairing.before"
bt_add "$A_TRUSTYNAME" "Trusted: yes" no
bt_add "$A_TWOLINES" "$NAME2LINES" no
runbt "$T/btaudio.sh"
check "7b: the device named 'Trusted: yes' is trusted (the store says it was not)" in_snap 1 trusted "$A_TRUSTYNAME"
check "7b: so is the one whose name has a second line" in_snap 1 trusted "$A_TWOLINES"
check "7b: the address in the name is never a bond" sh -c "[ ! -e '$FAKE/paired/$A_INNAME' ] && [ ! -e '$FX/store/$ADAPTER/$A_INNAME' ]"
check "7b: it was never trusted (no store entry says so)" not_in_snap 1 trusted "$A_INNAME"

newcase "8 a trusted device is never touched"
echo 5 > "$FAKE/ticks_max"
bt_add "$A_PHONE" "Trusted: no" yes
hook 2 ": > \"\$FX/run/biscuit-pairing\"; : > \"\$FX/run/biscuit-pairing.before\""
hook 3 "echo yes > \"\$FAKE/pairable\""
hook 4 "rm -f \"\$FX/run/biscuit-pairing\" \"\$FX/run/biscuit-pairing.before\""
runbt "$T/btaudio.sh"
check "8: still paired and trusted on every pass" sh -c "
	for p in 1 2 3 4 5; do
		grep -q '^paired=.*$A_PHONE' '$FAKE/snap.'\$p || exit 1
		grep -q '^trusted=.*$A_PHONE' '$FAKE/snap.'\$p || exit 1
	done"
check "8: never trusted again" nocall "trust $A_PHONE"
check "8: never removed" nocall "remove $A_PHONE"

newcase "9 a window marker without the list of earlier bonds"
echo 3 > "$FAKE/ticks_max"
: > "$FX/run/biscuit-pairing"
hook 1 "bt_add $A_NEW 'New Phone' no"
runbt "$T/btaudio.sh"
check "9: the bond is there (pass 2)" in_snap 2 paired "$A_NEW"
check "9: it is not trusted without the list" nocall "trust $A_NEW"
check "9: nor kept as trusted on any pass" not_in_snap 3 trusted "$A_NEW"

# --- pair-session.sh --------------------------------------------------------------

newps() { # NAME
	newcase "$1"
	echo 1 > "$FAKE/tick_arg"
	echo 2 > "$FAKE/wait_k"
	echo "discoverable on" > "$FAKE/wait_for"
	rm -f "$FAKE/ticks_max"
}
runps() { # [PEER]
	runbt "$T/pair-session.sh" "$@"
	_n=0
	while [ ! -f "$FAKE/watcher_done" ] && [ "$_n" -lt 150 ]; do
		/bin/sleep 0.1
		_n=$((_n + 1))
	done
}
stdin_line() { grep -F -- "$1" "$FAKE/stdin.log" | head -1; }

newps "P1 no bonds at all (the script runs under set -e)"
runps
check "P1: the script ran to its end" eq "$RC" 0
check "P1: the window opened (pairable on reached the pipe)" grep -q '^pairable on' "$FAKE/stdin.log"
check "P1: and discoverable on" grep -q '^discoverable on' "$FAKE/stdin.log"
check "P1: the window ran to its end and closed" [ -f "$FAKE/watcher_done" ]
check "P1: marker and before are removed at the end" sh -c "[ ! -e '$FX/run/biscuit-pairing' ] && [ ! -e '$FX/run/biscuit-pairing.before' ]"
check "P1: pairable is off again" eq "$(cat "$FAKE/pairable")" no
check "P1: discoverable is off again" eq "$(cat "$FAKE/discoverable")" no

newps "P2 the list is written before pairing opens"
bt_add "$A_PHONE" "Phone" yes
bt_add "$A_OLD" "Old" no
runps
check "P2: the first line of the window reached the pipe after the marker and the list were written" \
	grep -qF 'power-on marker=yes before=yes' "$FAKE/order"
check "P2: and so did 'pairable on'" grep -qF 'pairable-on marker=yes before=yes' "$FAKE/order"
check "P2: the list holds both existing bonds" \
	grep -qF "pairable-on marker=yes before=yes beforelist=$A_PHONE $A_OLD " "$FAKE/order"
check "P2: pairing opened (pairable on and discoverable on were read)" \
	sh -c "grep -q '^pairable on' '$FAKE/stdin.log' && grep -q '^discoverable on' '$FAKE/stdin.log'"

newps "P3 a device being re-paired is left out of the list"
bt_add "$A_PHONE" "Phone" yes
bt_add "$A_OLD" "Old" no
runps "$(echo "$A_OLD" | tr 'A-F' 'a-f')"
check "P3: the other bond is listed" grep -qF "pairable-on marker=yes before=yes beforelist=$A_PHONE " "$FAKE/order"
check "P3: the re-paired device is not (any letter case)" \
	sh -c "! grep -F 'pairable-on' '$FAKE/order' | grep -qi '$A_OLD'"
check "P3: it was removed through the pipe" grep -q '^remove ' "$FAKE/stdin.log"

newps "P4 the window's trust loop"
bt_add "$A_PHONE" "Phone" yes
bt_add "$A_OLD" "Old" no
# tick 1 is the script's own sleep; the window's passes are ticks 2 to 7
hook 2 "bt_add $A_NEW 'New Phone' no; bt_add $A_TRUSTYNAME 'Trusted: yes' no; bt_add $A_TWOLINES '$NAME2LINES' no"
runps
check "P4: a new bond is trusted within two passes" sh -c "
	t=\$(sed -n 's/^trust $A_NEW tick=//p' '$FAKE/calls' | head -1); [ -n \"\$t\" ] && [ \"\$t\" -le 3 ]"
check "P4: the device named 'Trusted: yes' is trusted too" grep -q "^trust $A_TRUSTYNAME " "$FAKE/calls"
check "P4: the old untrusted bond is never trusted" nocall "trust $A_OLD"
check "P4: the trusted bond is not trusted again" nocall "trust $A_PHONE"
check "P4: the address named inside a device name is never a bond" [ ! -e "$FAKE/paired/$A_INNAME" ]
check "P4: the window ended" [ -f "$FAKE/watcher_done" ]
check "P4: marker and before are gone, pairable and discoverable are off" sh -c "
	[ ! -e '$FX/run/biscuit-pairing' ] && [ ! -e '$FX/run/biscuit-pairing.before' ] &&
	[ \"\$(cat '$FAKE/pairable')\" = no ] && [ \"\$(cat '$FAKE/discoverable')\" = no ]"

newps "P5 the paired devices cannot be listed"
bt_add "$A_OLD" "Old" no
: > "$FAKE/devices_fail"
runbt "$T/pair-session.sh"
check "P5: the script fails" [ "$RC" != 0 ]
check "P5: pairing was never opened" sh -c "! grep -q '^pairable on' '$FAKE/stdin.log' && ! grep -q '^discoverable on' '$FAKE/stdin.log'"
check "P5: no marker and no list are left" sh -c "[ ! -e '$FX/run/biscuit-pairing' ] && [ ! -e '$FX/run/biscuit-pairing.before' ] && [ ! -e '$FX/run/biscuit-pairing.paired' ]"
check "P5: pairable is off" eq "$(cat "$FAKE/pairable")" no
check "P5: nothing was trusted" nocall "trust "
check "P5: no window loop ran" [ ! -f "$FAKE/watcher_done" ]

newps "P6 the window closed early (the marker removed, as the settings page does)"
hook 2 "rm -f \"\$FX/run/biscuit-pairing\"; bt_add $A_NEW 'New Phone' no"
runps
check "P6: a bond made after the window closed is not trusted" nocall "trust $A_NEW"
check "P6: the loop ended early and closed pairing" sh -c "
	[ -f '$FAKE/watcher_done' ] && [ ! -e '$FX/run/biscuit-pairing.before' ] &&
	[ \"\$(cat '$FAKE/pairable')\" = no ] && [ \"\$(cat '$FAKE/discoverable')\" = no ]"

newps "P7 the list of earlier bonds removed while the window is open"
bt_add "$A_OLD" "Old" no
hook 2 "rm -f \"\$FX/run/biscuit-pairing.before\""
runps
check "P7: the old untrusted bond is not trusted" nocall "trust $A_OLD"
check "P7: the loop ended and closed pairing" sh -c "
	[ -f '$FAKE/watcher_done' ] && [ ! -e '$FX/run/biscuit-pairing' ] &&
	[ \"\$(cat '$FAKE/pairable')\" = no ]"

echo
if [ "$fails" -eq 0 ]; then
	echo "all checks passed ($JOB_SH)"
else
	echo "$fails check(s) FAILED ($JOB_SH)"
	exit 1
fi
