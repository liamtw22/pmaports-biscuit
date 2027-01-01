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
#
# A case that writes $FX/proc/uptime (clock_on) runs on a fake clock instead:
# sleep moves that clock and returns at once, date prints 19:00:00 plus it,
# and the supplicant, the DHCP client and the access point follow an air the
# case describes in files (when the access point is on the air, when its DHCP
# server answers, and so on; $T/lib/clock.sh). Every other case runs on the
# fakes as before. Section 25 runs setup sessions that wifi.start's give-up
# asked for (its marker), on the host's clock (25l on the fake one).
# Section 27 runs the give-up and the setup session it asks for on one fake
# clock, the tree's scripts against the candidate's, and a grid of airs on
# which the tree's must be no later than the candidate's (8 points;
# FULL_GRID=1 runs all 44, for a release). Section 28 checks that the v1.1
# part of CHANGELOG.md and SECURITY.md describe the two switches
# (DHCP_WAIT, EARLY_CLOSE) as the tree sets them. Section 29 is the country
# set-up gives the Wi-Fi driver (tests/test-wifi-antenna.sh, section 7, has
# the one a start gives it).
#
# Optional comparison bases, files taken with git show when git can read this
# tree: BASE_WIFI (r330's wifi.start), BASE_V11_WIFI and BASE_V11_SETUP (the
# v1.1 candidate's wifi.start and biscuit-setup.sh, e4b2053). REQUIRE_BASE=1
# counts a missing one as a failed check.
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
# Optional: the v1.1 candidate's wifi.start and biscuit-setup.sh (e4b2053), for
# "as before" on the fake clock (section 26).
BASE_V11_WIFI=${BASE_V11_WIFI:-}
BASE_V11_SETUP=${BASE_V11_SETUP:-}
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
RING_PID=""
trap '[ -n "$RING_PID" ] && kill "$RING_PID" 2>/dev/null; rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/lib"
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

# The fake clock and the air, sourced by the fakes in clock mode and by the
# case helpers. Not in $T/bin: where the shell prefers its own applets, every
# file there becomes a shell function, and clock.sh is no function name.
# Every name it sets starts with ck_, _ck or CK_, or is one of its functions.
#
# The clock is $FX/proc/uptime ("N.00 N.00", whole seconds). The air, in
# files a case writes (seconds of the clock): ap_at, the access point is on
# the air from then (none: never), until ap_off; dhcp_at, its DHCP server
# answers from then (none: never); key wrong, the saved password is not the
# access point's; branch B, the station cannot use its network while the
# setup network is up (A, the default: it can); freq, the access point's
# frequency (5745); hidden, it is found only by a network block with
# scan_ssid=1; two_bss, the network has two BSSes (1 on freq, 2 on 2437), and
# dead_bss (1 or 2) carries no data; phone_from and phone_to, a phone on the
# setup network then (hostapd lists it; it takes an address, logged by
# dnsmasq, unless phone_nodhcp); dhcp_instant, the DHCP client's tries take no
# time; flap, the link comes and goes (no association in a second divisible
# by 3); slow_exit N, a stopped supplicant takes N s to exit (pkill, pgrep,
# wpa_supplicant); uptime_lost N, the copy of the start that reads
# $FX/proc/uptime.start loses its clock N s after the first association
# (air_tick). What the fakes record: sup_at (the supplicant's start), first_completed,
# online_at (the first lease), ap_up_at and ap_down_at (one line per start and
# stop of hostapd), bg_since and bg_pidfile (a client asking in the
# background).
CLOCK_SH=$T/lib/clock.sh
export CLOCK_SH
cat > "$CLOCK_SH" <<'EOF'
# ck_get FILE: its first line in _ck_v (empty when there is none).
ck_get() {
	_ck_v=""
	[ -f "$1" ] && IFS= read -r _ck_v < "$1"
	return 0
}
# The clock now, in CK_NOW.
ck_now() {
	CK_NOW=""
	IFS=. read -r CK_NOW _ck_r < "$FX/proc/uptime"
	case "$CK_NOW" in
	""|*[!0-9]*)
		# Read while another call rewrote it: once more.
		IFS=. read -r CK_NOW _ck_r < "$FX/proc/uptime" ;;
	esac
}
clk() {
	ck_now
	echo "$CK_NOW"
}
# clk_add N: N seconds pass, one at a time, the air moving after each.
clk_add() {
	_ck_n=${1:-0}
	while [ "$_ck_n" -gt 0 ]; do
		ck_now
		CK_NOW=$((CK_NOW + 1))
		echo "$CK_NOW.00 $CK_NOW.00" > "$FX/proc/uptime"
		air_tick
		_ck_n=$((_ck_n - 1))
	done
}
# The supplicant's state now in CK_AIR: empty with no supplicant (wpa_cli
# then fails), else SCANNING, ASSOCIATING, 4WAY_HANDSHAKE or COMPLETED. A
# supplicant scans 3 s after its start and every 5 s after that, and is
# COMPLETED 2 s after a scan that saw the access point; reassociate costs 2 s.
air_now() {
	ck_now
	CK_AIR=""
	[ -f "$FAKE/sup_running" ] || return 0
	CK_AIR=SCANNING
	ck_get "$FAKE/good_ssid"
	_ck_gs=$_ck_v
	[ -n "$_ck_gs" ] && [ -f "$FAKE/sup_conf" ] || return 0
	_ck_g=no
	_ck_sc=no
	while IFS= read -r _ck_l || [ -n "$_ck_l" ]; do
		case "$_ck_l" in *"ssid=\"$_ck_gs\""*) _ck_g=yes ;; esac
		case "$_ck_l" in *scan_ssid=1*) _ck_sc=yes ;; esac
	done < "$FAKE/sup_conf"
	[ "$_ck_g" = yes ] || return 0
	[ -f "$FAKE/hidden" ] && [ "$_ck_sc" = no ] && return 0
	ck_get "$FAKE/ap_at"
	_ck_aa=$_ck_v
	[ -n "$_ck_aa" ] && [ "$CK_NOW" -ge "$_ck_aa" ] || return 0
	ck_get "$FAKE/ap_off"
	[ -n "$_ck_v" ] && [ "$CK_NOW" -ge "$_ck_v" ] && return 0
	ck_get "$FAKE/branch"
	_ck_br=${_ck_v:-A}
	[ "$_ck_br" = B ] && [ -f "$FAKE/hostapd_running" ] && return 0
	ck_get "$FAKE/key"
	if [ "$_ck_v" = wrong ]; then
		[ $(( (CK_NOW / 5) % 2 )) -eq 0 ] && CK_AIR=4WAY_HANDSHAKE
		return 0
	fi
	ck_get "$FAKE/reassoc_until"
	if [ -n "$_ck_v" ] && [ "$CK_NOW" -lt "$_ck_v" ]; then
		CK_AIR=ASSOCIATING
		return 0
	fi
	[ -f "$FAKE/flap" ] && [ $((CK_NOW % 3)) -eq 0 ] && return 0
	ck_get "$FAKE/sup_at"
	_ck_sa=${_ck_v:-0}
	_ck_b=$_ck_sa
	[ "$_ck_aa" -gt "$_ck_b" ] && _ck_b=$_ck_aa
	if [ "$_ck_br" = B ] && [ -f "$FAKE/ap_down_at" ]; then
		_ck_d=""
		while IFS= read -r _ck_l; do _ck_d=$_ck_l; done < "$FAKE/ap_down_at"
		[ -n "$_ck_d" ] && [ "$_ck_d" -gt "$_ck_b" ] && _ck_b=$_ck_d
	fi
	# The first scan at or after the later of the start and the air.
	_ck_k=$(( (_ck_b - _ck_sa - 3 + 4) / 5 ))
	[ "$_ck_k" -lt 0 ] && _ck_k=0
	if [ "$CK_NOW" -ge $((_ck_sa + 3 + 5 * _ck_k + 2)) ]; then
		CK_AIR=COMPLETED
		[ -f "$FAKE/first_completed" ] || echo "$CK_NOW" > "$FAKE/first_completed"
	fi
	return 0
}
air_state() {
	air_now
	echo "$CK_AIR"
}
# The current BSS: CK_BSS (1 or 2), CK_BSSID, CK_FREQ.
bss_now() {
	ck_get "$FAKE/freq"
	CK_FREQ=${_ck_v:-5745}
	CK_BSS=1
	CK_BSSID=02:00:00:00:00:01
	if [ -f "$FAKE/two_bss" ]; then
		ck_get "$FAKE/bss_cur"
		CK_BSS=${_ck_v:-1}
		if [ "$CK_BSS" = 2 ]; then
			CK_FREQ=2437
			CK_BSSID=02:00:00:00:00:02
		fi
	fi
	return 0
}
# A DHCP server answers now on the current association.
lease_ok() {
	air_now
	[ "$CK_AIR" = COMPLETED ] || return 1
	ck_get "$FAKE/dhcp_at"
	[ -n "$_ck_v" ] && [ "$CK_NOW" -ge "$_ck_v" ] || return 1
	if [ -f "$FAKE/two_bss" ] && [ -f "$FAKE/dead_bss" ]; then
		bss_now
		ck_get "$FAKE/dead_bss"
		[ "$CK_BSS" != "$_ck_v" ] || return 1
	fi
	return 0
}
got_lease() {
	: > "$FAKE/sta_ip"
	ck_now
	[ -f "$FAKE/online_at" ] || echo "$CK_NOW" > "$FAKE/online_at"
}
# After each second: the phone takes its address (dnsmasq logs it), and a
# client asking in the background gets a lease while the air gives one, in
# its rounds of four discovers over 12 s every 32 s (busybox udhcpc -b).
air_tick() {
	ck_now
	if [ -f "$FAKE/uptime_lost" ]; then
		ck_get "$FAKE/first_completed"
		_ck_fc=$_ck_v
		ck_get "$FAKE/uptime_lost"
		if [ -n "$_ck_fc" ] && [ "$CK_NOW" -ge $((_ck_fc + _ck_v)) ]; then
			rm -f "$FX/proc/uptime.start"
		else
			echo "$CK_NOW.00 $CK_NOW.00" > "$FX/proc/uptime.start"
		fi
	fi
	if [ -f "$FAKE/phone_from" ] && [ -f "$FAKE/hostapd_running" ] &&
		[ ! -f "$FAKE/phone_logged" ] && [ ! -f "$FAKE/phone_nodhcp" ] &&
		[ -f "$FAKE/dnsmasq_log" ]; then
		ck_get "$FAKE/phone_from"
		if [ "$CK_NOW" -ge "$_ck_v" ]; then
			ck_get "$FAKE/dnsmasq_log"
			echo "+${CK_NOW}s dnsmasq-dhcp[1]: DHCPACK(p2p0) 192.168.4.10 02:00:00:00:00:09" >> "$_ck_v"
			: > "$FAKE/phone_logged"
		fi
	fi
	if [ ! -f "$FAKE/sta_ip" ] && [ -f "$FAKE/bg_pidfile" ]; then
		ck_get "$FAKE/bg_pidfile"
		if [ -n "$_ck_v" ] && [ -e "$_ck_v" ] && lease_ok; then
			ck_get "$FAKE/bg_since"
			[ $(( (CK_NOW - ${_ck_v:-0}) % 32 )) -lt 12 ] && got_lease
		fi
	fi
	return 0
}
EOF
. "$CLOCK_SH"

cat > "$T/bin/sleep" <<'EOF'
#!/bin/sh
# Clock mode: the whole seconds pass on the fake clock, at once; a fraction
# costs nothing.
if [ -n "${FX:-}" ] && [ -f "$FX/proc/uptime" ]; then
	. "$CLOCK_SH"
	_n=${1:-0}
	_n=${_n%%.*}
	case "$_n" in ""|*[!0-9]*) _n=0 ;; esac
	clk_add "$_n"
	exit 0
fi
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

# date: in clock mode 19:00:00 plus the clock, as the unit's clock read before
# it was set on 2026-11-23, in the two forms the scripts log with; otherwise
# (and for any other form) the date the scripts would otherwise run.
if [ -n "$BBPATH" ]; then REALDATE="$BB date"; else REALDATE=$(command -v date); fi
{
	echo '#!/bin/sh'
	echo "REALDATE=\"$REALDATE\""
	cat <<'EOF'
if [ -n "${FX:-}" ] && [ -f "$FX/proc/uptime" ]; then
	. "$CLOCK_SH"
	ck_now
	_s=$((19 * 3600 + CK_NOW))
	_hms=$(printf '%02d:%02d:%02d' $((_s / 3600 % 24)) $((_s / 60 % 60)) $((_s % 60)))
	case "$*" in
	"+%H:%M:%S")
		echo "$_hms"
		exit 0 ;;
	"+%Y-%m-%d %H:%M:%S")
		echo "2026-11-23 $_hms"
		exit 0 ;;
	esac
fi
exec $REALDATE "$@"
EOF
} > "$T/bin/date"

# back_after_ap: the station is back on its network (associated, with an
# address) as soon as the setup network is up. Each start begins a new count
# of status calls for submit_on_status (see wpa_cli).
cat > "$T/bin/hostapd" <<'EOF'
#!/bin/sh
echo "FAKE hostapd $*" >> "$FXLOG"
: > "$FAKE/hostapd_running"
rm -f "$FAKE/status_n"
if [ -f "$FAKE/back_after_ap" ]; then
	echo COMPLETED > "$FAKE/state"
	: > "$FAKE/sta_ip"
fi
# Clock mode: when it started (ap_up_at).
if [ -n "${FX:-}" ] && [ -f "$FX/proc/uptime" ]; then
	. "$CLOCK_SH"
	clk >> "$FAKE/ap_up_at"
fi
exit 0
EOF

# Clock mode, list_sta: the phone while hostapd runs, from phone_from until
# phone_to; else nothing. Otherwise the same two lines for every call, but
# for list_sta: with no_hostapd_cli, a "not found" and status 127; with
# ap_stations, what it holds and the status in list_sta_rc (0).
cat > "$T/bin/hostapd_cli" <<'EOF'
#!/bin/sh
case "$*" in
*list_sta*)
	if [ -n "${FX:-}" ] && [ -f "$FX/proc/uptime" ]; then
		. "$CLOCK_SH"
		ck_now
		if [ -f "$FAKE/hostapd_running" ] && [ -f "$FAKE/phone_from" ]; then
			ck_get "$FAKE/phone_from"
			_f=$_ck_v
			ck_get "$FAKE/phone_to"
			_t=${_ck_v:-999999}
			[ "$CK_NOW" -ge "$_f" ] && [ "$CK_NOW" -lt "$_t" ] && echo 02:00:00:00:00:09
		fi
		exit 0
	fi
	if [ -f "$FAKE/no_hostapd_cli" ]; then
		echo "sh: hostapd_cli: not found" >&2
		exit 127
	fi
	if [ -f "$FAKE/ap_stations" ]; then
		cat "$FAKE/ap_stations"
		exit "$(cat "$FAKE/list_sta_rc" 2>/dev/null || echo 0)"
	fi ;;
esac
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

# dnsmasq_logs: it writes its log as dnsmasq does (the log-facility= file of
# its -C configuration, whose path goes to dnsmasq_log): a start line and the
# range line, whose "DHCP" no message name follows; dhcp_client: also a lease
# given to a phone; dnsmasq_log_mode: the log's mode.
cat > "$T/bin/dnsmasq" <<'EOF'
#!/bin/sh
echo "FAKE dnsmasq $*" >> "$FXLOG"
: > "$FAKE/dnsmasq_running"
if [ -f "$FAKE/dnsmasq_logs" ]; then
	_c=""
	while [ $# -gt 0 ]; do
		[ "$1" = -C ] && _c=${2:-}
		shift
	done
	_l=$(sed -n 's/^log-facility=//p' "$_c" 2>/dev/null)
	if [ -n "$_l" ]; then
		echo "$_l" > "$FAKE/dnsmasq_log"
		echo "dnsmasq[1]: started, version 2 (a fake)" >> "$_l"
		echo "dnsmasq-dhcp[1]: DHCP, IP range 192.168.4.10 -- 192.168.4.100, lease time 12h" >> "$_l"
		[ -f "$FAKE/dhcp_client" ] &&
			echo "dnsmasq-dhcp[1]: DHCPACK(p2p0) 192.168.4.10 02:00:00:00:00:09" >> "$_l"
		[ -f "$FAKE/dnsmasq_log_mode" ] && chmod "$(cat "$FAKE/dnsmasq_log_mode")" "$_l"
	fi
fi
exit 0
EOF

# Clock mode, slow_exit: a stopped supplicant is still found until it has
# exited (sup_dying, which pkill writes).
cat > "$T/bin/pgrep" <<'EOF'
#!/bin/sh
case "$*" in
*wpa_supplicant*)
	[ -f "$FAKE/sup_running" ] && exit 0
	if [ -f "$FAKE/sup_dying" ] && [ -n "${FX:-}" ] && [ -f "$FX/proc/uptime" ]; then
		. "$CLOCK_SH"
		ck_now
		[ "$CK_NOW" -lt "$(cat "$FAKE/sup_dying")" ] && exit 0
	fi
	exit 1 ;;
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
"reg set "*)
	# A country given to the kernel, with the one the driver has then (read
	# only from a plain file: a case may put /dev/full there).
	echo "$3 driver=$([ -f "$FX/proc/net/wlan/country" ] && cat "$FX/proc/net/wlan/country")" >> "$FAKE/reg" ;;
*scan*)
	# scan_country: the neighbours name it in their beacons. FarNet, on channel
	# 13, is found only while the driver is not on its US list.
	if [ -f "$FAKE/scan_country" ]; then
		printf 'BSS 02:00:00:00:00:03(on wlan0)\n\tfreq: 2462\n\tsignal: -70.00 dBm\n\tcapability: ESS Privacy\n\tSSID: NearNet\n\tCountry: %s\tEnvironment: Indoor/Outdoor\n' \
			"$(cat "$FAKE/scan_country")"
		case "$(cat "$FX/proc/net/wlan/country" 2>/dev/null)" in
		""|US) ;;
		*) printf 'BSS 02:00:00:00:00:04(on wlan0)\n\tfreq: 2472\n\tsignal: -55.00 dBm\n\tcapability: ESS Privacy\n\tSSID: FarNet\n' ;;
		esac
	fi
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

# Clock mode, slow_exit: while a stopped one has not exited (sup_dying), a new
# one cannot take the control socket and exits 1.
cat > "$T/bin/wpa_supplicant" <<'EOF'
#!/bin/sh
echo "FAKE wpa_supplicant $*" >> "$FXLOG"
if [ -f "$FAKE/sup_dying" ] && [ -n "${FX:-}" ] && [ -f "$FX/proc/uptime" ]; then
	. "$CLOCK_SH"
	ck_now
	if [ "$CK_NOW" -lt "$(cat "$FAKE/sup_dying")" ]; then
		echo "FAKE wpa_supplicant refused: the old one still runs" >> "$FXLOG"
		exit 1
	fi
fi
conf=
while [ $# -gt 0 ]; do
	[ "$1" = -c ] && conf=$2
	shift
done
cp "$conf" "$FAKE/sup_conf"
: > "$FAKE/sup_running"
[ -f "$FX/proc/net/wlan/country" ] && cat "$FX/proc/net/wlan/country" > "$FAKE/country_at_sup"
# Clock mode: when it started, with no reassociation pending; with two BSSes
# it starts on BSS 1 with nothing ignored.
if [ -n "${FX:-}" ] && [ -f "$FX/proc/uptime" ]; then
	. "$CLOCK_SH"
	clk > "$FAKE/sup_at"
	rm -f "$FAKE/reassoc_until"
	if [ -f "$FAKE/two_bss" ]; then
		: > "$FAKE/bss_ignored"
		echo 1 > "$FAKE/bss_cur"
	fi
fi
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

# Clock mode: status reports the air (with COMPLETED, the current BSS and the
# network's name, as the DHCP helper reads it); reassociate costs 2 s and is
# logged, as blacklist is (without its argument). With two BSSes, blacklist
# lists one, and reassociate moves to the first not listed, or clears the
# list and takes BSS 1 when both are (wpa_supplicant 2.11 with one network).
cat > "$T/bin/wpa_cli" <<'EOF'
#!/bin/sh
[ "${1:-}" = -i ] && shift 2
_clock=no
if [ -n "${FX:-}" ] && [ -f "$FX/proc/uptime" ]; then
	_clock=yes
	. "$CLOCK_SH"
fi
case "${1:-}" in
status)
	[ -f "$FAKE/sup_running" ] || exit 255
	if [ $_clock = yes ]; then
		air_now
		echo "wpa_state=$CK_AIR"
		if [ "$CK_AIR" = COMPLETED ]; then
			bss_now
			echo "bssid=$CK_BSSID"
			echo "freq=$CK_FREQ"
			ck_get "$FAKE/good_ssid"
			echo "ssid=$_ck_v"
		fi
		exit 0
	fi
	# term_in_join: the session is stopped (the service's stop sends TERM)
	# while it waits for the new network to associate.
	[ -f "$FAKE/term_in_join" ] && kill -TERM "$(cat "$FX/run/biscuit-setup.pid")"
	# submit_on_status N: the Nth status call since hostapd started brings
	# the case's submission, as the portal writes it (the portal then writes
	# none itself); submit_once as there.
	if [ -f "$FAKE/submit_on_status" ] && [ -f "$FAKE/hostapd_running" ] && [ -f "$FAKE/submit_ssid" ]; then
		_k=$(($(cat "$FAKE/status_n" 2>/dev/null || echo 0) + 1))
		echo "$_k" > "$FAKE/status_n"
		if [ "$_k" -eq "$(cat "$FAKE/submit_on_status")" ]; then
			cat "$FAKE/submit_ssid" > "$FX/run/biscuit-setup/ssid_choice"
			cat "$FAKE/submit_psk" > "$FX/run/biscuit-setup/psk"
			[ -f "$FAKE/submit_once" ] && rm -f "$FAKE/submit_ssid"
			: > "$FX/run/biscuit-setup/submitted"
		fi
	fi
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
reassociate)
	if [ $_clock = yes ]; then
		ck_now
		echo $((CK_NOW + 2)) > "$FAKE/reassoc_until"
		echo "FAKE wpa_cli reassociate" >> "$FXLOG"
		if [ -f "$FAKE/two_bss" ]; then
			_i1=no
			_i2=no
			if [ -f "$FAKE/bss_ignored" ]; then
				while IFS= read -r _x; do
					case "$_x" in
					1) _i1=yes ;;
					2) _i2=yes ;;
					esac
				done < "$FAKE/bss_ignored"
			fi
			if [ $_i1 = no ]; then
				echo 1 > "$FAKE/bss_cur"
			elif [ $_i2 = no ]; then
				echo 2 > "$FAKE/bss_cur"
			else
				: > "$FAKE/bss_ignored"
				echo 1 > "$FAKE/bss_cur"
			fi
		fi
	fi ;;
blacklist)
	if [ $_clock = yes ]; then
		echo "FAKE wpa_cli blacklist" >> "$FXLOG"
		if [ -f "$FAKE/two_bss" ]; then
			case "${2:-}" in
			02:00:00:00:00:01) echo 1 >> "$FAKE/bss_ignored" ;;
			02:00:00:00:00:02) echo 2 >> "$FAKE/bss_ignored" ;;
			esac
		fi
		# lock_after N: a setup session takes its lock (a person asked for
		# setup) with the Nth blacklist.
		if [ -f "$FAKE/lock_after" ]; then
			_k=$(($(cat "$FAKE/blacklist_n" 2>/dev/null || echo 0) + 1))
			echo "$_k" > "$FAKE/blacklist_n"
			if [ "$_k" -eq "$(cat "$FAKE/lock_after")" ]; then
				mkdir -p "$FX/run/biscuit-setup.lock"
				echo "FAKE a setup session takes its lock" >> "$FXLOG"
			fi
		fi
	fi ;;
esac
exit 0
EOF

# A lease when the router answers and the station is associated. Without one,
# -n (biscuit-wlan-dhcp's start) exits 1, as udhcpc does; -b returns (it would
# go on asking in the background, which this does not model).
# Clock mode: the air gives the lease. -n asks four times 3 s apart and exits
# 1 after 12 s (dhcp_instant: at once); -b without a lease now leaves a client
# asking in the background (bg_since, and its pidfile, which names no
# process), whose lease comes in air_tick.
cat > "$T/bin/udhcpc" <<'EOF'
#!/bin/sh
echo "FAKE udhcpc $*" >> "$FXLOG"
if [ -n "${FX:-}" ] && [ -f "$FX/proc/uptime" ]; then
	. "$CLOCK_SH"
	case " $* " in
	*" -n "*)
		_j=0
		while [ $_j -lt 4 ]; do
			if lease_ok; then
				got_lease
				exit 0
			fi
			[ -f "$FAKE/dhcp_instant" ] || clk_add 3
			_j=$((_j + 1))
		done
		exit 1 ;;
	*" -b "*)
		if lease_ok; then
			got_lease
			exit 0
		fi
		clk > "$FAKE/bg_since"
		_p=""
		while [ $# -gt 0 ]; do
			[ "$1" = -p ] && _p=${2:-}
			shift
		done
		if [ -n "$_p" ]; then
			echo "$_p" > "$FAKE/bg_pidfile"
			echo fake-bg > "$_p"
		fi
		exit 0 ;;
	esac
	exit 0
fi
if [ -f "$FAKE/router_up" ] && [ "$(cat "$FAKE/state" 2>/dev/null)" = COMPLETED ]; then
	: > "$FAKE/sta_ip"
	exit 0
fi
case " $* " in
*" -n "*) exit 1 ;;
esac
exit 0
EOF

# Clock mode: when a running hostapd stopped (ap_down_at; a stop with none
# running changes nothing on the air), and udhcpc's ends the client asking in
# the background.
cat > "$T/bin/pkill" <<'EOF'
#!/bin/sh
echo "FAKE pkill $*" >> "$FXLOG"
[ "${1:-}" = -f ] && shift
_clock=no
if [ -n "${FX:-}" ] && [ -f "$FX/proc/uptime" ]; then
	_clock=yes
	. "$CLOCK_SH"
fi
case "${1:-}" in
wpa_supplicant)
	# slow_exit N (clock mode): the running one takes N s to exit.
	if [ $_clock = yes ] && [ -f "$FAKE/slow_exit" ] && [ -f "$FAKE/sup_running" ]; then
		ck_now
		echo $((CK_NOW + $(cat "$FAKE/slow_exit"))) > "$FAKE/sup_dying"
		echo "FAKE supplicant exiting until $(cat "$FAKE/sup_dying")" >> "$FXLOG"
	fi
	rm -f "$FAKE/sup_running" "$FAKE/state"
	# link_on_stop: a join completes in the moment before the stop, so the
	# station is linked after it (and the driver keeps the link).
	[ -f "$FAKE/link_on_stop" ] && : > "$FAKE/linked" ;;
hostapd)
	[ $_clock = yes ] && [ -f "$FAKE/hostapd_running" ] && clk >> "$FAKE/ap_down_at"
	rm -f "$FAKE/hostapd_running"
	# drop_on_ap_down: the station loses its network as the setup network
	# goes down.
	if [ -f "$FAKE/drop_on_ap_down" ]; then
		echo DISCONNECTED > "$FAKE/state"
		rm -f "$FAKE/sta_ip"
	fi ;;
udhcpc*)
	if [ $_clock = yes ]; then
		ck_get "$FAKE/bg_pidfile"
		[ -n "$_ck_v" ] && rm -f "$_ck_v"
	fi ;;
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
# give-up's detached helper). Clock mode: a setup restart is only logged;
# anything else is run, and counted when it starts (setsid_started) and when
# it has ended (setsid_done), for wait_detached.
cat > "$T/bin/setsid" <<'EOF'
#!/bin/sh
echo "FAKE setsid $*" >> "${FXLOG:-/dev/null}"
if [ -n "${FX:-}" ] && [ -f "$FX/proc/uptime" ]; then
	[ "$*" = "rc-service biscuit-setup restart" ] && exit 0
	echo x >> "$FAKE/setsid_started"
	"$@"
	_rc=$?
	echo x >> "$FAKE/setsid_done"
	exit $_rc
fi
if [ -f "$FAKE/setsid_runs" ]; then
	if [ -f "$FAKE/sup_running" ]; then _s=yes; else _s=no; fi
	echo "FAKE setsid called, supplicant running: $_s ($1)" >> "${FXLOG:-/dev/null}"
	exec "$@"
fi
exit 0
EOF

for n in sync chpasswd adduser addgroup deluser passwd hostname; do
	cat > "$T/bin/$n" <<'EOF'
#!/bin/sh
echo "FAKE ${0##*/} $*" >> "${FXLOG:-/dev/null}"
exit 0
EOF
done
# The module tools log as those do. mod: the Wi-Fi module is modelled, its
# state in the file: loaded (or empty), unloaded (not yet loaded, as at boot)
# or removed. lsmod lists it while loaded; rmmod removes it, and wlan0 and
# p2p0 go with it; insmod or modprobe load it, with wlan0 only (p2p0 is
# setup's to raise), unless it was removed and reload_fails.
cat > "$T/bin/lsmod" <<'EOF'
#!/bin/sh
echo "FAKE ${0##*/} $*" >> "${FXLOG:-/dev/null}"
[ -f "$FAKE/mod" ] || exit 0
_m=$(cat "$FAKE/mod")
case "${0##*/}" in
lsmod)
	case "$_m" in ""|loaded) echo "wlan_mt6625l 1048576 0" ;; esac ;;
rmmod)
	case "$_m" in
	""|loaded)
		echo removed > "$FAKE/mod"
		rm -rf "$FX/sys/class/net/wlan0" "$FX/sys/class/net/p2p0" ;;
	esac ;;
insmod|modprobe)
	if [ "$_m" = unloaded ] || { [ "$_m" = removed ] && [ ! -f "$FAKE/reload_fails" ]; }; then
		echo loaded > "$FAKE/mod"
		mkdir -p "$FX/sys/class/net/wlan0"
	fi ;;
esac
exit 0
EOF
for n in insmod rmmod modprobe; do
	cp "$T/bin/lsmod" "$T/bin/$n"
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
# submit_on_status: the submission comes with a status call instead (see
# wpa_cli). portal_extends: the page is used, and moves the deadline on.
# Run with -c it is setup's reading of apps.json, and answers app_packages.
cat > "$T/bin/python3" <<'EOF'
#!/bin/sh
if [ "${1:-}" = -c ]; then
	cat "$FAKE/app_packages" 2>/dev/null
	exit 0
fi
R=$FX/run/biscuit-setup
cp "$R/networks" "$FAKE/networks_shown" 2>/dev/null
if [ -f "$FAKE/portal_extends" ]; then
	_dl=$(cat "$R/deadline")
	echo $((_dl + 2)) > "$R/deadline"
fi
/bin/sleep 1
if [ -f "$FAKE/submit_ssid" ] && [ ! -f "$FAKE/submit_on_status" ]; then
	cat "$FAKE/submit_ssid" > "$R/ssid_choice"
	cat "$FAKE/submit_psk" > "$R/psk"
	for f in device_name timezone settings_port packages region; do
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

# rewrite_setup SCRIPT [clock]: its window cut to 4 s (8 s at most) and the
# portal's wait for the session to a second; clock: those left as they are,
# and the uptime it reads moved to the case's fake clock. The early close is
# always on here (its value in the tree is checked against the documents).
rewrite_setup() {
	if [ "${2:-}" = clock ]; then
		set -- "$1" -e 's#/proc/uptime#${FX}/proc/uptime#g'
	else
		set -- "$1" \
			-e 's#^WINDOW=600#WINDOW=4#' \
			-e 's#^MAX_WINDOW=1800#MAX_WINDOW=8#' \
			-e 's#^\([[:space:]]*\)deadline=30$#\1deadline=1#'
	fi
	_rs=$1
	shift
	sed \
		-e 's#^JOB_WAIT=600#JOB_WAIT=20#' \
		-e 's#^EARLY_CLOSE=no$#EARLY_CLOSE=yes#' \
		-e 's#^PROC=/proc/net/wlan/p2p_mode#PROC=${FX}/p2p_mode#' \
		-e 's#^DRV_COUNTRY=/proc/net/wlan/#DRV_COUNTRY=${FX}/proc/net/wlan/#' \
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
		"$@" "$_rs"
}
# Nothing it writes may be outside the case's tree.
setup_real_path() { # FILE
	grep -v '^[[:space:]]*#' "$1" |
		grep -E '(>|>>|mv|cp|rm|mkdir|ln|chmod|tee|sed -i)[^#|]* /(etc|run|opt|var/log|usr/bin|sys|proc/sys)/' >/dev/null
}
rewrite_setup "$SETUP" > "$T/setup.sh"
if setup_real_path "$T/setup.sh"; then
	echo "the rewritten setup script still names a real path" >&2
	exit 2
fi
grep -q 'deadline=1$' "$T/setup.sh" || { echo "deadline rewrite missing" >&2; exit 2; }
grep -qxF 'DRV_COUNTRY=${FX}/proc/net/wlan/country' "$T/setup.sh" || { echo "country path rewrite missing (setup)" >&2; exit 2; }
grep -q '^JOB_WAIT=20$' "$T/setup.sh" || { echo "JOB_WAIT rewrite missing" >&2; exit 2; }
grep -q '^DHCP=${FX}/libexec/biscuit-wlan-dhcp$' "$T/setup.sh" || { echo "helper path rewrite missing (setup)" >&2; exit 2; }
for p in GIVEUP_FRESH=60 BACK_POLLS=5 EARLY_CLOSE=yes; do
	grep -qx "$p" "$T/setup.sh" || { echo "setup line missing: $p" >&2; exit 2; }
done
grep -qxF 'GIVEUP_MARK=${FX}/run/biscuit-setup.giveup' "$T/setup.sh" || { echo "give-up marker rewrite missing (setup)" >&2; exit 2; }
# The same on the fake clock, for section 27: its window as it is (600 s, up
# to 1800 s), the uptime it reads the case's.
rewrite_setup "$SETUP" clock > "$T/setup-clock.sh"
if setup_real_path "$T/setup-clock.sh"; then
	echo "the rewritten setup script still names a real path (setup-clock.sh)" >&2
	exit 2
fi
[ "$(grep -cF '${FX}/proc/uptime' "$T/setup-clock.sh")" -ge 3 ] || { echo "uptime rewrite missing (setup-clock.sh)" >&2; exit 2; }
grep -q '^WINDOW=600' "$T/setup-clock.sh" || { echo "setup-clock.sh line missing: WINDOW=600" >&2; exit 2; }
for p in MAX_WINDOW=1800 GIVEUP_FRESH=60 BACK_POLLS=5 EARLY_CLOSE=yes; do
	grep -qx "$p" "$T/setup-clock.sh" || { echo "setup-clock.sh line missing: $p" >&2; exit 2; }
done

# wifi.start whole, the same way, with the wait for association cut to two
# polls. Named wifi.start, so that its process is recognisable as setup's
# guard check expects. full: the wait as it is, for the fake clock (which
# setup's guard check does not recognise; no case needs it to). The uptime it
# reads is the case's fake clock (none in a case without one), and the wait
# for an address always runs here (its value in the tree is checked against
# the documents).
rewrite_wifi() { # SCRIPT [full]
	if [ "${2:-}" = full ]; then
		set -- "$1"
	else
		set -- "$1" -e 's#while \[ \$i -lt 30 \]#while [ $i -lt 2 ]#'
	fi
	_rw=$1
	shift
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
		-e 's#^UPTIME=/proc/uptime$#UPTIME=${FX}/proc/uptime#' \
		-e 's#^DHCP_WAIT=0$#DHCP_WAIT=300#' \
		"$@" "$_rw"
}
wifi_real_path() { # FILE
	grep -v '^[[:space:]]*#' "$1" |
		grep -E '(>|>>|mv|cp|rm|mkdir|ln|chmod|tee|sed -i)[^#|]* /(etc|run|opt|var/log|usr/bin|sys|proc)/' >/dev/null
}
rewrite_wifi "$WIFI" > "$T/wifi.start"
rewrite_wifi "$WIFI" full > "$T/wifi-clock.start"
for f in "$T/wifi.start" "$T/wifi-clock.start"; do
	if wifi_real_path "$f"; then
		echo "the rewritten wifi.start still names a real path (${f##*/})" >&2
		exit 2
	fi
	grep -q '^DHCP=${FX}/libexec/biscuit-wlan-dhcp$' "$f" || { echo "helper path rewrite missing (${f##*/})" >&2; exit 2; }
	grep -qxF 'UPTIME=${FX}/proc/uptime' "$f" || { echo "uptime rewrite missing (${f##*/})" >&2; exit 2; }
	grep -qx 'DHCP_WAIT=300' "$f" || { echo "DHCP_WAIT rewrite missing (${f##*/})" >&2; exit 2; }
	grep -qx 'MAX_ATTEMPTS=40' "$f" || { echo "MAX_ATTEMPTS line missing (${f##*/})" >&2; exit 2; }
	grep -qxF 'GIVEUP_MARK=${FX}/run/biscuit-setup.giveup' "$f" || { echo "give-up marker rewrite missing (${f##*/})" >&2; exit 2; }
done
grep -q 'while \[ \$i -lt 2 \]' "$T/wifi.start" || { echo "association wait rewrite missing" >&2; exit 2; }
grep -q 'while \[ \$i -lt 30 \]' "$T/wifi-clock.start" || { echo "association wait missing (wifi-clock.start)" >&2; exit 2; }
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
# The v1.1 candidate's wifi.start and biscuit-setup.sh (e4b2053), for the
# fake clock's "as before" (BASE_V11): files, or taken from git the same way.
# Without both, the cases that need them are not run, and the end of the run
# says so.
mkdir -p "$T/base11"
if [ -z "$BASE_V11_WIFI" ] &&
	git -C "$HERE" show e4b2053:device/testing/device-amazon-biscuit/wifi.start > "$T/base11/v11-wifi.start" 2>/dev/null &&
	[ -s "$T/base11/v11-wifi.start" ]; then
	BASE_V11_WIFI=$T/base11/v11-wifi.start
fi
if [ -z "$BASE_V11_SETUP" ] &&
	git -C "$HERE" show e4b2053:device/testing/device-amazon-biscuit/biscuit-setup.sh > "$T/base11/v11-biscuit-setup.sh" 2>/dev/null &&
	[ -s "$T/base11/v11-biscuit-setup.sh" ]; then
	BASE_V11_SETUP=$T/base11/v11-biscuit-setup.sh
fi
for f in "$BASE_V11_WIFI" "$BASE_V11_SETUP"; do
	[ -z "$f" ] || [ -f "$f" ] || { echo "no $f" >&2; exit 2; }
done
BASE_V11=""
BASE11_NOTE=""
if [ -n "$BASE_V11_WIFI" ] && [ -n "$BASE_V11_SETUP" ]; then
	BASE_V11=$T/base11
	rewrite_wifi "$BASE_V11_WIFI" full > "$T/base11/wifi-clock.start"
	rewrite_setup "$BASE_V11_SETUP" clock > "$T/base11/setup-clock.sh"
	if wifi_real_path "$T/base11/wifi-clock.start" || setup_real_path "$T/base11/setup-clock.sh"; then
		echo "a rewritten v1.1 candidate script still names a real path" >&2
		exit 2
	fi
else
	BASE11_NOTE="the comparison with the v1.1 candidate's scripts was NOT run (git could not read them; pass BASE_V11_WIFI and BASE_V11_SETUP)"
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

# SSCRIPT: another rewritten setup script (as WSCRIPT for run_wifi).
run_session() {
	FX=$FX FAKE=$FAKE FXLOG=$LOGF
	export FX FAKE FXLOG
	runsh "${SSCRIPT:-$T/setup.sh}" run > "$FX/out" 2>&1
	RC=$?
}
# The service's stop, as its restart runs it before a new session.
run_setup_stop() {
	FX=$FX FAKE=$FAKE FXLOG=$LOGF
	export FX FAKE FXLOG
	runsh "${SSCRIPT:-$T/setup.sh}" stop > "$FX/out.stop" 2>&1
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
	command -v timeout >/dev/null 2>&1 && _to="timeout ${RUN_TIMEOUT:-120}"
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
	# A give-up's marker is this start's to write, not an earlier one's.
	rm -f "$FX/run/biscuit-setup.giveup"
	# A comparison base's start (r330's, the candidate's): its log holds
	# what the tree's no longer writes, so 26m leaves this case out.
	case "${WSCRIPT:-}" in
	"$T"/base/*|"$T"/base11/*) : > "$FAKE/base_start" ;;
	esac
	FX=$FX FAKE=$FAKE FXLOG=$WLOG
	export FX FAKE FXLOG
	runsh "${WSCRIPT:-$T/wifi.start}" > "$FX/out" 2>&1
	RC=$?
}
wlog() { grep -qF -- "$1" "$WLOG"; }
nowlog() { ! grep -qF -- "$1" "$WLOG"; }
wlogn() { grep -cF -- "$1" "$WLOG"; }
wfirst() { _n=$(grep -nF -- "$1" "$WLOG" | head -1 | cut -d: -f1); echo "${_n:-999999}"; }
# A line that a call the start detached (setsid ... &) writes can land after
# the start has exited: wait for it, at most about 5 s of real time, before a
# check reads it. The check still decides; this only waits.
wlog_soon() {
	_wl=0
	while ! grep -qF -- "$1" "$WLOG" 2>/dev/null && [ $_wl -lt 50 ]; do
		/bin/sleep 0.1
		_wl=$((_wl + 1))
	done
	return 0
}

# --- the fake clock: case helpers ---------------------------------------------
# clock_on N: this case runs on the fake clock, from uptime N.
clock_on() {
	mkdir -p "$FX/proc"
	echo "$1.00 $1.00" > "$FX/proc/uptime"
}
# Until what a start detached (setsid ... &) has ended, as the fake setsid
# counts it in clock mode. Real time only (the fake clock does not move), at
# most about 10 s; a short wait first, for a call that has not started yet.
wait_detached() {
	/bin/sleep 0.2
	_wd=0
	while [ $_wd -lt 100 ]; do
		_ws=0
		_wn=0
		[ -f "$FAKE/setsid_started" ] && _ws=$(grep -c x "$FAKE/setsid_started")
		[ -f "$FAKE/setsid_done" ] && _wn=$(grep -c x "$FAKE/setsid_done")
		[ "$_ws" -eq "$_wn" ] && return 0
		/bin/sleep 0.1
		_wd=$((_wd + 1))
	done
	echo "note: $CASE: a detached call had not ended after 10 s"
	return 1
}
# ring_tap: the ring's FIFO, read into $FAKE/rings, one line per command
# (ring() writes only to a FIFO). ring_untap ends the reader. The reader
# holds the FIFO open for writing too, so it never sees an end of file.
ring_tap() {
	mkdir -p "$FX/run/biscuit-ring"
	rm -f "$FX/run/biscuit-ring/control"
	mkfifo "$FX/run/biscuit-ring/control" || return 1
	: > "$FAKE/rings"
	sh -c 'exec 3<>"$1"; exec cat <&3 >> "$2"' sh "$FX/run/biscuit-ring/control" "$FAKE/rings" \
		</dev/null >/dev/null 2>&1 &
	RING_PID=$!
}
ring_untap() {
	/bin/sleep 0.2
	rm -f "$FX/run/biscuit-ring/control"
	[ -n "$RING_PID" ] && kill "$RING_PID" 2>/dev/null
	wait "$RING_PID" 2>/dev/null
	RING_PID=""
}
# Time stamps: the first start-log line holding TEXT, as HH:MM:SS (wat) and as
# seconds of the fake clock (wsec; 19:00:00 is 0; no such line: -100000).
wat() { grep -F -- "$1" "$WLOG" | head -n 1 | cut -c1-8; }
hms_s() {
	case "$1" in
	[0-9][0-9]:[0-9][0-9]:[0-9][0-9]) ;;
	*)
		echo -100000
		return 0 ;;
	esac
	_hh=${1%%:*}
	_hr=${1#*:}
	_hm=${_hr%%:*}
	_hs=${_hr#*:}
	echo $(( ${_hh#0} * 3600 + ${_hm#0} * 60 + ${_hs#0} - 19 * 3600 ))
}
wsec() { hms_s "$(wat "$1")"; }
# (Not _d: check holds its description there.)
near() { # A B TOLERANCE (seconds)
	_nd=$(($1 - $2))
	[ $_nd -lt 0 ] && _nd=$((0 - _nd))
	[ $_nd -le "$3" ]
}
at_near() { near "$(wsec "$1")" "$(hms_s "$2")" "$3"; } # TEXT HH:MM:SS TOLERANCE
between() { [ "$1" -ge "$2" ] && [ "$1" -le "$3" ]; } # N LOW HIGH
fake_n() { _v=$(cat "$FAKE/$1" 2>/dev/null); echo "${_v:--100000}"; } # FILE: its number
# The start's log with its time stamps, for "the same to the second": what the
# start and its foreground calls wrote in order, then what detached calls
# wrote (setsid, the listener, a client asking in the background) as a set.
# The up and no-address lines without what the candidate's held and the
# tree's no longer logs, as in norm (section 21).
# The radio's settings lines are left out of both sides, as there.
DETACHED='^FAKE setsid |^FAKE wpa_cli listener |^FAKE udhcpc .* -b '
cnorm() {
	sed -e "s#$FX#FX#g" \
		-e 's/^\([0-9][0-9]:[0-9][0-9]:[0-9][0-9] \)up: .*attempt=\([0-9]*\)$/\1up: attempt=\2/' \
		-e 's/^\([0-9][0-9]:[0-9][0-9]:[0-9][0-9] attempt [0-9]*\): associated .*but no DHCP - blacklisting$/\1: associated but no DHCP - blacklisting/' \
		-e '/^[0-9:]* antenna: /d' -e '/^[0-9:]* roam 5g bias: /d' \
		-e '/^[0-9:]* power save disabled$/d' -e '/^[0-9:]* regulatory domain set to US$/d' \
		"$WLOG" | grep -vE "$DETACHED"
	echo "-- detached:"
	sed -e "s#$FX#FX#g" "$WLOG" | grep -E "$DETACHED" | sort
	ls "$FX/persist"
	cat "$CONF" 2>/dev/null
}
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
wlog_soon "FAKE setsid wpa_cli -i wlan0 -a $FX/libexec/biscuit-wlan-dhcp"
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
wlog_soon "FAKE setsid $FX/libexec/biscuit-wlan-dhcp start-bg"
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
# 26f. The same case has no clock: the start cannot time a wait for an
# address, so it makes none, and writes no give-up marker.
check "26f: no clock: no wait for an address" nowlog "asking for one until"
check "26f: no clock: no give-up marker" absent "$FX/run/biscuit-setup.giveup"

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
wlog_soon "reboot-checked"
check "21: trial, status 3: one restart asked for" count_is "$(wlogn 'reboot-checked')" 1

# With no helper, the start does what r330's did: the same commands in the
# same order and the same log, case by case (BASE_WIFI: r330's wifi.start).
# The lines of what the start detaches (setsid ... &) land when they land: they
# are compared as a set, after the rest in order, once they have had time.
# The start's up line and its no-address line are compared without what
# r330's held and the tree's no longer logs (the address, the access point's
# hardware address and the frequency), and without the lines of the radio's
# settings after each driver load (the antenna, the 5 GHz preference, the
# regulatory domain, power save): v1.1's start logs them, r330's did not, and
# test-wifi-antenna.sh checks them.
norm() {
	/bin/sleep 1
	sed -e 's/^[0-9][0-9]:[0-9][0-9]:[0-9][0-9] //' \
		-e 's/^up: .*attempt=\([0-9]*\)$/up: attempt=\1/' \
		-e 's/^\(attempt [0-9]*\): associated .*but no DHCP - blacklisting$/\1: associated but no DHCP - blacklisting/' \
		-e "s#$FX#FX#g" \
		-e '/^antenna: /d' -e '/^roam 5g bias: /d' \
		-e '/^power save disabled$/d' -e '/^regulatory domain set to US$/d' \
		"$WLOG" | grep -v '^FAKE setsid '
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

# --- 25. a session the Wi-Fi start's give-up asked for --------------------------
# wifi.start's give-up writes its uptime to the marker (GIVEUP_MARK). The
# session that takes it closes its setup network early once the Echo is back
# on its saved network (associated, with an address, on BACK_POLLS looks in a
# row) while no phone uses the setup network, and does not raise it when the
# Echo is back before. Here on the host's clock, as setup.sh reads it, with
# its 4-s window. The fakes' opt-ins: back_after_ap (the station is back as
# soon as hostapd starts); ap_stations and list_sta_rc (what hostapd_cli
# list_sta prints, and its status); no_hostapd_cli; dnsmasq_logs, dhcp_client
# and dnsmasq_log_mode (dnsmasq's log); portal_extends (the page moves the
# deadline on); submit_on_status N (the submission comes with the Nth look at
# the station); drop_on_ap_down (the station loses its network as the setup
# network goes down).
giveup_mark() { # [AGE]: the marker, AGE seconds old on the host's uptime
	echo $(($(cut -d. -f1 /proc/uptime) - ${1:-0})) > "$FX/run/biscuit-setup.giveup"
}
# NAME: the saved network (also in $FX/S), the owner account, a fresh marker,
# a supplicant running on the saved file and not associated, a router that
# answers, dnsmasq writing its log, and no station on the setup network.
giveup_case() {
	newcase "$1"
	mkconf "$CONF" HomeNet
	cp "$CONF" "$FX/S"
	owner
	giveup_mark
	cp "$CONF" "$FAKE/sup_conf"
	: > "$FAKE/sup_running"
	echo DISCONNECTED > "$FAKE/state"
	: > "$FAKE/router_up"
	: > "$FAKE/dnsmasq_logs"
	: > "$FAKE/ap_stations"
}
# The sound fake, so a case can see which sounds were asked for.
earcon_fake() {
	printf '#!/bin/sh\necho "FAKE earcon $*" >> "$FXLOG"\n' > "$FX/bin/biscuit-earcon"
	chmod +x "$FX/bin/biscuit-earcon"
}
# In the ring's commands: the first FIRST comes before the last LAST.
ring_order() { # FIRST LAST
	_r1=$(grep -nxF -- "$1" "$FAKE/rings" | head -n 1 | cut -d: -f1)
	_r2=$(grep -nxF -- "$2" "$FAKE/rings" | tail -n 1 | cut -d: -f1)
	[ -n "$_r1" ] && [ -n "$_r2" ] && [ "$_r2" -gt "$_r1" ]
}
OPENED="opened by the Wi-Fi start's give-up: the setup network closes early if the Echo gets back on its saved network while no phone uses it"
NOTRAISED="the Echo is back on its saved network; the setup network is not raised"
CLOSED="the Echo is back on its saved network and no phone has used the setup network; closing it early"
BACKLINE="no submission needed: the Echo is back on its saved network. The button set to Enter setup mode reopens setup"
RESYNC="back on the saved network; it is joined as soon as it is on the air"

# 25a. Back during the window, nobody on the setup network: closed early.
giveup_case "25a back during the window, nobody on it"
: > "$FAKE/back_after_ap"
earcon_fake
ring_tap
run_session
ring_untap
check "25a: exit 0" count_is "$RC" 0
check "25a: the session takes the give-up's marker" haslog "$OPENED"
check "25a: closed early" haslog "$CLOSED"
check "25a: not by the window" nolog "setup window expired"
check "25a: the setup network is down" haslog "setup AP down"
check "25a: its own line for the end" haslog "$BACKLINE"
check "25a: rejoin_saved left the working station alone" nolog "FAKE pkill wpa_supplicant"
check "25a: the marker is used up" absent "$FX/run/biscuit-setup.giveup"
check "25a: no restart" nolog "FAKE reboot"
check "25a: the success light after the setup light stops" ring_order "stop act_setup_mode" "play act_setup_success 4"
check "25a: no success sound (the setup chime only)" \
	sh -c "grep -qF 'FAKE earcon setup_mode' '$LOGF' && ! grep -qF 'FAKE earcon setup_success' '$LOGF'"

# 25b. Back before the setup network is raised: it is not raised.
giveup_case "25b back before the setup network"
echo COMPLETED > "$FAKE/state"
: > "$FAKE/sta_ip"
earcon_fake
ring_tap
run_session
ring_untap
check "25b: exit 0" count_is "$RC" 0
check "25b: the setup network is not raised" haslog "$NOTRAISED"
check "25b: no hostapd" nolog "FAKE hostapd"
check "25b: its own line for the end" haslog "$BACKLINE"
check "25b: the working station left alone" nolog "FAKE pkill wpa_supplicant"
check "25b: the marker is used up" absent "$FX/run/biscuit-setup.giveup"
check "25b: the success light" grep -qxF 'play act_setup_success 4' "$FAKE/rings"
check "25b: no sound" nolog "FAKE earcon"

# 25c. A phone is or was there, or a check cannot say: the window as before.
for how in station list_sta_fails list_sta_text no_hostapd_cli dhcp_client no_dnsmasq_log log_unreadable page_used; do
	giveup_case "25c back during the window, $how"
	: > "$FAKE/back_after_ap"
	case $how in
	station) echo 02:00:00:00:00:09 > "$FAKE/ap_stations" ;;
	list_sta_fails) echo 1 > "$FAKE/list_sta_rc" ;;
	list_sta_text) echo "Failed to connect to hostapd - wpa_ctrl_open: No such file or directory" > "$FAKE/ap_stations" ;;
	no_hostapd_cli) : > "$FAKE/no_hostapd_cli" ;;
	dhcp_client) : > "$FAKE/dhcp_client" ;;
	no_dnsmasq_log) rm -f "$FAKE/dnsmasq_logs" ;;
	log_unreadable) echo 000 > "$FAKE/dnsmasq_log_mode" ;;
	page_used) : > "$FAKE/portal_extends" ;;
	esac
	run_session
	check "25c $how: the session takes the give-up's marker" haslog "$OPENED"
	check "25c $how: not closed early" nolog "closing it early"
	check "25c $how: the window ran out as before" haslog "setup window expired with no submission"
	check "25c $how: the working station was left alone" nolog "FAKE pkill wpa_supplicant"
done

# 25d. Not a give-up's session: the window as before, and the marker is gone.
sed -e 's#^EARLY_CLOSE=yes$#EARLY_CLOSE=no#' "$T/setup.sh" > "$T/setup-early-no.sh"
check "25d: the copy has the early close off" grep -qx 'EARLY_CLOSE=no' "$T/setup-early-no.sh"
for how in no_marker stale not_a_number no_owner default_account no_network switch_off; do
	giveup_case "25d back during the window, $how"
	: > "$FAKE/back_after_ap"
	_ss=$T/setup.sh
	case $how in
	no_marker) rm -f "$FX/run/biscuit-setup.giveup" ;;
	stale) giveup_mark 100 ;;
	not_a_number) echo x1 > "$FX/run/biscuit-setup.giveup" ;;
	no_owner) rm -f "$FX/persist/provisioned" ;;
	default_account)
		mkdir -p "$FX/run/biscuit-sshd"
		: > "$FX/run/biscuit-sshd/default-account.conf" ;;
	no_network)
		( umask 077; printf 'ctrl_interface=/var/run/wpa_supplicant\nupdate_config=1\n' > "$CONF" ) ;;
	switch_off) _ss=$T/setup-early-no.sh ;;
	esac
	SSCRIPT=$_ss run_session
	check "25d $how: not taken as a give-up's session" nolog "$OPENED"
	check "25d $how: not closed early" nolog "closing it early"
	check "25d $how: the window ran out as before" haslog "setup window expired with no submission"
	check "25d $how: the marker is gone" absent "$FX/run/biscuit-setup.giveup"
done

# 25e. A submission in a give-up's session: joined as before.
giveup_case "25e a submission in a give-up's session"
echo OtherNet > "$FAKE/good_ssid"
submit OtherNet "a passphrase"
run_session
check "25e: the session takes the give-up's marker" haslog "$OPENED"
check "25e: joined as before" haslog "setup complete"
check "25e: not closed early" nolog "closing it early"

# 25f. A submission that comes with the fifth look: the submission wins.
giveup_case "25f a submission with the fifth look"
: > "$FAKE/back_after_ap"
submit HomeNet "a passphrase"
echo 5 > "$FAKE/submit_on_status"
run_session
check "25f: it came with the fifth look" count_is "$(cat "$FAKE/status_n" 2>/dev/null)" 5
check "25f: the submission is taken" haslog "submission received"
check "25f: not closed early" nolog "closing it early"

# 25g. A join that failed (JOIN_TRIED): the next pass's window as before.
# (The submission comes with the first look of pass 1, so that it lands
# before five looks could close the window.)
giveup_case "25g a failed join, then the next pass"
: > "$FAKE/back_after_ap"
: > "$FAKE/submit_once"
submit OtherNet "a passphrase"
echo 1 > "$FAKE/submit_on_status"
run_session
check "25g: pass 1's join failed" haslog "kept the saved network: the new one did not connect"
check "25g: a second pass" haslog "restarting setup (attempt 2 of 3)"
check "25g: not closed early (a join was tried)" nolog "closing it early"
check "25g: the second pass's window ran out" haslog "setup window expired with no submission"
check "25g: back on the saved network" haslog "$RESYNC"
check "25g: the supplicant runs on the saved file" same "$FAKE/sup_conf" "$FX/S"

# 25h. The station drops as the setup network closes: rejoin_saved
# resynchronises it.
giveup_case "25h the station drops at the close"
: > "$FAKE/back_after_ap"
: > "$FAKE/drop_on_ap_down"
run_session
check "25h: closed early" haslog "$CLOSED"
check "25h: then back on the saved network" [ "$(lastline "$RESYNC")" -gt "$(firstline 'closing it early')" ]
check "25h: a supplicant started after the close" [ "$(lastline 'FAKE wpa_supplicant')" -gt "$(firstline 'closing it early')" ]
check "25h: on the saved file" same "$FAKE/sup_conf" "$FX/S"
check "25h: no restart" nolog "FAKE reboot"

# 25i. A second session in the same boot (the button): the marker was taken.
giveup_case "25i a second session"
: > "$FAKE/back_after_ap"
run_session
check "25i: the first session closed early" haslog "$CLOSED"
run_session
check "25i: the second is not taken as a give-up's session" count_is "$(logn "$OPENED")" 1
check "25i: and closes nothing early" count_is "$(logn 'closing it early')" 1
check "25i: its window ran out as before" count_is "$(logn 'setup window expired with no submission')" 1

# 25j. The lines it adds hold no network name, address or hardware address.
NEWSETUP="opened by the Wi-Fi start's give-up|the setup network is not raised|closing it early|no submission needed: the Echo is back"
new_setup_lines_clean() {
	cat "$T"/case*/var/log/biscuit-setup.log > "$T/all-setup.log" 2>/dev/null
	grep -E "$NEWSETUP" "$T/all-setup.log" > "$T/new-setup.log"
	[ -s "$T/new-setup.log" ] &&
		! grep -qE 'HomeNet|OtherNet|192\.0\.2\.|192\.168\.4\.1[0-9]|02:00:00:' "$T/new-setup.log"
}
check "25j: the lines it adds hold no network name, address or hardware address" new_setup_lines_clean

# 25k. In the script: the marker is written in one place, after the give-up's
# client is started and before setup is asked for.
_gm_mv=$(grep -n 'mv -f "$GIVEUP_MARK.tmp" "$GIVEUP_MARK"' "$WIFI" | cut -d: -f1)
_gm_bg=$(grep -n 'setsid "$DHCP" start-bg' "$WIFI" | cut -d: -f1)
_gm_es=$(grep -n '^enter_setup "saved credentials failed' "$WIFI" | cut -d: -f1)
check "25k: the marker is named in three lines only (its path, its write, its rename)" \
	count_is "$(grep -v '^[[:space:]]*#' "$WIFI" | grep -c 'GIVEUP_MARK')" 3
check "25k: after the give-up's client, before setup is asked for (lines ${_gm_bg:-?}, ${_gm_mv:-?}, ${_gm_es:-?})" \
	sh -c "[ '${_gm_mv:-0}' -gt '${_gm_bg:-999999}' ] && [ '${_gm_mv:-0}' -lt '${_gm_es:-0}' ]"

# 25l. A link that comes and goes (flap: associated two seconds in three),
# with an address: never BACK_POLLS good looks in a row, 2 s apart, so the
# setup network is raised and the window runs out, as before. On the fake
# clock (setup-clock.sh: its 600 s window, which the 4 s one here would cut
# short of the count), from three start seconds, so that the first look
# falls on each second of the three.
for _st in 500 501 502; do
	newcase "25l a give-up's session, the link coming and going (clock $_st)"
	mkconf "$CONF" HomeNet
	owner
	clock_on $_st
	echo $_st > "$FX/run/biscuit-setup.giveup"
	cp "$CONF" "$FAKE/sup_conf"
	: > "$FAKE/sup_running"
	echo 0 > "$FAKE/ap_at"
	echo 0 > "$FAKE/dhcp_at"
	: > "$FAKE/sta_ip"
	: > "$FAKE/dnsmasq_logs"
	: > "$FAKE/flap"
	RUN_TIMEOUT=600 SSCRIPT=$T/setup-clock.sh run_session
	check "25l $_st: the session takes the give-up's marker" haslog "$OPENED"
	check "25l $_st: the setup network is raised" sh -c "grep -qF 'FAKE hostapd' '$LOGF' && ! grep -qF '$NOTRAISED' '$LOGF'"
	check "25l $_st: not closed early" nolog "closing it early"
	check "25l $_st: the window ran out" haslog "setup window expired with no submission"
done

# --- 26. wifi.start on the fake clock ------------------------------------------
# The whole start, its wait for association as it is, against an air that
# changes (see $T/lib/clock.sh): wlan0 comes up at uptime 36, as on
# 2026-11-23, when the unit's clock read 19:00:36. The setup it asks for is
# the logging fake; what it detaches is waited for (wait_detached).
clock_case() { # NAME: a saved network, the owner account, the clock at 36
	newcase "$1"
	mkconf "$CONF" HomeNet
	owner
	clock_on 36
}
run_clock() { # [SCRIPT]: the start on the fake clock (the tree's by default)
	RUN_TIMEOUT=600 WSCRIPT=${1:-$T/wifi-clock.start} run_wifi
	wait_detached
}

# 26a. 23 November, on the candidate: the hotspot on the air at 19:02:38 (158),
# its DHCP server not yet answering. The field's log: attempts 1 and 2 failed
# to associate at 19:01:39 and 19:02:41, attempts 3 and 4 associated without
# an address, and the start gave up at 19:03:10. Its times are kept for the
# cases below that must match the candidate (T26A1, T26A2, T26AG).
T26A1=""
T26A2=""
T26AG=""
if [ -n "$BASE_V11" ]; then
	clock_case "26a S2 on the candidate"
	echo 158 > "$FAKE/ap_at"
	echo 5745 > "$FAKE/freq"
	run_clock "$T/base11/wifi-clock.start"
	cnorm > "$T/cmp.26a"
	T26A1=$(wat 'attempt 1: association failed (state=SCANNING)')
	T26A2=$(wat 'attempt 2: association failed (state=SCANNING)')
	T26AG=$(wat 'giving up after 4 attempts')
	check "26a: attempt 1 failed to associate at 19:01:39 +-3 (here $(wat 'attempt 1: association failed'))" \
		at_near 'attempt 1: association failed (state=SCANNING)' 19:01:39 3
	check "26a: attempt 2 at 19:02:41 +-3 (here $(wat 'attempt 2: association failed'))" \
		at_near 'attempt 2: association failed (state=SCANNING)' 19:02:41 3
	check "26a: attempts 3 and 4 associated without an address" count_is "$(wlogn 'but no DHCP - blacklisting')" 2
	check "26a: the give-up at 19:03:10 +-5 (here $(wat 'giving up after 4 attempts'))" \
		at_near 'giving up after 4 attempts' 19:03:10 5
	check "26a: setup is asked for" wlog "entering setup mode: saved credentials failed after 4 attempts"
else
	echo "note: BASE_V11 not given; case 26a was not run"
fi

# The number in the start's "giving up after N attempts" and "up: ...
# attempt=N" lines (none: 0).
gave_up_n() { _g=$(sed -n 's/^.* giving up after \([0-9]*\) attempts.*$/\1/p' "$WLOG" | head -n 1); echo "${_g:-0}"; }
up_n() { _g=$(sed -n 's/^.* up: .* attempt=\([0-9]*\)$/\1/p' "$WLOG" | head -n 1); echo "${_g:-0}"; }
# The lines the wait for an address adds.
ASKING="attempt 4: the network accepted the key but gave no address; asking for one until 300s after the first association"
# The same line at any attempt.
ASKS="the network accepted the key but gave no address"
STILL="associated, still no address"
# The give-up between the first association + DHCP_WAIT and + DHCP_WAIT and
# the longest attempt (75 s).
gave_up_in_window() {
	_fc=$(fake_n first_completed)
	_gu=$(wsec 'giving up after')
	between "$_gu" $((_fc + 300)) $((_fc + 375))
}

# 26b. The same air with the wait for an address: attempts 1 and 2 as before,
# then the start asks again until 300 s after the first association (attempt
# 3), and gives up.
clock_case "26b S2, DHCP never"
echo 158 > "$FAKE/ap_at"
ring_tap
run_clock
ring_untap
N26B=$(gave_up_n)
if [ -n "$T26A1" ]; then
	check "26b: attempts 1 and 2 at the candidate's seconds ($T26A1, $T26A2)" \
		sh -c "[ '$(wat 'attempt 1: association failed (state=SCANNING)')' = '$T26A1' ] && [ '$(wat 'attempt 2: association failed (state=SCANNING)')' = '$T26A2' ]"
fi
check "26b: says once that it asks again" count_is "$(wlogn "$ASKING")" 1
check "26b: and at no other attempt" count_is "$(wlogn "$ASKS")" 1
check "26b: gave up after 5 to 40 attempts ($N26B)" between "$N26B" 5 40
check "26b: 300 to 375 s after the first association (at $(fake_n first_completed), gave up at $(wsec 'giving up after'))" gave_up_in_window
check "26b: each later attempt associated without an address" count_is "$(wlogn "$STILL")" $((N26B - 4))
check "26b: no driver reload (every attempt from 3 associated)" nowlog "reloading driver"
check "26b: setup is asked for with the same count" wlog "entering setup mode: saved credentials failed after $N26B attempts"
check "26b: the error light once, as before (later)" count_is "$(grep -cx "play act_wifi_error 4" "$FAKE/rings")" 1
# The give-up's marker for the setup session: one line, the uptime of the
# give-up, root only.
marker_at_giveup() {
	_mk=$(cat "$FX/run/biscuit-setup.giveup" 2>/dev/null)
	case "$_mk" in ""|*[!0-9]*) return 1 ;; esac
	[ "$(wc -l < "$FX/run/biscuit-setup.giveup")" -eq 1 ] && near "$_mk" "$(wsec 'giving up after')" 1
}
check "26b: the give-up's marker holds its uptime, within 1 s of the give-up line ($(cat "$FX/run/biscuit-setup.giveup" 2>/dev/null))" marker_at_giveup
check "26b: the marker is mode 0600" is_mode600 "$FX/run/biscuit-setup.giveup"
check "26b: no marker left half-written" absent "$FX/run/biscuit-setup.giveup.tmp"

# 26c. 23 November with the hotspot's DHCP server answering 120 s after its
# radio (19:04:38): joined, no setup.
clock_case "26c S2, DHCP 120 s after the radio"
echo 158 > "$FAKE/ap_at"
echo 278 > "$FAKE/dhcp_at"
ring_tap
run_clock
ring_untap
check "26c: up after attempt 4 (attempt=$(up_n))" [ "$(up_n)" -ge 5 ]
check "26c: up at 19:04:38 +-15 (here $(wat ' up: '))" at_near ' up: ' 19:04:38 15
check "26c: exit 0" count_is "$RC" 0
check "26c: setup was not asked for" nowlog "entering setup mode"
check "26c: no give-up marker" absent "$FX/run/biscuit-setup.giveup"
check "26c: the connecting light stopped, and no error light" \
	sh -c "grep -qx 'stop act_wifi_connecting' '$FAKE/rings' && ! grep -q act_wifi_error '$FAKE/rings'"

# 26d. No access point on the air: the give-up as before, to the second and
# to the line.
clock_case "26d absent"
run_clock
cnorm > "$T/cmp.26d"
T26D=$(wat 'giving up after 4 attempts')
check "26d: 4 attempts" wlog "giving up after 4 attempts"
check "26d: about 254 s after wlan0, 19:04:50 +-6 (here $T26D)" at_near 'giving up after 4 attempts' 19:04:50 6
check "26d: one driver reload (attempt 4)" count_is "$(wlogn 'reloading driver')" 1
check "26d: no wait for an address" nowlog "asking for one until"
if [ -n "$BASE_V11" ]; then
	clock_case "26d absent, on the candidate"
	run_clock "$T/base11/wifi-clock.start"
	cnorm > "$T/cmp.26d.base"
	check "26d: the candidate gave up at the same second ($(wat 'giving up after 4 attempts'))" \
		[ "$(wat 'giving up after 4 attempts')" = "$T26D" ]
	check "26d: the same log as the candidate's, line for line, to the second" cmp -s "$T/cmp.26d.base" "$T/cmp.26d"
	cmp -s "$T/cmp.26d.base" "$T/cmp.26d" || diff "$T/cmp.26d.base" "$T/cmp.26d" | head -20
fi

# 26e. A saved password the access point refuses: never COMPLETED, so as 26d.
clock_case "26e wrong key"
echo 40 > "$FAKE/ap_at"
echo wrong > "$FAKE/key"
run_clock
check "26e: 4 attempts, at 26d's second ($(wat 'giving up after 4 attempts'))" \
	[ "$(wat 'giving up after 4 attempts')" = "$T26D" ]
check "26e: no wait for an address" nowlog "accepted the key"

# 26g. The helper missing: no wait (its old udhcpc call leaves a client in the
# background at every attempt).
clock_case "26g helper missing"
echo 158 > "$FAKE/ap_at"
rm -f "$FX/libexec/biscuit-wlan-dhcp"
run_clock
check "26g: 4 attempts" wlog "giving up after 4 attempts"
check "26g: the old call in attempts 3 and 4 only" count_is "$(wlogn "$OLDCALL")" 2
check "26g: no wait for an address" nowlog "asking for one until"

# 26h. A setup trial ends at attempt 1, kept or failed, as before: (i) it
# associates and gets no address; (ii) it is not on the air.
for how in nodhcp absent; do
	newcase "26h a setup trial, $how"
	mkconf "$CONF" OtherNet
	mkconf "$PREV" HomeNet
	cp "$PREV" "$FX/S"
	marker
	owner
	clock_on 36
	echo OtherNet > "$FAKE/good_ssid"
	[ $how = nodhcp ] && echo 40 > "$FAKE/ap_at"
	run_clock
	if [ $how = nodhcp ]; then
		check "26h (i): the trial failed for want of an address" wlog "did not connect (associated, but no address)"
	else
		check "26h (ii): the trial failed to associate" wlog "did not connect (not connected (state=SCANNING))"
	fi
	check "26h $how: no attempt 2" nowlog "attempt 2:"
	check "26h $how: no wait for an address" nowlog "asking for one until"
	check "26h $how: one restart asked for" count_is "$(wlogn "FAKE setsid $FX/bin/biscuit-setup.sh reboot-checked")" 1
	check "26h $how: the network that worked is back" same "$CONF" "$FX/S"
done

# 26i. Associated in attempt 3, the access point gone before attempt 4: attempt
# 4 reloads the driver as before, later attempts restart the supplicant only.
clock_case "26i associated in 3, gone in 4"
echo 158 > "$FAKE/ap_at"
echo 176 > "$FAKE/ap_off"
run_clock
check "26i: one driver reload (attempt 4)" count_is "$(wlogn 'reloading driver')" 1
check "26i: attempt 4 reloaded it" wlog "attempt 4: association failed (state=SCANNING) - reloading driver"
check "26i: later attempts restart the supplicant" \
	grep -qE '^[0-9:]{8} attempt ([5-9]|[1-3][0-9]|40): association failed \(state=SCANNING\) - restarting supplicant$' "$WLOG"
check "26i: the give-up no later than the first association + 375 s" \
	[ "$(wsec 'giving up after')" -le $(($(fake_n first_completed) + 375)) ]
check "26i: and after it" [ "$(wsec 'giving up after')" -gt "$(fake_n first_completed)" ]

# 26j. Attempt 4's reload leaves no wlan0: the give-up at once, which reloads.
# (The module is not loaded when the start begins, as at boot; its first
# load works, the reload does not.)
clock_case "26j wlan0 gone"
echo 158 > "$FAKE/ap_at"
echo 176 > "$FAKE/ap_off"
echo unloaded > "$FAKE/mod"
rm -rf "$FX/sys/class/net/wlan0"
: > "$FAKE/reload_fails"
run_clock
check "26j: the start's own load worked" wlog "wlan0 up after load attempt 1"
check "26j: the reload failed" wlog "driver reload failed; wlan0 is gone"
check "26j: 4 attempts" wlog "giving up after 4 attempts"
check "26j: the give-up reloads" wlog "wlan0 missing at give-up; reloading so it can still be configured"
check "26j: no attempt 5" nowlog "attempt 5:"

# 26k. A setup session holds its lock (no owner account: it runs beside the
# attempts): the give-up at attempt 4, and the session is restarted as before
# (which raises its network again). (i) DHCP never; (ii) no access point, the
# module reloaded by attempt 4 (the fake rmmod takes p2p0 too).
clock_case "26k a setup session's lock, DHCP never"
echo 158 > "$FAKE/ap_at"
mkdir -p "$FX/run/biscuit-setup.lock"
run_clock
if [ -n "$T26AG" ]; then
	check "26k (i): 4 attempts, at 26a's second ($T26AG)" [ "$(wat 'giving up after 4 attempts')" = "$T26AG" ]
else
	check "26k (i): 4 attempts" wlog "giving up after 4 attempts"
fi
check "26k (i): no wait for an address" nowlog "asking for one until"
wlog_soon "FAKE setsid $FX/libexec/biscuit-wlan-dhcp start-bg"
wlog_soon "FAKE setsid rc-service biscuit-setup restart"
check "26k (i): the give-up's client" wlog "FAKE setsid $FX/libexec/biscuit-wlan-dhcp start-bg"
check "26k (i): the running session is restarted, as before" wlog "FAKE setsid rc-service biscuit-setup restart"
check "26k (i): no give-up marker (a session holds its lock)" absent "$FX/run/biscuit-setup.giveup"
clock_case "26k a setup session's lock, no access point, the module reloaded"
mkdir -p "$FX/run/biscuit-setup.lock"
# Not loaded when the start begins; p2p0 is the session's network.
echo unloaded > "$FAKE/mod"
rm -rf "$FX/sys/class/net/wlan0"
run_clock
check "26k (ii): one driver reload" count_is "$(wlogn 'reloading driver')" 1
check "26k (ii): the module was removed once, by attempt 4's reload" count_is "$(wlogn 'FAKE rmmod')" 1
check "26k (ii): 4 attempts" wlog "giving up after 4 attempts"
check "26k (ii): p2p0 is gone at the give-up" absent "$FX/sys/class/net/p2p0"
wlog_soon "FAKE setsid $FX/libexec/biscuit-wlan-dhcp start-bg"
wlog_soon "FAKE setsid rc-service biscuit-setup restart"
check "26k (ii): the give-up's client" wlog "FAKE setsid $FX/libexec/biscuit-wlan-dhcp start-bg"
check "26k (ii): the running session is restarted, which raises its network again" \
	wlog "FAKE setsid rc-service biscuit-setup restart"
check "26k (ii): no give-up marker (a session holds its lock)" absent "$FX/run/biscuit-setup.giveup"

# 26t. A setup session takes its lock during the wait (a person asked for
# setup): the start gives up at the end of that attempt and restarts the
# session, as 26k, and writes no give-up marker, so the session that takes
# its place keeps its whole window.
clock_case "26t a setup session's lock during the wait"
echo 158 > "$FAKE/ap_at"
echo 4 > "$FAKE/lock_after"
run_clock
check "26t: the lock came in the wait" wlog "FAKE a setup session takes its lock"
check "26t: the give-up at the end of that attempt (attempt 6; here $(gave_up_n))" count_is "$(gave_up_n)" 6
check "26t: no give-up marker" absent "$FX/run/biscuit-setup.giveup"
wlog_soon "FAKE setsid rc-service biscuit-setup restart"
check "26t: the running session is restarted, as before" wlog "FAKE setsid rc-service biscuit-setup restart"

# 26l. However fast the attempts go, no more than MAX_ATTEMPTS.
clock_case "26l MAX_ATTEMPTS"
echo 40 > "$FAKE/ap_at"
: > "$FAKE/dhcp_instant"
run_clock
check "26l: giving up after 40 attempts" wlog "giving up after 40 attempts"
check "26l: setup is asked for" wlog "entering setup mode: saved credentials failed after 40 attempts"
check "26l: no attempt 41" nowlog "attempt 41:"

# 26n. Two saved networks: one present without DHCP, one not on the air.
clock_case "26n two saved networks"
( umask 077
  printf 'ctrl_interface=/var/run/wpa_supplicant\nupdate_config=1\nnetwork={\n\tssid="HomeNet"\n\tpsk=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\n}\nnetwork={\n\tssid="OtherNet"\n\tpsk=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\n}\n' > "$CONF" )
echo 158 > "$FAKE/ap_at"
run_clock
check "26n: says once that it asks again" count_is "$(wlogn "$ASKING")" 1
check "26n: and at no other attempt" count_is "$(wlogn "$ASKS")" 1
check "26n: gives up 300 to 375 s after the first association" gave_up_in_window
check "26n: no driver reload" nowlog "reloading driver"

# 26o. Two BSSes of the one network: the blacklist still moves the station
# between them in the wait. (i) BSS 1 carries no data, DHCP from 278: up on
# BSS 2; (ii) DHCP never.
clock_case "26o two BSSes, one dead"
: > "$FAKE/two_bss"
echo 1 > "$FAKE/dead_bss"
echo 158 > "$FAKE/ap_at"
echo 278 > "$FAKE/dhcp_at"
run_clock
check "26o (i): up on BSS 2 after attempt 4 (attempt=$(up_n))" \
	sh -c "grep -qE ' up: (.* )?freq=2437 attempt=[0-9]+\$' '$WLOG' && [ $(up_n) -ge 5 ]"
check "26o (i): within 30 s of 19:04:38 (here $(wat ' up: '))" at_near ' up: ' 19:04:38 30
check "26o (i): setup was not asked for" nowlog "entering setup mode"
clock_case "26o two BSSes, DHCP never"
: > "$FAKE/two_bss"
echo 158 > "$FAKE/ap_at"
run_clock
check "26o (ii): gives up 300 to 375 s after the first association" gave_up_in_window
check "26o (ii): no driver reload" nowlog "reloading driver"
check "26o (ii): one blacklist per attempt without an address" \
	count_is "$(wlogn 'FAKE wpa_cli blacklist')" $(($(wlogn 'but no DHCP - blacklisting') + $(wlogn "$STILL")))
check "26o (ii): both BSSes were tried" sh -c "grep -qF '(5745 MHz) but no DHCP' '$WLOG' && grep -qF '(2437 MHz) but no DHCP' '$WLOG'"

# 26p. A hidden network: (i) saved as setup writes it (no scan_ssid), so never
# found: as 26d; (ii) saved with scan_ssid=1: as 26c.
clock_case "26p hidden, no scan_ssid"
: > "$FAKE/hidden"
echo 40 > "$FAKE/ap_at"
run_clock
check "26p (i): 4 attempts, at 26d's second ($(wat 'giving up after 4 attempts'))" \
	[ "$(wat 'giving up after 4 attempts')" = "$T26D" ]
check "26p (i): one driver reload" count_is "$(wlogn 'reloading driver')" 1
check "26p (i): no wait for an address" nowlog "asking for one until"
clock_case "26p hidden, scan_ssid=1"
( umask 077
  printf 'ctrl_interface=/var/run/wpa_supplicant\nupdate_config=1\nnetwork={\n\tssid="HomeNet"\n\tscan_ssid=1\n\tpsk=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\n}\n' > "$CONF" )
: > "$FAKE/hidden"
echo 158 > "$FAKE/ap_at"
echo 278 > "$FAKE/dhcp_at"
run_clock
check "26p (ii): up after attempt 4 (attempt=$(up_n))" [ "$(up_n)" -ge 5 ]
check "26p (ii): up at 19:04:38 +-15 (here $(wat ' up: '))" at_near ' up: ' 19:04:38 15
check "26p (ii): setup was not asked for" nowlog "entering setup mode"

# 26q. The switch off (DHCP_WAIT=0): the candidate's start, to the second and
# to the line (26a).
sed -e 's#^DHCP_WAIT=300$#DHCP_WAIT=0#' "$T/wifi-clock.start" > "$T/wifi-clock-wait0.start"
check "26q: the copy has the wait off" grep -qx 'DHCP_WAIT=0' "$T/wifi-clock-wait0.start"
clock_case "26q the wait off"
echo 158 > "$FAKE/ap_at"
echo 5745 > "$FAKE/freq"
run_clock "$T/wifi-clock-wait0.start"
cnorm > "$T/cmp.26q"
check "26q: no wait for an address" nowlog "asking for one until"
if [ -n "$T26AG" ]; then
	check "26q: 4 attempts, at 26a's second ($T26AG)" [ "$(wat 'giving up after 4 attempts')" = "$T26AG" ]
	check "26q: the candidate's log (26a), line for line, to the second" cmp -s "$T/cmp.26a" "$T/cmp.26q"
	cmp -s "$T/cmp.26a" "$T/cmp.26q" || diff "$T/cmp.26a" "$T/cmp.26q" | head -20
else
	check "26q: 4 attempts" wlog "giving up after 4 attempts"
fi

# 26r. A supplicant that takes 5 s to exit (slow_exit), 26i's air: after
# attempt 4 an attempt that stops the supplicant waits for it to exit, so the
# next one starts a new one. (Attempt 5 follows attempt 4's driver reload,
# which on the Echo takes the module out and waits 2 s first; here the
# module is not modelled, so attempt 5 is not looked at.)
clock_case "26r a supplicant slow to exit"
echo 158 > "$FAKE/ap_at"
echo 176 > "$FAKE/ap_off"
echo 5 > "$FAKE/slow_exit"
run_clock
check "26r: a stopped supplicant was slow to exit" wlog "FAKE supplicant exiting until"
check "26r: no attempt from 6 on ran without a supplicant" \
	sh -c "! grep -qE ' attempt ([6-9]|[1-3][0-9]|40): association failed \(state=\) ' '$WLOG'"
check "26r: no supplicant start refused from attempt 5 on" \
	sh -c "[ \$(sed -n '/ attempt 5: /,\$p' '$WLOG' | grep -c 'FAKE wpa_supplicant refused') -eq 0 ]"
check "26r: the give-up no later than the first association + 375 s" \
	[ "$(wsec 'giving up after')" -le $(($(fake_n first_completed) + 375)) ]

# 26s. The clock lost in the wait (now() fails from then): the give-up at the
# end of that attempt, not at MAX_ATTEMPTS, and no marker. A copy of the start
# reads its uptime from a file that follows the clock until 30 s after the
# first association (uptime_lost).
sed -e 's#^UPTIME=${FX}/proc/uptime$#UPTIME=${FX}/proc/uptime.start#' "$T/wifi-clock.start" > "$T/wifi-clock-lost.start"
check "26s: the copy reads its own uptime file" grep -qxF 'UPTIME=${FX}/proc/uptime.start' "$T/wifi-clock-lost.start"
clock_case "26s the clock lost in the wait"
echo "36.00 36.00" > "$FX/proc/uptime.start"
echo 30 > "$FAKE/uptime_lost"
echo 158 > "$FAKE/ap_at"
run_clock "$T/wifi-clock-lost.start"
N26S=$(gave_up_n)
check "26s: the wait began" wlog "$ASKING"
check "26s: the give-up within one attempt of the loss (first association at $(fake_n first_completed), gave up at $(wsec 'giving up after'))" \
	between "$(wsec 'giving up after')" $(($(fake_n first_completed) + 30)) $(($(fake_n first_completed) + 30 + 75))
check "26s: well before MAX_ATTEMPTS ($N26S attempts)" between "$N26S" 5 39
check "26s: setup is asked for with the same count" wlog "entering setup mode: saved credentials failed after $N26S attempts"
check "26s: no give-up marker (no clock to write it with)" absent "$FX/run/biscuit-setup.giveup"

# --- 27. the give-up and a real setup session on one fake clock --------------
# wifi.start and the setup session its give-up asks for, both the tree's
# (new) or both the v1.1 candidate's (today), on one fake clock and one air:
# the start (its wait for association as it is), then, when it asked for
# setup, the service's restart of setup-clock.sh (stop, then run; its window
# as it is), then the clock on, the air moving, until the station has an
# address or W+1800 (uptime 1836). What is compared: when the station first
# had an address (online; none: never), when the setup network went up (the
# first hostapd start) and down (the last stop; 0: never raised), how many
# times hostapd started, and any restart asked for. Each air is run once per
# pair of scripts: the cases and the grid share the runs.
mkdir -p "$T/e2e"
# e2e new|today NAME AIR...: AIR is FILE=VALUE, or FILE for an empty one, in
# $FAKE (the air of $T/lib/clock.sh). The results: E_ON, E_UP, E_GONE, E_NAP
# (hostapd starts), E_RB (restart lines in either log), E_RC (the session's
# status; empty: no session), E_FC (the first association), E_GU (the
# give-up's second; -100000: none), E_E1 (yes: the start blacklisted an
# access point that gave no address, and asked for setup) and E_APON (yes:
# hostapd still runs at the end). FX, FAKE, LOGF,
# WLOG and CONF are then the run's.
e2e() {
	_ew=$1
	_en=$2
	shift 2
	_ef=$T/e2e/$(echo "$_ew $*" | tr ' =' '_-')
	if [ ! -f "$_ef" ]; then
		newcase "27 $_en ($_ew)"
		mkconf "$CONF" HomeNet
		owner
		clock_on 36
		: > "$FAKE/dnsmasq_logs"
		for _ea in "$@"; do
			case "$_ea" in
			*=*) echo "${_ea#*=}" > "$FAKE/${_ea%%=*}" ;;
			*) : > "$FAKE/$_ea" ;;
			esac
		done
		if [ "$_ew" = today ]; then
			_ews=$T/base11/wifi-clock.start
			_ess=$T/base11/setup-clock.sh
		else
			_ews=$T/wifi-clock.start
			_ess=$T/setup-clock.sh
		fi
		RUN_TIMEOUT=600 WSCRIPT=$_ews run_wifi
		wait_detached
		_erc=""
		if wlog "entering setup mode"; then
			RUN_TIMEOUT=600 SSCRIPT=$_ess run_setup_stop
			RUN_TIMEOUT=600 SSCRIPT=$_ess run_session
			_erc=$RC
		fi
		# The background client asks on, its lease coming with the air.
		ck_now
		while [ ! -f "$FAKE/sta_ip" ] && [ "$CK_NOW" -lt 1836 ]; do
			clk_add 1
		done
		_ee1=no
		wlog "but no DHCP - blacklisting" && wlog "entering setup mode" && _ee1=yes
		{
			echo "E_FX=$FX"
			echo "E_ON=$(cat "$FAKE/online_at" 2>/dev/null)"
			echo "E_UP=$(head -n 1 "$FAKE/ap_up_at" 2>/dev/null)"
			echo "E_GONE=$(tail -n 1 "$FAKE/ap_down_at" 2>/dev/null)"
			echo "E_NAP=$(cat "$FAKE/ap_up_at" 2>/dev/null | grep -c .)"
			echo "E_RB=$(cat "$WLOG" "$LOGF" 2>/dev/null | grep -cE 'FAKE reboot|reboot-checked')"
			echo "E_RC=$_erc"
			echo "E_FC=$(cat "$FAKE/first_completed" 2>/dev/null)"
			echo "E_GU=$(wsec 'giving up after')"
			echo "E_E1=$_ee1"
			if [ -f "$FAKE/hostapd_running" ]; then echo "E_APON=yes"; else echo "E_APON=no"; fi
		} > "$_ef"
	fi
	. "$_ef"
	E_UP=${E_UP:-0}
	E_GONE=${E_GONE:-0}
	FX=$E_FX
	FAKE=$FX/fake
	LOGF=$FX/var/log/biscuit-setup.log
	WLOG=$FX/var/log/wifi-start.log
	CONF=$FX/etc/wpa_supplicant/wpa_supplicant.conf
}
# e2e_today NAME AIR...: the candidate's run, its results also in T_*.
e2e_today() {
	e2e today "$@"
	T_ON=$E_ON
	T_UP=$E_UP
	T_GONE=$E_GONE
	T_NAP=$E_NAP
	T_RB=$E_RB
	T_E1=$E_E1
}
# no_later TODAY NEW TOL: NEW no later than TODAY + TOL; empty is never, which
# is no later than never, and later than any time.
no_later() {
	if [ -z "$2" ]; then
		[ -z "$1" ]
		return
	fi
	[ -z "$1" ] || [ "$2" -le $(($1 + $3)) ]
}
at_most() { [ -n "$1" ] && [ "$1" -le "$2" ]; } # TIME LIMIT (never: false)
span() { [ -n "$1" ] && [ -n "$2" ] && between $(($2 - $1)) "$3" "$4"; } # A B LOW HIGH: B - A
# The setup network up and down at the candidate's seconds, +-TOL.
up_down_near() { near "$E_UP" "$T_UP" "$1" && near "$E_GONE" "$T_GONE" "$1"; }
# Down, and online, at the candidate's seconds, +-TOL (never and never agree).
gone_on_near() {
	near "$E_GONE" "$T_GONE" "$1" || return 1
	[ -z "$E_ON$T_ON" ] && return 0
	[ -n "$E_ON" ] && [ -n "$T_ON" ] && near "$E_ON" "$T_ON" "$1"
}
# A phone took an address on the setup network (dnsmasq's log).
phone_dhcp() { grep -qE 'DHCP(DISCOVER|OFFER|REQUEST|ACK|INFORM)' "$FX/run/biscuit-setup/dnsmasq.log" 2>/dev/null; }
no_phone_dhcp() { ! phone_dhcp; }

# 27a. 23 November with the hotspot's DHCP server answering 600 s after its
# radio, branch A (the Echo can use its network beside the setup network):
# the give-up comes later, and its session closes the setup network within
# 14 s of the address.
e2e new "27a S2 L600 A" ap_at=158 dhcp_at=758 branch=A
check "27a: closed early" haslog "$CLOSED"
check "27a: down within 14 s of the address (online at $E_ON, down at $E_GONE)" span "$E_ON" "$E_GONE" 0 14
check "27a: the session's exit 0" count_is "$E_RC" 0
check "27a: no supplicant stopped after the close" [ "$(lastline 'FAKE pkill wpa_supplicant')" -lt "$(firstline "$CLOSED")" ]
check "27a: one hostapd start" count_is "$E_NAP" 1
check "27a: the marker is used up" absent "$FX/run/biscuit-setup.giveup"

# 27b. The same in branch B (it cannot): the window runs out as before, then
# the Echo joins, at most 380 s later than today (exception E1).
[ -n "$BASE_V11" ] && e2e_today "27b S2 L600 B" ap_at=158 dhcp_at=758 branch=B
e2e new "27b S2 L600 B" ap_at=158 dhcp_at=758 branch=B
check "27b: the window ran out" haslog "setup window expired with no submission"
check "27b: then back on the saved network" haslog "$RESYNC"
check "27b: online after the setup network went down (down at $E_GONE, online at $E_ON)" span "$E_GONE" "$E_ON" 1 1800
if [ -n "$BASE_V11" ]; then
	check "27b: online at most 380 s after the candidate (E1; candidate at $T_ON, here at $E_ON)" span "$T_ON" "$E_ON" -1800 380
fi

# 27c. 23 November with the DHCP server 120 s after the radio, both branches:
# no setup network, online by W+265.
for _b27 in A B; do
	e2e new "27c S2 L120 $_b27" ap_at=158 dhcp_at=278 branch=$_b27
	check "27c $_b27: no setup network" count_is "$E_NAP" 0
	check "27c $_b27: online by W+265 (at $E_ON)" at_most "$E_ON" 301
done

# 27d. The network gone (S4), branch A: the whole window, as today. hostapd
# starts 6 s before the window (start_ap's own waits), so the network is down
# 606 s after its start.
[ -n "$BASE_V11" ] && e2e_today "27d S4 A" branch=A
e2e new "27d S4 A" branch=A
check "27d: down 606 +-4 s after hostapd's start, the window's 600 s after start_ap (here $((E_GONE - E_UP)))" \
	near $((E_GONE - E_UP)) 606 4
if [ -n "$BASE_V11" ]; then
	check "27d: up and down at the candidate's seconds +-2 (candidate $T_UP to $T_GONE, here $E_UP to $E_GONE)" up_down_near 2
fi

# 27e. A wrong password (S3), branch B: the setup network as today.
if [ -n "$BASE_V11" ]; then
	e2e_today "27e S3 B" ap_at=40 key=wrong branch=B
	e2e new "27e S3 B" ap_at=40 key=wrong branch=B
	check "27e: up and down at the candidate's seconds +-2 (candidate $T_UP to $T_GONE, here $E_UP to $E_GONE)" up_down_near 2
fi

# 27f. A phone on the setup network from 30 s after it is up, for 200 s; the
# router's Wi-Fi and DHCP back at W+300 (during the window), branch A: no
# early close, the window and the address as today. (Today's scripts never
# look for a phone, so their run of this air without one is the same run.)
S1R300A="ap_at=336 dhcp_at=336 branch=A"
if [ -n "$BASE_V11" ]; then
	e2e_today "27f S1 R300 D0 A" $S1R300A
	_pu=$T_UP
else
	e2e new "27f S1 R300 D0 A" $S1R300A
	_pu=$E_UP
fi
e2e new "27f a phone on the setup network" $S1R300A phone_from=$((_pu + 30)) phone_to=$((_pu + 230))
check "27f: the phone took an address (dnsmasq's log)" phone_dhcp
check "27f: not closed early" nolog "closing it early"
if [ -n "$BASE_V11" ]; then
	check "27f: down and online at the candidate's seconds +-2 (candidate $T_GONE and $T_ON, here $E_GONE and $E_ON)" gone_on_near 2
fi

# 27g. An access point that accepts the key and never gives an address (S11),
# branch A: the give-up 300 to 375 s after the first association, then the
# whole window; never online, no restart.
e2e new "27g S11 A" ap_at=40 branch=A
check "27g: the give-up 300 to 375 s after the first association (at $E_FC, gave up at $E_GU)" span "$E_FC" "$E_GU" 300 375
check "27g: down 606 +-4 s after hostapd's start (here $((E_GONE - E_UP)))" near $((E_GONE - E_UP)) 606 4
check "27g: never online" [ -z "$E_ON" ]
check "27g: no restart" count_is "$E_RB" 0

# 27h. The router's Wi-Fi back at W+60, its DHCP 90 s later (S1): today a
# setup network; now none, and online by W+157.
if [ -n "$BASE_V11" ]; then
	e2e_today "27h S1 R60 D90 A" ap_at=96 dhcp_at=186 branch=A
	check "27h: the candidate raised the setup network once" count_is "$T_NAP" 1
fi
e2e new "27h S1 R60 D90 A" ap_at=96 dhcp_at=186 branch=A
check "27h: no setup network" count_is "$E_NAP" 0
check "27h: online by W+157 (at $E_ON)" at_most "$E_ON" 193

# 27i. A phone hostapd lists from 8 s after the network is up until 20 s, that
# takes no address and has left before the Echo is back (S9): no early
# close, as today. (A session that asked only while the station was back
# would have closed it.) Compared with 27f's run of the candidate (T_* again).
[ -n "$BASE_V11" ] && e2e_today "27f S1 R300 D0 A" $S1R300A
e2e new "27i a phone seen, gone before the Echo is back" $S1R300A phone_from=$((_pu + 8)) phone_to=$((_pu + 20)) phone_nodhcp
check "27i: the phone took no address (dnsmasq's log)" no_phone_dhcp
check "27i: not closed early" nolog "closing it early"
if [ -n "$BASE_V11" ]; then
	check "27i: down and online at the candidate's seconds +-2 (candidate $T_GONE and $T_ON, here $E_GONE and $E_ON)" gone_on_near 2
fi

# The grid: never later than today. Each point is an air, run on the
# candidate's scripts and on the tree's. S1: the router's Wi-Fi back R s after
# wlan0, its DHCP D s after that; S2: 23 November, DHCP L s after the radio;
# S3: a wrong password; S4: the network gone; S11: DHCP never; each in branch
# A and B. Exception E1, the only one: where today's start blacklisted an
# access point that gave no address and then asked for setup, the tree's may
# be up to 380 s later (the wait for an address); everywhere else 2 s. Where
# the tree's never gets online, its setup network goes down no sooner than
# today's (-2 s): an early end there takes setup mode from a person who
# needs it (S3, S4). And nowhere a restart, a hostapd start more than one
# beyond today's, or a setup network left up at the end.
# grid_air POINT: its air in GA.
grid_air() {
	case $1 in
	S1_R*)
		_gr=${1#S1_R}
		_gd=${_gr#*_D}
		_gr=${_gr%%_*}
		_gb=${_gd#*_}
		_gd=${_gd%%_*}
		GA="ap_at=$((36 + _gr)) dhcp_at=$((36 + _gr + _gd)) branch=$_gb" ;;
	S2_L*)
		_gl=${1#S2_L}
		_gb=${_gl#*_}
		_gl=${_gl%%_*}
		GA="ap_at=158 dhcp_at=$((158 + _gl)) branch=$_gb" ;;
	S3_*) GA="ap_at=40 key=wrong branch=${1#S3_}" ;;
	S4_*) GA="branch=${1#S4_}" ;;
	S11_*) GA="ap_at=40 branch=${1#S11_}" ;;
	esac
}
# The tree's run (E_*) no later than the candidate's (T_*), +TOL; never
# online, its setup network down no sooner (-2 s).
grid_later_ok() {
	no_later "$T_ON" "$E_ON" "$1" && no_later "$T_GONE" "$E_GONE" "$1" &&
		{ [ -n "$E_ON" ] || [ "$E_GONE" -ge $((T_GONE - 2)) ]; }
}
grid_starts_ok() { [ "$E_RB" -eq 0 ] && [ "$E_NAP" -le $((T_NAP + 1)) ] && [ "$E_APON" = no ]; }
if [ "${FULL_GRID:-0}" = 1 ]; then
	GRID=""
	for _gr in 60 180 300 480 1200; do
		for _gd in 0 45 90; do
			GRID="$GRID S1_R${_gr}_D${_gd}_A S1_R${_gr}_D${_gd}_B"
		done
	done
	for _gl in 30 120 280 600; do
		GRID="$GRID S2_L${_gl}_A S2_L${_gl}_B"
	done
	GRID="$GRID S3_A S3_B S4_A S4_B S11_A S11_B"
else
	GRID="S2_L120_B S2_L600_A S2_L600_B S1_R300_D0_A S1_R300_D0_B S3_B S4_A S11_A"
fi
if [ -n "$BASE_V11" ]; then
	_gn=0
	for _gp in $GRID; do
		_gn=$((_gn + 1))
		grid_air "$_gp"
		e2e_today "grid $_gp" $GA
		e2e new "grid $_gp" $GA
		if [ "$T_E1" = yes ]; then _gt=380; _gx=", E1"; else _gt=2; _gx=""; fi
		check "grid $_gp: no later than the candidate (+${_gt} s$_gx), and down no sooner when never online (online ${T_ON:-never} / ${E_ON:-never}, down $T_GONE / $E_GONE)" \
			grid_later_ok "$_gt"
		check "grid $_gp: no restart, no hostapd start more than one beyond the candidate's, none left up (restart lines $E_RB; hostapd $T_NAP / $E_NAP; up at the end: $E_APON)" \
			grid_starts_ok
	done
	echo "note: the grid ran $_gn points (FULL_GRID=1 runs all 44)"
fi

# 26m. The lines this wait adds hold no network name, the station's address
# or a hardware address; nor does any line of any start log the tree's
# wifi.start wrote (the up line and the no-address line no longer name the
# address or the access point). The comparison bases' runs are left out
# (base_start): their logs hold both. After section 27, so that its starts,
# and the helper's lines from its sessions, are read too.
NEWWIFI='asking for one until|associated, still no address|giving up after [0-9]+ attempts|saved credentials failed after [0-9]+ attempts'
PRIVATE='HomeNet|OtherNet|NoSuchNet|192\.0\.2\.|02:00:00:'
check "26m: the wait's lines hold no network name, address or hardware address" \
	sh -c "! cat '$T'/case*/var/log/wifi-start.log* | grep -E '$NEWWIFI' | grep -qE 'HomeNet|OtherNet|192\\.0\\.2\\.|02:00:00:'"
# Every start log of the tree's cases, into one file (base_start cases out).
tree_start_logs() {
	: > "$T/tree-start.log"
	for _c in "$T"/case*; do
		[ -f "$_c/fake/base_start" ] && continue
		cat "$_c"/var/log/wifi-start.log* >> "$T/tree-start.log" 2>/dev/null
	done
	return 0
}
tree_start_logs
check "26m: no start log line holds a network name, the station's address or a hardware address ($(grep -c ' up: freq=' "$T/tree-start.log") up lines read)" \
	sh -c "grep -q ' up: freq=' '$T/tree-start.log' && ! grep -qE '$PRIVATE' '$T/tree-start.log'"
# 25j again, now that section 27's sessions have written the same lines.
check "27: the lines a give-up's session adds (25 and 27) hold no network name, address or hardware address" new_setup_lines_clean

# --- 28. the documents follow the switches -------------------------------------
# The tree's DHCP_WAIT (wifi.start) and EARLY_CLOSE (biscuit-setup.sh) against
# the v1.1 part of CHANGELOG.md and against SECURITY.md: a release that turns
# either part off must change the sentences that describe it in the same
# commit. The documents are read with their lines joined, so that a rewrap
# changes nothing.
#
# The parts of the CHANGELOG bullet "Wi-Fi after a power cut" (SPEC 6.1, with
# [W] in one block), in order: [W], only with DHCP_WAIT=300, from "When your
# router is back" to "asked for over USB."; [E], only with EARLY_CLOSE=yes, from
# "The setup hotspot of an Echo that has been set up" to "10 minutes are over,
# as before."; [S], with [W] or [E], "A changed router password ... as before.";
# [P], always, the last two sentences. With both switches off the bullet is [P]
# alone, without its bold title. In SECURITY.md, [W] is ", and up to about six
# minutes more ... gives the Echo no address", and [E] is "up to " before "10
# minutes" and the sentence "When it opened on a device that is already set up
# ...". One phrase of each group of sentences is checked, so that a part cannot
# be half removed.
#
# After the v1.1 release its entry is history and says what v1.1 did: a later
# release that sets a switch to its other value points these checks at its
# own entry, or retires them.
DOC_W=$(sed -n 's/^DHCP_WAIT=//p' "$WIFI")
DOC_E=$(sed -n 's/^EARLY_CLOSE=//p' "$SETUP")
DOC_CL=$(sed -n '/^## v1\.1/,/^## v1\.0/p' "$HERE/../../CHANGELOG.md" | tr '\n' ' ' | tr -s ' ')
DOC_SEC=$(tr '\n' ' ' < "$HERE/../../SECURITY.md" | tr -s ' ')
# says VALUE ON TEXT PHRASE: TEXT holds PHRASE exactly when VALUE is ON.
says() {
	if [ "$1" = "$2" ]; then
		printf '%s\n' "$3" | grep -qF -- "$4"
	else
		! printf '%s\n' "$3" | grep -qF -- "$4"
	fi
}
case "$DOC_W:$DOC_E" in
0:yes|0:no|300:yes|300:no) pass "28a: the switches hold values the documents describe (DHCP_WAIT=$DOC_W, EARLY_CLOSE=$DOC_E)" ;;
*) fail "28a: a switch value the documents do not describe (DHCP_WAIT=$DOC_W, EARLY_CLOSE=$DOC_E)" ;;
esac
check "28: CHANGELOG.md has its v1.1 part" [ -n "$DOC_CL" ]
check "28b: the CHANGELOG's v1.1 part says the wait for an address exactly when DHCP_WAIT=300" \
	says "$DOC_W" 300 "$DOC_CL" "keeps asking for up to five minutes"
check "28b: SECURITY.md says it exactly when DHCP_WAIT=300" \
	says "$DOC_W" 300 "$DOC_SEC" "up to about six minutes more"
check "28b: the CHANGELOG's v1.1 part gives the wait's costs exactly when DHCP_WAIT=300" \
	says "$DOC_W" 300 "$DOC_CL" "Two cases now take four to six minutes longer"
check "28b: and says the boot sound waits for the address exactly when DHCP_WAIT=300" \
	says "$DOC_W" 300 "$DOC_CL" "the boot sound waits too"
check "28c: the CHANGELOG's v1.1 part says the early close exactly when EARLY_CLOSE=yes" \
	says "$DOC_E" yes "$DOC_CL" "closes by itself"
check "28c: SECURITY.md says it exactly when EARLY_CLOSE=yes" \
	says "$DOC_E" yes "$DOC_SEC" "it can close early"
check "28c: the CHANGELOG's v1.1 part says for which routers exactly when EARLY_CLOSE=yes" \
	says "$DOC_E" yes "$DOC_CL" "works if the router is on 2.4 GHz channel 6"
check "28c: SECURITY.md says 'up to 10 minutes' exactly when EARLY_CLOSE=yes" \
	says "$DOC_E" yes "$DOC_SEC" "stays up for up to 10 minutes"

# --- 29. the country the driver gets in set-up --------------------------------
# country_file [CC]: the driver's proc entry, holding what a start left there.
country_file() {
	mkdir -p "$FX/proc/net/wlan"
	echo "${1:-US}" > "$FX/proc/net/wlan/country"
}
drv_is() { [ "$(cat "$FX/proc/net/wlan/country")" = "$1" ]; }
reg_is() {
	_rg=$(cat "$FAKE/reg" 2>/dev/null | tr '\n' ';')
	[ "$_rg" = "$1" ] || { echo "  got [$_rg], want [$1]"; return 1; }
}
shown() { grep -qx "$1" "$FAKE/networks_shown"; }
not_shown() { ! shown "$1"; }
fn_of() { sed -n -e '/^drv_list() {/p' -e '/^set_country() {/,/^}$/p' "$1"; }
check "29: drv_list and set_country are there, the same in wifi.start and in set-up" sh -c \
	'[ "$(printf "%s\n" "$1" | grep -c "() {")" = 2 ] && [ "$1" = "$2" ]' _ "$(fn_of "$SETUP")" "$(fn_of "$WIFI")"

# A first set-up in Germany, the router on channel 13.
newcase "29a first set-up, the neighbours name DE"
country_file
echo DE > "$FAKE/scan_country"
echo FarNet > "$FAKE/good_ssid"
: > "$FAKE/router_up"
printf DE > "$FAKE/x_region"
submit FarNet "a passphrase"
run_session
check "29a: the network on channel 13 is in the list" shown FarNet
check "29a: with those of the first scan" sh -c 'grep -qx HomeNet "$1" && grep -qx NearNet "$1"' _ "$FAKE/networks_shown"
check "29a: logged" haslog "scanning again on the channels of DE, the country the neighbours name"
check "29a: joined (exit 0)" count_is "$RC" 0
check "29a: the region is saved" [ "$(cat "$FX/persist/region")" = DE ]
check "29a: the driver has it as the supplicant starts" [ "$(cat "$FAKE/country_at_sup")" = DE ]
check "29a: at each step the kernel has the country before the driver" \
	reg_is "DE driver=US;00 driver=DE;DE driver=DE;DE driver=DE;"
check "29a: not given to the driver again at the join" nolog "the driver is on the channels of"

# The neighbours name none: the join gives the driver what the owner chose,
# before the supplicant starts, and once, though the first join fails.
newcase "29a2 no country in the air, the owner chooses JP"
country_file
printf JP > "$FAKE/x_region"
submit OtherNet "a passphrase"
run_session
check "29a2: three passes" haslog "setup gave up after 3 attempts"
check "29a2: the driver has JP as the supplicant starts" [ "$(cat "$FAKE/country_at_sup")" = JP ]
check "29a2: given to the driver once" count_is "$(logn 'the driver is on the channels of JP now')" 1
check "29a2: the kernel had it before the driver, and ends on it" \
	reg_is "JP driver=US;JP driver=US;00 driver=JP;JP driver=JP;JP driver=JP;JP driver=JP;"

# The United States, and Canada and Mexico, whose list is the same one: as
# before this, the driver gets nothing.
for r in US CA MX; do
	newcase "29a3 the owner chooses $r"
	country_file
	: > "$FAKE/router_up"
	printf $r > "$FAKE/x_region"
	submit HomeNet "a passphrase"
	run_session
	check "29a3: $r: joined (exit 0)" count_is "$RC" 0
	check "29a3: $r: the kernel is told once, as before, the driver nothing" reg_is "$r driver=US;"
	check "29a3: $r: no line about the driver" nolog "the driver is on the channels of"
done

# A second set-up: a saved FR, chosen again, and then DE, and US.
for r in FR DE US; do
	newcase "29a4 set up again, FR saved, the owner chooses $r"
	country_file FR
	echo FR > "$FX/persist/region"
	: > "$FAKE/router_up"
	printf $r > "$FAKE/x_region"
	submit HomeNet "a passphrase"
	run_session
	case $r in FR) n=0 ;; *) n=1 ;; esac
	check "29a4: $r: the driver has it as the supplicant starts" [ "$(cat "$FAKE/country_at_sup")" = $r ]
	check "29a4: $r: given to the driver $n times" count_is "$(logn 'the driver is on the channels of')" $n
done

# The neighbours name one country, the owner confirms another.
for r in US CA FR; do
	newcase "29b the neighbours name DE, the owner chooses $r"
	country_file
	echo DE > "$FAKE/scan_country"
	: > "$FAKE/router_up"
	printf $r > "$FAKE/x_region"
	submit HomeNet "a passphrase"
	run_session
	case $r in FR) d=FR ;; *) d=US ;; esac
	check "29b: $r: joined (exit 0)" count_is "$RC" 0
	check "29b: $r: the driver has $d as the supplicant starts" [ "$(cat "$FAKE/country_at_sup")" = $d ]
	check "29b: $r: the kernel ends on $r, after the driver" [ "$(tail -n 1 "$FAKE/reg")" = "$r driver=$d" ]
	check "29b: $r: the kernel had $d before the driver" sh -c \
		'[ "$(tail -n 3 "$1" | head -n 1)" = "$2 driver=DE" ]' _ "$FAKE/reg" $d
done

# Neighbours in the US, Canada or Mexico, or that name none: nothing is given
# at the scan (the driver is on the US list already).
for c in US CA MX ""; do
	newcase "29c neighbours: ${c:-none}"
	country_file
	[ -n "$c" ] && echo "$c" > "$FAKE/scan_country"
	run_session
	check "29c: neighbours ${c:-none}: nothing given to the kernel" absent "$FAKE/reg"
	check "29c: neighbours ${c:-none}: the driver as it was" drv_is US
	check "29c: neighbours ${c:-none}: no second-scan line" nolog "scanning again on the channels"
done

# A saved region: the start gave it to the driver, and the scan leaves it.
newcase "29d a saved region"
country_file FR
echo FR > "$FX/persist/region"
echo DE > "$FAKE/scan_country"
run_session
check "29d: the scan gives nothing" absent "$FAKE/reg"
check "29d: the driver keeps the saved one" drv_is FR
check "29d: the saved one is as it was" [ "$(cat "$FX/persist/region")" = FR ]

# A running supplicant: the country is left alone at the scan.
newcase "29e a supplicant running, no saved region"
mkconf "$CONF" HomeNet
working_echo
country_file
echo DE > "$FAKE/scan_country"
run_session
check "29e: the scan gives nothing" absent "$FAKE/reg"
check "29e: the driver as it was" drv_is US
check "29e: the supplicant was not stopped" nolog "FAKE pkill wpa_supplicant"

# No region chosen: nothing is saved, and the join gives the driver nothing.
newcase "29f no region chosen"
country_file
: > "$FAKE/router_up"
submit HomeNet "a passphrase"
run_session
check "29f: joined (exit 0)" count_is "$RC" 0
check "29f: nothing saved, nothing given" sh -c '[ ! -e "$1" ] && [ ! -e "$2" ]' _ "$FX/persist/region" "$FAKE/reg"
check "29f: the driver as it was" drv_is US

# A station the driver keeps linked: the join is made after a restart, whose
# start gives the driver the country; the link is not disturbed here.
newcase "29g a station still linked"
owner
mkconf "$CONF" HomeNet
working_echo
: > "$FAKE/linked"
country_file
printf DE > "$FAKE/x_region"
submit OtherNet "a passphrase"
run_session
check "29g: restarts for the join" haslog "FAKE reboot"
check "29g: the region is saved for that start" [ "$(cat "$FX/persist/region")" = DE ]
check "29g: the driver is not touched" drv_is US
check "29g: the kernel is told as before, once a pass" sh -c \
	'[ -s "$1" ] && [ -z "$(grep -v "^DE driver=US$" "$1")" ]' _ "$FAKE/reg"

# The driver refuses: said so, and the join is made.
newcase "29h a refused country"
mkdir -p "$FX/proc/net/wlan"
ln -s /dev/full "$FX/proc/net/wlan/country"
: > "$FAKE/router_up"
printf DE > "$FAKE/x_region"
submit HomeNet "a passphrase"
run_session
check "29h: joined (exit 0)" count_is "$RC" 0
check "29h: logged" haslog "the driver refused the region DE"
check "29h: the kernel still ends on DE" [ "$(tail -n 1 "$FAKE/reg")" = "DE driver=" ]

echo
[ -n "$BASE_NOTE" ] && echo "note: $BASE_NOTE"
[ -n "$BASE11_NOTE" ] && echo "note: $BASE11_NOTE"
if [ "${REQUIRE_BASE:-0}" = 1 ]; then
	[ -n "$BASE_WIFI" ] || fail "the comparison base is missing: BASE_WIFI (r330's wifi.start)"
	[ -n "$BASE_V11" ] || fail "the comparison base is missing: BASE_V11 (the v1.1 candidate's wifi.start and biscuit-setup.sh)"
fi
_notes="$BASE_NOTE${BASE_NOTE:+${BASE11_NOTE:+; }}$BASE11_NOTE"
if [ "$fails" -eq 0 ]; then
	echo "all checks passed ($JOB_SH)${_notes:+; $_notes}"
else
	echo "$fails check(s) FAILED ($JOB_SH)"
	exit 1
fi
