#!/bin/sh
# Host test of the saved-network handling around setup mode: biscuit-setup.sh
# (the saved network is kept while a new one is tried and put back when the new
# one does not connect, the station is resynchronised after a session that did
# not end in a working join, a network name or password with control
# characters is refused; on a station still linked through a driver without the
# disconnect fix, the new network is saved for a trial after a restart, and no
# linked supplicant is stopped at the end), the block of wifi.start that
# restores an interrupted join, the whole of wifi.start for that trial, and
# biscuit-factory-reset.sh; and how both scripts use biscuit-wlan-dhcp, the
# owner of wlan0's DHCP client (its own test is test-wlan-dhcp.sh), including
# wifi.start's way back to the old udhcpc call when the helper is missing or
# fails. Not packaged.
#
#     busybox sh tools/tests/test-setup-fallback.sh
#     dash tools/tests/test-setup-fallback.sh dash
#     sh tools/tests/test-setup-fallback.sh "busybox sh"
#
# The argument is the shell the scripts under test run under (the shell running
# this file by default: busybox ash when started with busybox, else sh). Under
# busybox the scripts also get busybox's grep, sed, awk and the other tools they
# call, as on the Echo. Needs a Linux host (or WSL); installs nothing and
# refuses to run as root.
#
# biscuit-setup.sh runs for real, in a temporary directory: sed rewrites its
# paths (and shortens its window to 4 s and the wait for association to a
# moment), and fakes stand in for hostapd, dnsmasq, iw, ip, wpa_supplicant,
# wpa_cli, wpa_passphrase, udhcpc, pkill and the portal. biscuit-wlan-dhcp
# runs for real, its paths moved the same way, on the same fakes (the fake
# udhcpc stays in no process table, so the helper finds no client running and
# its stop is a flush). The fakes keep the
# station in files: whether an address is present (sta_ip), whether a supplicant
# is running (sup_running) and what it reports (state: COMPLETED only if the
# config it was started with holds the case's good_ssid). Every call the fakes
# receive is written to the same log as the script's own lines (FAKE ...), so
# the order of events can be read from one file.
# Prints PASS or FAIL per check; exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
PKG=$HERE/../../device/testing/device-amazon-biscuit
SETUP=$PKG/biscuit-setup.sh
WIFI=$PKG/wifi.start
RESET=$PKG/biscuit-factory-reset.sh
WDHCP=$PKG/biscuit-wlan-dhcp
# Optional: wifi.start as it was before biscuit-wlan-dhcp (BASE_WIFI=FILE, a
# copy taken with git show), for section 21's comparison.
BASE_WIFI=${BASE_WIFI:-}
for f in "$SETUP" "$WIFI" "$RESET" "$WDHCP"; do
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

# --- the fakes -------------------------------------------------------------
# $FAKE holds the state, $FXLOG is the session's log, $FX the case's tree.

cat > "$T/bin/sleep" <<'EOF'
#!/bin/sh
# Instant, except the two-second waits of the loop that watches the window,
# which need a little real time to reach the deadline.
[ "${1:-}" = 2 ] && exec /bin/sleep 0.3
# job_polls: the running package job ends after that many one-second sleeps
# (the wait for it polls every second).
if [ "${1:-}" = 1 ] && [ -f "$FAKE/job_polls" ]; then
	n=$(($(cat "$FAKE/job_polls") - 1))
	echo "$n" > "$FAKE/job_polls"
	[ "$n" -le 0 ] && echo state=ok > "$FX/run/biscuit-packages/status"
fi
# term_in_wait (sent by the grep below): every sleep after the signal is
# counted in sleeps_after_term.
[ -f "$FAKE/term_sent" ] && echo x >> "$FAKE/sleeps_after_term"
exit 0
EOF

# grep as Alpine's busybox builds it (without CONFIG_EXTRA_COMPAT): a line
# ends at its first NUL, so nothing after the first argument of a
# /proc/PID/cmdline file matches. Modelled for that file only; every other call
# goes to the grep the scripts would otherwise run.
# term_in_wait: the session is stopped (TERM, as the service's stop sends it)
# at its first look at a running package job's status, the start of its wait.
if [ -n "$BBPATH" ]; then REALGREP="$BB grep"; else REALGREP=$(command -v grep); fi
cat > "$T/bin/grep" <<EOF
#!/bin/sh
if [ -f "\$FAKE/term_in_wait" ] && [ "\$1" = -qx ] && [ "\$2" = state=running ]; then
	rm -f "\$FAKE/term_in_wait"
	: > "\$FAKE/term_sent"
	kill -TERM "\$(cat "\$FX/run/biscuit-setup.pid")"
fi
if [ \$# -eq 3 ]; then
	case "\$3" in
	/proc/[0-9]*/cmdline)
		{ tr '\\0' '\\n' < "\$3" | head -n 1; } 2>/dev/null | $REALGREP "\$1" "\$2"
		exit \$? ;;
	esac
fi
exec $REALGREP "\$@"
EOF

cat > "$T/bin/hostapd" <<'EOF'
#!/bin/sh
echo "FAKE hostapd $*" >> "$FXLOG"
: > "$FAKE/hostapd_running"
exit 0
EOF

cat > "$T/bin/hostapd_cli" <<'EOF'
#!/bin/sh
echo "state=ENABLED"
echo "freq=2437"
EOF

cat > "$T/bin/pidof" <<'EOF'
#!/bin/sh
if [ "${1:-}" = hostapd ] && [ -f "$FAKE/hostapd_running" ]; then
	echo 4242
	exit 0
fi
exit 1
EOF

cat > "$T/bin/dnsmasq" <<'EOF'
#!/bin/sh
echo "FAKE dnsmasq $*" >> "$FXLOG"
: > "$FAKE/dnsmasq_running"
exit 0
EOF

cat > "$T/bin/pgrep" <<'EOF'
#!/bin/sh
case "$*" in
*wpa_supplicant*) [ -f "$FAKE/sup_running" ] ;;
*) [ -f "$FAKE/dnsmasq_running" ] ;;
esac
EOF

# linked: the station reports a link, whatever the supplicant does (a driver
# without the fix keeps it after a stop).
cat > "$T/bin/iw" <<'EOF'
#!/bin/sh
case "$*" in
*"dev wlan0 link"*)
	if [ -f "$FAKE/linked" ]; then
		printf 'Connected to 02:00:00:00:00:01 (on wlan0)\n\tSSID: HomeNet\n'
	else
		echo "Not connected."
	fi ;;
*scan*)
	printf 'BSS 02:00:00:00:00:01(on wlan0)\n\tfreq: 2437\n\tsignal: -50.00 dBm\n\tcapability: ESS Privacy\n\tSSID: HomeNet\n\tRSN:\t * Version: 1\n'
	printf 'BSS 02:00:00:00:00:02(on wlan0)\n\tfreq: 2412\n\tsignal: -60.00 dBm\n\tcapability: ESS Privacy\n\tSSID: OtherNet\n\tRSN:\t * Version: 1\n' ;;
esac
exit 0
EOF

cat > "$T/bin/ip" <<'EOF'
#!/bin/sh
case "$*" in
*"addr show"*)
	if [ -f "$FAKE/sta_ip" ]; then
		case "$*" in
		*wlan0*) echo "3: wlan0    inet 192.0.2.7/24 brd 192.0.2.255 scope global wlan0" ;;
		esac
	fi
	exit 0 ;;
esac
echo "FAKE ip $*" >> "$FXLOG"
case "$*" in
*flush*"dev wlan0"*)
	# ip_sticky: an address a disassociated interface keeps after the flush the
	# script asks for (the stale address of a failed join).
	[ -f "$FAKE/ip_sticky" ] || rm -f "$FAKE/sta_ip" ;;
esac
exit 0
EOF

cat > "$T/bin/wpa_passphrase" <<'EOF'
#!/bin/sh
# wpa_passphrase's output layout: the passphrase as a comment, then the key.
printf 'network={\n\tssid="%s"\n\t#psk="%s"\n\tpsk=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\n}\n' "$1" "$2"
EOF

cat > "$T/bin/wpa_supplicant" <<'EOF'
#!/bin/sh
echo "FAKE wpa_supplicant $*" >> "$FXLOG"
conf=
while [ $# -gt 0 ]; do
	[ "$1" = -c ] && conf=$2
	shift
done
cp "$conf" "$FAKE/sup_conf"
: > "$FAKE/sup_running"
# What the start script's trial looks like from here: the marker is gone, the
# guard names a process.
[ -e "$FX/persist/wifi-trial" ] && echo "FAKE marker present at supplicant start" >> "$FXLOG"
[ -f "$FX/run/wifi-trial.active" ] && cp "$FX/run/wifi-trial.active" "$FAKE/guard_at_sup"
# setup_in_trial: a setup start (the button) while the trial runs.
if [ -f "$FAKE/setup_in_trial" ]; then
	rm -f "$FAKE/setup_in_trial"
	"$RUNSETUP" >/dev/null 2>&1
fi
good=$(cat "$FAKE/good_ssid" 2>/dev/null)
if [ -n "$good" ] && grep -q "ssid=\"$good\"" "$conf"; then
	echo COMPLETED > "$FAKE/state"
	# link_on_assoc: the association links the station (and the driver keeps
	# the link).
	[ -f "$FAKE/link_on_assoc" ] && : > "$FAKE/linked"
else
	echo DISCONNECTED > "$FAKE/state"
fi
exit 0
EOF

cat > "$T/bin/wpa_cli" <<'EOF'
#!/bin/sh
[ "${1:-}" = -i ] && shift 2
case "${1:-}" in
status)
	[ -f "$FAKE/sup_running" ] || exit 255
	# term_in_join: the session is stopped (the service's stop sends TERM)
	# while it waits for the new network to associate.
	[ -f "$FAKE/term_in_join" ] && kill -TERM "$(cat "$FX/run/biscuit-setup.pid")"
	echo "wpa_state=$(cat "$FAKE/state")" ;;
wps_pbc|save_config) echo OK ;;
-a)
	# The listener (biscuit-wlan-dhcp's): it needs a running supplicant, as
	# wpa_cli without -r does. Here it only says whether it came up.
	if [ -f "$FAKE/sup_running" ]; then
		echo "FAKE wpa_cli listener up" >> "$FXLOG"
		exit 0
	fi
	echo "FAKE wpa_cli listener refused: no supplicant" >> "$FXLOG"
	exit 255 ;;
esac
exit 0
EOF

# A lease when the router answers and the station is associated. Without one,
# -n (biscuit-wlan-dhcp's start) exits 1, as udhcpc does; -b returns (it would
# go on asking in the background, which this does not model).
cat > "$T/bin/udhcpc" <<'EOF'
#!/bin/sh
echo "FAKE udhcpc $*" >> "$FXLOG"
if [ -f "$FAKE/router_up" ] && [ "$(cat "$FAKE/state" 2>/dev/null)" = COMPLETED ]; then
	: > "$FAKE/sta_ip"
	exit 0
fi
case " $* " in
*" -n "*) exit 1 ;;
esac
exit 0
EOF

cat > "$T/bin/pkill" <<'EOF'
#!/bin/sh
echo "FAKE pkill $*" >> "$FXLOG"
[ "${1:-}" = -f ] && shift
case "${1:-}" in
wpa_supplicant)
	rm -f "$FAKE/sup_running" "$FAKE/state"
	# link_on_stop: a join completes in the moment before the stop, so the
	# station is linked after it (and the driver keeps the link).
	[ -f "$FAKE/link_on_stop" ] && : > "$FAKE/linked" ;;
hostapd) rm -f "$FAKE/hostapd_running" ;;
esac
case "$*" in
*dnsmasq*) rm -f "$FAKE/dnsmasq_running" ;;
esac
exit 0
EOF

cat > "$T/bin/rc-service" <<'EOF'
#!/bin/sh
# The settings page reads "stopped" (3), so setup has nothing to pause;
# settings_running: it runs until it is stopped.
case "$*" in
*"biscuit-settings status"*) [ -f "$FAKE/settings_running" ] && exit 0; exit 3 ;;
esac
echo "FAKE rc-service $*" >> "$FXLOG"
case "$*" in
*"biscuit-settings stop"*) rm -f "$FAKE/settings_running" ;;
esac
exit 0
EOF

# setsid only logs, unless setsid_runs: then it also says whether a
# supplicant runs at that moment, and runs what it was given (for the
# give-up's detached helper).
cat > "$T/bin/setsid" <<'EOF'
#!/bin/sh
echo "FAKE setsid $*" >> "${FXLOG:-/dev/null}"
if [ -f "$FAKE/setsid_runs" ]; then
	if [ -f "$FAKE/sup_running" ]; then _s=yes; else _s=no; fi
	echo "FAKE setsid called, supplicant running: $_s ($1)" >> "${FXLOG:-/dev/null}"
	exec "$@"
fi
exit 0
EOF

for n in sync chpasswd adduser addgroup deluser passwd hostname lsmod insmod rmmod modprobe; do
	cat > "$T/bin/$n" <<'EOF'
#!/bin/sh
echo "FAKE ${0##*/} $*" >> "${FXLOG:-/dev/null}"
exit 0
EOF
done

# reboot_terms: the restart stops the setup service, which sends the running
# session TERM (biscuit-setup.initd stop). reboot_fails: reboot exits 1.
cat > "$T/bin/reboot" <<'EOF'
#!/bin/sh
echo "FAKE reboot $*" >> "${FXLOG:-/dev/null}"
if [ -f "$FAKE/reboot_terms" ] && [ -f "$FX/run/biscuit-setup.pid" ]; then
	kill -TERM "$(cat "$FX/run/biscuit-setup.pid")"
fi
[ -f "$FAKE/reboot_fails" ] && exit 1
exit 0
EOF

# Nothing is installed.
cat > "$T/bin/apk" <<'EOF'
#!/bin/sh
exit 1
EOF

# The portal: a second after it starts it writes the case's submission, if the
# case has one (submit_ssid, submit_psk, and x_<file> for the other fields), as
# the real page does, and stays up. submit_once: only on the first pass.
# Run with -c it is setup's reading of apps.json, and answers app_packages.
cat > "$T/bin/python3" <<'EOF'
#!/bin/sh
if [ "${1:-}" = -c ]; then
	cat "$FAKE/app_packages" 2>/dev/null
	exit 0
fi
/bin/sleep 1
R=$FX/run/biscuit-setup
if [ -f "$FAKE/submit_ssid" ]; then
	cat "$FAKE/submit_ssid" > "$R/ssid_choice"
	cat "$FAKE/submit_psk" > "$R/psk"
	for f in device_name timezone settings_port packages; do
		[ -f "$FAKE/x_$f" ] && cp "$FAKE/x_$f" "$R/$f"
	done
	[ -f "$FAKE/submit_wps" ] && : > "$R/wps"
	[ -f "$FAKE/submit_once" ] && rm -f "$FAKE/submit_ssid"
	: > "$R/submitted"
fi
/bin/sleep 3
exit 0
EOF
chmod +x "$T"/bin/*

# --- the script under test, with its paths and timings moved ---------------

sed \
	-e 's#^WINDOW=600#WINDOW=4#' \
	-e 's#^MAX_WINDOW=1800#MAX_WINDOW=8#' \
	-e 's#^JOB_WAIT=600#JOB_WAIT=20#' \
	-e 's#^PROC=/proc/net/wlan/p2p_mode#PROC=${FX}/p2p_mode#' \
	-e 's#\([^r]\)/run/#\1${FX}/run/#g' \
	-e 's#/opt/persist#${FX}/persist#g' \
	-e 's#/var/log/#${FX}/var/log/#g' \
	-e 's#/etc/wpa_supplicant/wpa_supplicant\.conf#${FX}/etc/wpa_supplicant/wpa_supplicant.conf#' \
	-e 's#/usr/bin/biscuit-#${FX}/bin/biscuit-#g' \
	-e 's#/usr/libexec/#${FX}/libexec/#g' \
	-e 's#/sys/class/net#${FX}/sys/class/net#g' \
	-e 's#/sys/module/#${FX}/sys/module/#g' \
	-e 's#/var/lib/biscuit#${FX}/var/lib/biscuit#g' \
	-e 's#/proc/sys/net#${FX}/proc/sys/net#g' \
	-e 's# /etc/# ${FX}/etc/#g' \
	-e 's#^\([[:space:]]*\)deadline=30$#\1deadline=1#' \
	"$SETUP" > "$T/setup.sh"
# Nothing it writes may be outside the case's tree.
if grep -v '^[[:space:]]*#' "$T/setup.sh" |
	grep -E '(>|>>|mv|cp|rm|mkdir|ln|chmod|tee|sed -i)[^#|]* /(etc|run|opt|var/log|usr/bin|sys|proc/sys)/' >/dev/null; then
	echo "the rewritten setup script still names a real path" >&2
	exit 2
fi
grep -q 'deadline=1$' "$T/setup.sh" || { echo "deadline rewrite missing" >&2; exit 2; }
grep -q '^JOB_WAIT=20$' "$T/setup.sh" || { echo "JOB_WAIT rewrite missing" >&2; exit 2; }
grep -q '^DHCP=${FX}/libexec/biscuit-wlan-dhcp$' "$T/setup.sh" || { echo "helper path rewrite missing (setup)" >&2; exit 2; }

# wifi.start whole, the same way, with the wait for association cut to two
# polls. Named wifi.start, so that its process is recognisable as setup's
# guard check expects.
rewrite_wifi() { # SCRIPT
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
		"$1"
}
rewrite_wifi "$WIFI" > "$T/wifi.start"
if grep -v '^[[:space:]]*#' "$T/wifi.start" |
	grep -E '(>|>>|mv|cp|rm|mkdir|ln|chmod|tee|sed -i)[^#|]* /(etc|run|opt|var/log|usr/bin|sys|proc)/' >/dev/null; then
	echo "the rewritten wifi.start still names a real path" >&2
	exit 2
fi
grep -q 'while \[ \$i -lt 2 \]' "$T/wifi.start" || { echo "association wait rewrite missing" >&2; exit 2; }
grep -q '^DHCP=${FX}/libexec/biscuit-wlan-dhcp$' "$T/wifi.start" || { echo "helper path rewrite missing (wifi.start)" >&2; exit 2; }
# r330's wifi.start, for section 21, named wifi.start too.
# Without BASE_WIFI, taken from git (9492eb2, the commit N-4 starts from) when
# git can read this tree; the end of the run says when the comparison was not
# run.
BASE_NOTE=""
if [ -z "$BASE_WIFI" ]; then
	mkdir -p "$T/base"
	if git -C "$HERE" show 9492eb2:device/testing/device-amazon-biscuit/wifi.start > "$T/base/r330-wifi.start" 2>/dev/null &&
		[ -s "$T/base/r330-wifi.start" ]; then
		BASE_WIFI=$T/base/r330-wifi.start
	else
		BASE_NOTE="the comparison with r330's wifi.start was NOT run (git could not read it; pass BASE_WIFI)"
	fi
fi
if [ -n "$BASE_WIFI" ]; then
	[ -f "$BASE_WIFI" ] || { echo "no $BASE_WIFI" >&2; exit 2; }
	mkdir -p "$T/base"
	rewrite_wifi "$BASE_WIFI" > "$T/base/wifi.start"
fi

# biscuit-wlan-dhcp, the same way. Each case gets it as
# $FX/libexec/biscuit-wlan-dhcp, a wrapper that runs it under the shell under
# test ($T/runhelper, below).
sed \
	-e 's#\([^r]\)/run/#\1${FX}/run/#g' \
	-e 's#/var/log/#${FX}/var/log/#g' \
	-e 's#/usr/libexec/#${FX}/libexec/#g' \
	"$WDHCP" > "$T/wlan-dhcp.sh"
for p in 'RUN=${FX}/run/biscuit-wlan' 'LOG=${FX}/var/log/wifi-start.log' 'SELF=${FX}/libexec/biscuit-wlan-dhcp'; do
	grep -qxF "$p" "$T/wlan-dhcp.sh" || { echo "helper rewrite missing: $p" >&2; exit 2; }
done
if grep -v '^[[:space:]]*#' "$T/wlan-dhcp.sh" |
	grep -E '(>|>>|mv|cp|rm|mkdir|ln|chmod|tee|sed -i)[^#|]* /(etc|run|opt|var/log|usr|sys|proc)/' >/dev/null; then
	echo "the rewritten helper still names a real path" >&2
	exit 2
fi

# --- case helpers ----------------------------------------------------------

N=0
# newcase NAME: a fresh tree. FX, FAKE, LOGF are set.
newcase() {
	N=$((N + 1))
	CASE=$1
	FX=$T/case$N
	FAKE=$FX/fake
	LOGF=$FX/var/log/biscuit-setup.log
	mkdir -p "$FAKE" "$FX/run" "$FX/persist" "$FX/bin" "$FX/etc/wpa_supplicant" \
		"$FX/var/log" "$FX/sys/class/net/p2p0" "$FX/sys/class/net/wlan0" "$FX/libexec"
	cp "$T/runhelper" "$FX/libexec/biscuit-wlan-dhcp"
	echo 02:00:00:00:be:ef > "$FX/sys/class/net/wlan0/address"
	: > "$FX/p2p_mode"
	: > "$LOGF"
	CONF=$FX/etc/wpa_supplicant/wpa_supplicant.conf
	PREV=$CONF.prev
	echo HomeNet > "$FAKE/good_ssid"
}

# mkconf FILE SSID: a saved network as the setup script writes it (mode 0600).
mkconf() {
	( umask 077
	  printf 'ctrl_interface=/var/run/wpa_supplicant\nupdate_config=1\nnetwork={\n\tssid="%s"\n\tpsk=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\n}\n' "$2" > "$1" )
	chmod 600 "$1"
}

# A supplicant already running on the saved network, with its address.
working_echo() {
	cp "$CONF" "$FAKE/sup_conf"
	: > "$FAKE/sup_running"
	echo COMPLETED > "$FAKE/state"
	: > "$FAKE/sta_ip"
	: > "$FAKE/router_up"
}

submit() { # SSID PSK
	printf '%s' "$1" > "$FAKE/submit_ssid"
	printf '%s' "$2" > "$FAKE/submit_psk"
}

run_session() {
	FX=$FX FAKE=$FAKE FXLOG=$LOGF
	export FX FAKE FXLOG
	runsh "$T/setup.sh" run > "$FX/out" 2>&1
	RC=$?
}

logn() { grep -cF -- "$1" "$LOGF"; }
haslog() { grep -qF -- "$1" "$LOGF"; }
nolog() { ! grep -qF -- "$1" "$LOGF"; }
# Line numbers in the log; a line that is not there reads as very late (first)
# or very early (last), so the comparisons below fail instead of erroring.
firstline() { _n=$(grep -nF -- "$1" "$LOGF" | head -1 | cut -d: -f1); echo "${_n:-999999}"; }
lastline() { _n=$(grep -nF -- "$1" "$LOGF" | tail -1 | cut -d: -f1); echo "${_n:-0}"; }
same() { cmp -s "$1" "$2"; }
absent() { [ ! -e "$1" ]; }
mode_of() { set -- $(ls -l "$1"); echo "$1"; }
is_mode600() { [ "$(mode_of "$1")" = "-rw-------" ]; }
count_is() { [ "$1" = "$2" ]; }

# Make sure the fakes are what the shell finds. A busybox built to run its own
# applets in preference to PATH (Ubuntu's, in WSL) would run the real ip, sleep
# and reboot; Alpine's, on the Echo and the build VM, does not. When the shell
# prefers applets the fakes are put in front of it as shell functions instead,
# and the script under test is sourced after them.
WRAP=no
runsh() { # SCRIPT ARGS...: run a script under the shell with the fakes in front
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
	_found=$(env PATH="$RUNPATH" $JOB_SH -c 'command -v pkill; command -v ip; command -v sleep' | tr '\n' ' ')
	[ "$_found" = "$T/bin/pkill $T/bin/ip $T/bin/sleep " ]
}
if ! fakes_first; then
	case "$JOB_SH" in
	busybox*) ;;
	*) echo "the shell under test does not find the fakes first" >&2; exit 2 ;;
	esac
	WRAP=yes
	# (A name with a hyphen cannot be a function here; rc-service is no applet.)
	for f in "$T"/bin/*; do
		case "${f##*/}" in
		*-*) ;;
		*) echo "${f##*/}() { \"$f\" \"\$@\"; }" ;;
		esac
	done > "$T/fakefns.sh"
	_t=$(env PATH="$RUNPATH" $JOB_SH -c ". '$T/fakefns.sh'; type ip; type sleep; type reboot; type pkill")
	case "$_t" in
	*"ip is a function"*"sleep is a function"*"reboot is a function"*"pkill is a function"*) ;;
	*) echo "could not put the fakes in front of $JOB_SH: $_t" >&2; exit 2 ;;
	esac
	echo "note: $JOB_SH prefers its own applets; the fakes are shell functions here"
fi

# A setup session started from inside a fake (setup_in_trial), the way runsh
# would start it.
RUNSETUP=$T/runsetup
if [ "$WRAP" = yes ]; then
	printf '#!/bin/sh\nexec env PATH="%s" %s -c ". %s; . %s" sh run\n' \
		"$RUNPATH" "$JOB_SH" "'$T/fakefns.sh'" "'$T/setup.sh'" > "$RUNSETUP"
else
	printf '#!/bin/sh\nexec env PATH="%s" %s "%s" run\n' "$RUNPATH" "$JOB_SH" "$T/setup.sh" > "$RUNSETUP"
fi
chmod +x "$RUNSETUP"
export RUNSETUP
# biscuit-wlan-dhcp as the scripts call it, under the shell under test.
if [ "$WRAP" = yes ]; then
	printf '#!/bin/sh\nexec env PATH="%s" %s -c ". %s; . %s" sh "$@"\n' \
		"$RUNPATH" "$JOB_SH" "'$T/fakefns.sh'" "'$T/wlan-dhcp.sh'" > "$T/runhelper"
else
	printf '#!/bin/sh\nexec env PATH="%s" %s "%s" "$@"\n' "$RUNPATH" "$JOB_SH" "$T/wlan-dhcp.sh" > "$T/runhelper"
fi
chmod +x "$T/runhelper"

# wifi.start, as the "local" service runs it, in the case's tree. The setup
# script it would start is a fake that only logs; WLOG is wifi.start's log,
# which the fakes write to as well.
run_wifi() {
	WLOG=$FX/var/log/wifi-start.log
	# Each start's checks read that start's lines; earlier ones go to .all.
	if [ -f "$WLOG" ]; then
		cat "$WLOG" >> "$WLOG.all"
		: > "$WLOG"
	fi
	printf '#!/bin/sh\necho "FAKE biscuit-setup.sh $*" >> "$FXLOG"\n' > "$FX/bin/biscuit-setup.sh"
	chmod +x "$FX/bin/biscuit-setup.sh"
	FX=$FX FAKE=$FAKE FXLOG=$WLOG
	export FX FAKE FXLOG
	runsh "${WSCRIPT:-$T/wifi.start}" > "$FX/out" 2>&1
	RC=$?
}
wlog() { grep -qF -- "$1" "$WLOG"; }
nowlog() { ! grep -qF -- "$1" "$WLOG"; }
wlogn() { grep -cF -- "$1" "$WLOG"; }
wfirst() { _n=$(grep -nF -- "$1" "$WLOG" | head -1 | cut -d: -f1); echo "${_n:-999999}"; }
# The owner account exists (the start asks for setup otherwise).
owner() { id -un > "$FX/persist/provisioned"; }
# The marker setup writes for the start that tries the new network.
marker() { printf 'setup\n' > "$FX/persist/wifi-trial"; }
MARK=wifi-trial
# The driver with the fix: its parameter reads Y.
with_fix() {
	mkdir -p "$FX/sys/module/wlan_mt6625l/parameters"
	echo Y > "$FX/sys/module/wlan_mt6625l/parameters/reports_local_disconnect"
}

# --- syntax and line ends --------------------------------------------------

for f in "$SETUP" "$WIFI" "$RESET" "$WDHCP"; do
	b=${f##*/}
	check "$b: syntax ($JOB_SH -n)" $JOB_SH -n "$f"
	check "$b: no CR bytes" [ "$(grep -c "$(printf '\r')" "$f")" = 0 ]
done

# --- 1. a join that never connects, three passes ----------------------------
newcase "1 failed join keeps the saved network"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
submit OtherNet "a passphrase"
run_session
check "1: session gave up (exit 1)" count_is "$RC" 1
check "1: CONF equals the saved network byte for byte" same "$CONF" "$FX/S"
check "1: CONF is mode 0600" is_mode600 "$CONF"
check "1: no .prev left" absent "$PREV"
check "1: logged 'kept the saved network' once per pass" count_is "$(logn 'kept the saved network')" 3
check "1: the supplicant was last started on the saved network" same "$FAKE/sup_conf" "$FX/S"
check "1: the supplicant is running" [ -f "$FAKE/sup_running" ]
check "1: the station address was flushed at the end" [ "$(lastline 'FAKE ip -4 addr flush dev wlan0')" -gt "$(lastline 'setup gave up')" ]
check "1: three passes, then gave up" haslog "setup gave up after 3 attempts"
check "1: the new network was written for the join (it is not the saved one)" haslog "FAKE wpa_supplicant -B -i wlan0 -c"
check "1: back on the saved network is logged last" [ "$(lastline 'back on the saved network; it is joined')" -gt "$(lastline 'setup gave up')" ]

# --- 2. the new network joins -----------------------------------------------
newcase "2 successful join"
mkconf "$CONF" HomeNet
echo OtherNet > "$FAKE/good_ssid"
: > "$FAKE/router_up"
submit OtherNet "a passphrase"
run_session
check "2: session ended well (exit 0)" count_is "$RC" 0
check "2: CONF holds the new network" grep -q 'ssid="OtherNet"' "$CONF"
check "2: CONF no longer holds the old one" sh -c "! grep -q 'ssid=\"HomeNet\"' '$CONF'"
check "2: no .prev left" absent "$PREV"
check "2: setup complete is logged" haslog "setup complete"
check "2: the saved network was not put back" nolog "kept the saved network"

# --- 3. no submission, no station address -----------------------------------
newcase "3 no submission, station down"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
run_session
check "3: exit 0" count_is "$RC" 0
check "3: the supplicant was started on the saved network" same "$FAKE/sup_conf" "$FX/S"
check "3: udhcpc -b was started (through the helper: a client that stays)" haslog "FAKE udhcpc -i wlan0 -b -t 4 -T 3 -p"
check "3: 'back on the saved network' is logged" haslog "back on the saved network; it is joined as soon as it is on the air"
check "3: the window text names the button and a restart" haslog "The button set to Enter setup mode, or a restart, reopens setup"

# --- 4. no submission, a working Echo ---------------------------------------
newcase "4 no submission, working Echo"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
run_session
check "4: exit 0" count_is "$RC" 0
check "4: the supplicant was not killed" nolog "FAKE pkill wpa_supplicant"
check "4: the supplicant was not restarted" nolog "FAKE wpa_supplicant"
check "4: the address was not flushed" nolog "addr flush dev wlan0"
check "4: nothing resynchronised" nolog "it is joined as soon as it is on the air"

# --- 5. an interrupted join: .prev at start ---------------------------------
newcase "5 .prev present at start"
mkconf "$CONF" OtherNet
mkconf "$PREV" HomeNet
cp "$PREV" "$FX/S"
run_session
check "5: exit 0" count_is "$RC" 0
check "5: CONF is the saved network again" same "$CONF" "$FX/S"
check "5: CONF is mode 0600" is_mode600 "$CONF"
check "5: no .prev left" absent "$PREV"
check "5: restored line is logged" haslog "restored the saved network an interrupted join left behind"
check "5: restored before the first pass" [ "$(firstline 'restored the saved network')" -lt "$(firstline 'scan found')" ]
check "5: the supplicant was started on the saved network" same "$FAKE/sup_conf" "$FX/S"

# --- 6. an address but no supplicant ----------------------------------------
newcase "6 address present, no supplicant"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
: > "$FAKE/sta_ip"
run_session
check "6: exit 0" count_is "$RC" 0
check "6: the supplicant was started on the saved network" same "$FAKE/sup_conf" "$FX/S"
check "6: it is running" [ -f "$FAKE/sup_running" ]

# --- 7. a working Echo, the new network fails three times, a stale address --
newcase "7 working Echo, three failed joins, stale address"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
: > "$FAKE/ip_sticky"
submit OtherNet "a passphrase"
run_session
check "7: session gave up (exit 1)" count_is "$RC" 1
check "7: CONF equals the saved network" same "$CONF" "$FX/S"
check "7: no .prev left" absent "$PREV"
check "7: the station address was flushed at the end" [ "$(lastline 'FAKE ip -4 addr flush dev wlan0')" -gt "$(lastline 'setup gave up')" ]
check "7: the supplicant was started on the saved network after the last pass" [ "$(lastline 'FAKE wpa_supplicant')" -gt "$(lastline 'setup gave up')" ]
check "7: it runs on the saved network" same "$FAKE/sup_conf" "$FX/S"
check "7: it reports associated" [ "$(cat "$FAKE/state")" = COMPLETED ]

# --- 8. control characters in the network name -------------------------------
newcase "8 control characters"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
submit 'x
update_config=0' "a passphrase"
run_session
check "8: session gave up (exit 1)" count_is "$RC" 1
check "8: CONF equals the saved network" same "$CONF" "$FX/S"
check "8: no .prev left" absent "$PREV"
check "8: the name was refused on every pass" count_is "$(logn 'refused a network name or password with control characters')" 3
check "8: no supplicant restart before the last refusal" [ "$(firstline 'FAKE pkill wpa_supplicant')" -gt "$(lastline 'refused a network name')" ]
check "8: the supplicant was started once, on the saved network" count_is "$(logn 'FAKE wpa_supplicant')" 1
check "8: it runs on the saved network" same "$FAKE/sup_conf" "$FX/S"
check "8: a session that tried a join resynchronises even a working station" haslog "FAKE ip -4 addr flush dev wlan0"
check "8: 'update_config=0' never reached a config file" sh -c "! grep -q 'update_config=0' '$CONF'"

# A password with a control character is refused too.
newcase "8b control characters in the password"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
submit OtherNet 'pass
word'
run_session
check "8b: CONF equals the saved network" same "$CONF" "$FX/S"
check "8b: refused on every pass" count_is "$(logn 'refused a network name or password with control characters')" 3

# --- 8c. the session is stopped in the middle of a join -----------------------
newcase "8c stopped mid-join"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
: > "$FAKE/term_in_join"
submit OtherNet "a passphrase"
run_session
check "8c: the session ended on the signal (exit 143)" count_is "$RC" 143
check "8c: the new network had been written when the signal came" grep -q 'ssid="OtherNet"' "$FAKE/sup_conf"
check "8c: CONF is the saved network again" same "$CONF" "$FX/S"
check "8c: CONF is mode 0600" is_mode600 "$CONF"
check "8c: no .prev left" absent "$PREV"
check "8c: the lock and the pid file are gone" sh -c "[ ! -e '$FX/run/biscuit-setup.lock' ] && [ ! -e '$FX/run/biscuit-setup.pid' ]"

# --- 9. has_ctrl --------------------------------------------------------------
HC_FN=$(sed -n '/^has_ctrl()/p' "$SETUP")
[ -n "$HC_FN" ] || { echo "has_ctrl not found" >&2; exit 2; }
hc() { # expected description fragment-that-sets-v
	_out=$(env PATH="$RUNPATH" $JOB_SH -c "$HC_FN
$3
if has_ctrl \"\$v\"; then echo true; else echo false; fi" 2>&1)
	if [ "$_out" = "$1" ]; then pass "9: has_ctrl $2 is $1"; else fail "9: has_ctrl $2 is $1 (got: $_out)"; fi
}
hc false '"abc"' "v=abc"
hc false '"a b"' "v='a b'"
hc false 'empty' "v="
hc true '"a<TAB>b"' "v=\$(printf 'a\\tb')"
hc true '"ab<newline>"' "v='ab
'"
hc true '"x<newline>update_config=0"' "v='x
update_config=0'"
hc true '"a<DEL>b"' "v=\$(printf 'a\\177b')"
hc true '"a<US>b"' "v=\$(printf 'a\\037b')"
hc true '"a<CR>b"' "v=\$(printf 'a\\rb')"
hc false 'UTF-8 "caf<e acute>"' "v=\$(printf 'caf\\303\\251')"
hc false 'UTF-8 "<yen>"' "v=\$(printf '\\342\\200\\231')"

# --- 10. wifi.start: the block that restores an interrupted join --------------
BLK=$(sed -n '/A setup join a power cut/,/^fi$/p' "$WIFI")
case "$BLK" in
*'mv -f "$CONF.prev" "$CONF"'*) pass "10: the block is found in wifi.start" ;;
*) fail "10: the block is found in wifi.start" ;;
esac
wstart() { # DIR: runs the block against DIR/wpa.conf, logging to DIR/log
	env PATH="$RUNPATH" $JOB_SH -c "CONF=$1/wpa.conf
log() { echo \"\$*\" >> $1/log; }
$BLK"
}
W=$T/w1
mkdir -p "$W"
mkconf "$W/wpa.conf" OtherNet
mkconf "$W/wpa.conf.prev" HomeNet
cp "$W/wpa.conf.prev" "$W/S"
chmod 644 "$W/wpa.conf.prev"
wstart "$W"
check "10: .prev is back as the config" same "$W/wpa.conf" "$W/S"
check "10: .prev is gone" absent "$W/wpa.conf.prev"
check "10: the config is mode 0600" is_mode600 "$W/wpa.conf"
check "10: it logs the restore" grep -q "restored the saved network an interrupted setup join left behind" "$W/log"
W=$T/w2
mkdir -p "$W"
mkconf "$W/wpa.conf" HomeNet
cp "$W/wpa.conf" "$W/S"
wstart "$W"
check "10: without .prev the config is untouched" same "$W/wpa.conf" "$W/S"
check "10: and nothing is logged" absent "$W/log"
W=$T/w3
mkdir -p "$W"
mkconf "$W/wpa.conf.prev" HomeNet
cp "$W/wpa.conf.prev" "$W/S"
wstart "$W"
check "10: .prev with no config becomes the config" same "$W/wpa.conf" "$W/S"

# --- 11. factory reset ---------------------------------------------------------
newcase "11 factory reset"
sed -e "s#^STORE=/opt/persist#STORE=$FX/store#" "$RESET" > "$T/reset.sh"
check "11: the rewritten reset script names the temporary store" grep -q "^STORE=$FX/store" "$T/reset.sh"
S=$FX/store
mkdir -p "$S/wpa_supplicant" "$S/bluetooth/aa/bb" "$S/etc"
mkconf "$S/wpa_supplicant/wpa_supplicant.conf" HomeNet
mkconf "$S/wpa_supplicant/wpa_supplicant.conf.prev" OtherNet
mkconf "$S/wpa_supplicant/wpa_supplicant.conf.prev.tmp" OtherNet
printf 'setup\n' > "$S/wifi-trial"
echo 192.0.2.30 > "$S/voice-assistant-satellite"
FXLOG=$LOGF
export FXLOG
runsh "$T/reset.sh" --yes > "$FX/out" 2>&1
check "11: the reset ran to the reboot" haslog "FAKE reboot"
check "11: the config is erased" absent "$S/wpa_supplicant/wpa_supplicant.conf"
check "11: the saved copy of an unfinished join is erased too" absent "$S/wpa_supplicant/wpa_supplicant.conf.prev"
check "11: and its copy in progress" absent "$S/wpa_supplicant/wpa_supplicant.conf.prev.tmp"
check "11: the marker of a network to try at the next start is erased" absent "$S/wifi-trial"
check "11: the directory (a mount point) is left" [ -d "$S/wpa_supplicant" ]
check "11: the voice assistant's saved Home Assistant address is erased" absent "$S/voice-assistant-satellite"
check "11: the settings page's network reset erases it too (reset.conf)" \
	grep -qE '^network +voice-assistant-satellite ' "$PKG/biscuit-reset.conf"

# --- helpers for the linked-station cases --------------------------------------
# A time zone the host has, for apply_extras to find.
TZ_PICK=""
for z in Etc/UTC UTC Europe/London; do
	if [ -f "/usr/share/zoneinfo/$z" ]; then TZ_PICK=$z; break; fi
done
# The next start: the driver is fresh, nothing runs, /run is empty.
fresh_boot() {
	rm -f "$FAKE/sup_running" "$FAKE/state" "$FAKE/linked" "$FAKE/sta_ip" "$FAKE/guard_at_sup"
	rm -rf "$FX/run"
	mkdir -p "$FX/run"
}
# The whole submission, extras included.
submit_all() { # SSID
	submit "$1" "a passphrase"
	echo kitchen > "$FAKE/x_device_name"
	echo 8099 > "$FAKE/x_settings_port"
	[ -n "$TZ_PICK" ] && echo "$TZ_PICK" > "$FAKE/x_timezone"
	echo biscuit-app-test > "$FAKE/x_packages"
	echo biscuit-app-test > "$FAKE/app_packages"
}
job_running() { mkdir -p "$FX/run/biscuit-packages"; echo state=running > "$FX/run/biscuit-packages/status"; }
boot_unsafe() { mkdir -p "$FX/var/lib/biscuit"; echo "boot partitions out of step" > "$FX/var/lib/biscuit/boot-unsafe"; }
boot_damaged() { mkdir -p "$FX/run/biscuit-packages"; : > "$FX/run/biscuit-packages/boot-damaged"; }
RN() { cat "$FX/run/wifi-restart-needed" 2>/dev/null; }
has_new_only() { grep -q 'ssid="OtherNet"' "$1" && ! grep -q 'ssid="HomeNet"' "$1"; }
contains() { case "$1" in *"$2"*) true ;; *) false ;; esac; }

# --- 12. linked, no fix: saved for a trial after one restart --------------------
newcase "12 linked station without the fix"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
: > "$FAKE/linked"
: > "$FAKE/settings_running"
echo OtherNet > "$FAKE/good_ssid"
submit_all OtherNet
run_session
check "12: the session ended at the restart (exit 0)" count_is "$RC" 0
check "12: one restart was asked for" count_is "$(logn 'FAKE reboot')" 1
check "12: the settings page was paused" haslog "paused the settings page"
check "12: and is not started on the way down" nolog "FAKE setsid rc-service biscuit-settings"
check "12: the extras were applied before the marker was written" \
	[ "$(firstline 'device name set to kitchen')" -lt "$(firstline 'is saved and tried after a restart')" ]
check "12: after the supplicant was stopped" [ "$(firstline 'FAKE pkill wpa_supplicant')" -lt "$(firstline 'FAKE reboot')" ]
check "12: no supplicant was started on the new network" nolog "FAKE wpa_supplicant"
check "12: CONF holds the new network alone" has_new_only "$CONF"
check "12: CONF is mode 0600" is_mode600 "$CONF"
check "12: .prev is the network that worked, kept by the exit trap" same "$PREV" "$FX/S"
check "12: no .prev.tmp left" absent "$PREV.tmp"
check "12: the marker is written" [ -f "$FX/persist/$MARK" ]
check "12: the marker is written before the restart" haslog "is saved and tried after a restart"
check "12: the device name is applied" grep -qx kitchen "$FX/persist/etc/hostname"
check "12: the settings port is applied" grep -qx 8099 "$FX/persist/settings-port"
if [ -n "$TZ_PICK" ]; then
	check "12: the time zone is applied" grep -qx "$TZ_PICK" "$FX/persist/timezone"
else
	echo "note: no time zone file on this host; 12's time zone check not run"
fi
check "12: the app choice is written down" grep -qx biscuit-app-test "$FX/persist/apps-pending"
check "12: its install was not started" nolog "biscuit-pkgjob.sh"
check "12: setup complete is not claimed" nolog "setup complete"
check "12: no restart-needed record" absent "$FX/run/wifi-restart-needed"
check "12: the lock and the pid file are gone" sh -c "[ ! -e '$FX/run/biscuit-setup.lock' ] && [ ! -e '$FX/run/biscuit-setup.pid' ]"
# The start after that restart tries it, and it works.
fresh_boot
owner
: > "$FAKE/router_up"
printf '#!/bin/sh\necho "FAKE earcon $*" >> "$FXLOG"\n' > "$FX/bin/biscuit-earcon"
chmod +x "$FX/bin/biscuit-earcon"
run_wifi
check "12: start: exit 0" count_is "$RC" 0
check "12: start: the setup success sound is played, as the done page promised" wlog "FAKE earcon setup_success"
check "12: start: the trial is logged" wlog "trying the network setup saved, alone and once"
check "12: start: the marker was gone when the supplicant started" nowlog "FAKE marker present at supplicant start"
check "12: start: and the removal was synced first" [ "$(wfirst 'FAKE sync')" -lt "$(wfirst 'FAKE wpa_supplicant')" ]
check "12: start: the guard named this start while it ran" grep -qE '^[0-9]+$' "$FAKE/guard_at_sup"
check "12: start: the supplicant ran on the new network alone" has_new_only "$FAKE/sup_conf"
check "12: start: up on attempt 1" wlog "attempt=1"
check "12: start: the new network is kept" has_new_only "$CONF"
check "12: start: .prev is removed" absent "$PREV"
check "12: start: the guard is released" absent "$FX/run/wifi-trial.active"
check "12: start: no restart" nowlog "reboot-checked"
check "12: start: setup was not asked for" nowlog "entering setup mode"

# --- 12b. the restart stops the session (the service's stop sends TERM) ---------
newcase "12b linked, the restart signals the session"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
: > "$FAKE/linked"
: > "$FAKE/reboot_terms"
submit OtherNet "a passphrase"
run_session
check "12b: the session ended on the signal (exit 143)" count_is "$RC" 143
check "12b: .prev is kept through the exit trap" same "$PREV" "$FX/S"
check "12b: CONF holds the new network" has_new_only "$CONF"
check "12b: the marker stays" [ -f "$FX/persist/$MARK" ]

# --- 12c. the trial fails: one more restart, and the network that worked is back
newcase "12c linked, the trial fails"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
: > "$FAKE/linked"
submit OtherNet "a passphrase"
run_session
check "12c: the session asked for one restart" count_is "$(logn 'FAKE reboot')" 1
fresh_boot
owner
: > "$FAKE/router_up"
run_wifi
check "12c: start 1: exit 0" count_is "$RC" 0
check "12c: start 1: the trial failed in attempt 1" wlog "attempt 1: the network setup saved did not connect (not connected (state="
check "12c: start 1: the put-back is logged after the cause" [ "$(wfirst 'the one that worked is back')" -gt "$(wfirst 'did not connect (not connected')" ]
check "12c: start 1: no further attempt" nowlog "restarting supplicant"
check "12c: start 1: setup was not asked for" nowlog "entering setup mode"
check "12c: start 1: CONF is the network that worked again" same "$CONF" "$FX/S"
check "12c: start 1: CONF is mode 0600" is_mode600 "$CONF"
check "12c: start 1: no .prev left" absent "$PREV"
check "12c: start 1: the guard is released" absent "$FX/run/wifi-trial.active"
check "12c: start 1: one restart is asked for, detached" count_is "$(wlogn 'FAKE setsid '"$FX"'/bin/biscuit-setup.sh reboot-checked')" 1
check "12c: start 1: after the file is back" [ "$(wfirst 'restarting once the settings page')" -gt "$(wfirst 'the one that worked is back')" ]
check "12c: start 1: the supplicant runs on the restored file meanwhile" same "$FAKE/sup_conf" "$FX/S"
# The detached waiter, as wifi.start starts it.
runsh "$T/setup.sh" reboot-checked "the network setup saved did not connect" >/dev/null 2>&1
check "12c: the waiter restarts (the checks pass)" count_is "$(wlogn 'FAKE reboot')" 1
fresh_boot
run_wifi
check "12c: start 2: on the network that worked, attempt 1" wlog "attempt=1"
check "12c: start 2: no trial" nowlog "trying the network setup saved, alone"
check "12c: start 2: no restart" nowlog "reboot-checked"
check "12c: restarts for the one submission: 2" \
	count_is "$(cat "$LOGF" "$WLOG.all" "$WLOG" | grep -c 'FAKE reboot')" 2

# --- 12d. a trial that associates but gets no address ---------------------------
newcase "12d trial: associated, no address"
mkconf "$CONF" OtherNet
mkconf "$PREV" HomeNet
cp "$PREV" "$FX/S"
marker
owner
echo OtherNet > "$FAKE/good_ssid"
run_wifi
check "12d: the trial failed for want of an address" wlog "did not connect (associated, but no address)"
check "12d: nothing was blacklisted" nowlog "blacklisting"
check "12d: CONF is the network that worked" same "$CONF" "$FX/S"
check "12d: one restart is asked for" count_is "$(wlogn 'reboot-checked')" 1
check "12d: the guard is released" absent "$FX/run/wifi-trial.active"

# Not linked when join() looks before the stop, linked after it (a give-up
# supplicant's handshake that completes just then): the decision after the
# stop is what counts.
newcase "12e linked only after the stop"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
: > "$FAKE/link_on_stop"
echo OtherNet > "$FAKE/good_ssid"
submit OtherNet "a passphrase"
run_session
check "12e: the station was not linked before the stop" haslog "FAKE pkill wpa_supplicant"
check "12e: one restart" count_is "$(logn 'FAKE reboot')" 1
check "12e: the marker is written" [ -f "$FX/persist/$MARK" ]
check "12e: .prev is the network that worked" same "$PREV" "$FX/S"
check "12e: CONF holds the new network" has_new_only "$CONF"
check "12e: no supplicant was started on the new network" nolog "FAKE wpa_supplicant"

newcase "12f linked, the marker cannot be written"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
: > "$FAKE/linked"
: > "$FAKE/submit_once"
submit OtherNet "a passphrase"
chmod 555 "$FX/persist"
run_session
chmod 755 "$FX/persist"
check "12f: the portal is told why" grep -qx restart "$FX/run/biscuit-setup/last_error"
check "12f: the record says why" contains "$(RN)" "could not write"
check "12f: CONF is the network that worked" same "$CONF" "$FX/S"
check "12f: no .prev left" absent "$PREV"
check "12f: no marker" absent "$FX/persist/$MARK"
check "12f: one restart, on the saved file" count_is "$(logn 'FAKE reboot')" 1
check "12f: after the window closed" [ "$(firstline 'FAKE reboot')" -gt "$(firstline 'no submission')" ]

newcase "12g linked, the restart itself fails"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
: > "$FAKE/linked"
: > "$FAKE/settings_running"
: > "$FAKE/reboot_fails"
: > "$FAKE/submit_once"
submit OtherNet "a passphrase"
run_session
check "12g: the session went on (exit 0)" count_is "$RC" 0
check "12g: the portal is told on the next pass" grep -qx restart "$FX/run/biscuit-setup/last_error"
check "12g: the failed restart is recorded" contains "$(RN)" "(the restart failed)"
check "12g: CONF is the network that worked" same "$CONF" "$FX/S"
check "12g: no .prev left" absent "$PREV"
check "12g: no marker" absent "$FX/persist/$MARK"
check "12g: the end of the session tries the restart once more" count_is "$(logn 'FAKE reboot')" 2
check "12g: the supplicant then runs on the saved file" same "$FAKE/sup_conf" "$FX/S"
check "12g: and the settings page is started again" haslog "FAKE setsid rc-service biscuit-settings restart"

# --- 13. a driver with the fix, and an unlinked station: the live join ----------
newcase "13 linked station with the fix"
mkconf "$CONF" HomeNet
working_echo
: > "$FAKE/linked"
with_fix
echo OtherNet > "$FAKE/good_ssid"
submit OtherNet "a passphrase"
run_session
check "13: joined live (exit 0)" count_is "$RC" 0
check "13: setup complete" haslog "setup complete"
check "13: no restart" nolog "FAKE reboot"
check "13: no marker" absent "$FX/persist/$MARK"
check "13: no .prev left" absent "$PREV"
check "13: the supplicant ran on the new network" has_new_only "$FAKE/sup_conf"

newcase "13b unlinked station without the fix"
mkconf "$CONF" HomeNet
working_echo
echo OtherNet > "$FAKE/good_ssid"
submit OtherNet "a passphrase"
run_session
check "13b: joined live (exit 0)" count_is "$RC" 0
check "13b: no restart" nolog "FAKE reboot"
check "13b: no marker" absent "$FX/persist/$MARK"
check "13b: CONF holds the new network" has_new_only "$CONF"

# The fix counts only when its parameter reads Y.
for v in N empty; do
	newcase "13c the parameter reads $v"
	mkconf "$CONF" HomeNet
	cp "$CONF" "$FX/S"
	working_echo
	: > "$FAKE/linked"
	mkdir -p "$FX/sys/module/wlan_mt6625l/parameters"
	if [ "$v" = N ]; then
		echo N > "$FX/sys/module/wlan_mt6625l/parameters/reports_local_disconnect"
	else
		: > "$FX/sys/module/wlan_mt6625l/parameters/reports_local_disconnect"
	fi
	echo OtherNet > "$FAKE/good_ssid"
	submit OtherNet "a passphrase"
	run_session
	check "13c ($v): taken as no fix: one restart" count_is "$(logn 'FAKE reboot')" 1
	check "13c ($v): the marker is written" [ -f "$FX/persist/$MARK" ]
	check "13c ($v): .prev is the network that worked" same "$PREV" "$FX/S"
	check "13c ($v): no supplicant was started on the new network" nolog "FAKE wpa_supplicant"
done

# With the fix, a submission that fails on a linked station: three passes, then
# the resynchronisation as before, and no restart.
newcase "13e linked station with the fix, the new network fails"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
: > "$FAKE/linked"
with_fix
submit OtherNet "a passphrase"
run_session
check "13e: three passes failed" haslog "setup gave up after 3 attempts"
check "13e: no restart" nolog "FAKE reboot"
check "13e: no marker" absent "$FX/persist/$MARK"
check "13e: no restart-needed record" absent "$FX/run/wifi-restart-needed"
check "13e: CONF is the network that worked" same "$CONF" "$FX/S"
check "13e: the supplicant was restarted after setup gave up" [ "$(lastline 'FAKE wpa_supplicant')" -gt "$(firstline 'setup gave up')" ]
check "13e: on the saved file" same "$FAKE/sup_conf" "$FX/S"

# --- 14. linked, no fix, a restart not allowed ---------------------------------
newcase "14 restart refused: a package job runs"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
: > "$FAKE/linked"
job_running
submit_all OtherNet
run_session
check "14: no restart" nolog "FAKE reboot"
check "14: each pass refused" count_is "$(logn 'a restart is needed: setup could not switch networks')" 3
check "14: the portal is told why" grep -qx restart "$FX/run/biscuit-setup/last_error"
check "14: the record names the job" contains "$(RN)" "package job is still running"
check "14: CONF is the network that worked" same "$CONF" "$FX/S"
check "14: no .prev left" absent "$PREV"
check "14: no marker" absent "$FX/persist/$MARK"
check "14: nothing else was applied" absent "$FX/persist/etc/hostname"
check "14: no app choice written" absent "$FX/persist/apps-pending"
check "14: the job was waited for" haslog "waiting for a package job to finish before a restart"
check "14: refused before the supplicant was stopped" nolog "FAKE pkill wpa_supplicant"
check "14: so the Echo stays on its network" sh -c "[ -f '$FAKE/sup_running' ] && [ -f '$FAKE/sta_ip' ]"
check "14: logged" haslog "the station stays on the network it has"
check "14: no supplicant was started" nolog "FAKE wpa_supplicant"
check "14: the end of the session leaves it alone" nolog "a join left the station linked"

newcase "14b restart refused: boot_unsafe"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
: > "$FAKE/linked"
boot_unsafe
: > "$FAKE/submit_once"
submit OtherNet "a passphrase"
run_session
check "14b: no restart" nolog "FAKE reboot"
check "14b: the portal is told why" grep -qx restart "$FX/run/biscuit-setup/last_error"
check "14b: the record gives the reason" contains "$(RN)" "do not restart yet: boot partitions out of step"
check "14b: CONF is the network that worked" same "$CONF" "$FX/S"
check "14b: no marker" absent "$FX/persist/$MARK"
check "14b: the supplicant was never stopped" nolog "FAKE pkill wpa_supplicant"

newcase "14c restart refused: boot_damaged"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
: > "$FAKE/linked"
boot_damaged
: > "$FAKE/submit_once"
submit OtherNet "a passphrase"
run_session
check "14c: no restart" nolog "FAKE reboot"
check "14c: the record gives the reason" contains "$(RN)" "a boot partition may be damaged"
check "14c: CONF is the network that worked" same "$CONF" "$FX/S"
check "14c: no marker" absent "$FX/persist/$MARK"
check "14c: the supplicant was never stopped" nolog "FAKE pkill wpa_supplicant"

newcase "14d a package job that ends during the wait"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
: > "$FAKE/linked"
job_running
echo 4 > "$FAKE/job_polls"
submit OtherNet "a passphrase"
run_session
check "14d: waited for the job, then restarted" count_is "$(logn 'FAKE reboot')" 1
check "14d: the job was waited for" sh -c "grep -qF 'waiting for a package job' '$LOGF' && [ \"\$(cat '$FAKE/job_polls')\" -le 0 ]"
check "14d: the marker is written" [ -f "$FX/persist/$MARK" ]
check "14d: .prev is the network that worked" same "$PREV" "$FX/S"

# A link that forms between the test before the stop and the stop itself: the
# decision after the stop refuses, and only then is the Echo offline.
newcase "14e linked only after the stop, a restart not allowed"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
: > "$FAKE/link_on_stop"
boot_unsafe
: > "$FAKE/submit_once"
submit OtherNet "a passphrase"
run_session
check "14e: no restart" nolog "FAKE reboot"
check "14e: refused after the stop" [ "$(firstline 'FAKE pkill wpa_supplicant')" -lt "$(firstline 'a restart is needed: setup could not switch')" ]
check "14e: the portal is told why" grep -qx restart "$FX/run/biscuit-setup/last_error"
check "14e: CONF is the network that worked" same "$CONF" "$FX/S"
check "14e: no marker" absent "$FX/persist/$MARK"
check "14e: the end of the session records the restart it needs" contains "$(RN)" "a join left the station linked"
check "14e: and says so" haslog "back on the saved network; a restart is needed before it can join"
check "14e: the supplicant runs on the saved file" same "$FAKE/sup_conf" "$FX/S"

# A stop during the wait for a package job ends the session within a poll.
newcase "14f the session is stopped during the wait for a package job"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
: > "$FAKE/linked"
job_running
: > "$FAKE/term_in_wait"
submit OtherNet "a passphrase"
run_session
check "14f: the session ended on the signal (exit 143)" count_is "$RC" 143
check "14f: at once: no further poll after the signal" absent "$FAKE/sleeps_after_term"
check "14f: the supplicant was never stopped" nolog "FAKE pkill wpa_supplicant"
check "14f: CONF is the network that worked" same "$CONF" "$FX/S"
check "14f: no .prev left" absent "$PREV"
check "14f: the lock is gone" absent "$FX/run/biscuit-setup.lock"

# --- 15. WPS on a linked station ------------------------------------------------
newcase "15 WPS on a linked station without the fix"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
: > "$FAKE/linked"
: > "$FAKE/submit_wps"
: > "$FAKE/submit_once"
submit OtherNet ""
run_session
check "15: the portal is told to type the password" grep -qx wpsheld "$FX/run/biscuit-setup/last_error"
check "15: WPS was not started" sh -c "! grep -q 'WPS started' '$LOGF'"
check "15: no marker" absent "$FX/persist/$MARK"
check "15: CONF is the network that worked" same "$CONF" "$FX/S"
check "15: refused before the supplicant was stopped" nolog "FAKE pkill wpa_supplicant"
check "15: no restart" nolog "FAKE reboot"
check "15: the Echo stays on its network" sh -c "[ -f '$FAKE/sup_running' ] && [ -f '$FAKE/sta_ip' ]"

# WPS when the link forms only between the test before the stop and the stop.
newcase "15b WPS, linked only after the stop"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
: > "$FAKE/link_on_stop"
: > "$FAKE/submit_wps"
: > "$FAKE/submit_once"
submit OtherNet ""
run_session
check "15b: the portal is told to type the password" grep -qx wpsheld "$FX/run/biscuit-setup/last_error"
check "15b: WPS was not started" sh -c "! grep -q 'WPS started' '$LOGF'"
check "15b: CONF is the network that worked" same "$CONF" "$FX/S"
check "15b: one restart, at the end of the session" count_is "$(logn 'FAKE reboot')" 1
check "15b: after the window closed" [ "$(firstline 'FAKE reboot')" -gt "$(firstline 'no submission')" ]

# --- 16. rejoin_saved on a linked station without the fix ---------------------
newcase "16 no join, linked, no address (the router came back during the window)"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
cp "$CONF" "$FAKE/sup_conf"
: > "$FAKE/sup_running"
echo COMPLETED > "$FAKE/state"
: > "$FAKE/linked"
: > "$FAKE/router_up"
run_session
check "16: exit 0" count_is "$RC" 0
check "16: the supplicant was not stopped" nolog "FAKE pkill wpa_supplicant"
check "16: no supplicant was started" nolog "FAKE wpa_supplicant"
check "16: the DHCP client was started (through the helper: a client that stays)" haslog "FAKE udhcpc -i wlan0 -b -t 4 -T 3 -p"
check "16: logged" haslog "the station is linked; asked for an address on it"
check "16: the address came" [ -f "$FAKE/sta_ip" ]
check "16: no restart" nolog "FAKE reboot"

newcase "16b a live join that ended linked, then no submission"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
echo OtherNet > "$FAKE/good_ssid"
: > "$FAKE/link_on_assoc"
: > "$FAKE/submit_once"
submit OtherNet "a passphrase"
run_session
check "16b: the live join failed for want of an address" haslog "associated to OtherNet but no DHCP lease"
check "16b: CONF is the network that worked" same "$CONF" "$FX/S"
check "16b: one restart, after the window closed" count_is "$(logn 'FAKE reboot')" 1
check "16b: no supplicant stopped after the window" [ "$(lastline 'FAKE pkill wpa_supplicant')" -lt "$(firstline 'no submission')" ]
check "16b: no marker" absent "$FX/persist/$MARK"
check "16b: no .prev left" absent "$PREV"

newcase "16c the same, a restart not allowed"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
echo OtherNet > "$FAKE/good_ssid"
: > "$FAKE/link_on_assoc"
: > "$FAKE/submit_once"
boot_unsafe
submit OtherNet "a passphrase"
run_session
check "16c: no restart" nolog "FAKE reboot"
check "16c: a restart is recorded as needed" contains "$(RN)" "a join left the station linked"
check "16c: the supplicant runs on the saved file" same "$FAKE/sup_conf" "$FX/S"
check "16c: and it was restarted after the window" [ "$(lastline 'FAKE wpa_supplicant')" -gt "$(firstline 'no submission')" ]

# Linked and no supplicant at all: an earlier session was stopped after its
# join had stopped the supplicant. An address alone cannot help.
newcase "16d no join, linked, no supplicant"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
: > "$FAKE/linked"
: > "$FAKE/router_up"
run_session
check "16d: exit 0" count_is "$RC" 0
check "16d: one checked restart" count_is "$(logn 'FAKE reboot')" 1
check "16d: logged" haslog "restarting: the station is linked and no supplicant runs"
check "16d: CONF is the saved network" same "$CONF" "$FX/S"

newcase "16e the same, a restart not allowed"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
: > "$FAKE/linked"
: > "$FAKE/router_up"
boot_damaged
run_session
check "16e: no restart" nolog "FAKE reboot"
check "16e: the restart is recorded as needed" contains "$(RN)" "the station is linked and no supplicant runs"
check "16e: a supplicant runs on the saved file" sh -c "[ -f '$FAKE/sup_running' ] && cmp -s '$FAKE/sup_conf' '$FX/S'"
check "16e: logged" haslog "back on the saved network; a restart is needed before it can join"

# --- 17. setup while wifi.start holds the trial guard --------------------------
mkdir -p "$T/g"
printf 'while :; do /bin/sleep 1; done\n' > "$T/g/wifi.start"
newcase "17 the guard names a running wifi.start"
mkconf "$CONF" OtherNet
mkconf "$PREV" HomeNet
cp "$PREV" "$FX/S"
cp "$CONF" "$FX/N"
marker
sh "$T/g/wifi.start" &
GP=$!
echo "$GP" > "$FX/run/wifi-trial.active"
run_session
kill "$GP" 2>/dev/null
wait "$GP" 2>/dev/null
check "17: exit 0" count_is "$RC" 0
check "17: refused, and logged" haslog "setup not started: the Wi-Fi start is trying the network setup saved"
check "17: before anything else" nolog "scan found"
check "17: no lock or pid file was made" sh -c "[ ! -e '$FX/run/biscuit-setup.lock' ] && [ ! -e '$FX/run/biscuit-setup.pid' ]"
check "17: .prev is untouched" same "$PREV" "$FX/S"
check "17: CONF is untouched" same "$CONF" "$FX/N"
check "17: the marker is untouched" [ -f "$FX/persist/$MARK" ]

newcase "17b a stale guard (its process has ended)"
mkconf "$CONF" OtherNet
mkconf "$PREV" HomeNet
cp "$PREV" "$FX/S"
marker
sh -c 'exit 0' &
DP=$!
wait "$DP"
echo "$DP" > "$FX/run/wifi-trial.active"
run_session
check "17b: setup ran" haslog "scan found"
check "17b: .prev was put back" same "$CONF" "$FX/S"
check "17b: and the marker removed" absent "$FX/persist/$MARK"
check "17b: logged" haslog "removed the marker of a network setup saved"

newcase "17c a guard naming a process that is not wifi.start"
mkconf "$CONF" HomeNet
echo "$$" > "$FX/run/wifi-trial.active"
run_session
check "17c: setup ran" haslog "scan found"

# The guard is read with the lock held: a session already running refuses a
# duplicate first, and a refused session leaves the lock of a running one alone.
newcase "17d a guard, and a session already running"
mkconf "$CONF" OtherNet
mkconf "$PREV" HomeNet
sh "$T/g/wifi.start" &
GP=$!
echo "$GP" > "$FX/run/wifi-trial.active"
mkdir "$FX/run/biscuit-setup.lock"
run_session
kill "$GP" 2>/dev/null
wait "$GP" 2>/dev/null
check "17d: refused as a duplicate" haslog "setup already running; ignoring duplicate start"
check "17d: the running session's lock is left" [ -d "$FX/run/biscuit-setup.lock" ]

# --- 18. wifi.start: the trial's other paths ---------------------------------
# Modelled with a store directory this (non-root) user cannot write, which
# leaves the marker in place but still lets .prev be renamed. On the Echo the
# scripts run as root, so the likely cause there is a read-only store, where
# moving .prev fails too: the start then runs an ordinary start on the
# submitted file and leaves .prev and the marker for later starts, as before
# this change. "CONF is the network that worked" holds only in this model.
newcase "18 the marker cannot be removed"
mkconf "$CONF" OtherNet
mkconf "$PREV" HomeNet
cp "$PREV" "$FX/S"
owner
marker
: > "$FAKE/router_up"
chmod 555 "$FX/persist"
run_wifi
chmod 755 "$FX/persist"
check "18: no trial" nowlog "trying the network setup saved, alone"
check "18: logged" wlog "not trying the network setup saved"
check "18: CONF is the network that worked" same "$CONF" "$FX/S"
check "18: no .prev left" absent "$PREV"
check "18: no guard held" sh -c "[ ! -e '$FAKE/guard_at_sup' ] && [ ! -e '$FX/run/wifi-trial.active' ]"
check "18: no restart" nowlog "reboot-checked"
check "18: an ordinary start on it" wlog "attempt=1"

newcase "18b a marker with no kept network"
mkconf "$CONF" HomeNet
owner
marker
: > "$FAKE/router_up"
run_wifi
check "18b: the marker is removed" absent "$FX/persist/$MARK"
check "18b: logged" wlog "removed a trial marker with no kept network beside it"
check "18b: no trial" nowlog "trying the network setup saved, alone"
check "18b: an ordinary start" wlog "attempt=1"
check "18b: no restart" nowlog "reboot-checked"

newcase "18c setup is asked for at that start (no owner account)"
mkconf "$CONF" OtherNet
mkconf "$PREV" HomeNet
cp "$PREV" "$FX/S"
echo no-such-account-here > "$FX/persist/provisioned"
marker
: > "$FAKE/router_up"
run_wifi
check "18c: no trial" nowlog "trying the network setup saved, alone"
check "18c: the marker is removed" absent "$FX/persist/$MARK"
check "18c: CONF is the network that worked" same "$CONF" "$FX/S"
check "18c: no .prev left" absent "$PREV"
check "18c: setup is asked for" wlog "entering setup mode: device has no owner account"
check "18c: no guard held" sh -c "[ ! -e '$FAKE/guard_at_sup' ] && [ ! -e '$FX/run/wifi-trial.active' ]"
check "18c: no restart" nowlog "reboot-checked"

newcase "18d setup is asked for at that start (no network block)"
( umask 077; printf 'ctrl_interface=/var/run/wpa_supplicant\nupdate_config=1\n' > "$CONF" )
mkconf "$PREV" HomeNet
cp "$PREV" "$FX/S"
owner
marker
: > "$FAKE/router_up"
run_wifi
check "18d: no trial" nowlog "trying the network setup saved, alone"
check "18d: CONF is the network that worked" same "$CONF" "$FX/S"
check "18d: the marker is removed" absent "$FX/persist/$MARK"

newcase "18e after a power cut during the trial: new file, .prev, no marker"
mkconf "$CONF" OtherNet
mkconf "$PREV" HomeNet
cp "$PREV" "$FX/S"
owner
: > "$FAKE/router_up"
run_wifi
check "18e: CONF is the network that worked" same "$CONF" "$FX/S"
check "18e: restored before the supplicant started" [ "$(wfirst 'restored the saved network')" -lt "$(wfirst 'FAKE wpa_supplicant')" ]
check "18e: no trial" nowlog "trying the network setup saved, alone"
check "18e: no guard held" absent "$FAKE/guard_at_sup"
check "18e: no restart" nowlog "reboot-checked"
check "18e: up on the network that worked" wlog "attempt=1"

newcase "18f the button starts setup during the trial"
mkconf "$CONF" OtherNet
mkconf "$PREV" HomeNet
owner
marker
echo OtherNet > "$FAKE/good_ssid"
: > "$FAKE/router_up"
: > "$FAKE/setup_in_trial"
run_wifi
check "18f: setup refused while the trial ran" grep -qF "setup not started: the Wi-Fi start is trying" "$LOGF"
check "18f: it put nothing back" sh -c "! grep -qF 'restored the saved network' '$LOGF'"
check "18f: the trial kept the new network" has_new_only "$CONF"
check "18f: no .prev left" absent "$PREV"
check "18f: the guard is released" absent "$FX/run/wifi-trial.active"

# A setup session that took its lock before the start wrote the guard: setup is
# asked for, so no trial; .prev is put back as without a marker.
newcase "18g a setup session holds its lock at that start"
mkconf "$CONF" OtherNet
mkconf "$PREV" HomeNet
cp "$PREV" "$FX/S"
owner
marker
: > "$FAKE/router_up"
mkdir -p "$FX/run/biscuit-setup.lock"
run_wifi
check "18g: no trial" nowlog "trying the network setup saved, alone"
check "18g: the marker is removed" absent "$FX/persist/$MARK"
check "18g: CONF is the network that worked" same "$CONF" "$FX/S"
check "18g: no .prev left" absent "$PREV"
check "18g: no guard held" sh -c "[ ! -e '$FX/run/wifi-trial.active' ] && [ ! -e '$FX/run/wifi-trial.active.tmp' ]"
check "18g: no restart" nowlog "reboot-checked"

# --- 19. the restart checks against the settings page's own ----------------------
# biscuit_system.py's boot_unsafe and boot_damaged on the same files, with the
# host's Python, against `biscuit-setup.sh reboot-checked`.
PYCHK=$T/bootcheck.py
cat > "$PYCHK" <<'EOF'
import os, sys
sys.path.insert(0, sys.argv[1])
import biscuit_system as s
fx = sys.argv[2]
s.PKG_RUNDIR = os.path.join(fx, "run", "biscuit-packages")
s.BOOT_UNSAFE = os.path.join(fx, "var", "lib", "biscuit", "boot-unsafe")
s.BOOT_RECORD = os.path.join(fx, "var", "lib", "biscuit", "boot-installed.json")
print("refused" if (s.boot_unsafe() or s.boot_damaged()) else "allowed")
EOF
HOSTPY=""
[ -x /usr/bin/python3 ] && HOSTPY=/usr/bin/python3
bootcase() { # NAME FIXTURE-COMMANDS EXPECTED
	newcase "19 $1"
	mkdir -p "$FX/run/biscuit-packages" "$FX/var/lib/biscuit"
	( cd "$FX" && eval "$2" )
	FX=$FX FAKE=$FAKE FXLOG=$LOGF
	export FX FAKE FXLOG
	runsh "$T/setup.sh" reboot-checked probe > "$FX/out" 2>&1
	if haslog "FAKE reboot"; then _sh=allowed; else _sh=refused; fi
	check "19: $1: the script's checks say $3" count_is "$_sh" "$3"
	if [ -n "$HOSTPY" ]; then
		_py=$(env -i PATH=/usr/bin:/bin "$HOSTPY" -I -B "$PYCHK" "$PKG" "$FX" 2>&1)
		check "19: $1: biscuit_system.py says the same" count_is "$_py" "$_sh"
	fi
}
REC=var/lib/biscuit/boot-installed.json
bootcase "nothing set" ":" allowed
bootcase "boot-unsafe on the root filesystem" "echo why > var/lib/biscuit/boot-unsafe" refused
bootcase "an empty boot-unsafe" ": > var/lib/biscuit/boot-unsafe" allowed
bootcase "boot-unsafe in /run" "echo why > run/biscuit-packages/boot-unsafe" refused
bootcase "boot-damaged in /run" ": > run/biscuit-packages/boot-damaged" refused
bootcase "a damage record" "echo '{\"kernel\": \"k\", \"damaged\": {\"sha256\": \"x\"}}' > $REC" refused
bootcase "a damage record, every slot checked since" "echo '{\"damaged\": {\"sha256\": \"x\"}}' > $REC; touch -t 202001010000 $REC; : > run/biscuit-packages/boot-verified" allowed
bootcase "a record without damage" "echo '{\"kernel\": \"k\"}' > $REC" allowed
bootcase "a job finished" "echo state=ok > run/biscuit-packages/status" allowed
[ -n "$HOSTPY" ] || echo "note: no /usr/bin/python3; the comparison with biscuit_system.py was not run"
newcase "19 a job still running after the wait"
job_running
FX=$FX FAKE=$FAKE FXLOG=$LOGF
export FX FAKE FXLOG
runsh "$T/setup.sh" reboot-checked "probe" > "$FX/out" 2>&1
check "19: a job still running: refused (exit 1)" count_is "$?" 1
check "19: no restart" nolog "FAKE reboot"
check "19: recorded" contains "$(RN)" "probe: a package job is still running"

newcase "19 the restart itself fails"
: > "$FAKE/reboot_fails"
FX=$FX FAKE=$FAKE FXLOG=$LOGF
export FX FAKE FXLOG
runsh "$T/setup.sh" reboot-checked "probe" > "$FX/out" 2>&1
check "19: a failed restart is recorded as needed" contains "$(RN)" "probe (the restart failed)"

newcase "19 a setup session that does not end"
mkdir -p "$FX/run/biscuit-setup.lock"
FX=$FX FAKE=$FAKE FXLOG=$LOGF
export FX FAKE FXLOG
runsh "$T/setup.sh" reboot-checked "probe" > "$FX/out" 2>&1
check "19: the restart waits for a setup session: refused (exit 1)" count_is "$?" 1
check "19: no restart while it runs" nolog "FAKE reboot"
check "19: recorded" contains "$(RN)" "probe: a setup session is still running"

# The boot tool's record and a check in the same second: the check may have come
# first, so the record still counts (the settings page compares fractions).
newcase "19 a damage record and a check in the same second"
mkdir -p "$FX/run/biscuit-packages" "$FX/var/lib/biscuit"
echo '{"damaged": {"sha256": "x"}}' > "$FX/var/lib/biscuit/boot-installed.json"
touch -t 202001010000.00 "$FX/var/lib/biscuit/boot-installed.json"
: > "$FX/run/biscuit-packages/boot-verified"
touch -t 202001010000.00 "$FX/run/biscuit-packages/boot-verified"
FX=$FX FAKE=$FAKE FXLOG=$LOGF
export FX FAKE FXLOG
runsh "$T/setup.sh" reboot-checked "probe" > "$FX/out" 2>&1
check "19: same second: refused" nolog "FAKE reboot"

# --- 20. the copy of the saved network cannot be made ---------------------------
newcase "20 no copy of the saved network can be kept"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
echo OtherNet > "$FAKE/good_ssid"
: > "$FAKE/submit_once"
submit OtherNet "a passphrase"
chmod 555 "$FX/etc/wpa_supplicant"
run_session
chmod 755 "$FX/etc/wpa_supplicant"
check "20: the portal is told why" grep -qx store "$FX/run/biscuit-setup/last_error"
check "20: logged" haslog "join not tried: could not keep a copy of the saved network"
check "20: CONF is unchanged" same "$CONF" "$FX/S"
check "20: no .prev or .prev.tmp" sh -c "[ ! -e '$PREV' ] && [ ! -e '$PREV.tmp' ]"
check "20: the supplicant was not stopped for the join" [ "$(firstline 'FAKE pkill wpa_supplicant')" -gt "$(firstline 'no submission')" ]

# --- 21. wifi.start and biscuit-wlan-dhcp: the DHCP call and its way back -----
# fake_helper STATUS: a helper that only logs, prints its verdict line and
# exits STATUS. fake_helper_silent STATUS: the same without the verdict line.
fake_helper() {
	printf '#!/bin/sh\necho "FAKE wlan-dhcp $*" >> "$FXLOG"\necho "dhcp-done %s"\nexit %s\n' "$1" "$1" > "$FX/libexec/biscuit-wlan-dhcp"
	chmod +x "$FX/libexec/biscuit-wlan-dhcp"
}
fake_helper_silent() {
	printf '#!/bin/sh\necho "FAKE wlan-dhcp $*" >> "$FXLOG"\nexit %s\n' "$1" > "$FX/libexec/biscuit-wlan-dhcp"
	chmod +x "$FX/libexec/biscuit-wlan-dhcp"
}
# The real helper (paths moved) cut after line N, as a power cut during its
# installation could leave it.
cut_helper() { # N
	head -n "$1" "$T/wlan-dhcp.sh" > "$FX/libexec/biscuit-wlan-dhcp"
	chmod 755 "$FX/libexec/biscuit-wlan-dhcp"
}
# Line numbers: the end of the function definitions, and the end of the part
# that takes the lock (just before the verbs are run).
CUT_FUNCS=$(($(grep -n '^case "${1:-}" in$' "$T/wlan-dhcp.sh" | cut -d: -f1) - 1))
CUT_LOCK=$(($(grep -n '^case "$1" in$' "$T/wlan-dhcp.sh" | cut -d: -f1) - 1))
[ "$CUT_FUNCS" -gt 100 ] && [ "$CUT_LOCK" -gt "$CUT_FUNCS" ] || { echo "cut lines not found in the helper" >&2; exit 2; }
# A saved network that joins and a router that answers.
plain_start() {
	mkconf "$CONF" HomeNet
	owner
	: > "$FAKE/router_up"
}
OLDCALL="FAKE udhcpc -i wlan0 -b -q -t 4 -T 3"

newcase "21 the helper in place"
plain_start
run_wifi
check "21: helper: up on attempt 1" wlog "attempt=1"
check "21: helper: udhcpc waits for a lease and stays (-n, its pidfile, no -q)" \
	wlog "FAKE udhcpc -i wlan0 -n -t 4 -T 3 -p $FX/run/biscuit-wlan/udhcpc.pid"
check "21: helper: no udhcpc call quits after its lease (-q)" nowlog " -q"
check "21: helper: no fallback" nowlog "running udhcpc as before"
check "21: helper: the listener is started" wlog "FAKE setsid wpa_cli -i wlan0 -a $FX/libexec/biscuit-wlan-dhcp"
check "21: helper: the lease is logged" wlog "dhcp: lease obtained; the client stays and renews"
check "21: helper: setup was not asked for" nowlog "entering setup mode"

for how in missing not-executable; do
	newcase "21 the helper $how"
	plain_start
	if [ "$how" = missing ]; then
		rm -f "$FX/libexec/biscuit-wlan-dhcp"
	else
		chmod 644 "$FX/libexec/biscuit-wlan-dhcp"
	fi
	run_wifi
	check "21: $how: up on attempt 1" wlog "attempt=1"
	check "21: $how: the call made before the helper existed, once" count_is "$(wlogn "$OLDCALL")" 1
	check "21: $how: nothing else ends a client" nowlog "FAKE pkill -f udhcpc"
	check "21: $how: nothing is logged about it" nowlog "biscuit-wlan-dhcp"
	check "21: $how: setup was not asked for" nowlog "entering setup mode"
done

for st in 2 3 4 126 127 255; do
	newcase "21 the helper exits $st"
	plain_start
	fake_helper "$st"
	run_wifi
	check "21: status $st: the helper was asked first" wlog "FAKE wlan-dhcp start"
	check "21: status $st: logged" wlog "biscuit-wlan-dhcp start failed (status $st); running udhcpc as before"
	check "21: status $st: any client it left is ended first" \
		[ "$(wfirst 'FAKE pkill -f udhcpc -i wlan0')" -lt "$(wfirst "$OLDCALL")" ]
	check "21: status $st: and any listener it left" \
		[ "$(wfirst "FAKE pkill -f wpa_cli -i wlan0 -a $FX/libexec/biscuit-wlan-dhcp")" -lt "$(wfirst "$OLDCALL")" ]
	check "21: status $st: then the old call, once" count_is "$(wlogn "$OLDCALL")" 1
	check "21: status $st: up on attempt 1" wlog "attempt=1"
	check "21: status $st: setup was not asked for" nowlog "entering setup mode"
done

# A helper that exits 0 (or 1) having done nothing: no verdict line, so the way
# back is taken, as for any other failure. An empty file is run by the shell
# as a script and exits 0; so does one cut short before its verbs run.
for how in exit0 exit1 empty cut-funcs cut-lock; do
	newcase "21 the helper ends without its verdict ($how)"
	plain_start
	case $how in
	exit0) fake_helper_silent 0 ;;
	exit1) fake_helper_silent 1 ;;
	empty)
		: > "$FX/libexec/biscuit-wlan-dhcp"
		chmod 755 "$FX/libexec/biscuit-wlan-dhcp" ;;
	cut-funcs) cut_helper "$CUT_FUNCS" ;;
	cut-lock) cut_helper "$CUT_LOCK" ;;
	esac
	run_wifi
	check "21: no verdict ($how): logged" wlog "biscuit-wlan-dhcp start ended without its verdict"
	check "21: no verdict ($how): the listener and any client ended first" \
		sh -c "[ $(wfirst 'FAKE pkill -f wpa_cli -i wlan0 -a') -lt $(wfirst "$OLDCALL") ] && [ $(wfirst 'FAKE pkill -f udhcpc -i wlan0') -lt $(wfirst "$OLDCALL") ]"
	check "21: no verdict ($how): then the old call, once" count_is "$(wlogn "$OLDCALL")" 1
	check "21: no verdict ($how): up on attempt 1" wlog "attempt=1"
	check "21: no verdict ($how): setup was not asked for" nowlog "entering setup mode"
done

# "No lease" is a verdict, not a fault: the attempts go on as before, and no
# udhcpc is run beside the helper.
newcase "21 the helper finds no lease"
plain_start
fake_helper 1
run_wifi
check "21: no lease: no udhcpc run directly" nowlog "FAKE udhcpc"
check "21: no lease: no fallback" nowlog "running udhcpc as before"
check "21: no lease: four attempts" count_is "$(wlogn 'FAKE wlan-dhcp start')" 4
check "21: no lease: each blacklisted, as before" count_is "$(wlogn 'but no DHCP - blacklisting')" 4
check "21: no lease: setup is asked for" wlog "entering setup mode: saved credentials failed after 4 attempts"
check "21: no lease: and the give-up supplicant gets a client and its listener, detached" \
	wlog "FAKE setsid $FX/libexec/biscuit-wlan-dhcp start-bg"
# (Detached, so its line can land after setup's; the order is the script's.)
check "21: no lease: started before setup is asked for (in the script)" \
	[ "$(grep -n 'setsid "$DHCP" start-bg' "$WIFI" | cut -d: -f1)" -lt "$(grep -n '^enter_setup "saved credentials failed' "$WIFI" | cut -d: -f1)" ]
# And after the give-up's supplicant start (its listener needs a supplicant),
# detached (setup mode is not held up by udhcpc's foreground).
_gu_sup=$(grep -n 'wpa_supplicant -B -i $IFACE' "$WIFI" | tail -n 1 | cut -d: -f1)
_gu_dhcp=$(grep -n 'setsid "$DHCP" start-bg' "$WIFI" | cut -d: -f1)
check "21: give-up: the helper is started after the give-up's supplicant (in the script)" [ "${_gu_dhcp:-0}" -gt "${_gu_sup:-999999}" ]
check "21: give-up: and detached (the line ends in &)" sh -c "grep 'setsid \"\$DHCP\" start-bg' '$WIFI' | grep -q '&\$'"

# The give-up's detached helper run for real, after association failures (no
# supplicant runs until the give-up starts one): its listener comes up.
newcase "21 give-up, the detached helper runs"
mkconf "$CONF" HomeNet
owner
: > "$FAKE/router_up"
echo NoSuchNet > "$FAKE/good_ssid"
: > "$FAKE/setsid_runs"
run_wifi
_i=0
while ! grep -q 'FAKE wpa_cli listener' "$WLOG" && [ $_i -lt 50 ]; do
	/bin/sleep 0.1
	_i=$((_i + 1))
done
/bin/sleep 0.5
check "21: give-up, run: setup is asked for" wlog "entering setup mode: saved credentials failed after 4 attempts"
check "21: give-up, run: the helper ran start-bg" wlog "FAKE setsid $FX/libexec/biscuit-wlan-dhcp start-bg"
check "21: give-up, run: it was started once the supplicant ran" wlog "FAKE setsid called, supplicant running: yes ($FX/libexec/biscuit-wlan-dhcp)"
check "21: give-up, run: never before" nowlog "FAKE setsid called, supplicant running: no ($FX/libexec/biscuit-wlan-dhcp)"
check "21: give-up, run: its listener came up (a supplicant was running)" wlog "FAKE wpa_cli listener up"
check "21: give-up, run: no listener was refused" nowlog "FAKE wpa_cli listener refused"
check "21: give-up, run: a client keeps asking (-b)" wlog "FAKE udhcpc -i wlan0 -b -t 4 -T 3 -p"

newcase "21 no lease, the helper missing"
plain_start
rm -f "$FAKE/router_up" "$FX/libexec/biscuit-wlan-dhcp"
run_wifi
check "21: no lease, no helper: the old call in each attempt" count_is "$(wlogn "$OLDCALL")" 4
check "21: no lease, no helper: nothing started at give-up, as before" nowlog "FAKE setsid $FX/libexec"
check "21: no lease, no helper: setup is asked for" wlog "entering setup mode: saved credentials failed after 4 attempts"

# The trial's paths with a helper that fails: every call falls back.
newcase "21 a failed trial, the helper exits 3"
mkconf "$CONF" OtherNet
mkconf "$PREV" HomeNet
cp "$PREV" "$FX/S"
marker
owner
echo OtherNet > "$FAKE/good_ssid"
fake_helper 3
run_wifi
check "21: trial, status 3: the attempt fell back" wlog "biscuit-wlan-dhcp start failed (status 3)"
check "21: trial, status 3: the trial failed for want of an address" wlog "did not connect (associated, but no address)"
check "21: trial, status 3: its stop fell back to ending udhcpc" wlog "biscuit-wlan-dhcp stop failed (status 3)"
check "21: trial, status 3: start-bg fell back to the old call" wlog "biscuit-wlan-dhcp start-bg failed (status 3)"
check "21: trial, status 3: the old call twice (the attempt, then on the restored file)" count_is "$(wlogn "$OLDCALL")" 2
check "21: trial, status 3: the supplicant runs on the restored file" same "$FAKE/sup_conf" "$FX/S"
check "21: trial, status 3: one restart asked for" count_is "$(wlogn 'reboot-checked')" 1

# With no helper, the start does what r330's did: the same commands in the
# same order and the same log, case by case (BASE_WIFI: r330's wifi.start).
# The lines of what the start detaches (setsid ... &) land when they land: they
# are compared as a set, after the rest in order, once they have had time.
norm() {
	/bin/sleep 1
	sed -e 's/^[0-9][0-9]:[0-9][0-9]:[0-9][0-9] //' -e "s#$FX#FX#g" "$WLOG" | grep -v '^FAKE setsid '
	echo "-- detached:"
	sed -e "s#$FX#FX#g" "$WLOG" | grep '^FAKE setsid ' | sort
	ls "$FX/persist"
	cat "$CONF" 2>/dev/null
}
f_up() { plain_start; }
f_nodhcp() { mkconf "$CONF" HomeNet; owner; }
f_noassoc() { mkconf "$CONF" HomeNet; owner; : > "$FAKE/router_up"; echo NoSuchNet > "$FAKE/good_ssid"; }
f_trialok() { mkconf "$CONF" OtherNet; mkconf "$PREV" HomeNet; marker; owner; echo OtherNet > "$FAKE/good_ssid"; : > "$FAKE/router_up"; }
f_trialdhcp() { mkconf "$CONF" OtherNet; mkconf "$PREV" HomeNet; marker; owner; echo OtherNet > "$FAKE/good_ssid"; }
f_trialassoc() { mkconf "$CONF" OtherNet; mkconf "$PREV" HomeNet; marker; owner; : > "$FAKE/router_up"; }
if [ -n "$BASE_WIFI" ]; then
	for f in f_up f_nodhcp f_noassoc f_trialok f_trialdhcp f_trialassoc; do
		newcase "21 $f, no helper"
		$f
		rm -f "$FX/libexec/biscuit-wlan-dhcp"
		run_wifi
		norm > "$T/cmp.new"
		newcase "21 $f, r330's wifi.start"
		$f
		rm -f "$FX/libexec/biscuit-wlan-dhcp"
		WSCRIPT=$T/base/wifi.start run_wifi
		norm > "$T/cmp.base"
		check "21: no helper, $f: the same commands, log and files as r330's start" cmp -s "$T/cmp.new" "$T/cmp.base"
		cmp -s "$T/cmp.new" "$T/cmp.base" || diff "$T/cmp.base" "$T/cmp.new" | head -20
	done
else
	echo "note: BASE_WIFI not given; the comparison with r330's wifi.start was not run"
fi

# --- 22. no udhcpc call that quits after its lease, outside the way back -------
# Every udhcpc call in the two scripts is inside their wlan_dhcp, the fallback;
# the helper makes none with -q.
calls_all() { grep -v '^[[:space:]]*#' "$1" | grep -cE '(^|[[:space:];&|(])udhcpc '; }
calls_in() { sed -n '/^wlan_dhcp() {/,/^}/p' "$1" | grep -v '^[[:space:]]*#' | grep -cE '(^|[[:space:];&|(])udhcpc '; }
q_all() { grep -v '^[[:space:]]*#' "$1" | grep -cE '(^|[[:space:];&|(])udhcpc .*-q( |$)'; }
q_in() { sed -n '/^wlan_dhcp() {/,/^}/p' "$1" | grep -v '^[[:space:]]*#' | grep -cE '(^|[[:space:];&|(])udhcpc .*-q( |$)'; }
for f in "$WIFI" "$SETUP"; do
	b=${f##*/}
	check "22: $b: its fallback (wlan_dhcp) makes the old call" [ "$(q_in "$f")" -ge 1 ]
	check "22: $b: no udhcpc ... -q outside it" count_is "$(q_all "$f")" "$(q_in "$f")"
	check "22: $b: no udhcpc call at all outside it" count_is "$(calls_all "$f")" "$(calls_in "$f")"
done
check "22: biscuit-wlan-dhcp: no udhcpc ... -q" count_is "$(q_all "$WDHCP")" 0
check "22: the factory reset runs no udhcpc" count_is "$(calls_all "$RESET")" 0

# --- 23. set-up's join clears a stale address before its test for success ------
# A working Echo; the new network associates but no DHCP server answers. The
# old network's address must not read as success.
newcase "23 the join and a stale address"
mkconf "$CONF" HomeNet
cp "$CONF" "$FX/S"
working_echo
rm -f "$FAKE/router_up"
echo OtherNet > "$FAKE/good_ssid"
: > "$FAKE/submit_once"
submit OtherNet "a passphrase"
run_session
check "23: the join failed for want of an address" haslog "join failed: associated to OtherNet but no DHCP lease"
check "23: no false success on the old address" nolog "joined OtherNet"
check "23: setup complete is not claimed" nolog "setup complete"
check "23: the portal is told why" grep -qx dhcp "$FX/run/biscuit-setup/last_error"
check "23: the address was flushed before the supplicant was stopped" \
	[ "$(firstline 'FAKE ip -4 addr flush dev wlan0')" -lt "$(firstline 'FAKE pkill wpa_supplicant')" ]
check "23: the join asked through the helper (-n)" haslog "FAKE udhcpc -i wlan0 -n -t 4 -T 3 -p"
check "23: CONF is the saved network again" same "$CONF" "$FX/S"
check "23: no udhcpc call quit after its lease (-q)" nolog " -q"

newcase "23b the join, the new network gives an address"
mkconf "$CONF" HomeNet
working_echo
echo OtherNet > "$FAKE/good_ssid"
submit OtherNet "a passphrase"
run_session
check "23b: joined (exit 0)" count_is "$RC" 0
check "23b: through the helper's start" haslog "FAKE udhcpc -i wlan0 -n -t 4 -T 3 -p"
check "23b: after the flush" [ "$(firstline 'FAKE ip -4 addr flush dev wlan0')" -lt "$(firstline 'FAKE udhcpc')" ]
check "23b: the listener is started" haslog "FAKE setsid wpa_cli -i wlan0 -a $FX/libexec/biscuit-wlan-dhcp"

# --- 24. rejoin_saved, the trial paths and set-up's way back, through the helper -
newcase "24 rejoin_saved through the helper"
mkconf "$CONF" HomeNet
: > "$FAKE/router_up"
run_session
check "24: the helper stopped the client after the supplicant" \
	[ "$(firstline 'FAKE pkill wpa_supplicant')" -lt "$(firstline 'FAKE ip -4 addr flush dev wlan0')" ]
check "24: start-bg after the supplicant was started" \
	[ "$(lastline 'FAKE wpa_supplicant')" -lt "$(lastline 'FAKE udhcpc -i wlan0 -b -t 4 -T 3 -p')" ]
check "24: logged by the helper" grep -qF "dhcp: stopped; address flushed" "$FX/var/log/wifi-start.log"
check "24: no old call" nolog " -q"
check "24: the address came" [ -f "$FAKE/sta_ip" ]

newcase "24b linked, no address: restart through the helper"
mkconf "$CONF" HomeNet
cp "$CONF" "$FAKE/sup_conf"
: > "$FAKE/sup_running"
echo COMPLETED > "$FAKE/state"
: > "$FAKE/linked"
: > "$FAKE/router_up"
run_session
check "24b: restart" grep -qF "dhcp: restart: a new lease is asked for" "$FX/var/log/wifi-start.log"
check "24b: no old call" nolog " -q"

newcase "24c a trial that works, through the helper"
f_trialok
run_wifi
check "24c: kept" wlog "the network setup saved works"
check "24c: its attempt through the helper's start" wlog "FAKE udhcpc -i wlan0 -n -t 4 -T 3 -p"
check "24c: the client stays (trial_kept starts nothing more)" count_is "$(wlogn 'FAKE udhcpc')" 1
check "24c: no old call" nowlog " -q"

newcase "24d a trial that fails, through the helper"
f_trialdhcp
cp "$PREV" "$FX/S"
run_wifi
check "24d: the trial failed" wlog "did not connect (associated, but no address)"
check "24d: the helper's start left nothing (stop after the supplicant stop)" \
	[ "$(wfirst 'FAKE pkill wpa_supplicant')" -lt "$(wfirst 'dhcp: stopped; address flushed')" ]
check "24d: start-bg on the restored file" \
	[ "$(wfirst 'the one that worked is back')" -lt "$(wfirst 'FAKE udhcpc -i wlan0 -b -t 4 -T 3 -p')" ]
check "24d: the supplicant runs on the restored file" same "$FAKE/sup_conf" "$FX/S"
check "24d: no old call" nowlog " -q"

newcase "24e set-up without the helper"
mkconf "$CONF" HomeNet
working_echo
echo OtherNet > "$FAKE/good_ssid"
submit OtherNet "a passphrase"
rm -f "$FX/libexec/biscuit-wlan-dhcp"
run_session
check "24e: joined (exit 0)" count_is "$RC" 0
check "24e: with the old call" haslog "$OLDCALL"
check "24e: no failure logged" nolog "biscuit-wlan-dhcp"

newcase "24f set-up, the helper exits 3"
mkconf "$CONF" HomeNet
working_echo
echo OtherNet > "$FAKE/good_ssid"
submit OtherNet "a passphrase"
fake_helper 3
run_session
check "24f: joined (exit 0)" count_is "$RC" 0
check "24f: the join's stop and start fell back" \
	sh -c "grep -qF 'biscuit-wlan-dhcp stop failed (status 3)' '$LOGF' && grep -qF 'biscuit-wlan-dhcp start failed (status 3)' '$LOGF'"
check "24f: with the old call" haslog "$OLDCALL"

newcase "24g linked, no address, the helper exits 2: restart falls back"
mkconf "$CONF" HomeNet
cp "$CONF" "$FAKE/sup_conf"
: > "$FAKE/sup_running"
echo COMPLETED > "$FAKE/state"
: > "$FAKE/linked"
: > "$FAKE/router_up"
fake_helper 2
run_session
check "24g: the helper was asked to restart" haslog "FAKE wlan-dhcp restart"
check "24g: logged" haslog "biscuit-wlan-dhcp restart failed (status 2); running udhcpc as before"
check "24g: its listener and client ended before the old call" \
	sh -c "[ $(firstline 'FAKE pkill -f wpa_cli -i wlan0 -a') -lt $(firstline "$OLDCALL") ] && [ $(firstline 'FAKE pkill -f udhcpc -i wlan0') -lt $(firstline "$OLDCALL") ]"
check "24g: the old call" haslog "$OLDCALL"

newcase "24h rejoin_saved, the helper exits 2: stop and start-bg fall back"
mkconf "$CONF" HomeNet
: > "$FAKE/router_up"
fake_helper 2
run_session
check "24h: stop fell back" haslog "biscuit-wlan-dhcp stop failed (status 2)"
check "24h: start-bg fell back" haslog "biscuit-wlan-dhcp start-bg failed (status 2)"
check "24h: the old call after the supplicant was started" \
	[ "$(lastline 'FAKE wpa_supplicant')" -lt "$(lastline "$OLDCALL")" ]
check "24h: the address came" [ -f "$FAKE/sta_ip" ]

newcase "24i set-up's join, the helper exits 0 without its verdict"
mkconf "$CONF" HomeNet
working_echo
echo OtherNet > "$FAKE/good_ssid"
submit OtherNet "a passphrase"
fake_helper_silent 0
run_session
check "24i: joined (exit 0)" count_is "$RC" 0
check "24i: the join's stop and start fell back" \
	sh -c "grep -qF 'biscuit-wlan-dhcp stop ended without its verdict (status 0)' '$LOGF' && grep -qF 'biscuit-wlan-dhcp start ended without its verdict (status 0)' '$LOGF'"
check "24i: with the old call" haslog "$OLDCALL"
check "24i: joined on the new network's address" haslog "joined OtherNet"

echo
[ -n "$BASE_NOTE" ] && echo "note: $BASE_NOTE"
if [ "$fails" -eq 0 ]; then
	echo "all checks passed ($JOB_SH)${BASE_NOTE:+; $BASE_NOTE}"
else
	echo "$fails check(s) FAILED ($JOB_SH)"
	exit 1
fi
