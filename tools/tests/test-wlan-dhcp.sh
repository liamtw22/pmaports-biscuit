#!/bin/sh
# Host test of biscuit-wlan-dhcp, the owner of wlan0's DHCP client: each verb
# with and without a running client, no lease, the wpa_cli -a event entry (the
# same network, another network, a disconnect), stale pidfiles and pidfiles
# that name another program, calls made at the same time, and the listener
# when wpa_supplicant goes away. Not packaged.
#
#     dash tools/tests/test-wlan-dhcp.sh dash
#     busybox sh tools/tests/test-wlan-dhcp.sh "busybox sh"
#
# The argument is the shell the helper runs under (as in test-setup-fallback.sh;
# under busybox it also gets busybox's cat, tr, sed and the other tools it
# calls). Needs a Linux host (or WSL); installs nothing; refuses to run as root.
#
# The helper runs for real, with its paths moved into a temporary tree. The
# process table is real: the fake udhcpc and the fake wpa_cli listener are
# real background processes whose command lines look like the real ones, and
# the helper finds, signals and ends them as it would on the Echo. The fakes:
#   udhcpc   writes its pidfile at start and deconfigures; with $FAKE/lease
#            binds that address; -n without a lease exits 1 and removes the
#            pidfile; otherwise forks a daemon that rewrites the pidfile a
#            moment after the parent has exited (as busybox does) and answers
#            USR1 (renew; with $FAKE/server_down unanswered, and the lease is
#            lost a moment later, as busybox cuts what is left of it to 30 s
#            on USR1), USR2 (release and deconfigure) and TERM (with -R also
#            those; removes the pidfile). event_in_fg: a CONNECTED comes
#            while it asks in the foreground; move_to: the station moves to
#            another network then. Every step goes to $FAKE/calls.
#   wpa_cli  status: COMPLETED and $FAKE/ssid while $FAKE/sup exists.
#            -a ACTION: refuses without $FAKE/sup; drops events queued before
#            it attached (wpa_cli passes none of those); otherwise stays while it
#            exists (and exits when it goes, as wpa_cli's failed PING makes it)
#            and runs ACTION wlan0 EVENT, waiting for it, for each event file
#            (evq.*) the test drops; ev.done lists the events run.
#   ip       addr show / flush on $FAKE/addr.
# Prints PASS or FAIL per check; exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
PKG=$HERE/../../device/testing/device-amazon-biscuit
HELPER=$PKG/biscuit-wlan-dhcp
[ -f "$HELPER" ] || { echo "no $HELPER" >&2; exit 2; }
[ "$(id -u)" = 0 ] && { echo "refusing to run as root" >&2; exit 2; }

if [ -n "${1:-}" ]; then
	JOB_SH=$1
elif [ -n "${BB_ASH_VERSION:-}" ] || case "$(readlink /proc/$$/exe 2>/dev/null)" in *busybox*) true ;; *) false ;; esac; then
	JOB_SH="busybox sh"
else
	JOB_SH=sh
fi

T=$(mktemp -d)
cleanup() {
	pkill -f "$T/bin/" 2>/dev/null
	/bin/sleep 0.3
	pkill -KILL -f "$T/" 2>/dev/null
	rm -rf "$T"
}
trap cleanup EXIT
trap 'exit 130' INT TERM
mkdir -p "$T/bin"
fails=0
pass() { echo "PASS $1"; }
fail() { echo "FAIL $1"; fails=$((fails + 1)); }
check() { # description command...
	_d=$1
	shift
	if "$@"; then pass "$_d"; else fail "$_d"; fi
}

BBPATH=""
case "$JOB_SH" in
busybox*)
	BB=$(command -v busybox) || { echo "no busybox" >&2; exit 2; }
	mkdir -p "$T/bb"
	for t in cat chmod date grep head mkdir rm sed setsid tr; do
		ln -s "$BB" "$T/bb/$t"
	done
	BBPATH=$T/bb: ;;
esac
RUNPATH=$T/bin:$BBPATH$PATH

# --- the fakes ---------------------------------------------------------------

cat > "$T/bin/udhcpc" <<'EOF'
#!/bin/sh
c() { echo "$*" >> "$FAKE/calls"; }
daemon=no
if [ "${1:-}" = --daemon ]; then
	daemon=yes
	shift
fi
mode=
pidf=
rel=no
prev=
for a in "$@"; do
	[ "$prev" = -p ] && pidf=$a
	case "$a" in
	-n) mode=n ;;
	-b) mode=b ;;
	-q) mode=q ;;
	-R) rel=yes ;;
	esac
	prev=$a
done
# bind_noaddr: the client reports a lease but no address shows on wlan0.
bind() { [ -f "$FAKE/bind_noaddr" ] || cat "$FAKE/lease" > "$FAKE/addr"; c "bound"; }
if [ $daemon = no ]; then
	c "udhcpc $*"
	if [ -f "$FAKE/udhcpc_exit" ]; then
		exit "$(cat "$FAKE/udhcpc_exit")"
	fi
	[ -n "$pidf" ] && echo $$ > "$pidf"
	rm -f "$FAKE/addr"
	c deconfig
	# event_in_fg: a CONNECTED comes while this asks in the foreground (once
	# a listener is up, if one comes within a second).
	if [ -f "$FAKE/event_in_fg" ]; then
		rm -f "$FAKE/event_in_fg"
		_w=0
		while ! grep -q "listener up" "$FAKE/calls" && [ $_w -lt 10 ]; do
			/bin/sleep 0.1
			_w=$((_w + 1))
		done
		echo CONNECTED > "$FAKE/evq.fg"
		/bin/sleep 0.5
	fi
	# move_to: the station moves to that network while this asks.
	if [ -f "$FAKE/move_to" ]; then
		cat "$FAKE/move_to" > "$FAKE/ssid"
		rm -f "$FAKE/move_to"
	fi
	if [ -f "$FAKE/lease" ]; then
		bind
		if [ "$mode" = q ]; then
			rm -f "$pidf"
			exit 0
		fi
		st=bound
	else
		if [ "$mode" = n ]; then
			c "no lease, failing"
			rm -f "$pidf"
			exit 1
		fi
		st=init
	fi
	FAKE_ST=$st "$0" --daemon "$@" </dev/null >/dev/null 2>&1 &
	exit 0
fi
st=$FAKE_ST
# USR1 as busybox's udhcpc: a renew; with no server answering (server_down)
# the rest of the lease is cut to 30 s and, after the unanswered renew and
# rebinds (about 12 s; here about half a second), the lease is lost.
lost_in=-1
trap 'c renew; if [ -f "$FAKE/server_down" ]; then c "renew unanswered"; lost_in=5; elif [ -f "$FAKE/lease" ]; then cat "$FAKE/lease" > "$FAKE/addr"; st=bound; fi' USR1
trap 'c release; rm -f "$FAKE/addr"; st=released' USR2
trap 'if [ $rel = yes ]; then c release; rm -f "$FAKE/addr"; c deconfig; fi; rm -f "$pidf"; c exit; exit 0' TERM
# The pidfile is rewritten a moment after the parent has exited.
/bin/sleep 0.2
[ -n "$pidf" ] && echo $$ > "$pidf"
while :; do
	if [ "$st" = init ] && [ -f "$FAKE/lease" ] && [ ! -f "$FAKE/no_bg_bind" ] && [ ! -f "$FAKE/server_down" ]; then
		bind
		st=bound
	fi
	if [ $lost_in -ge 0 ]; then
		lost_in=$((lost_in - 1))
		if [ $lost_in -lt 0 ]; then
			c "lease lost"
			rm -f "$FAKE/addr"
			st=init
		fi
	fi
	/bin/sleep 0.1 &
	wait $!
done
EOF

cat > "$T/bin/wpa_cli" <<'EOF'
#!/bin/sh
ifc=
if [ "${1:-}" = -i ]; then
	ifc=$2
	shift 2
fi
case "${1:-}" in
status)
	[ -f "$FAKE/sup" ] || exit 255
	echo "wpa_state=COMPLETED"
	[ -s "$FAKE/ssid" ] && echo "ssid=$(cat "$FAKE/ssid")"
	exit 0 ;;
-a)
	action=$2
	if [ ! -f "$FAKE/sup" ] || [ -f "$FAKE/listener_refused" ]; then
		echo "Failed to connect to non-global ctrl_ifname: $ifc" >&2
		exit 255
	fi
	# Events from before it attached are not passed to it.
	rm -f "$FAKE"/evq.*
	echo "listener up" >> "$FAKE/calls"
	trap 'echo "listener TERM" >> "$FAKE/calls"; exit 0' TERM
	while [ -f "$FAKE/sup" ]; do
		for e in "$FAKE"/evq.*; do
			[ -f "$e" ] || continue
			ev=$(cat "$e")
			rm -f "$e"
			"$action" "$ifc" "$ev"
			echo "$ev" >> "$FAKE/ev.done"
		done
		/bin/sleep 0.1 &
		wait $!
	done
	echo "listener exit: no supplicant" >> "$FAKE/calls"
	exit 0 ;;
esac
exit 0
EOF

cat > "$T/bin/ip" <<'EOF'
#!/bin/sh
case "$*" in
*"addr show"*)
	[ -f "$FAKE/addr" ] && echo "3: wlan0    inet $(cat "$FAKE/addr") brd 192.0.2.255 scope global wlan0"
	exit 0 ;;
*"addr flush dev wlan0"*)
	echo "ip flush" >> "$FAKE/calls"
	rm -f "$FAKE/addr" ;;
esac
exit 0
EOF
chmod +x "$T/bin"/*

# --- the helper, with its paths in the case's tree --------------------------
# SELF, the action file the listener runs, is a wrapper that runs the helper
# under the shell under test (exec all the way, so the helper's parent is the
# listener, as on the Echo).
sed \
	-e 's#^RUN=/run/biscuit-wlan$#RUN=${FX}/run/biscuit-wlan#' \
	-e 's#^LOG=/var/log/wifi-start.log$#LOG=${FX}/wifi-start.log#' \
	-e 's#^SELF=/usr/libexec/biscuit-wlan-dhcp$#SELF='"$T"'/self#' \
	-e 's#^LOCK_WAIT=30$#LOCK_WAIT=${LOCK_WAIT_T:-30}#' \
	-e 's#^LOG_MAX=1048576$#LOG_MAX=${LOG_MAX_T:-1048576}#' \
	"$HELPER" > "$T/helper.sh"
for p in 'RUN=${FX}/run/biscuit-wlan' 'LOG=${FX}/wifi-start.log' "SELF=$T/self" 'LOCK_WAIT=${LOCK_WAIT_T:-30}' 'LOG_MAX=${LOG_MAX_T:-1048576}'; do
	grep -qxF "$p" "$T/helper.sh" || { echo "rewrite missing: $p" >&2; exit 2; }
done
if grep -v '^[[:space:]]*#' "$T/helper.sh" | grep -E '(>|>>|mv|cp|rm|mkdir|chmod)[^#|]* /(etc|run|opt|var/log|usr)/' >/dev/null; then
	echo "the rewritten helper still names a real path" >&2
	exit 2
fi

# Busybox may run its own ip, udhcpc and sleep before PATH (Ubuntu's does);
# then the fakes are put in front as shell functions, as test-setup-fallback.sh
# does.
WRAP=no
_found=$(env PATH="$RUNPATH" $JOB_SH -c 'command -v ip; command -v udhcpc' | tr '\n' ' ')
if [ "$_found" != "$T/bin/ip $T/bin/udhcpc " ]; then
	case "$JOB_SH" in
	busybox*) ;;
	*) echo "the shell under test does not find the fakes first" >&2; exit 2 ;;
	esac
	WRAP=yes
	for f in ip udhcpc wpa_cli; do
		echo "$f() { \"$T/bin/$f\" \"\$@\"; }"
	done > "$T/fakefns.sh"
	echo "note: $JOB_SH prefers its own applets; the fakes are shell functions here"
fi
if [ "$WRAP" = yes ]; then
	printf '#!/bin/sh\nexec env PATH="%s" %s -c ". %s; . %s" sh "$@"\n' \
		"$RUNPATH" "$JOB_SH" "'$T/fakefns.sh'" "'$T/helper.sh'" > "$T/self"
else
	printf '#!/bin/sh\nexec env PATH="%s" %s "%s" "$@"\n' "$RUNPATH" "$JOB_SH" "$T/helper.sh" > "$T/self"
fi
chmod +x "$T/self"

# --- case helpers ------------------------------------------------------------

N=0
newcase() {
	# The fakes of the case before, gone before this one starts.
	pkill -f "$T/bin/" 2>/dev/null
	_i=0
	while pgrep -f "$T/bin/" >/dev/null && [ $_i -lt 20 ]; do
		/bin/sleep 0.1
		_i=$((_i + 1))
	done
	pkill -KILL -f "$T/bin/" 2>/dev/null
	N=$((N + 1))
	FX=$T/case$N
	FAKE=$FX/fake
	mkdir -p "$FAKE" "$FX/run"
	: > "$FAKE/calls"
	: > "$FX/wifi-start.log"
	: > "$FAKE/sup"
	echo 192.0.2.7/24 > "$FAKE/lease"
	echo NetA > "$FAKE/ssid"
	export FX FAKE
	R=$FX/run/biscuit-wlan
}
h() { # VERB...: the helper, as the scripts call it; its stdout in $FX/out
	env PATH="$RUNPATH" timeout 120 "$T/self" "$@" </dev/null >"$FX/out" 2>/dev/null
	RC=$?
}
verdict() { [ "$(tail -n 1 "$FX/out" 2>/dev/null)" = "dhcp-done $1" ]; }
pidof_file() { cat "$1" 2>/dev/null; }
alive() { [ -n "$1" ] && kill -0 "$1" 2>/dev/null; }
# Live fake processes of one kind (udhcpc daemons; listeners).
nclients() { pgrep -f "$T/bin/udhcpc --daemon" | wc -l | tr -d ' '; }
nlisteners() { pgrep -f "$T/bin/wpa_cli -i wlan0 -a" | wc -l | tr -d ' '; }
calls() { grep -cF -- "$1" "$FAKE/calls"; }
hascall() { grep -qF -- "$1" "$FAKE/calls"; }
nocall() { ! grep -qF -- "$1" "$FAKE/calls"; }
haslog() { grep -qF -- "$1" "$FX/wifi-start.log"; }
is() { [ "$1" = "$2" ]; }
# Waits up to 5 s for COMMAND to succeed.
waitfor() {
	_i=0
	while ! "$@"; do
		[ $_i -ge 50 ] && return 1
		/bin/sleep 0.1
		_i=$((_i + 1))
	done
}
cpid() { pidof_file "$R/udhcpc.pid"; }
lpid() { pidof_file "$R/listener.pid"; }
settled() { alive "$(cpid)" && is "$(nclients)" 1; }
# An event from the listener. Waits until the listener has run the action
# file and, unless "quiet" (an event the entry drops without a word), until
# the detached call it hands the event to has logged and let go of the lock.
EV=0
event() { # EVENT [quiet]
	EV=$((EV + 1))
	_before=$(cat "$FAKE/ev.done" 2>/dev/null | wc -l)
	_lb=$(grep -c 'dhcp: ' "$FX/wifi-start.log")
	echo "$1" > "$FAKE/evq.$EV"
	waitfor sh -c "[ \$(cat '$FAKE/ev.done' 2>/dev/null | wc -l) -gt $_before ]"
	[ "${2:-}" = quiet ] && return 0
	waitfor sh -c "[ \$(grep -c 'dhcp: ' '$FX/wifi-start.log') -gt $_lb ] && [ ! -e '$R/lock' ]"
}
mode_of() { set -- $(ls -ld "$1"); echo "$1"; }
# After a failed check of the case: the fakes' calls, the log and the processes.
diag_from=0
diag() { # LABEL
	[ "$fails" -gt "$diag_from" ] || return 0
	diag_from=$fails
	echo "--- $1: the fakes' calls"
	sed 's/^/    /' "$FAKE/calls"
	echo "--- $1: the log"
	sed 's/^/    /' "$FX/wifi-start.log"
	echo "--- $1: processes"
	pgrep -af "$T/bin/" | sed 's/^/    /'
}

# --- syntax and line ends ----------------------------------------------------

for s in "sh" "dash" "busybox sh"; do
	b=${s%% *}
	command -v "$b" >/dev/null 2>&1 || { echo "note: no $b; its syntax check not run"; continue; }
	check "syntax ($s -n)" $s -n "$HELPER"
done
check "no CR bytes" [ "$(grep -c "$(printf '\r')" "$HELPER")" = 0 ]
check "the helper never asks udhcpc to quit after the lease (-q)" \
	sh -c "! grep -v '^[[:space:]]*#' '$HELPER' | grep -E 'udhcpc .*-q( |\$)'"

# --- 1. start, nothing running, a lease -------------------------------------
newcase "start"
h start
check "1: start: exit 0" is "$RC" 0
check "1: the address is there" [ -f "$FAKE/addr" ]
check "1: udhcpc was asked to wait for a lease and stay" hascall "udhcpc -i wlan0 -n -t 4 -T 3 -p $R/udhcpc.pid"
check "1: never with -q" nocall " -q"
check "1: nor -R (TERM, as at shutdown, does not release the lease)" nocall " -R"
waitfor settled
check "1: one client runs" is "$(nclients)" 1
check "1: its pidfile names it (after the daemon rewrote it)" alive "$(cpid)"
check "1: one listener runs" is "$(nlisteners)" 1
check "1: its pidfile names it" alive "$(lpid)"
check "1: the listener runs this helper as its action file" \
	sh -c "tr '\\0' ' ' < /proc/$(lpid)/cmdline | grep -qF -- '-a $T/self'"
check "1: the network is recorded" grep -qx NetA "$R/ssid"
check "1: under /run only, in a directory only root can read" is "$(mode_of "$R")" drwx------
check "1: the record is mode 0600" is "$(mode_of "$R/ssid")" -rw-------
check "1: no network name in the log" sh -c "! grep -q NetA '$FX/wifi-start.log'"
check "1: logged" haslog "lease obtained; the client stays and renews"
check "1: the log line carries the date" grep -qE '^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} dhcp: lease obtained' "$FX/wifi-start.log"
check "1: the verdict line is printed last (dhcp-done 0)" verdict 0
check "1: the lock is released" [ ! -e "$R/lock" ]
C1=$(cpid)
L1=$(lpid)

# --- 2. start / start-bg with a client running --------------------------------
h start
check "2: start again: exit 0" is "$RC" 0
check "2: no second udhcpc" is "$(calls 'udhcpc -i wlan0')" 1
check "2: the same client" is "$(cpid)" "$C1"
check "2: one listener, the same" sh -c "[ $(nlisteners) = 1 ] && [ '$(lpid)' = '$L1' ]"
h start-bg
check "2: start-bg with a client: exit 0" is "$RC" 0
check "2: still no second udhcpc" is "$(calls 'udhcpc -i wlan0')" 1
check "2: one client" is "$(nclients)" 1

# --- 3. renew --------------------------------------------------------------------
h renew
check "3: renew: exit 0" is "$RC" 0
waitfor hascall renew
check "3: the client was asked to renew (USR1)" hascall renew
check "3: the same client" is "$(cpid)" "$C1"
check "3: the address is kept" [ -f "$FAKE/addr" ]

# --- 4. stop -------------------------------------------------------------------
h stop
check "4: stop: exit 0" is "$RC" 0
check "4: the client released its lease" hascall release
check "4: and exited" sh -c "! kill -0 $C1 2>/dev/null"
check "4: the listener is gone" sh -c "! kill -0 $L1 2>/dev/null"
check "4: no client or listener runs" sh -c "[ $(nclients) = 0 ] && [ $(nlisteners) = 0 ]"
check "4: the address is flushed" [ ! -f "$FAKE/addr" ]
check "4: flushed by the helper too" hascall "ip flush"
check "4: no pidfiles left" sh -c "[ ! -e '$R/udhcpc.pid' ] && [ ! -e '$R/listener.pid' ]"
check "4: the network record is gone" [ ! -e "$R/ssid" ]
: > "$FAKE/calls"
h stop
check "4: stop with nothing running: exit 0" is "$RC" 0
check "4: it still flushes" hascall "ip flush"

# A TERM alone, as every process gets at shutdown: no release, so the lease
# survives a restart of the Echo as it did before.
newcase "TERM alone"
h start
waitfor settled
C1=$(cpid)
: > "$FAKE/calls"
kill -TERM "$C1"
waitfor sh -c "! kill -0 $C1 2>/dev/null"
check "4b: TERM alone: the client exits" hascall exit
check "4b: without a release" nocall release
check "4b: the address stays until the restart" [ -f "$FAKE/addr" ]

# --- 5. start with no lease ----------------------------------------------------------
newcase "no lease"
rm -f "$FAKE/lease"
h start
check "5: start without a lease: exit 1" is "$RC" 1
check "5: udhcpc failed" hascall "no lease, failing"
/bin/sleep 0.5
check "5: no client left" is "$(nclients)" 0
check "5: no listener left" is "$(nlisteners)" 0
check "5: no pidfiles" sh -c "[ ! -e '$R/udhcpc.pid' ] && [ ! -e '$R/listener.pid' ]"
check "5: no network record" [ ! -e "$R/ssid" ]
check "5: no address" [ ! -f "$FAKE/addr" ]
check "5: logged" haslog "dhcp: no lease"
check "5: the verdict line says 1" verdict 1

# udhcpc says it has a lease, and no address shows: no lease, nothing left.
newcase "a lease without an address"
: > "$FAKE/bind_noaddr"
h start
check "5b: start: exit 1" is "$RC" 1
/bin/sleep 0.5
check "5b: the client it started is ended" is "$(nclients)" 0
check "5b: no listener" is "$(nlisteners)" 0
check "5b: no pidfiles" sh -c "[ ! -e '$R/udhcpc.pid' ] && [ ! -e '$R/listener.pid' ]"

# start while a start-bg client is still asking: the caller wants a verdict,
# so that client is replaced by one in the foreground.
newcase "start beside a client still asking"
rm -f "$FAKE/lease"
: > "$FAKE/no_bg_bind"
h start-bg
waitfor settled
C1=$(cpid)
echo 192.0.2.7/24 > "$FAKE/lease"
h start
check "5c: start: exit 0" is "$RC" 0
waitfor settled
check "5c: the client still asking was ended" sh -c "! kill -0 $C1 2>/dev/null"
check "5c: a new one waited for the lease (-n)" hascall "udhcpc -i wlan0 -n"
check "5c: one client" is "$(nclients)" 1
check "5c: an address" [ -f "$FAKE/addr" ]
check "5c: logged" haslog "a client runs without an address; it is started over"

# start with no lease while a start-bg client and its listener run: nothing is
# left, the listener included.
newcase "start, no lease, beside a client still asking and its listener"
rm -f "$FAKE/lease"
h start-bg
waitfor settled
waitfor sh -c "[ \$(pgrep -f '$T/bin/wpa_cli -i wlan0 -a' | wc -l) = 1 ]"
C1=$(cpid)
L1=$(lpid)
check "5d: (precondition) a client and a listener run" sh -c "kill -0 $C1 && kill -0 $L1"
h start
check "5d: start: exit 1" is "$RC" 1
/bin/sleep 0.5
check "5d: the client still asking was ended" sh -c "! kill -0 $C1 2>/dev/null"
check "5d: its listener was ended" sh -c "! kill -0 $L1 2>/dev/null"
check "5d: no client, no listener" sh -c "[ $(nclients) = 0 ] && [ $(nlisteners) = 0 ]"
check "5d: no pidfiles, no record" sh -c "[ ! -e '$R/udhcpc.pid' ] && [ ! -e '$R/listener.pid' ] && [ ! -e '$R/ssid' ]"

# --- 6. start-bg with no lease, then a server answers ----------------------------
newcase "start-bg"
rm -f "$FAKE/lease"
h start-bg
check "6: start-bg without a lease: exit 0" is "$RC" 0
check "6: with -b" hascall "udhcpc -i wlan0 -b -t 4 -T 3 -p $R/udhcpc.pid"
waitfor settled
check "6: one client keeps asking in the background" is "$(nclients)" 1
check "6: one listener" is "$(nlisteners)" 1
echo 192.0.2.8/24 > "$FAKE/lease"
waitfor test -f "$FAKE/addr"
check "6: the address comes when the server answers" grep -qx 192.0.2.8/24 "$FAKE/addr"

# --- 7. renew and restart with nothing running ---------------------------------------
newcase "renew, nothing running"
h renew
check "7: renew with no client: exit 0" is "$RC" 0
check "7: a client is started (start-bg)" hascall "udhcpc -i wlan0 -b -t 4"
waitfor settled
check "7: one client" is "$(nclients)" 1
newcase "restart"
h start
waitfor settled
C1=$(cpid)
L1=$(lpid)
h restart
check "7: restart: exit 0" is "$RC" 0
waitfor settled
check "7: the old client released and exited" sh -c "grep -q release '$FAKE/calls' && ! kill -0 $C1 2>/dev/null"
check "7: a new client" sh -c "[ '$(cpid)' != '$C1' ] && [ $(nclients) = 1 ]"
check "7: with -b" hascall "udhcpc -i wlan0 -b -t 4"
check "7: a new listener, one" sh -c "[ '$(lpid)' != '$L1' ] && [ $(nlisteners) = 1 ]"
check "7: an address" [ -f "$FAKE/addr" ]

# --- 8. events -------------------------------------------------------------------------
newcase "event: the same network"
h start
waitfor settled
C1=$(cpid)
L1=$(lpid)
: > "$FAKE/calls"
# No DHCP server answers (a router whose DHCP is slower than its Wi-Fi, a
# separate server that is down): a renew asked for would lose the address.
: > "$FAKE/server_down"
event CONNECTED
/bin/sleep 1.5
check "8: CONNECTED to the same network: the client is not signalled" nocall renew
check "8: no new client" nocall "udhcpc -i wlan0"
check "8: the same client and listener" sh -c "[ '$(cpid)' = '$C1' ] && [ '$(lpid)' = '$L1' ]"
check "8: logged" haslog "connected to the same network; the client keeps its lease"
check "8: the address is kept, with no server answering" [ -f "$FAKE/addr" ]
check "8: the lease was not lost" nocall "lease lost"
# The fake models busybox's USR1 (precondition of the checks above): the renew
# verb, asked for by hand with no server answering, loses the lease.
h renew
waitfor hascall "lease lost"
check "8: (precondition) a USR1 with no server answering loses the lease in the fake" sh -c "grep -q 'lease lost' '$FAKE/calls' && [ ! -f '$FAKE/addr' ]"

newcase "event: another network"
h start
waitfor settled
C1=$(cpid)
L1=$(lpid)
: > "$FAKE/calls"
echo NetB > "$FAKE/ssid"
echo 198.51.100.9/24 > "$FAKE/lease"
event CONNECTED
waitfor settled
check "8b: CONNECTED to another network: the old lease is released" hascall release
check "8b: and the old client has exited" sh -c "! kill -0 $C1 2>/dev/null"
check "8b: the address was flushed" hascall "ip flush"
check "8b: a new client asks (start-bg)" hascall "udhcpc -i wlan0 -b -t 4"
check "8b: one client" is "$(nclients)" 1
check "8b: the new network's address" grep -qx 198.51.100.9/24 "$FAKE/addr"
check "8b: the listener that called is kept" sh -c "[ '$(lpid)' = '$L1' ] && [ $(nlisteners) = 1 ]"
check "8b: the new network is recorded" grep -qx NetB "$R/ssid"
check "8b: logged" haslog "connected to another network: a new lease is asked for"

newcase "event: disconnect"
h start
waitfor settled
C1=$(cpid)
: > "$FAKE/calls"
event DISCONNECTED
check "8c: DISCONNECTED: nothing is sent to the client" sh -c "! grep -qE 'renew|release|udhcpc|ip flush' '$FAKE/calls'"
check "8c: the address is kept" [ -f "$FAKE/addr" ]
check "8c: the same client" is "$(cpid)" "$C1"
check "8c: logged" haslog "disconnected; the client and the address are kept"

newcase "event: no client"
h start
waitfor settled
C1=$(cpid)
kill -KILL "$C1"
waitfor sh -c "! kill -0 $C1 2>/dev/null"
: > "$FAKE/calls"
event CONNECTED
waitfor settled
check "8d: CONNECTED with no client (a stale pidfile): one is started" hascall "udhcpc -i wlan0 -b -t 4"
check "8d: one client" is "$(nclients)" 1
check "8d: logged" haslog "connected, no client running: one is started"

newcase "event: a client without an address"
rm -f "$FAKE/lease"
h start-bg
waitfor settled
C1=$(cpid)
echo 192.0.2.9/24 > "$FAKE/lease"
rm -f "$FAKE/addr"
: > "$FAKE/no_bg_bind"
: > "$FAKE/calls"
# A client still asking (it does not bind by itself here): the event starts
# it over at once.
event CONNECTED
check "8e: CONNECTED with a client that has no address: started over" haslog "connected, no address: the client is started over"
waitfor settled
check "8e: one client" is "$(nclients)" 1
check "8e: an address" [ -f "$FAKE/addr" ]

newcase "event: recorded before association"
: > "$FAKE/ssid"
h start
waitfor settled
check "8f: nothing recorded while the network was not reported" [ ! -s "$R/ssid" ]
echo NetA > "$FAKE/ssid"
: > "$FAKE/calls"
event CONNECTED
check "8f: CONNECTED: the client is not signalled" nocall renew
check "8f: no new client" nocall "udhcpc -i wlan0"
check "8f: logged" haslog "connected; the client keeps its lease"
check "8f: and the network is recorded" grep -qx NetA "$R/ssid"
check "8f: the record is mode 0600" is "$(mode_of "$R/ssid")" -rw-------

newcase "event: the network not reported"
h start
waitfor settled
C1=$(cpid)
: > "$FAKE/ssid"
: > "$FAKE/calls"
event CONNECTED
check "8h: CONNECTED, no network reported: the client is not signalled" nocall renew
check "8h: nothing restarted" sh -c "! grep -qE 'release|udhcpc|ip flush' '$FAKE/calls' && [ '$(cpid)' = '$C1' ]"
check "8h: logged" haslog "connected (network not reported); the client keeps its lease"
check "8h: the address is kept" [ -f "$FAKE/addr" ]

# The station moves from NetA to NetB while udhcpc asks: which network gave the
# lease is not known, so the next CONNECTED asks again.
newcase "event: the network changed while the lease was asked for"
echo NetB > "$FAKE/move_to"
h start
check "8i: start: exit 0" is "$RC" 0
waitfor settled
check "8i: both names recorded (no single name equals them)" is "$(wc -l < "$R/ssid" | tr -d ' ')" 2
check "8i: logged" haslog "the network changed while the lease was asked for"
C1=$(cpid)
: > "$FAKE/calls"
event CONNECTED
waitfor settled
check "8i: CONNECTED to NetB: the client is started over" haslog "connected to another network: a new lease is asked for"
check "8i: a new client" sh -c "[ '$(cpid)' != '$C1' ] && [ $(nclients) = 1 ]"
check "8i: NetB recorded" grep -qx NetB "$R/ssid"

# A CONNECTED that comes while start-bg's udhcpc asks in the foreground: the
# listener runs already, so it is not missed; it is acted on once the call ends.
newcase "event: CONNECTED during start-bg's foreground"
rm -f "$FAKE/lease"
: > "$FAKE/no_bg_bind"
: > "$FAKE/event_in_fg"
h start-bg
check "8j: start-bg: exit 0" is "$RC" 0
waitfor haslog "connected, no address: the client is started over"
check "8j: the event was acted on (the client started over at once)" haslog "connected, no address: the client is started over"

newcase "event: not from the current listener"
h start
waitfor settled
C1=$(cpid)
: > "$FAKE/calls"
echo NetB > "$FAKE/ssid"
h wlan0 CONNECTED
check "8g: an event whose caller is not the listener: exit 0" is "$RC" 0
check "8g: ignored" haslog "CONNECTED from a listener that is no longer current: ignored"
check "8g: nothing done" sh -c "[ ! -s '$FAKE/calls' ] && [ '$(cpid)' = '$C1' ]"
h wlan1 CONNECTED
check "8g: another interface: exit 0, nothing done" sh -c "[ $RC = 0 ] && [ ! -s '$FAKE/calls' ]"
event SOMETHING-ELSE quiet
/bin/sleep 0.5
check "8g: another event: nothing done" sh -c "[ ! -s '$FAKE/calls' ]"

# --- 9. pidfiles: stale, and naming another program -------------------------------------
newcase "stale pidfile"
mkdir -p "$R"
sh -c 'exit 0' &
DP=$!
wait $DP
echo "$DP" > "$R/udhcpc.pid"
echo "$DP" > "$R/listener.pid"
h start
check "9: start with stale pidfiles: exit 0" is "$RC" 0
waitfor settled
check "9: a client is started" hascall "udhcpc -i wlan0 -n"
check "9: one client, one listener" sh -c "[ $(nclients) = 1 ] && [ $(nlisteners) = 1 ]"

newcase "pidfiles naming another program"
mkdir -p "$R"
/bin/sleep 60 &
OP=$!
echo "$OP" > "$R/udhcpc.pid"
echo "$OP" > "$R/listener.pid"
h start
check "9b: start: exit 0" is "$RC" 0
waitfor settled
check "9b: a client is started (the pidfile was not taken for one)" hascall "udhcpc -i wlan0 -n"
check "9b: one client, one listener" sh -c "[ $(nclients) = 1 ] && [ $(nlisteners) = 1 ]"
check "9b: the other program was not signalled" alive "$OP"
echo "$OP" > "$R/udhcpc.pid"
h stop
check "9b: stop with the pidfile naming it: the other program lives" alive "$OP"
check "9b: stop removed that pidfile" [ ! -e "$R/udhcpc.pid" ]
kill "$OP" 2>/dev/null
pkill -f "$T/bin/udhcpc" 2>/dev/null

# --- 10. calls at the same time ------------------------------------------------------------
newcase "two starts at once"
( h start ) &
A=$!
( h start ) &
B=$!
wait $A
wait $B
waitfor settled
/bin/sleep 0.5
check "10: one udhcpc was started" is "$(calls 'udhcpc -i wlan0')" 1
check "10: one client" is "$(nclients)" 1
check "10: one listener" is "$(nlisteners)" 1
check "10: the lock is released" [ ! -e "$R/lock" ]
diag "10"

newcase "start and start-bg at once"
( h start-bg ) &
A=$!
( h start ) &
B=$!
wait $A
wait $B
waitfor settled
/bin/sleep 0.5
check "10b: one client" is "$(nclients)" 1
check "10b: one listener" is "$(nlisteners)" 1
diag "10b"

# An event that waits for the lock while stop also waits: whichever goes
# first, nothing runs once both are done, and an event that comes after the
# stop does nothing.
newcase "an event and stop at once"
h start
waitfor settled
mkdir -p "$R/lock"
/bin/sleep 60 &
HP=$!
echo "$HP" > "$R/lock/pid"
echo NetB > "$FAKE/ssid"
echo CONNECTED > "$FAKE/evq.x"
( h stop ) &
SP=$!
/bin/sleep 0.5
kill "$HP"
wait "$SP"
waitfor sh -c "grep -q CONNECTED '$FAKE/ev.done' 2>/dev/null"
waitfor sh -c "! pgrep -f 'event CONNECTED' >/dev/null"
/bin/sleep 0.5
check "10c: no client after both" is "$(nclients)" 0
check "10c: no listener after both" is "$(nlisteners)" 0
check "10c: no address" [ ! -f "$FAKE/addr" ]
_sl=$(grep -n 'dhcp: stopped' "$FX/wifi-start.log" | head -1 | cut -d: -f1)
_el=$(grep -n 'dhcp: connected' "$FX/wifi-start.log" | head -1 | cut -d: -f1)
if [ -z "$_el" ] || [ "${_el:-0}" -lt "${_sl:-0}" ]; then
	check "10c: the event acted only before the stop (or not at all)" true
else
	fail "10c: the event acted only before the stop (or not at all)"
fi

# --- 11. the listener and wpa_supplicant -------------------------------------------------------
newcase "the supplicant goes away"
h start
waitfor settled
L1=$(lpid)
C1=$(cpid)
rm -f "$FAKE/sup"
waitfor sh -c "! kill -0 $L1 2>/dev/null"
check "11: (precondition: the fake listener exits when the supplicant goes away)" sh -c "! kill -0 $L1 2>/dev/null"
check "11: the client stays (its lease is still good)" alive "$C1"
: > "$FAKE/sup"
h start-bg
check "11: start-bg after the supplicant is back: exit 0" is "$RC" 0
waitfor sh -c "[ \$(pgrep -f '$T/bin/wpa_cli -i wlan0 -a' | wc -l) = 1 ]"
check "11: a new listener, one" sh -c "[ '$(lpid)' != '$L1' ] && [ $(nlisteners) = 1 ]"
check "11: the same client, no second" sh -c "[ '$(cpid)' = '$C1' ] && [ $(nclients) = 1 ]"

newcase "no supplicant at start"
rm -f "$FAKE/sup"
h start
check "11b: a lease without a supplicant to listen to: exit 0" is "$RC" 0
/bin/sleep 0.3
check "11b: no listener" is "$(nlisteners)" 0
check "11b: the client runs" is "$(nclients)" 1
: > "$FAKE/sup"
h start
/bin/sleep 0.3
check "11b: the next call starts the listener" is "$(nlisteners)" 1

# --- 12. udhcpc cannot run; the lock; usage ---------------------------------------------------
newcase "udhcpc cannot run"
echo 127 > "$FAKE/udhcpc_exit"
h start
check "12: start: exit 4" is "$RC" 4
h start-bg
check "12: start-bg: exit 4" is "$RC" 4
check "12: nothing runs" sh -c "[ $(nclients) = 0 ] && [ $(nlisteners) = 0 ]"
check "12: logged" haslog "udhcpc could not be run (status 127)"

newcase "the lock held"
mkdir -p "$R/lock"
/bin/sleep 60 &
HP=$!
echo "$HP" > "$R/lock/pid"
LOCK_WAIT_T=2
export LOCK_WAIT_T
h start
check "12b: a lock held for LOCK_WAIT: exit 3" is "$RC" 3
check "12b: no verdict line" sh -c "! grep -q dhcp-done '$FX/out'"
check "12b: nothing started" nocall "udhcpc"
check "12b: the holder's lock is left" [ -d "$R/lock" ]
kill "$HP"
wait "$HP" 2>/dev/null
h start
check "12b: a lock whose holder has gone is taken over: exit 0" is "$RC" 0
check "12b: logged" haslog "took over a lock its holder left"
unset LOCK_WAIT_T

newcase "the run directory is not a directory"
: > "$FX/run/biscuit-wlan"
_s0=$(date +%s)
h start
_s1=$(date +%s)
check "12d: exit 3" is "$RC" 3
check "12d: at once, not after the lock wait" [ $((_s1 - _s0)) -le 5 ]
check "12d: nothing started" nocall "udhcpc"
check "12d: logged" haslog "is not a directory; nothing done"

newcase "the log passes its cap"
LOG_MAX_T=2000
export LOG_MAX_T
awk 'BEGIN { for (i = 0; i < 100; i++) print "12:00:00 an older line of the start script" }' > "$FX/wifi-start.log"
h start
check "12e: start: exit 0" is "$RC" 0
check "12e: the earlier lines moved to .1" grep -q "an older line" "$FX/wifi-start.log.1"
check "12e: the log starts again, small" sh -c "[ \$(wc -c < '$FX/wifi-start.log') -lt 2000 ] && ! grep -q 'an older line' '$FX/wifi-start.log'"
check "12e: and says so" haslog "the earlier lines are in"
check "12e: the new log is not readable by others" is "$(mode_of "$FX/wifi-start.log")" -rw-r-----
unset LOG_MAX_T

newcase "usage"
h
check "12c: no verb: exit 2" is "$RC" 2
h bogus
check "12c: an unknown verb: exit 2" is "$RC" 2
check "12c: nothing started" nocall "udhcpc"

pkill -f "$T/bin/" 2>/dev/null
echo
if [ "$fails" -eq 0 ]; then
	echo "all checks passed ($JOB_SH)"
else
	echo "$fails check(s) FAILED ($JOB_SH)"
	exit 1
fi
