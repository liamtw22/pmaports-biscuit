#!/bin/sh
# Host test of biscuit-antenna-auto, which chooses between the Echo's two Wi-Fi
# antennas by the signal: the whole script on a made-up clock and made-up
# signals, so that a day takes seconds. Weak, equal, drifting, strong and
# falling signals; a gain that does not last; the link or the router lost
# during a look, soon after a change and hours later; music, a call, a voice
# request, an update, a Wi-Fi change and Wi-Fi traffic before and during a
# look; the losses counted over restarts, crashes and orderly ends; and random
# days, checked against the rules alone. Not packaged.
#
#     dash tools/tests/test-antenna-auto.sh dash
#     busybox sh tools/tests/test-antenna-auto.sh "busybox sh"
#
# The argument is the shell the script runs under (sh by default). A second
# argument runs only the cases whose number it names ("3 7"). The script is
# copied with its paths moved into a temporary directory per case (sed); sleep
# (which moves the clock), date, iw, ip, ping, wpa_cli, pactl, stat, timeout,
# sync and the helper biscuit-antenna are shell functions. iw repeats a reading
# for five seconds, as the driver does. Needs a Linux host (or WSL); installs
# nothing, refuses to run as root, never calls sudo. Prints PASS or FAIL per
# check; exits 1 if any failed.

HERE=$(cd "$(dirname "$0")" && pwd)
AUTO=$HERE/../../device/testing/device-amazon-biscuit/biscuit-antenna-auto
[ -f "$AUTO" ] || { echo "no $AUTO" >&2; exit 2; }
[ "$(id -u)" = 0 ] && { echo "refusing to run as root" >&2; exit 2; }
JOB_SH=${1:-sh}
ONLY=${2:-}

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
fails=0
passes=0
pass() { echo "PASS $1"; passes=$((passes + 1)); }
fail() {
	echo "FAIL $1"
	fails=$((fails + 1))
	[ -z "${FX:-}" ] || { echo "  picks: $(tr '\n' ';' < "$FX/picks" 2>/dev/null | cut -c1-400)"
		echo "  log:   $(tail -n 3 "$FX/log" 2>/dev/null | tr '\n' ';')"
		echo "  err:   $(head -n 2 "$FX/err" 2>/dev/null)"; }
}
check() { # DESCRIPTION COMMAND...
	_d=$1
	shift
	if "$@"; then pass "$_d"; else fail "$_d"; fi
}

sed \
	-e 's#=/run/#=${FX}/run/#' \
	-e 's#=/opt/persist/#=${FX}/persist/#' \
	-e 's#^LOG=.*#LOG=${FX}/log#' \
	-e 's#^UPTIME=.*#UPTIME=${FX}/uptime#' \
	-e 's#^NET=.*#NET=${FX}/net#' \
	-e 's#^HELPER=.*#HELPER=fakehelper#' \
	"$AUTO" > "$T/auto"
if grep -E '^[A-Z_0-9]+=/' "$T/auto" >/dev/null; then
	echo "the copy still names a real path" >&2
	exit 2
fi
for p in 'STATUS=${FX}/run/biscuit-antenna.auto' 'LOST_FILE=${FX}/persist/antenna.auto' \
	'RING=${FX}/run/biscuit-ring/state' 'CALL=${FX}/run/biscuit-btcall/call' \
	'PACKAGES=${FX}/run/biscuit-packages/status' 'HELPER=fakehelper'; do
	grep -qxF "$p" "$T/auto" || { echo "copy: missing $p" >&2; exit 2; }
done

# --- the Echo the script sees ---------------------------------------------------
# A scene (scene.sh of the case) replaces any of: sig ANT TIME (sets S, dBm),
# up ANT TIME, router ANT TIME, use TIME (sets F_USE), ap ANT TIME (sets F_AP),
# tick (after each sleep), fail_pick ANT.
cat > "$T/echo.sh" <<'EOF'
F_T=$F_START
F_ANT=a
F_USE=none
F_WAS=""
F_RX=1000
F_AP=02:00:00:00:00:01
sig() { S=-50; }
up() { return 0; }
router() { up "$1" "$2"; }
use() { F_USE=none; }
ap() { F_AP=02:00:00:00:00:01; }
tick() { :; }
fail_pick() { return 1; }
rejoin() { :; }
# NOISE of at most $1 dB either way, the same for the same moment.
noise() { NOISE=$((((F_T / 6) * 7919 + ${F_SEED:-7} * 104729 + (F_T / 6) * (F_T / 6) * 31) % (2 * $1 + 1) - $1)); }

f_clock() { printf '%s.00 0.00\n' "$F_T" > "$FX/uptime"; }
f_use() {
	use "$F_T"
	[ "$F_USE" = "$F_WAS" ] && return 0
	F_WAS=$F_USE
	_l=0
	case "$F_USE" in ring) _l=3 ;; timer) _l=2 ;; esac
	printf '{"visible": "x", "layer": %s, "active": [{"name": "x", "layer": %s}, {"name": "_mic-mute", "layer": 0}]}\n' \
		"$_l" "$_l" > "$FX/run/biscuit-ring/state"
	_s=ok
	[ "$F_USE" = update ] && _s=running
	printf 'action=update\nstate=%s\n' "$_s" > "$FX/run/biscuit-packages/status"
	case "$F_USE" in
	call|oldcall) echo "up 1" > "$FX/run/biscuit-btcall/call" ;;
	*) [ ! -e "$FX/run/biscuit-btcall/call" ] || rm -f "$FX/run/biscuit-btcall/call" ;;
	esac
}
sleep() {
	F_T=$((F_T + $1))
	f_clock
	_r=1500
	[ "$F_USE" = traffic ] && _r=30000
	F_RX=$((F_RX + $1 * _r))
	echo "$F_RX" > "$FX/net/rx_bytes"
	f_use
	tick
	[ "$F_T" -lt "$F_END" ] || exit 9
}
date() {
	case "$1" in
	+%s) echo $((F_T + 1766600000)) ;;
	*) echo "12:00:00" ;;
	esac
}
stat() {
	_age=3
	[ "$F_USE" = oldcall ] && _age=500
	echo $((F_T + 1766600000 - _age))
}
sync() { :; }
timeout() { shift; "$@"; }
# Without a program started for each minute of a day: mv by the shell itself,
# and grep, the real one, only once for each state of the files it reads.
mv() {
	_m=""
	while IFS= read -r _ml; do
		_m="$_m$_ml
"
	done < "$2"
	printf '%s' "$_m" > "$3"
}
F_G1=""; F_G2=""
grep() {
	case "$1" in
	-q)
		[ "${F_G1% *}" = "$F_USE" ] || { command grep "$@"; F_G1="$F_USE $?"; }
		return "${F_G1##* }" ;;
	*)
		[ "${F_G2% *}" = "$F_USE" ] || { command grep "$@"; F_G2="$F_USE $?"; }
		return "${F_G2##* }" ;;
	esac
}
iw() {
	if ! up "$F_ANT" "$F_T"; then
		echo "Not connected."
		return 0
	fi
	_at=-100
	[ -f "$FX/reading" ] && read -r _at S < "$FX/reading"
	if [ $((F_T - _at)) -gt 5 ]; then
		sig "$F_ANT" "$F_T"
		echo "$F_T $S" > "$FX/reading"
	fi
	ap "$F_ANT" "$F_T"
	printf 'Connected to %s (on wlan0)\n\tSSID: canary-net\n\tfreq: 2437.0\n\tsignal: %s dBm\n\ttx bitrate: 65.0 MBit/s\n' \
		"$F_AP" "$S"
}
ip() { echo "default via 192.0.2.1 metric 202"; }
ping() {
	router "$F_ANT" "$F_T" && return 0
	F_T=$((F_T + 1))
	f_clock
	return 1
}
wpa_cli() { echo "$F_T wpa_cli $*" >> "$FX/joins"; rejoin; }
pactl() {
	case "$F_USE" in
	nopactl) return 1 ;;
	sound) printf 'Sink Input #7\n\tCorked: no\n\tMute: no\n' ;;
	paused) printf 'Sink Input #7\n\tCorked: yes\n' ;;
	esac
	return 0
}
fakehelper() {
	case "$1" in
	wifi-busy) [ "$F_USE" = wifi ] ;;
	pick)
		# TIME pick ANT USE look|back, by the script's own idea of home.
		_kind=look
		[ "$2" = "${HOME_ANT:-a}" ] && _kind=back
		if fail_pick "$2"; then
			echo "$F_T failed $2 $F_USE $_kind" >> "$FX/picks"
			return 1
		fi
		F_ANT=$2
		echo "$F_T pick $2 $F_USE $_kind" >> "$FX/picks" ;;
	*) echo "unknown helper verb $*" >&2; return 2 ;;
	esac
}
f_clock
echo "$F_RX" > "$FX/net/rx_bytes"
echo 500 > "$FX/net/tx_bytes"
EOF
cat > "$T/run.sh" <<'EOF'
. "$T_ALL/echo.sh"
. "$FX/scene.sh"
f_use
. "$T_ALL/auto"
EOF
export T_ALL="$T"

# --- cases ----------------------------------------------------------------------
N=0
RUN=yes
newcase() { # NAME
	N=$((N + 1))
	NAME=$1
	RUN=yes
	if [ -n "$ONLY" ]; then
		case " $ONLY " in *" $N "*) ;; *) RUN=no; return 1 ;; esac
	fi
	FX=$T/case$N
	mkdir -p "$FX/run/biscuit-ring" "$FX/run/biscuit-btcall" "$FX/run/biscuit-packages" "$FX/persist" "$FX/net"
	: > "$FX/picks"
	: > "$FX/log"
	: > "$FX/scene.sh"
	export FX
	return 0
}
scene() { cat > "$FX/scene.sh"; }
# sim HOURS [START]: from START seconds after the boot (30). RC 9: still
# running at the end, as it should be.
sim() {
	rm -f "$FX/reading"
	F_START=${2:-30}
	F_END=$((F_START + $1 * 3600))
	export F_START F_END
	$JOB_SH "$T/run.sh" > "$FX/out" 2> "$FX/err"
	RC=$?
}
is() { # DESCRIPTION TEST...
	_d="$N $NAME: $1"
	shift
	check "$_d" "$@"
}
running() { [ "$RC" = 9 ] && [ ! -s "$FX/err" ]; }
picks() { grep -c "pick $1" "$FX/picks"; }
no_picks() { [ ! -s "$FX/picks" ]; }
last_ant() { [ "$(tail -n 1 "$FX/picks" | cut -d' ' -f3)" = "$1" ]; }
status_is() { grep -qx "$1" "$FX/run/biscuit-antenna.auto"; }
logged() { grep -q -- "$1" "$FX/log"; }
lost_is() { [ "$(cat "$FX/persist/antenna.auto" 2>/dev/null)" = "$1" ]; }
# The first look, in seconds after boot.
first_at() { head -n 1 "$FX/picks" | cut -d' ' -f1; }
between() { [ "$1" -ge "$2" ] && [ "$1" -le "$3" ]; }
# Seconds on the other antenna in the first look.
first_stay() { awk 'NR == 1 { a = $1 } NR == 2 { print $1 - a; exit }' "$FX/picks"; }
# The rules that hold in every case: no look starts while something is in use,
# none before ten minutes after the start, and no address or name anywhere.
rules() {
	is "no look starts while the Echo is in use" awk '
		$5 == "look" && $4 != "none" && $4 != "paused" && $4 != "oldcall" { bad = 1 }
		END { exit bad }' "$FX/picks"
	is "ten minutes or more between looks" awk '
		$5 == "look" { if (p && $1 - p < 600) bad = 1; p = $1 }
		END { exit bad }' "$FX/picks"
	is "nothing in the first ten minutes" awk '$1 < 600 { bad = 1 } END { exit bad }' "$FX/picks"
	is "no address or network name written" sh -c \
		'! grep -rqE "canary|02:00:00|192\.0\.2" "$1/log" "$1/run" "$1/persist"' _ "$FX"
	is "no error output" [ ! -s "$FX/err" ]
}

if [ -z "$ONLY" ]; then
	check "syntax ($JOB_SH -n)" $JOB_SH -n "$AUTO"
	check "no CR bytes" [ "$(cat "$AUTO" "$0" | tr -cd '\r' | wc -c | tr -d ' ')" = 0 ]
	check "it never touches the lines itself, nor the saved setting" sh -c \
		'! grep -v "^[[:space:]]*#" "$1" | grep -qE "gpio|persist/antenna( |$)|sudo"' _ "$AUTO"
	check "a change needs twice the drift (6 dB); readings at least the driver's five seconds apart" sh -c \
		'grep -qx GAIN=6 "$1" && grep -qx READ_GAP=6 "$1" && grep -qx SETTLE=8 "$1"' _ "$AUTO"
	check "every command that can hang runs under timeout" sh -c \
		'! grep -v "^[[:space:]]*#" "$1" | grep -E "(^|[^a-z_])(iw|ip|ping|pactl|wpa_cli) (dev|-|list)" | grep -v timeout | grep -q .' _ "$AUTO"
fi

if newcase "weak, B much better"; then
	scene <<'EOF'
sig() { noise 2; case "$1" in a) S=$((-76 + NOISE)) ;; *) S=$((-62 + NOISE)) ;; esac; }
EOF
	sim 24
	rules
	is "changes to B, once, and stays there all day" sh -c '[ "$(wc -l < "$1")" = 1 ] && grep -q "pick b" "$1"' _ "$FX/picks"
	is "ten to fifteen minutes after the start" between "$(first_at)" 600 900
	is "still running" running
	is "confirmed in the log" logged "Antenna b stays"
	is "status: B, one change" sh -c 'grep -qx antenna=b "$1" && grep -qx changes=1 "$1" && grep -qx result=changed "$1"' _ "$FX/run/biscuit-antenna.auto"
	is "no loss counted" [ ! -e "$FX/persist/antenna.auto" ]
fi

if newcase "weak, both the same"; then
	scene <<'EOF'
sig() { noise 3; S=$((-75 + NOISE)); }
EOF
	sim 24
	rules
	is "never stays on B" last_ant a
	is "at most six looks in a day" between "$(picks b)" 2 6
	is "about half a minute on B" between "$(first_stay)" 15 45
	is "no change" status_is changes=0
	is "says so" logged "Antenna a stays"
	is "still running" running
fi

if newcase "strong"; then
	scene <<'EOF'
sig() { noise 3; case "$1" in a) S=$((-58 + NOISE)) ;; *) S=$((-40 + NOISE)) ;; esac; }
EOF
	sim 24
	rules
	is "never looks, though B would be better" no_picks
	is "still running" running
fi

if newcase "a small gain is drift"; then
	scene <<'EOF'
sig() { noise 2; case "$1" in a) S=$((-74 + NOISE)) ;; *) S=$((-71 + NOISE)) ;; esac; }
EOF
	sim 12
	rules
	is "3 dB is not enough" status_is changes=0
	is "back on A" last_ant a
fi

if newcase "a gain that does not last"; then
	# B reads -62 for its first minute, then -77.
	scene <<'EOF'
tick() { [ "$F_ANT" = b ] && { [ -n "$F_ON" ] || F_ON=$F_T; }; [ "$F_ANT" = a ] && F_ON=""; :; }
sig() { case "$1" in a) S=-75 ;; *) S=-77; [ $((F_T - ${F_ON:-$F_T})) -gt 60 ] || S=-62 ;; esac; }
EOF
	sim 2
	rules
	is "changed, then undone" sh -c 'grep -q "changed to Antenna b" "$1" && grep -q "did not stay better" "$1"' _ "$FX/log"
	is "within six minutes" between "$(first_stay)" 290 380
	is "back on A" last_ant a
	is "no loss counted" [ ! -e "$FX/persist/antenna.auto" ]
fi

if newcase "far worse"; then
	scene <<'EOF'
sig() { case "$1" in a) S=-74 ;; *) S=-90 ;; esac; }
EOF
	sim 1
	rules
	is "a look at a far worse antenna ends after two readings" between "$(first_stay)" 10 20
fi

if newcase "the link is lost on B"; then
	scene <<'EOF'
sig() { S=-75; }
up() { [ "$1" = a ] || [ "$2" -lt $((F_PICKED + 5)) ]; }
fail_pick() { [ "$1" = b ] && F_PICKED=$F_T; return 1; }
F_PICKED=999999
EOF
	sim 72
	rules
	is "back within ten seconds" between "$(first_stay)" 2 12
	is "three looks, then it stops" [ "$(picks b)" = 3 ]
	is "it has ended, on A" sh -c '[ "$1" = 0 ] && grep -qx state=stopped "$2" && grep -qx antenna=a "$2"' _ "$RC" "$FX/run/biscuit-antenna.auto"
	is "three losses kept" lost_is lost=3
	is "at least six hours between them" awk '$3 == "b" { if (p && $1 - p < 21600) bad = 1; p = $1 } END { exit bad }' "$FX/picks"
	: > "$FX/picks"
	sim 24
	is "the next start does not look at all" sh -c '[ "$1" = 0 ] && [ ! -s "$2" ]' _ "$RC" "$FX/picks"
fi

if newcase "the router is lost on B, the link stays"; then
	scene <<'EOF'
sig() { case "$1" in a) S=-75 ;; *) S=-55 ;; esac; }
router() { [ "$1" = a ]; }
EOF
	sim 2
	rules
	is "back within 20 s, whatever the signal says" between "$(first_stay)" 4 20
	is "counted" lost_is lost=1
	is "back on A" last_ant a
fi

if newcase "a router that never answers a ping"; then
	scene <<'EOF'
sig() { case "$1" in a) S=-75 ;; *) S=-55 ;; esac; }
router() { return 1; }
EOF
	sim 2
	rules
	is "the link alone counts: changes to B" last_ant b
	is "no loss counted" [ ! -e "$FX/persist/antenna.auto" ]
fi

if newcase "Wi-Fi gone until it is joined again"; then
	# Lost on B; A does not bring it back until wpa_cli reassociate.
	scene <<'EOF'
sig() { S=-75; }
F_GONE=no
fail_pick() { [ "$1" = b ] && F_GONE=yes; return 1; }
up() { [ "$F_GONE" = no ]; }
rejoin() { F_GONE=no; }
EOF
	sim 2
	rules
	is "joined again once" [ "$(wc -l < "$FX/joins")" = 1 ]
	is "says so" logged "after it was joined again"
	is "goes on" running
fi

if newcase "the link is lost two minutes after the change"; then
	scene <<'EOF'
sig() { case "$1" in a) S=-75 ;; *) S=-60 ;; esac; }
fail_pick() { [ "$1" = b ] && F_PICKED=$F_T; return 1; }
F_PICKED=999999
up() { [ "$1" = a ] || [ "$2" -lt $((F_PICKED + 120)) ]; }
EOF
	sim 2
	rules
	is "back about 15 s later" between "$(first_stay)" 120 145
	is "counted" lost_is lost=1
fi

if newcase "a router restart of three minutes, on B"; then
	scene <<'EOF'
sig() { case "$1" in a) S=-76 ;; *) S=-60 ;; esac; }
up() { [ "$2" -lt 20000 ] || [ "$2" -gt 20180 ]; }
EOF
	sim 24
	rules
	is "stays on B" last_ant b
	is "nothing counted" [ ! -e "$FX/persist/antenna.auto" ]
fi

if newcase "B drops the link hours later"; then
	scene <<'EOF'
sig() { case "$1" in a) S=-76 ;; *) S=-60 ;; esac; }
up() { [ "$1" = a ] || [ "$2" -lt 20000 ] || [ "$2" -gt 60000 ]; }
EOF
	sim 48
	rules
	is "back on A after five minutes" awk '$3 == "a" { exit !($1 >= 20300 && $1 <= 20500) }' "$FX/picks"
	is "a later look finds B again" last_ant b
	is "a day on B without a loss clears the count" [ ! -e "$FX/persist/antenna.auto" ]
fi

for u in sound call ring timer update wifi traffic nopactl; do
	if newcase "in use: $u"; then
		scene <<EOF
sig() { case "\$1" in a) S=-76 ;; *) S=-60 ;; esac; }
use() { F_USE=none; [ "\$1" -lt 7200 ] && F_USE=$u; :; }
EOF
		sim 3
		rules
		is "no look for two hours, one soon after" between "$(first_at)" 7200 8000
	fi
done

if newcase "a paused player and an old call file are no use"; then
	scene <<'EOF'
sig() { case "$1" in a) S=-76 ;; *) S=-60 ;; esac; }
use() { F_USE=paused; [ "$1" -lt 5000 ] || F_USE=oldcall; }
EOF
	sim 2
	rules
	is "looked all the same" last_ant b
fi

for u in ring sound call wifi update; do
	if newcase "$u starts during a look"; then
		scene <<EOF
sig() { case "\$1" in a) S=-76 ;; *) S=-60 ;; esac; }
use() { F_USE=none; [ -n "\$F_PICKED" ] && [ "\$1" -ge \$((F_PICKED + 9)) ] && [ "\$1" -lt \$((F_PICKED + 600)) ] && F_USE=$u; :; }
fail_pick() { [ "\$1" = b ] && [ -z "\$F_PICKED" ] && F_PICKED=\$F_T; return 1; }
EOF
		sim 1
		is "back within three seconds of it" between "$(first_stay)" 9 12
		is "tried again when it is over" last_ant b
		is "nothing counted" [ ! -e "$FX/persist/antenna.auto" ]
	fi
done

if newcase "music during the first minutes on B"; then
	# B gets worse than A was, with music on until 4000 s: undone only then.
	scene <<'EOF'
sig() { case "$1" in a) S=-75 ;; *) S=-77; [ "$2" -gt 800 ] || S=-62 ;; esac; }
use() { F_USE=none; [ "$1" -gt 810 ] && [ "$1" -lt 4000 ] && F_USE=sound; :; }
EOF
	sim 2
	is "no switch during music" awk '$4 != "none" { bad = 1 } END { exit bad }' "$FX/picks"
	is "undone once it ends" awk 'NR == 2 { exit !($3 == "a" && $1 >= 4000 && $1 <= 4100) }' "$FX/picks"
fi

if newcase "got worse, not weak"; then
	scene <<'EOF'
sig() { S=-52; [ "$2" -gt 10000 ] && S=-66; [ "$1" = b ] && S=-54; :; }
EOF
	sim 5
	rules
	is "looks after the fall, not before" between "$(first_at)" 10000 10900
	is "and changes" last_ant b
fi

if newcase "ended by the helper during a look"; then
	scene <<'EOF'
sig() { S=-75; }
tick() { [ "$F_ANT" = b ] && kill -TERM $$; :; }
EOF
	echo "lost=2" > "$FX/persist/antenna.auto"
	sim 1
	is "ends at once" [ "$RC" = 0 ]
	is "that is no loss" lost_is lost=2
fi

if newcase "a restart in the middle of a look"; then
	scene <<'EOF'
sig() { S=-75; }
tick() { [ "$F_ANT" = b ] && kill -KILL $$; :; }
EOF
	sim 1
	is "counted" lost_is lost=1
	sim 1
	sim 1
	is "three of them" lost_is lost=3
	: > "$FX/picks"
	sim 1
	is "then it stops" sh -c '[ "$1" = 0 ] && [ ! -s "$2" ]' _ "$RC" "$FX/picks"
fi

if newcase "the switch fails"; then
	scene <<'EOF'
sig() { S=-75; }
fail_pick() { [ "$1" = b ]; }
EOF
	sim 2
	is "A is selected again" last_ant a
	is "says so" status_is result=failed
	is "nothing counted" [ ! -e "$FX/persist/antenna.auto" ]
	is "goes on" running
fi

if newcase "the store cannot be written"; then
	scene <<'EOF'
sig() { S=-75; }
EOF
	rmdir "$FX/persist"
	sim 3
	is "no switch without the count" no_picks
	mkdir "$FX/persist"
fi

if newcase "B joins another access point"; then
	scene <<'EOF'
sig() { case "$1" in a) S=-75 ;; *) S=-50 ;; esac; }
ap() { F_AP=02:00:00:00:00:01; [ "$1" = b ] && F_AP=02:00:00:00:00:02; :; }
EOF
	sim 1
	rules
	is "not compared, back on A" last_ant a
	is "one look" [ "$(picks b)" = 1 ]
fi

if newcase "a mesh that changes access point every two minutes"; then
	scene <<'EOF'
sig() { S=-75; }
ap() { F_AP=02:00:00:00:00:0$(($2 / 120 % 3 + 1)); }
EOF
	sim 6
	rules
	is "never five steady readings, no look" no_picks
fi

if newcase "the readings of 14 Nov 2026"; then
	# One Echo, one spot: B's first run (-71..-70), then its second (-65..-62);
	# A as it read when nothing was selected (-74..-69): a weak link.
	scene <<'EOF'
sig() {
	_i=$((F_T / 6 % 4))
	if [ "$1" = a ]; then set -- -74 -71 -73 -72
	elif [ "$2" -lt 2000 ]; then set -- -71 -70 -71 -71
	else set -- -65 -64 -62 -63; fi
	shift $_i
	S=$1
}
EOF
	sim 4
	rules
	is "not at the first look, at the second" sh -c '[ "$(grep -c "pick b" "$1")" = 2 ] && [ "$(tail -n 1 "$1" | cut -d" " -f3)" = b ]' _ "$FX/picks"
fi

# Random days: both antennas wander, sound comes and goes, the link drops now
# and then. Only the rules are checked.
for seed in 3 11 29 71; do
	if newcase "a random day ($seed)"; then
		scene <<'EOF'
_wa=-72; _wb=-72; _wt=0
f_rnd() { F_RND=$(((F_RND * 1103 + 12289) % 65536)); }
F_RND=$((F_SEED * 977 + 5))
tick() {
	while [ "$_wt" -lt "$F_T" ]; do
		_wt=$((_wt + 60))
		f_rnd; _wa=$((_wa + F_RND / 256 % 5 - 2))
		f_rnd; _wb=$((_wb + F_RND / 256 % 5 - 2))
		[ "$_wa" -lt -88 ] && _wa=-88; [ "$_wa" -gt -45 ] && _wa=-45
		[ "$_wb" -lt -88 ] && _wb=-88; [ "$_wb" -gt -45 ] && _wb=-45
	done
	:
}
sig() { noise 2; case "$1" in a) S=$((_wa + NOISE)) ;; *) S=$((_wb + NOISE)) ;; esac; }
use() { F_USE=none; [ $((($1 / 900 * 37 + F_SEED) % 5)) = 0 ] && F_USE=sound; :; }
up() { [ $(((($2 / 30) * 131 + F_SEED) % 977)) != 0 ]; }
EOF
		F_SEED=$seed
		export F_SEED
		sim 24
		rules
		is "at most a look an hour" between "$(grep -c look "$FX/picks")" 0 24
		is "never more than a few changes" awk -F= '$1 == "changes" { exit !($2 <= 12) }' "$FX/run/biscuit-antenna.auto"
		is "ran to the end, or stopped after three losses" sh -c \
			'[ "$1" = 9 ] || [ "$(cat "$2" 2>/dev/null)" = lost=3 ]' _ "$RC" "$FX/persist/antenna.auto"
	fi
done

echo
echo "$passes passed, $fails failed ($JOB_SH)"
[ "$fails" -eq 0 ] || exit 1
exit 0
