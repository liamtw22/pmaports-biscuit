#!/bin/sh
# Host test of wifi.start's trial of a network the settings page saved (the
# marker's first line "page"; biscuit-netcfg.py's restart path): a network that
# gets an address keeps it and the kept networks are put back below it through
# the control socket (biscuit-netcfg.py wifi-trial-merge, run for real), a kept
# entry of the same name replaced, one disabled on disk back enabled, the file
# 0600; SAVE_CONFIG failing leaves the kept file for the next start; a trial
# that fails puts the kept file back and asks for exactly one restart; a trial
# not made, or cut by a power cut, puts the kept file back; and in each case
# the record the page reads (/opt/persist/wifi-trial.result), with no network
# name in wifi-start.log, and no address or access point hardware address in
# any of its lines. Set-up's own trial is covered by
# test-setup-fallback.sh; one case here checks that a "setup" marker still
# leaves no record and puts nothing back. Not packaged.
#
#     busybox sh tools/tests/test-wifi-page-trial.sh
#     dash tools/tests/test-wifi-page-trial.sh dash
#
# The argument is the shell wifi.start runs under (as in
# test-setup-fallback.sh, whose harness this follows). wifi.start runs whole, in
# a temporary directory, its paths moved by sed; biscuit-netcfg.py is copied
# with its paths moved too and runs under the host's python3. wpa_supplicant
# is fake_wpa_ctrl.py (its control socket, scriptable per network name: ok,
# no_dhcp, absent; --save-fail); wpa_cli, ip, iw, pkill, pgrep, setsid,
# reboot, the module tools and biscuit-wlan-dhcp are small fakes that log
# what they are asked (FAKE ...) into wifi-start.log. Needs a Linux host (or
# WSL) with python3; installs nothing and refuses to run as root. Prints PASS
# or FAIL per check; exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
PKG=$HERE/../../device/testing/device-amazon-biscuit
WIFI=$PKG/wifi.start
NETCFG=$PKG/biscuit-netcfg.py
FAKEPY=$HERE/fake_wpa_ctrl.py
for f in "$WIFI" "$NETCFG" "$FAKEPY"; do
	[ -f "$f" ] || { echo "no $f" >&2; exit 2; }
done
[ "$(id -u)" = 0 ] && { echo "refusing to run as root" >&2; exit 2; }
command -v python3 >/dev/null 2>&1 || { echo "no python3" >&2; exit 2; }

if [ -n "${1:-}" ]; then
	JOB_SH=$1
elif [ -n "${BB_ASH_VERSION:-}" ] || case "$(readlink /proc/$$/exe 2>/dev/null)" in *busybox*) true ;; *) false ;; esac; then
	JOB_SH="busybox sh"
else
	JOB_SH=sh
fi

T=$(mktemp -d)
trap 'for p in "$T"/case*/fake/pid; do [ -f "$p" ] && kill "$(cat "$p")" 2>/dev/null; done; rm -rf "$T"' EXIT
mkdir -p "$T/bin"
fails=0
passes=0
pass() { echo "PASS $1"; passes=$((passes + 1)); }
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
	for t in awk cat chmod cp cut date grep head id ln ls mkdir mv rm sed sort tail tr wc; do
		ln -s "$BB" "$T/bb/$t"
	done
	BBPATH=$T/bb: ;;
esac
RUNPATH=$T/bin:$BBPATH$PATH

# --- the fakes -------------------------------------------------------------
# $FX is the case's tree, $FAKE its state, $FXLOG wifi-start.log.

cat > "$T/bin/sleep" <<'EOF'
#!/bin/sh
exit 0
EOF

cat > "$T/bin/iw" <<'EOF'
#!/bin/sh
echo "FAKE iw $*" >> "$FXLOG"
exit 0
EOF

cat > "$T/bin/ip" <<'EOF'
#!/bin/sh
case "$*" in
*"addr show"*)
	[ -f "$FAKE/addr" ] && echo "3: wlan0    inet $(cat "$FAKE/addr")/24 brd 192.0.2.255 scope global wlan0"
	exit 0 ;;
esac
echo "FAKE ip $*" >> "$FXLOG"
case "$*" in
*flush*"dev wlan0"*) rm -f "$FAKE/addr" ;;
esac
exit 0
EOF

# wpa_supplicant -B: the fake control socket on the file it is given, with
# the case's air. Each start's file is kept (sup_conf.N), with whether the
# marker was still there and what the guard named.
cat > "$T/bin/wpa_supplicant" <<'EOF'
#!/bin/sh
echo "FAKE wpa_supplicant $*" >> "$FXLOG"
conf=
while [ $# -gt 0 ]; do
	[ "$1" = -c ] && conf=$2
	shift
done
n=$(($(cat "$FAKE/sup_starts" 2>/dev/null || echo 0) + 1))
echo $n > "$FAKE/sup_starts"
cp "$conf" "$FAKE/sup_conf.$n"
[ -e "$FX/persist/wifi-trial" ] && echo "FAKE marker present at supplicant start" >> "$FXLOG"
[ -f "$FX/run/wifi-trial.active" ] && cp "$FX/run/wifi-trial.active" "$FAKE/guard_at_sup.$n"
set --
while read -r a; do set -- "$@" --air "$a"; done < "$FAKE/air"
[ -f "$FAKE/save_fail" ] && set -- "$@" --save-fail
rm -f "$FX/ctrl/wlan0" "$FAKE/pid"
python3 "$FAKEPY" --ctrl-dir "$FX/ctrl" --state-dir "$FAKE" --conf "$conf" "$@" \
	</dev/null >/dev/null 2>&1 &
i=0
while [ ! -S "$FX/ctrl/wlan0" ] || [ ! -f "$FAKE/pid" ]; do
	i=$((i + 1))
	[ $i -gt 200 ] && { echo "FAKE wpa_supplicant: the fake socket did not come up" >> "$FXLOG"; exit 1; }
	/bin/sleep 0.05
done
: > "$FAKE/sup_running"
exit 0
EOF

cat > "$T/bin/wpa_cli" <<'EOF'
#!/bin/sh
[ "${1:-}" = -i ] && shift 2
case "${1:-}" in
status)
	[ -f "$FAKE/sup_running" ] || exit 255
	s=$(cat "$FAKE/state" 2>/dev/null)
	[ "$s" = COMPLETED ] && printf 'bssid=02:00:00:00:00:01\nfreq=2437\n'
	echo "wpa_state=$s" ;;
*) echo "FAKE wpa_cli $*" >> "$FXLOG" ;;
esac
exit 0
EOF

cat > "$T/bin/pkill" <<'EOF'
#!/bin/sh
echo "FAKE pkill $*" >> "$FXLOG"
[ "${1:-}" = -f ] && shift
case "${1:-}" in
wpa_supplicant)
	[ -f "$FAKE/pid" ] && kill "$(cat "$FAKE/pid")" 2>/dev/null
	rm -f "$FAKE/sup_running" "$FAKE/pid" "$FAKE/state" ;;
esac
exit 0
EOF

cat > "$T/bin/pgrep" <<'EOF'
#!/bin/sh
case "$*" in
*wpa_supplicant*) [ -f "$FAKE/sup_running" ] ;;
*) exit 1 ;;
esac
EOF

cat > "$T/bin/setsid" <<'EOF'
#!/bin/sh
echo "FAKE setsid $*" >> "$FXLOG"
exit 0
EOF

for n in sync lsmod insmod rmmod modprobe reboot rc-service; do
	cat > "$T/bin/$n" <<'EOF'
#!/bin/sh
echo "FAKE ${0##*/} $*" >> "${FXLOG:-/dev/null}"
exit 0
EOF
done
chmod +x "$T"/bin/*

# The DHCP helper: a lease when the router answers and the fake supplicant is
# joined to a network whose air gives one ("COMPLETED yes" in link).
cat > "$T/helper" <<'EOF'
#!/bin/sh
echo "FAKE helper $*" >> "$FXLOG"
case "$1" in
start|start-bg|restart)
	if [ -f "$FAKE/router_up" ] && grep -q '^COMPLETED yes' "$FAKE/link" 2>/dev/null; then
		echo 192.0.2.7 > "$FAKE/addr"
	elif [ "$1" = start ]; then
		echo "dhcp-done 1"
		exit 1
	fi ;;
stop) rm -f "$FAKE/addr" ;;
esac
echo "dhcp-done 0"
exit 0
EOF
chmod +x "$T/helper"

# --- the scripts under test, their paths moved --------------------------------

sed \
	-e 's#/lib/modules/#${FX}/lib/modules/#g' \
	-e 's#/sys/#${FX}/sys/#g' \
	-e 's#/proc/net/wlan/#${FX}/proc/net/wlan/#g' \
	-e 's#/opt/persist#${FX}/persist#g' \
	-e 's#\([^r]\)/run/#\1${FX}/run/#g' \
	-e 's#/var/log/#${FX}/var/log/#g' \
	-e 's#/etc/wpa_supplicant/wpa_supplicant\.conf#${FX}/etc/wpa_supplicant/wpa_supplicant.conf#' \
	-e 's#/usr/bin/biscuit-#${FX}/bin/biscuit-#g' \
	-e 's#/usr/libexec/#${FX}/libexec/#g' \
	-e 's#while \[ \$i -lt 30 \]#while [ $i -lt 2 ]#' \
	-e 's#^UPTIME=/proc/uptime$#UPTIME=${FX}/proc/uptime#' \
	"$WIFI" > "$T/wifi.start"
if grep -v '^[[:space:]]*#' "$T/wifi.start" |
	grep -E '(>|>>|mv|cp|rm|mkdir|ln|chmod|tee|sed -i)[^#|]* /(etc|run|opt|var/log|usr/bin|sys|proc)/' >/dev/null; then
	echo "the rewritten wifi.start still names a real path" >&2
	exit 2
fi
for p in 'TRIAL_RESULT=${FX}/persist/wifi-trial.result' 'NETCFG=${FX}/bin/biscuit-netcfg.py' \
	'TRIAL=${FX}/persist/wifi-trial' 'GUARD=${FX}/run/wifi-trial.active' \
	'TRIAL_RESTART=${FX}/run/wifi-trial.restart' 'UPTIME=${FX}/proc/uptime'; do
	grep -qxF "$p" "$T/wifi.start" || { echo "wifi.start rewrite missing: $p" >&2; exit 2; }
done

# biscuit-netcfg.py for a case: its paths in the case's tree.
cat > "$T/mknetcfg.py" <<'EOF'
import re, sys
src, dst, fx = sys.argv[1:4]
consts = {
    "WPA_CTRL_DIR": fx + "/ctrl",
    "WPA_CLIENT_DIR": fx + "/client",
    "WPA_CONF": fx + "/etc/wpa_supplicant/wpa_supplicant.conf",
    "WPA_CONF_PREV": fx + "/etc/wpa_supplicant/wpa_supplicant.conf.prev",
    "WIFI_LOG": fx + "/var/log/netcfg.log",
    "WIFI_TRIAL": fx + "/persist/wifi-trial",
    "WIFI_TRIAL_RESULT": fx + "/persist/wifi-trial.result",
    "WIFI_TRIAL_RESTART": fx + "/run/wifi-trial.restart",
    "WIFI_RESTART_NEEDED": fx + "/run/wifi-restart-needed",
    "WIFI_RUNDIR": fx + "/run/biscuit-wifi",
    "CTRL_TIMEOUT": 2.0,
}
text = open(src, encoding="utf-8").read()
for k, v in consts.items():
    text, n = re.subn(r"(?m)^%s = .*$" % k, "%s = %r" % (k, v), text)
    if n != 1:
        sys.exit("constant %s not found once" % k)
open(dst, "w", encoding="utf-8").write(text)
EOF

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
_found=$(env PATH="$RUNPATH" $JOB_SH -c 'command -v pkill; command -v ip; command -v sleep' | tr '\n' ' ')
if [ "$_found" != "$T/bin/pkill $T/bin/ip $T/bin/sleep " ]; then
	case "$JOB_SH" in
	busybox*) ;;
	*) echo "the shell under test does not find the fakes first" >&2; exit 2 ;;
	esac
	WRAP=yes
	for f in "$T"/bin/*; do
		case "${f##*/}" in
		*-*) ;;
		*) echo "${f##*/}() { \"$f\" \"\$@\"; }" ;;
		esac
	done > "$T/fakefns.sh"
	echo "note: $JOB_SH prefers its own applets; the fakes are shell functions here"
fi

# --- case helpers ----------------------------------------------------------

ODD='a "q#uoted" pass\word $HOME'
N=0
newcase() {
	N=$((N + 1))
	FX=$T/case$N
	FAKE=$FX/fake
	mkdir -p "$FAKE" "$FX/ctrl" "$FX/client" "$FX/run" "$FX/persist" "$FX/bin" "$FX/libexec" \
		"$FX/etc/wpa_supplicant" "$FX/var/log" "$FX/sys/class/net/wlan0"
	chmod 700 "$FX/client"
	cp "$T/helper" "$FX/libexec/biscuit-wlan-dhcp"
	python3 "$T/mknetcfg.py" "$NETCFG" "$FX/bin/biscuit-netcfg.py" "$FX" ||
		{ echo "could not copy biscuit-netcfg.py" >&2; exit 2; }
	printf '#!/bin/sh\necho "FAKE biscuit-setup.sh $*" >> "$FXLOG"\n' > "$FX/bin/biscuit-setup.sh"
	chmod +x "$FX/bin/biscuit-setup.sh"
	CONF=$FX/etc/wpa_supplicant/wpa_supplicant.conf
	PREV=$CONF.prev
	RES=$FX/persist/wifi-trial.result
	RESTARTING=$FX/run/wifi-trial.restart
	WLOG=$FX/var/log/wifi-start.log
	id -un > "$FX/persist/provisioned"
	: > "$FAKE/air"
	: > "$FAKE/router_up"
}
air() { echo "$1" >> "$FAKE/air"; }
# conf FILE BLOCK...: a file as wpa_supplicant writes it; a BLOCK is
# "NAME|PSK|extra line|...".
conf() {
	_f=$1
	shift
	( umask 077
	  printf 'ctrl_interface=/var/run/wpa_supplicant\nupdate_config=1\n'
	  for b in "$@"; do
		_n=${b%%|*}
		_r=${b#*|}
		_p=${_r%%|*}
		printf 'network={\n\tssid="%s"\n\tpsk="%s"\n' "$_n" "$_p"
		case "$_r" in
		*"|"*)
			_x=${_r#*|}
			while [ -n "$_x" ]; do
				printf '\t%s\n' "${_x%%|*}"
				case "$_x" in *"|"*) _x=${_x#*|} ;; *) _x="" ;; esac
			done ;;
		esac
		printf '}\n'
	  done ) > "$_f"
	chmod 600 "$_f"
}
page_marker() { printf 'page\naction=%s\n' "${1:-join}" > "$FX/persist/wifi-trial"; }
pending() { printf 'origin=page\naction=%s\nresult=%s\nreason=\n' "${2:-join}" "${1:-pending}" > "$RES"; }
run_wifi() {
	if [ -f "$WLOG" ]; then
		cat "$WLOG" >> "$WLOG.all"
		: > "$WLOG"
	fi
	FX=$FX FAKE=$FAKE FXLOG=$WLOG FAKEPY=$FAKEPY
	export FX FAKE FXLOG FAKEPY
	runsh "$T/wifi.start" > "$FX/out" 2>&1
	RC=$?
	# Commands sent while the start ran, and the fake ended.
	[ -f "$FAKE/pid" ] && kill "$(cat "$FAKE/pid")" 2>/dev/null
	rm -f "$FAKE/pid" "$FAKE/sup_running"
}
wlog() { grep -qF -- "$1" "$WLOG"; }
nowlog() { ! grep -qF -- "$1" "$WLOG"; }
wlogn() { grep -cF -- "$1" "$WLOG"; }
same() { cmp -s "$1" "$2"; }
absent() { [ ! -e "$1" ]; }
mode_of() { set -- $(ls -l "$1"); echo "$1"; }
is_mode600() { [ "$(mode_of "$1")" = "-rw-------" ]; }
count_is() { [ "$1" = "$2" ]; }
record_is() { # RESULT REASON ACTION
	printf 'origin=page\naction=%s\nresult=%s\nreason=%s\n' "${3:-join}" "$1" "$2" > "$T/want"
	cmp -s "$T/want" "$RES"
}
no_names() { # FILE...: no test network name
	! cat "$@" 2>/dev/null | grep -qE 'HomeNet|Spare|NewNet'
}
sent() { # COMMAND: how many the fake supplicant received (0 with none at all)
	if [ -f "$FAKE/commands" ]; then grep -c -- "^$1" "$FAKE/commands"; else echo 0; fi
}

# --- syntax and line ends --------------------------------------------------

check "wifi.start: syntax ($JOB_SH -n)" $JOB_SH -n "$WIFI"
check "wifi.start: no CR bytes" [ "$(grep -c "$(printf '\r')" "$WIFI")" = 0 ]
check "this test: no CR bytes" [ "$(grep -c "$(printf '\r')" "$0")" = 0 ]

# --- 1. a page trial that works: the kept networks back below it -------------
newcase "1 join works"
conf "$CONF" "NewNet|new-pass-1"
conf "$PREV" "HomeNet|home-pass-1|priority=3" "Spare|$ODD|disabled=1" "NewNet|old-wrong-1"
cp "$PREV" "$T/kept1"
cp "$CONF" "$T/tried1"
page_marker join
pending pending join
air NewNet=ok
air HomeNet=ok
air Spare=ok
run_wifi
check "1: the start ends 0" [ "$RC" = 0 ]
check "1: the trial is announced (page)" wlog "trying the network the settings page saved, alone and once (1 network block in the file); the ones that worked are kept"
check "1: the setup wording is not used" nowlog "trying the network setup saved"
check "1: the supplicant started once" count_is "$(cat "$FAKE/sup_starts")" 1
check "1: it started on the network tried alone" same "$FAKE/sup_conf.1" "$T/tried1"
check "1: the marker was gone when it started" nowlog "FAKE marker present at supplicant start"
check "1: the guard named this start then" [ -s "$FAKE/guard_at_sup.1" ]
check "1: the guard is gone after" absent "$FX/run/wifi-trial.active"
check "1: the marker is gone" absent "$FX/persist/wifi-trial"
check "1: the kept file is gone" absent "$PREV"
printf 'ctrl_interface=/var/run/wpa_supplicant\nupdate_config=1\nnetwork={\n\tssid="NewNet"\n\tpsk="new-pass-1"\n\tpriority=4\n}\nnetwork={\n\tssid="HomeNet"\n\tpsk="home-pass-1"\n\tpriority=3\n}\nnetwork={\n\tssid="Spare"\n\tpsk="%s"\n}\n' "$ODD" > "$T/want1"
check "1: saved: the new network on top, the kept ones below, the same name replaced, the disabled one enabled" same "$CONF" "$T/want1"
check "1: the passphrase with quotes, spaces, a backslash, \$ and # is kept as it was" grep -qxF "	psk=\"$ODD\"" "$CONF"
check "1: the file is 0600" is_mode600 "$CONF"
check "1: two kept networks were added" count_is "$(sent ADD_NETWORK)" 2
check "1: saved once" count_is "$(sent SAVE_CONFIG)" 1
check "1: nothing that leaves the link was sent" count_is "$(grep -cE '^(SELECT_NETWORK|DISABLE_NETWORK|REMOVE_NETWORK|SCAN|REASSOCIATE|RECONNECT|DISCONNECT)' "$FAKE/commands")" 0
check "1: the passphrases are on no command line (sent over the socket)" nowlog "home-pass-1"
check "1: the record: joined" record_is joined ""
check "1: the record is 0600" is_mode600 "$RES"
check "1: logged as kept" wlog "the network the settings page saved works; the networks that were kept are back below it, and saved"
check "1: no restart asked for" nowlog "reboot-checked"
check "1: no network name in wifi-start.log" no_names "$WLOG"
check "1: nor in the record" no_names "$RES"
# The next start: nothing left to do, the record kept for the page.
run_wifi
check "1b: the next start leaves the file" same "$CONF" "$T/want1"
check "1b: and the record" record_is joined ""
check "1b: and asks for no restart" nowlog "reboot-checked"

# --- 2. SAVE_CONFIG fails ----------------------------------------------------
newcase "2 save fails"
conf "$CONF" "NewNet|new-pass-1"
conf "$PREV" "HomeNet|home-pass-1" "Spare|spare-pass-1|disabled=1"
cp "$PREV" "$T/kept2"
cp "$CONF" "$T/tried2"
page_marker join
pending
air NewNet=ok
air HomeNet=ok
: > "$FAKE/save_fail"
run_wifi
check "2: the start ends 0 (on the new network)" [ "$RC" = 0 ]
check "2: the kept file stays" same "$PREV" "$T/kept2"
check "2: the saved file is the one tried" same "$CONF" "$T/tried2"
check "2: the file is 0600" is_mode600 "$CONF"
check "2: the record: unsaved" record_is unsaved merge
check "2: logged with the reason" wlog "could not be put back (save); the next start puts them back"
check "2: no restart asked for" nowlog "reboot-checked"
rm -f "$FAKE/save_fail"
run_wifi
check "2b: the next start puts the kept file back" same "$CONF" "$T/kept2"
check "2b: the kept file is gone" absent "$PREV"
check "2b: the record: failed, the kept networks could not be put back" record_is failed merge
check "2b: logged" wlog "the Wi-Fi change made on the settings page did not stay: the networks that were kept are back, without the new one"
check "2b: no restart" nowlog "reboot-checked"
check "2b: no network name in wifi-start.log" no_names "$WLOG"
run_wifi
check "2c: the start after it leaves the record" record_is failed merge

# --- 3. no address: the kept file back, exactly one restart --------------------
newcase "3 no address"
conf "$CONF" "NewNet|new-pass-1"
conf "$PREV" "HomeNet|home-pass-1" "Spare|spare-pass-1"
cp "$PREV" "$T/kept3"
page_marker join
pending
air NewNet=no_dhcp
air HomeNet=ok
run_wifi
check "3: the start ends 0" [ "$RC" = 0 ]
check "3: logged with the page's wording" wlog "attempt 1: the network the settings page saved did not connect (associated, but no address)"
check "3: the kept file is back" same "$CONF" "$T/kept3"
check "3: the kept file is gone" absent "$PREV"
check "3: the file is 0600" is_mode600 "$CONF"
check "3: the record: failed, no address" record_is failed no_address
check "3: one restart is asked for, through the checks" count_is "$(wlogn "FAKE setsid ${FX}/bin/biscuit-setup.sh reboot-checked the network the settings page saved did not connect")" 1
check "3: the supplicant runs on the kept file until then" same "$FAKE/sup_conf.2" "$T/kept3"
check "3: the guard is gone" absent "$FX/run/wifi-trial.active"
check "3: no merge was made" count_is "$(sent ADD_NETWORK)" 0
check "3: no network name in wifi-start.log" no_names "$WLOG"
check "3: the page is told a restart is on its way" [ -e "$RESTARTING" ]
# The restart: no marker, the old network (and /run is empty again).
rm -f "$RESTARTING"
run_wifi
check "3b: the start after it joins the kept network" wlog "up: freq="
check "3b: and asks for no further restart" nowlog "reboot-checked"
check "3b: the record stays failed" record_is failed no_address
check "3b: exactly one restart in the two starts" count_is "$(cat "$WLOG" "$WLOG.all" | grep -c 'reboot-checked')" 1
check "3b: nothing says a restart is on its way" absent "$RESTARTING"

# --- 4. not associated (a wrong password or not on the air) ------------------
newcase "4 not associated"
conf "$CONF" "NewNet|new-pass-1"
conf "$PREV" "HomeNet|home-pass-1"
cp "$PREV" "$T/kept4"
page_marker select
pending pending select
air HomeNet=ok
run_wifi
check "4: the kept file is back" same "$CONF" "$T/kept4"
check "4: the record: failed, not joined" record_is failed no_join select
check "4: one restart is asked for" count_is "$(wlogn "reboot-checked")" 1

# --- 5. a power cut after the marker was used up ------------------------------
newcase "5 power cut"
conf "$CONF" "NewNet|new-pass-1"
conf "$PREV" "HomeNet|home-pass-1"
cp "$PREV" "$T/kept5"
pending trying
air NewNet=ok
air HomeNet=ok
run_wifi
check "5: the kept file is back" same "$CONF" "$T/kept5"
check "5: the kept file is gone" absent "$PREV"
check "5: the record: failed, interrupted" record_is failed interrupted
check "5: logged" wlog "the Wi-Fi change made on the settings page was not completed (interrupted)"
check "5: no restart" nowlog "reboot-checked"
check "5: it joins the kept network" wlog "up: freq="
check "5: on the kept file" same "$FAKE/sup_conf.1" "$T/kept5"

# --- 6. not tried: set-up holds its lock at this start -------------------------
newcase "6 not tried"
conf "$CONF" "NewNet|new-pass-1"
conf "$PREV" "HomeNet|home-pass-1"
cp "$PREV" "$T/kept6"
page_marker forget
pending pending forget
mkdir "$FX/run/biscuit-setup.lock"
air HomeNet=ok
run_wifi
check "6: the kept file is back" same "$CONF" "$T/kept6"
check "6: the marker is gone" absent "$FX/persist/wifi-trial"
check "6: logged with the page's wording" wlog "not trying the network the settings page saved: setup is asked for at this start"
check "6: the record: failed, not tried" record_is failed not_tried forget

# --- 7. not tried: no owner account -------------------------------------------
newcase "7 no owner"
conf "$CONF" "NewNet|new-pass-1"
conf "$PREV" "HomeNet|home-pass-1"
cp "$PREV" "$T/kept7"
page_marker join
pending
echo no-such-account-n5 > "$FX/persist/provisioned"
air HomeNet=ok
run_wifi
check "7: the kept file is back" same "$CONF" "$T/kept7"
check "7: the record: failed, not tried" record_is failed not_tried

# --- 8. "Connect" on a saved network ----------------------------------------
newcase "8 select works"
conf "$CONF" "Spare|spare-pass-1"
conf "$PREV" "HomeNet|home-pass-1" "Spare|spare-pass-1|disabled=1"
page_marker select
pending pending select
air Spare=ok
air HomeNet=ok
run_wifi
printf 'ctrl_interface=/var/run/wpa_supplicant\nupdate_config=1\nnetwork={\n\tssid="Spare"\n\tpsk="spare-pass-1"\n\tpriority=1\n}\nnetwork={\n\tssid="HomeNet"\n\tpsk="home-pass-1"\n}\n' > "$T/want8"
check "8: saved: the network chosen on top, the other below" same "$CONF" "$T/want8"
check "8: one network added" count_is "$(sent ADD_NETWORK)" 1
check "8: the record: joined (select)" record_is joined "" select
check "8: the file is 0600" is_mode600 "$CONF"

# --- 9. Forget of the network the Echo was on ----------------------------------
newcase "9 forget works"
conf "$CONF" "Spare|spare-pass-1"
conf "$PREV" "HomeNet|home-pass-1" "Spare|spare-pass-1"
page_marker forget
pending pending forget
air Spare=ok
air HomeNet=ok
run_wifi
printf 'ctrl_interface=/var/run/wpa_supplicant\nupdate_config=1\nnetwork={\n\tssid="Spare"\n\tpsk="spare-pass-1"\n}\n' > "$T/want9"
check "9: saved without the forgotten network" same "$CONF" "$T/want9"
check "9: nothing added" count_is "$(sent ADD_NETWORK)" 0
check "9: the kept file is gone" absent "$PREV"
check "9: the record: joined (forget)" record_is joined "" forget

# --- 10. the merge cannot run ----------------------------------------------
newcase "10 merge cannot run"
conf "$CONF" "NewNet|new-pass-1"
conf "$PREV" "HomeNet|home-pass-1"
cp "$PREV" "$T/kept10"
page_marker join
pending
air NewNet=ok
rm -f "$FX/bin/biscuit-netcfg.py"
run_wifi
check "10: the start ends 0" [ "$RC" = 0 ]
check "10: the kept file stays" same "$PREV" "$T/kept10"
check "10: the record: unsaved" record_is unsaved merge
check "10: logged with the status" wlog "could not be put back (status 2)"

# --- 11. a record left pending with nothing to try -----------------------------
newcase "11 pending, nothing to try"
conf "$CONF" "HomeNet|home-pass-1"
cp "$CONF" "$T/c11"
pending pending
air HomeNet=ok
run_wifi
check "11: the file is left" same "$CONF" "$T/c11"
check "11: the record: failed, interrupted" record_is failed interrupted

# --- 12. set-up's trial is unchanged ------------------------------------------
newcase "12 setup marker"
conf "$CONF" "NewNet|new-pass-1"
conf "$PREV" "HomeNet|home-pass-1"
cp "$CONF" "$T/tried12"
printf 'setup\n' > "$FX/persist/wifi-trial"
air NewNet=ok
run_wifi
check "12: set-up's wording" wlog "trying the network setup saved, alone and once; the one that worked is kept"
check "12: the new network replaces the kept one" same "$CONF" "$T/tried12"
check "12: the kept file is gone" absent "$PREV"
check "12: no record is written" absent "$RES"
check "12: nothing was merged" absent "$FAKE/commands"
check "12: set-up's line" wlog "the network setup saved works; it replaces the one that was kept"
newcase "12b setup marker fails"
conf "$CONF" "NewNet|new-pass-1"
conf "$PREV" "HomeNet|home-pass-1"
cp "$PREV" "$T/kept12"
printf 'setup\n' > "$FX/persist/wifi-trial"
air HomeNet=ok
run_wifi
check "12b: set-up's wording" wlog "attempt 1: the network setup saved did not connect (not connected"
check "12b: set-up's restart reason" wlog "reboot-checked the network setup saved did not connect"
check "12b: the kept file is back" same "$CONF" "$T/kept12"
check "12b: no record is written" absent "$RES"
check "12b: nothing written for the settings page's refusal" absent "$RESTARTING"

# --- 13. a record of set-up's or an older start is left alone --------------------
newcase "13 a finished record"
conf "$CONF" "HomeNet|home-pass-1"
pending failed
air HomeNet=ok
run_wifi
check "13: a finished record is not rewritten" record_is failed ""

# --- 14. a power cut after the merge saved, before the kept file went ----------
newcase "14 saved, kept file still there"
conf "$CONF" "NewNet|new-pass-1" "HomeNet|home-pass-1"
conf "$PREV" "HomeNet|home-pass-1"
cp "$PREV" "$T/kept14"
pending saved
air HomeNet=ok
run_wifi
check "14: the kept file is put back" same "$CONF" "$T/kept14"
check "14: the kept file is gone" absent "$PREV"
check "14: the record: failed, interrupted" record_is failed interrupted
check "14: logged" wlog "the Wi-Fi change made on the settings page was cut off after it was saved"
check "14: no restart" nowlog "reboot-checked"

# --- 15. a power cut after the kept file went, before the record said joined ----
newcase "15 saved, kept file gone"
conf "$CONF" "NewNet|new-pass-1|priority=1" "HomeNet|home-pass-1"
cp "$CONF" "$T/c15"
pending saved
air NewNet=ok
air HomeNet=ok
run_wifi
check "15: the file is left" same "$CONF" "$T/c15"
check "15: the record: joined" record_is joined ""
check "15: logged" wlog "the Wi-Fi change made on the settings page was saved before a power cut; it stays"
check "15: no restart" nowlog "reboot-checked"

# --- 16. "unsaved", and set-up has since put the kept file back ---------------
newcase "16 unsaved, kept file already back"
conf "$CONF" "HomeNet|home-pass-1"
pending unsaved
printf 'origin=page\naction=join\nresult=unsaved\nreason=merge\n' > "$RES"
air HomeNet=ok
run_wifi
check "16: the record: failed, the kept networks could not be put back" record_is failed merge

# --- 17. a set-up trial at the start that would have tried the page's ---------
newcase "17 setup trial over a page change"
conf "$CONF" "NewNet|new-pass-1"
conf "$PREV" "HomeNet|home-pass-1"
cp "$CONF" "$T/tried17"
printf 'setup\n' > "$FX/persist/wifi-trial"
pending pending
air NewNet=ok
run_wifi
check "17: set-up's trial as before" wlog "trying the network setup saved, alone and once; the one that worked is kept"
check "17: the new network replaces the kept one" same "$CONF" "$T/tried17"
check "17: nothing was merged" absent "$FAKE/commands"
check "17: the page's record: failed, not tried" record_is failed not_tried
newcase "17b setup trial over a page change that is finished"
conf "$CONF" "NewNet|new-pass-1"
conf "$PREV" "HomeNet|home-pass-1"
printf 'setup\n' > "$FX/persist/wifi-trial"
pending joined
air NewNet=ok
run_wifi
check "17b: a finished record is left" record_is joined ""

# --- 18. the kept file cannot be put back (a store that cannot be written) ------
newcase "18 read-only, not tried"
conf "$CONF" "NewNet|new-pass-1"
conf "$PREV" "HomeNet|home-pass-1"
cp "$CONF" "$T/tried18"
cp "$PREV" "$T/kept18"
pending pending
air HomeNet=ok
air NewNet=ok
chmod 555 "$FX/etc/wpa_supplicant"
run_wifi
chmod 755 "$FX/etc/wpa_supplicant"
check "18: the start ends 0" [ "$RC" = 0 ]
check "18: logged" wlog "could not put back the saved network an interrupted join left behind; this start uses it where it is"
check "18: not 'restored'" nowlog "restored the saved network"
check "18: the supplicant runs on the kept file" same "$FAKE/sup_conf.1" "$T/kept18"
check "18: the files are as they were" same "$PREV" "$T/kept18"
check "18: the file beside it too" same "$CONF" "$T/tried18"
check "18: it joins the kept network" wlog "up: freq="

newcase "19 read-only, trial failed"
conf "$CONF" "NewNet|new-pass-1"
conf "$PREV" "HomeNet|home-pass-1"
cp "$PREV" "$T/kept19"
page_marker join
pending
air NewNet=no_dhcp
air HomeNet=ok
chmod 555 "$FX/etc/wpa_supplicant"
run_wifi
chmod 755 "$FX/etc/wpa_supplicant"
check "19: the trial was made" wlog "attempt 1: the network the settings page saved did not connect (associated, but no address)"
check "19: logged" wlog "could not put back the one that worked; it is used where it is"
check "19: the supplicant after it runs on the kept file" same "$FAKE/sup_conf.2" "$T/kept19"
check "19: the record: failed, no address" record_is failed no_address
check "19: one restart is asked for" count_is "$(wlogn "reboot-checked")" 1

# --- 20. no address in the start's log ------------------------------------------
# No line of any case's wifi-start.log holds the station's address or the
# access point's hardware address (the up line names neither any more).
start_logs_clean() {
	cat "$T"/case*/var/log/wifi-start.log* > "$T/all-start.log" 2>/dev/null
	grep -q ' up: freq=' "$T/all-start.log" &&
		! grep -qE '192\.0\.2\.7|02:00:00:00:00:01' "$T/all-start.log"
}
check "20: no start log line holds the station's address or the access point's hardware address" start_logs_clean

echo
echo "$passes passed, $fails failed ($JOB_SH)"
[ $fails -eq 0 ] || exit 1
exit 0
