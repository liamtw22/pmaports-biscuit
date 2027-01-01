#!/bin/sh
# Host test of wifi.start's antenna switch and 5 GHz preference: after each
# load of the driver (the first, the reload at the last attempt and the one at
# give-up) radio_after_load runs biscuit-antenna apply, then the regulatory
# domain and power save, then the 5 GHz preference, before the next connect;
# the boot guard counts one start however often the driver loads, and two
# starts in a row inside five minutes count two and still select the switch;
# every failure of the helper (missing, failing, silent, hung, a strange line)
# still reaches the join; the preference is written only while an antenna is
# selected, and only in its shape. Not packaged.
#
#     dash tools/tests/test-wifi-antenna.sh dash
#     busybox sh tools/tests/test-wifi-antenna.sh "busybox sh"
#
# The argument is the shell wifi.start and the helper run under (as in
# test-wifi-page-trial.sh, whose harness this follows). wifi.start runs whole
# in a temporary directory, its paths moved by sed; biscuit-antenna runs for
# real, its paths moved too, on fake gpiodetect, gpioset, gpioget and gpioinfo
# (gpioset -z leaves a holder process named gpioset). wpa_supplicant, wpa_cli,
# ip, iw, pkill, pgrep, setsid, sleep, the module tools, the DHCP helper and
# set-up are small fakes that log what they are asked (FAKE ...) into
# wifi-start.log, so the order can be read from one file; cat answers for the
# driver's roam_param what the driver would read back after a write. Needs a
# Linux host (or WSL); installs nothing and refuses to run as root. Prints
# PASS or FAIL per check; exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
PKG=$HERE/../../device/testing/device-amazon-biscuit
WIFI=$PKG/wifi.start
ANT=$PKG/biscuit-antenna
for f in "$WIFI" "$ANT"; do
	[ -f "$f" ] || { echo "no $f" >&2; exit 2; }
done
[ "$(id -u)" = 0 ] && { echo "refusing to run as root" >&2; exit 2; }
for t in gpiodetect gpioset gpioget gpioinfo; do
	command -v "$t" >/dev/null 2>&1 && { echo "this host has a real $t; refusing" >&2; exit 2; }
done

if [ -n "${1:-}" ]; then
	JOB_SH=$1
elif [ -n "${BB_ASH_VERSION:-}" ] || case "$(readlink /proc/$$/exe 2>/dev/null)" in *busybox*) true ;; *) false ;; esac; then
	JOB_SH="busybox sh"
else
	JOB_SH=sh
fi

T=$(mktemp -d)
T_ALL=$T
cleanup() {
	if [ -f "$T/holders.all" ]; then
		while read -r p; do kill "$p" 2>/dev/null; done < "$T/holders.all"
	fi
	rm -rf "$T"
}
trap cleanup EXIT
mkdir -p "$T/bin" "$T/gpio"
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
	for t in awk chmod cp cut date grep head id ln ls mkdir mv rm sed sort tail tr wc flock; do
		"$BB" --list 2>/dev/null | grep -qx "$t" && ln -s "$BB" "$T/bb/$t"
	done
	BBPATH=$T/bb:
	REAL_TIMEOUT="$BB timeout" ;;
*)
	REAL_TIMEOUT=$(command -v timeout) || { echo "no timeout" >&2; exit 2; } ;;
esac
[ -x /bin/cat ] || { echo "no /bin/cat" >&2; exit 2; }
REAL_CAT=/bin/cat
export T_ALL REAL_TIMEOUT REAL_CAT

# --- the fakes -------------------------------------------------------------
# $FX is the case's tree, $FAKE its state, $FXLOG wifi-start.log.

cat > "$T/bin/sleep" <<'EOF'
#!/bin/sh
exit 0
EOF

# iw: the Nth call (FAKE/iw_drop_at) takes wlan0 away, as a driver that
# loses its interface does.
cat > "$T/bin/iw" <<'EOF'
#!/bin/sh
echo "FAKE iw $*" >> "$FXLOG"
# A country given to the kernel, with the one the driver has at that moment
# (read only from a plain file: a case may put /dev/full there).
case "$*" in
"reg set "*) echo "$3 driver=$([ -f "$FX/proc/net/wlan/country" ] && cat "$FX/proc/net/wlan/country")" >> "$FAKE/reg" ;;
esac
n=$(($(cat "$FAKE/iw_calls" 2>/dev/null || echo 0) + 1))
echo $n > "$FAKE/iw_calls"
if [ -f "$FAKE/iw_drop_at" ] && [ "$(cat "$FAKE/iw_drop_at")" = $n ]; then
	rmdir "$FX/sys/class/net/wlan0" 2>/dev/null
	echo "FAKE wlan0 gone" >> "$FXLOG"
fi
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
exit 0
EOF

cat > "$T/bin/wpa_supplicant" <<'EOF'
#!/bin/sh
echo "FAKE wpa_supplicant $*" >> "$FXLOG"
: > "$FAKE/sup_running"
exit 0
EOF

# Joined when the case has an access point (FAKE/join) and a supplicant runs.
cat > "$T/bin/wpa_cli" <<'EOF'
#!/bin/sh
[ "${1:-}" = -i ] && shift 2
case "${1:-}" in
status)
	[ -f "$FAKE/sup_running" ] || exit 255
	if [ -f "$FAKE/join" ]; then
		printf 'bssid=02:00:00:00:00:01\nfreq=2437\nwpa_state=COMPLETED\n'
	else
		echo "wpa_state=SCANNING"
	fi ;;
*) echo "FAKE wpa_cli $*" >> "$FXLOG" ;;
esac
exit 0
EOF

cat > "$T/bin/pkill" <<'EOF'
#!/bin/sh
echo "FAKE pkill $*" >> "$FXLOG"
[ "${1:-}" = -f ] && shift
case "${1:-}" in
wpa_supplicant) rm -f "$FAKE/sup_running" ;;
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

for n in sync lsmod rmmod reboot rc-service; do
	cat > "$T/bin/$n" <<'EOF'
#!/bin/sh
echo "FAKE ${0##*/} $*" >> "${FXLOG:-/dev/null}"
exit 0
EOF
done
# A load brings wlan0 (back).
for n in insmod modprobe; do
	cat > "$T/bin/$n" <<'EOF'
#!/bin/sh
echo "FAKE ${0##*/} $*" >> "${FXLOG:-/dev/null}"
mkdir -p "$FX/sys/class/net/wlan0"
exit 0
EOF
done

# timeout: what it was asked, then the real one (FAKE/short_timeout: 2 s
# for the 20 s that wifi.start gives the helper).
cat > "$T/bin/timeout" <<'EOF'
#!/bin/sh
echo "$*" >> "$FAKE/timeouts"
if [ -f "$FAKE/short_timeout" ] && [ "$1" = 20 ]; then
	shift
	set -- 2 "$@"
fi
exec $REAL_TIMEOUT "$@"
EOF

# cat: the driver's roam_param reads back the values last written to it, as
# wlan_oid.c prints them; any other file as it is.
cat > "$T/bin/cat" <<'EOF'
#!/bin/sh
case "$#:${1:-}" in
1:*/proc/net/wlan/roam_param)
	v=$(sed -n 's/^roam_5g_bias //p' "$1")
	if [ -n "$v" ]; then
		echo "$v" | {
			IFS=, read -r a b c d e f
			printf 'rssiRangeHi:%s\nrssiRangeMed:%s\nrssiRangeLo:%s\npref5GhzHi:%s\npref5GhzMed:%s\npref5GhzLow:%s\nroaming_enable: true\n' \
				"$a" "$b" "$c" "$d" "$e" "$f"
		}
		exit 0
	fi ;;
esac
exec "$REAL_CAT" "$@"
EOF

# The pin controller, as in test-antenna.sh (on PATH unless FAKE/no_gpio).
cat > "$T/gpio/gpiodetect" <<'EOF'
#!/bin/sh
echo "gpiodetect $*" >> "$FAKE/calls"
[ -f "$FAKE/fail_gpiodetect" ] && exit 1
cat "$FAKE/detect"
EOF
cat > "$T/gpio/gpioset" <<'EOF'
#!/bin/sh
echo "gpioset $*" >> "$FAKE/calls"
[ -f "$FAKE/fail_gpioset" ] && exit 1
if [ -f "$FAKE/held" ] && kill -0 "$(cat "$FAKE/held")" 2>/dev/null; then
	echo "BUSY gpioset" >> "$FAKE/calls"
	exit 1
fi
for a in "$@"; do
	case "$a" in 85=*|86=*) printf '%s ' "$a" ;; esac
done > "$FAKE/levels"
( while :; do /bin/sleep 0.2; done ) </dev/null >/dev/null 2>&1 &
echo $! > "$FAKE/held"
echo $! >> "$T_ALL/holders.all"
exit 0
EOF
cat > "$T/gpio/gpioget" <<'EOF'
#!/bin/sh
echo "gpioget $*" >> "$FAKE/calls"
if [ -f "$FAKE/held" ] && kill -0 "$(cat "$FAKE/held")" 2>/dev/null; then
	echo "BUSY gpioget" >> "$FAKE/calls"
	exit 1
fi
echo "input" > "$FAKE/levels"
EOF
cat > "$T/gpio/gpioinfo" <<'EOF'
#!/bin/sh
echo "gpioinfo $*" >> "$FAKE/calls"
EOF
chmod +x "$T"/bin/* "$T"/gpio/*

# The DHCP helper: an address when joined.
cat > "$T/dhcp" <<'EOF'
#!/bin/sh
echo "FAKE dhcp $*" >> "$FXLOG"
case "$1" in
start)
	if [ -f "$FAKE/join" ] && [ -f "$FAKE/sup_running" ]; then
		echo 192.0.2.7 > "$FAKE/addr"
		echo "dhcp-done 0"
		exit 0
	fi
	echo "dhcp-done 1"
	exit 1 ;;
stop) rm -f "$FAKE/addr" ;;
esac
echo "dhcp-done 0"
exit 0
EOF
chmod +x "$T/dhcp"

# --- the scripts under test, their paths moved --------------------------------

sed \
	-e 's#/lib/modules/#${FX}/lib/modules/#g' \
	-e 's#/sys/#${FX}/sys/#g' \
	-e 's#/proc/net/wlan/#${FX}/proc/net/wlan/#g' \
	-e 's#/opt/persist#${FX}/persist#g' \
	-e 's#\([^r]\)/run/#\1${FX}/run/#g' \
	-e 's#/var/log/#${FX}/var/log/#g' \
	-e 's#/etc/wpa_supplicant/wpa_supplicant\.conf#${FX}/etc/wpa_supplicant/wpa_supplicant.conf#' \
	-e 's#/etc/biscuit/#${FX}/etc/biscuit/#g' \
	-e 's#/usr/bin/biscuit-#${FX}/bin/biscuit-#g' \
	-e 's#/usr/libexec/#${FX}/libexec/#g' \
	-e 's#while \[ \$i -lt 30 \]#while [ $i -lt 2 ]#' \
	-e 's#^UPTIME=/proc/uptime$#UPTIME=${FX}/proc/uptime#' \
	"$WIFI" > "$T/wifi.start"
if grep -v '^[[:space:]]*#' "$T/wifi.start" |
	grep -E '(>|>>|<|mv|cp|rm|mkdir|ln|chmod|tee|sed -i)[^#|]* /(etc|run|opt|var/log|usr/bin|usr/libexec|sys|proc/net)/' >/dev/null; then
	echo "the rewritten wifi.start still names a real path" >&2
	exit 2
fi
for p in 'ANTENNA=${FX}/libexec/biscuit-antenna' 'ROAM_PARAM=${FX}/proc/net/wlan/roam_param' \
	'ROAM_5G_OVERRIDE=${FX}/etc/biscuit/roam-5g-bias' 'DHCP=${FX}/libexec/biscuit-wlan-dhcp' \
	'UPTIME=${FX}/proc/uptime' 'ROAM_5G_BIAS=""'; do
	grep -qxF "$p" "$T/wifi.start" || { echo "wifi.start rewrite missing: $p" >&2; exit 2; }
done
# The same with the plan's starting point in ROAM_5G_BIAS.
sed 's#^ROAM_5G_BIAS=""$#ROAM_5G_BIAS="-65,-72,-78,25,20,20"#' "$T/wifi.start" > "$T/wifi-bias.start"
grep -qx 'ROAM_5G_BIAS="-65,-72,-78,25,20,20"' "$T/wifi-bias.start" || { echo "bias copy wrong" >&2; exit 2; }

# The helper, its paths in the case's tree; SELF is the case's wrapper.
sed \
	-e 's#=/opt/persist/#=${FX}/persist/#' \
	-e 's#=/run/#=${FX}/run/#' \
	-e 's#=/etc/wpa_supplicant/#=${FX}/etc/wpa_supplicant/#' \
	-e 's#^UPTIME=/proc/uptime$#UPTIME=${FX}/proc/uptime#' \
	-e 's#^ROAM_PARAM=/proc/net/wlan/roam_param$#ROAM_PARAM=${FX}/proc/net/wlan/roam_param#' \
	-e 's#^SELF=.*#SELF=${FX}/libexec/biscuit-antenna#' \
	-e 's#^AUTO=.*#AUTO=${FX}/libexec/biscuit-antenna-auto#' \
	"$ANT" > "$T/antenna"
if grep -E '^[A-Z_0-9]+=/(opt|run|etc|proc)/' "$T/antenna" >/dev/null; then
	echo "the helper copy still names a real path" >&2
	exit 2
fi

WRAP=no
runsh() { # SCRIPT ARGS...
	_s=$1
	shift
	_gp=$T/gpio:
	[ -f "$FAKE/no_gpio" ] && _gp=""
	if [ "$WRAP" = yes ]; then
		env PATH="$T/bin:$_gp$BBPATH$PATH" WRAP=yes $JOB_SH -c ". '$T/fakefns.sh'; . '$_s'" sh "$@"
	else
		env PATH="$T/bin:$_gp$BBPATH$PATH" WRAP=no $JOB_SH "$_s" "$@"
	fi
}
_found=$(env PATH="$T/bin:$BBPATH$PATH" $JOB_SH -c 'command -v pkill; command -v ip; command -v sleep; command -v cat' | tr '\n' ' ')
if [ "$_found" != "$T/bin/pkill $T/bin/ip $T/bin/sleep $T/bin/cat " ]; then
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
# The real helper's wrapper, installed per case at $FX/libexec/biscuit-antenna.
cat > "$T/antenna-wrap" <<EOF
#!/bin/sh
if [ "\$WRAP" = yes ]; then
	exec $JOB_SH -c ". '$T/fakefns.sh'; . '$T/antenna'" biscuit-antenna "\$@"
fi
exec $JOB_SH "$T/antenna" "\$@"
EOF
chmod +x "$T/antenna-wrap"

# --- case helpers ----------------------------------------------------------

STOCK_ROAM='rssiRangeHi:-60
rssiRangeMed:-67
rssiRangeLo:-70
pref5GhzHi:20
pref5GhzMed:15
pref5GhzLow:3
roaming_enable: true'
N=0
newcase() {
	N=$((N + 1))
	FX=$T/case$N
	FAKE=$FX/fake
	mkdir -p "$FAKE" "$FX/run" "$FX/persist" "$FX/bin" "$FX/libexec" "$FX/etc/wpa_supplicant" \
		"$FX/etc/biscuit" "$FX/var/log" "$FX/sys/class/net/wlan0" "$FX/proc/net/wlan"
	cp "$T/dhcp" "$FX/libexec/biscuit-wlan-dhcp"
	cp "$T/antenna-wrap" "$FX/libexec/biscuit-antenna"
	printf '#!/bin/sh\necho "FAKE biscuit-setup.sh $*" >> "$FXLOG"\n' > "$FX/bin/biscuit-setup.sh"
	chmod +x "$FX/bin/biscuit-setup.sh"
	printf 'ctrl_interface=/var/run/wpa_supplicant\nupdate_config=1\nnetwork={\n\tssid="HomeNet"\n\tpsk="home-pass-1"\n}\n' \
		> "$FX/etc/wpa_supplicant/wpa_supplicant.conf"
	chmod 600 "$FX/etc/wpa_supplicant/wpa_supplicant.conf"
	id -un > "$FX/persist/provisioned"
	echo "100.25 50.00" > "$FX/proc/uptime"
	: > "$FX/proc/net/wlan/country"
	printf '%s\n' "$STOCK_ROAM" > "$FX/proc/net/wlan/roam_param"
	printf 'gpiochip0 [1000b000.pinctrl] (155 lines)\ngpiochip1 [0-0018] (8 lines)\n' > "$FAKE/detect"
	: > "$FAKE/calls"
	: > "$FAKE/join"
	WLOG=$FX/var/log/wifi-start.log
	SCRIPT=$T/wifi.start
}
# A fresh boot: /run empty, the holder gone (the pads keep their level).
reboot_case() {
	if [ -f "$FAKE/held" ]; then
		kill "$(cat "$FAKE/held")" 2>/dev/null
		rm -f "$FAKE/held"
	fi
	rm -rf "$FX/run"
	mkdir -p "$FX/run"
	rm -f "$FAKE/sup_running" "$FAKE/addr" "$FAKE/iw_calls"
	mkdir -p "$FX/sys/class/net/wlan0"
}
cs_now() {
	read -r _u _r < /proc/uptime
	echo "${_u%.*}${_u#*.}"
}
run_wifi() {
	if [ -f "$WLOG" ]; then
		cat "$WLOG" >> "$WLOG.all"
		: > "$WLOG"
	fi
	FX=$FX FAKE=$FAKE FXLOG=$WLOG
	export FX FAKE FXLOG
	_t0=$(cs_now)
	runsh "$SCRIPT" > "$FX/out" 2>&1
	RC=$?
	CS=$(($(cs_now) - _t0))
}
wlog() { grep -qF -- "$1" "$WLOG"; }
nowlog() { ! grep -qF -- "$1" "$WLOG"; }
wlogn() { grep -cF -- "$1" "$WLOG"; }
wlogx() { grep -cx -- "[0-9:]* $1" "$WLOG"; }
is() { [ "$1" = "$2" ] || { echo "  got [$1], want [$2]"; return 1; }; }
file_is() { [ "$(cat "$1" 2>/dev/null)" = "$2" ]; }
absent() { [ ! -e "$1" ]; }
joined() { [ "$RC" = 0 ] && wlog "up: freq=2437 attempt=1"; }
roam_is_stock() { [ "$(cat "$FX/proc/net/wlan/roam_param")" = "$STOCK_ROAM" ]; }
# The tags of the radio lines in log order: A antenna, U regulatory domain,
# P power save, R a written 5 GHz preference, S a supplicant start, L a load.
order() {
	sed -n \
		-e 's/^[0-9:]* antenna: .*/A/p' \
		-e 's/^[0-9:]* regulatory domain set to [A-Z][A-Z]$/U/p' \
		-e 's/^[0-9:]* power save disabled$/P/p' \
		-e 's/^[0-9:]* roam 5g bias: wrote .*/R/p' \
		-e 's/^FAKE wpa_supplicant .*/S/p' \
		-e 's/^FAKE insmod .*/L/p' \
		-e 's/^FAKE modprobe .*/L/p' \
		"$WLOG" | tr -d '\n'
}

# --- 0. the shipped files ----------------------------------------------------

check "wifi.start: syntax ($JOB_SH -n)" $JOB_SH -n "$WIFI"
check "biscuit-antenna: syntax ($JOB_SH -n)" $JOB_SH -n "$ANT"
check "wifi.start: no CR bytes" [ "$(grep -c "$(printf '\r')" "$WIFI")" = 0 ]
check "this test: no CR bytes" [ "$(grep -c "$(printf '\r')" "$0")" = 0 ]
check "shipped: ROAM_5G_BIAS empty (A-2 off until measured)" [ "$(grep -cx 'ROAM_5G_BIAS=""' "$WIFI")" = 1 ]
check "shipped: its comment names the starting point and the far-spot measurement" sh -c \
	'grep -q -- "-65,-72,-78,25,20,20" "$1" && grep -q "far-spot measurement" "$1"' _ "$WIFI"
check "shipped: radio_after_load after the first load and the two reloads" \
	[ "$(grep -c '^[[:space:]]*\(\[ -d /sys/class/net/\$IFACE \] && \)\{0,1\}radio_after_load$' "$WIFI")" = 3 ]
check "shipped: set_radio_defaults is called only from radio_after_load" \
	[ "$(grep -c '^[[:space:]]*set_radio_defaults$' "$WIFI")" = 1 ]
check "shipped: the log mode line is there once" [ "$(grep -c 'chmod 640 "\$LOG"' "$WIFI")" = 1 ]
check "shipped: no set -e" sh -c '! grep -qE "^[[:space:]]*set -[a-z]*e" "$1"' _ "$WIFI"
sed -n '/^antenna_apply() {$/,/^}$/p; /^bias_shape() {$/,/^}$/p; /^roam_bias() {$/,/^}$/p; /^radio_after_load() {$/,/^}$/p' \
	"$WIFI" > "$T/new-functions"
check "shipped: the new functions hold no exit and no wait" sh -c \
	'[ -s "$1" ] && ! grep -qE "(^|[^_a-z])(exit|wait|sleep)([^_a-z]|$)" "$1"' _ "$T/new-functions"
check "shipped: the helper is given at most 20 s" grep -q 'timeout 20 "\$ANTENNA" apply' "$WIFI"
check "shipped: nothing in wifi.start reads the pads" sh -c '! grep -qE "gpio(get|set|info|detect)" "$1"' _ "$WIFI"

# --- 1. a start that joins ---------------------------------------------------
newcase
run_wifi
check "1: joins" joined
check "1: the antenna line" [ "$(wlogx "antenna: applied a (automatic)")" = 1 ]
check "1: the pads at A" file_is "$FAKE/levels" "85=1 86=0 "
check "1: one gpioset, no gpioget" sh -c '[ "$(grep -c "^gpioset " "$1")" = 1 ] && ! grep -q "^gpioget " "$1"' _ "$FAKE/calls"
check "1: counted once" file_is "$FX/persist/antenna.starting" 1
check "1: one boot-ok watcher" [ "$(wlogn "FAKE setsid sh -c sleep 300; exec '$FX/libexec/biscuit-antenna' boot-ok")" = 1 ]
check "1: the order: the load, antenna, regulatory domain, power save, then the supplicant" is "$(order)" "LAUPS"
check "1: the helper ran under timeout 20" grep -qx "20 $FX/libexec/biscuit-antenna apply" "$FAKE/timeouts"
check "1: ROAM_5G_BIAS empty: no 5 GHz line, the driver's values untouched" sh -c \
	'! grep -q "roam 5g bias" "$1"' _ "$WLOG"
check "1: roam_param untouched" roam_is_stock

newcase
SCRIPT=$T/wifi-bias.start
run_wifi
check "1b: with ROAM_5G_BIAS set: joins" joined
check "1b: the preference written after the antenna and before the supplicant" is "$(order)" "LAUPRS"
check "1b: logged with the driver's read-back" \
	[ "$(wlogx "roam 5g bias: wrote -65,-72,-78,25,20,20 (ROAM_5G_BIAS); the driver reads back -65,-72,-78,25,20,20")" = 1 ]
check "1b: the driver got it in its form" file_is "$FX/proc/net/wlan/roam_param" "roam_5g_bias -65,-72,-78,25,20,20"

# --- 2. the reload at the last attempt and the one at give-up -----------------
newcase
SCRIPT=$T/wifi-bias.start
rm -f "$FAKE/join"
echo 2 > "$FAKE/iw_drop_at"
run_wifi
check "2: the start ends in set-up (0)" sh -c '[ "$1" = 0 ] && grep -q "entering setup mode: saved credentials failed" "$2"' _ "$RC" "$WLOG"
check "2: the reload at the last attempt was taken" wlog "reloading driver"
check "2: the reload at give-up was taken" wlog "wlan0 missing at give-up; reloading so it can still be configured"
check "2: three loads, each followed by antenna, regulatory domain, power save and the preference" \
	is "$(order | sed 's/S//g')" "LAUPRLAUPRLAUPR"
check "2: the antenna applied after each load" [ "$(wlogx "antenna: applied a (automatic)")" = 3 ]
check "2: the preference written after each load (ANTENNA_ON=yes each time)" \
	[ "$(wlogn "roam 5g bias: wrote -65,-72,-78,25,20,20 (ROAM_5G_BIAS)")" = 3 ]
check "2: no supplicant between a load and its antenna line" sh -c \
	'case "$1" in *LS*|*LAS*|*LAUS*|*LAUPS*) exit 1 ;; esac' _ "$(order)"
check "2: counted once in three applies" file_is "$FX/persist/antenna.starting" 1
check "2: one boot-ok watcher" [ "$(wlogn "boot-ok")" = 1 ]
check "2: one request: the holder lived on, the later applies asked nothing" \
	sh -c '[ "$(grep -c "^gpioset " "$1")" = 1 ] && ! grep -q "^BUSY" "$1" && ! grep -q "^gpioget " "$1"' _ "$FAKE/calls"
check "2: the pads at A" file_is "$FAKE/levels" "85=1 86=0 "
_holder=$(cat "$FAKE/held" 2>/dev/null)
check "2: the holder still holds" kill -0 "${_holder:-0}"

# --- 3. two starts in a row inside five minutes, then a third ----------------
newcase
run_wifi
reboot_case
run_wifi
check "3: second start: joins" joined
check "3: second start: counted 2" file_is "$FX/persist/antenna.starting" 2
check "3: second start: the switch selected" [ "$(wlogx "antenna: applied a (automatic)")" = 1 ]
check "3: second start: requested again (a new holder)" [ "$(grep -c "^gpioset " "$FAKE/calls")" = 2 ]
reboot_case
SCRIPT=$T/wifi-bias.start
run_wifi
check "3: third start: joins" joined
check "3: third start: counted 3" file_is "$FX/persist/antenna.starting" 3
check "3: third start: the guard leaves the switch alone" \
	[ "$(wlogx "antenna: not selected (boot guard: the last 2 starts ended within five minutes)")" = 1 ]
check "3: third start: no request" [ "$(grep -c "^gpioset " "$FAKE/calls")" = 2 ]
check "3: third start: no preference without an antenna" sh -c \
	'grep -q "roam 5g bias: not written (no antenna selected)" "$1" && ! grep -q "roam 5g bias: wrote" "$1"' _ "$WLOG"
check "3: third start: roam_param untouched" roam_is_stock
# Five minutes up: boot-ok clears the count, and the next start selects.
FX=$FX FAKE=$FAKE runsh "$FX/libexec/biscuit-antenna" boot-ok
reboot_case
run_wifi
check "3: after boot-ok: counted 1 and selected" sh -c \
	'[ "$(cat "$1")" = 1 ] && grep -q "antenna: applied a" "$2"' _ "$FX/persist/antenna.starting" "$WLOG"

# --- 4. every failure of the helper still reaches the join -------------------
fake_helper() { # BODY: a helper of the case's that does BODY
	printf '#!/bin/sh\n%s\n' "$1" > "$FX/libexec/biscuit-antenna"
	chmod +x "$FX/libexec/biscuit-antenna"
}
not_on() { # DESCRIPTION: joined, no preference written
	check "4: $1: joins" joined
	check "4: $1: no preference without an antenna" sh -c \
		'grep -q "roam 5g bias: not written (no antenna selected)" "$1" && ! grep -q "roam 5g bias: wrote" "$1"' _ "$WLOG"
	check "4: $1: roam_param untouched" roam_is_stock
}
newcase; SCRIPT=$T/wifi-bias.start
rm "$FX/libexec/biscuit-antenna"
run_wifi
not_on "helper missing"
check "4: helper missing: said so" wlog "antenna: $FX/libexec/biscuit-antenna missing; switch left as found"

newcase; SCRIPT=$T/wifi-bias.start
chmod 644 "$FX/libexec/biscuit-antenna"
run_wifi
not_on "helper not executable"

newcase; SCRIPT=$T/wifi-bias.start
fake_helper 'echo "antenna: something went wrong"; exit 1'
run_wifi
not_on "helper exits 1"
check "4: helper exits 1: its line logged" [ "$(wlogx "antenna: something went wrong")" = 1 ]

newcase; SCRIPT=$T/wifi-bias.start
fake_helper 'exit 0'
run_wifi
not_on "helper prints nothing"
check "4: helper prints nothing: said so" wlog "antenna: no answer from $FX/libexec/biscuit-antenna"

newcase; SCRIPT=$T/wifi-bias.start
fake_helper 'exec /bin/sleep 60'
: > "$FAKE/short_timeout"
run_wifi
not_on "helper hangs"
check "4: helper hangs: cut off by the timeout" [ "$CS" -lt 1500 ]

newcase; SCRIPT=$T/wifi-bias.start
fake_helper 'kill -9 $$'
run_wifi
not_on "helper killed"

newcase; SCRIPT=$T/wifi-bias.start
fake_helper 'echo "antenna: applied ab"'
run_wifi
not_on "a line that only starts like applied"

newcase; SCRIPT=$T/wifi-bias.start
fake_helper 'i=0; while [ $i -lt 30 ]; do printf "antenna: applied a"; i=$((i + 1)); done; echo'
run_wifi
not_on "a long line"
check "4: a long line: not logged whole" wlog "antenna: an answer too long to log"

newcase; SCRIPT=$T/wifi-bias.start
fake_helper 'printf "antenna: applied b (on trial)\nantenna: second line\n"'
run_wifi
check "4: applied b on trial, two lines: joins" joined
check "4: applied b on trial: the first line logged, not the second" sh -c \
	'grep -q "antenna: applied b (on trial)$" "$1" && ! grep -q "second line" "$1"' _ "$WLOG"
check "4: applied b on trial: the preference written" [ "$(wlogn "roam 5g bias: wrote")" = 1 ]

newcase; SCRIPT=$T/wifi-bias.start
: > "$FAKE/no_gpio"
run_wifi
not_on "gpio tools missing"
check "4: gpio tools missing: the helper's line" [ "$(wlogx "antenna: not selected (gpio tools missing)")" = 1 ]

newcase; SCRIPT=$T/wifi-bias.start
printf 'gpiochip0 [10005000.pinctrl] (155 lines)\n' > "$FAKE/detect"
run_wifi
not_on "no pin controller"
check "4: no pin controller: the helper's line" [ "$(wlogx "antenna: pin controller not found, switch left as found")" = 1 ]

newcase; SCRIPT=$T/wifi-bias.start
: > "$FAKE/fail_gpioset"
run_wifi
not_on "gpioset fails"
check "4: gpioset fails: the helper's line" [ "$(wlogx "antenna: not selected (gpioset failed, status 1)")" = 1 ]

newcase; SCRIPT=$T/wifi-bias.start
echo off > "$FX/persist/antenna"
run_wifi
not_on "the antenna off"
check "4: off: the helper's line, one gpioget" sh -c \
	'grep -q "antenna: not selected (off)$" "$1" && [ "$(grep -c "^gpioget " "$2")" = 1 ]' _ "$WLOG" "$FAKE/calls"

newcase; SCRIPT=$T/wifi-bias.start
echo b > "$FX/persist/antenna"
run_wifi
check "4: b saved: joins on b, the preference written" sh -c \
	'grep -q "antenna: applied b$" "$1" && grep -q "roam 5g bias: wrote" "$1"' _ "$WLOG"
check "4: b saved: the pads at B" file_is "$FAKE/levels" "85=0 86=1 "

# The real 20 s: a helper that hangs holds the start up no longer.
newcase
fake_helper 'exec /bin/sleep 60'
run_wifi
check "4: helper hangs, the real limit: joins" joined
check "4: helper hangs, the real limit: the start goes on within 25 s" [ "$CS" -lt 2500 ]

# --- 5. the preference: only with an antenna, only in its shape --------------
newcase
echo "-60,-70,-80,30,20,10" > "$FX/etc/biscuit/roam-5g-bias"
run_wifi
check "5: the override, ROAM_5G_BIAS empty: written (the measurement)" \
	wlog "roam 5g bias: wrote -60,-70,-80,30,20,10 ($FX/etc/biscuit/roam-5g-bias); the driver reads back -60,-70,-80,30,20,10"

newcase; SCRIPT=$T/wifi-bias.start
echo "-60,-70,-80,30,20,10" > "$FX/etc/biscuit/roam-5g-bias"
run_wifi
check "5: the override wins over ROAM_5G_BIAS" sh -c \
	'grep -q "roam 5g bias: wrote -60,-70,-80,30,20,10 " "$1" && ! grep -q "wrote -65" "$1"' _ "$WLOG"

newcase; SCRIPT=$T/wifi-bias.start
echo "-60,-80,-70,30,20,10" > "$FX/etc/biscuit/roam-5g-bias"
run_wifi
check "5: an override out of shape: not used, ROAM_5G_BIAS written" sh -c \
	'grep -q "roam-5g-bias is not R1,R2,R3,P1,P2,P3; not used" "$1" && grep -q "roam 5g bias: wrote -65,-72,-78,25,20,20 (ROAM_5G_BIAS)" "$1"' _ "$WLOG"

newcase
echo "garbage" > "$FX/etc/biscuit/roam-5g-bias"
run_wifi
check "5: an override out of shape, ROAM_5G_BIAS empty: nothing written" sh -c \
	'grep -q "not used" "$1" && ! grep -q "roam 5g bias: wrote" "$1"' _ "$WLOG"
check "5: roam_param untouched" roam_is_stock

newcase
sed 's#^ROAM_5G_BIAS=""$#ROAM_5G_BIAS="-65,-72,-78,25,20,256"#' "$T/wifi.start" > "$T/wifi-badbias.start"
SCRIPT=$T/wifi-badbias.start
run_wifi
check "5: ROAM_5G_BIAS out of shape: not written, said so" sh -c \
	'grep -q "roam 5g bias: ROAM_5G_BIAS is not R1,R2,R3,P1,P2,P3; not written" "$1"' _ "$WLOG"
check "5: ROAM_5G_BIAS out of shape: joins, roam_param untouched" sh -c \
	'grep -q "up: freq=" "$1" && [ "$(cat "$2")" = "$3" ]' _ "$WLOG" "$FX/proc/net/wlan/roam_param" "$STOCK_ROAM"

# The shape test, cut out of wifi.start and run under the shell being tested.
sed -n '/^bias_shape() {$/,/^}$/p' "$WIFI" > "$T/shape.sh"
cat >> "$T/shape.sh" <<'EOF'
bad=0
good=0
R="-30 -31 -45 -60 -67 -70 -78 -86 -99 -100"
P="0 7 20 255"
for r1 in $R; do for r2 in $R; do for r3 in $R; do
	[ "$r1" -gt "$r2" ] && [ "$r2" -gt "$r3" ] || continue
	for p1 in $P; do for p2 in $P; do for p3 in $P; do
		if bias_shape "$r1,$r2,$r3,$p1,$p2,$p3"; then good=$((good + 1)); else bad=$((bad + 1)); echo "refused: $r1,$r2,$r3,$p1,$p2,$p3"; fi
	done; done; done
done; done; done
echo "good=$good bad=$bad"
while IFS= read -r v; do
	bias_shape "$v" && echo "accepted: [$v]"
done <<'LIST'

-65,-72,-78,25,20
-65,-72,-78,25,20,20,20
-65,-65,-78,25,20,20
-72,-65,-78,25,20,20
-29,-40,-50,1,1,1
-60,-70,-101,1,1,1
-65,-72,-78,256,20,20
-65,-72,-78,25,20,1000
-65,-72,-78,025,20,20
-065,-72,-78,25,20,20
-65,-72,-78,-1,20,20
65,-72,-78,25,20,20
+65,-72,-78,25,20,20
 -65,-72,-78,25,20,20
-65, -72,-78,25,20,20
-65,-72,-78,25,20,20,
,-65,-72,-78,25,20,20
-65,,-72,-78,25,20,20
-65,-72,-78,,25,20
a,b,c,d,e,f
-65--72,-78,25,20,20
-0,-72,-78,25,20,20
-65,-72,-78,2.5,20,20
-65,-72,-78,25,20,20x
-1000000000000000000000,-72,-78,25,20,20
LIST
bias_shape "-65,-72,-78,25,20,20 " && echo "accepted: a trailing blank"
bias_shape "-65,-72,-78,25,20,20$(printf '\t')" && echo "accepted: a trailing tab"
bias_shape "-65,-72,-78,25,20,20
" && echo "accepted: a trailing newline"
EOF
$JOB_SH "$T/shape.sh" > "$T/shape.out" 2>&1
check "5: shape: every value of the right shape passes (7680 of a grid)" grep -qx "good=7680 bad=0" "$T/shape.out"
check "5: shape: every value out of shape is refused (29)" sh -c '! grep -q "^accepted" "$1"' _ "$T/shape.out"

# --- 6. no address or name in the lines this adds -------------------------------
cat "$T"/case*/var/log/wifi-start.log* 2>/dev/null | grep -E '^[0-9:]* (antenna|roam 5g bias):' > "$T/added-lines"
check "6: the antenna and preference lines were seen" [ -s "$T/added-lines" ]
check "6: none holds an address-shaped value or a network name" sh -c \
	'! grep -qE "([0-9]{1,3}\.){3}[0-9]{1,3}|([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}|HomeNet|home-pass" "$1"' _ "$T/added-lines"

# --- 7. the country the driver gets -------------------------------------------
# country_case REGION: a start with REGION saved ("-": none saved).
country_case() {
	newcase
	[ "$1" = - ] || printf '%s\n' "$1" > "$FX/persist/region"
	run_wifi
}
drv_is() { file_is "$FX/proc/net/wlan/country" "$1"; }
reg_is() { is "$(cat "$FAKE/reg" 2>/dev/null | tr '\n' ';')" "$1"; }

for r in - US; do
	country_case $r
	check "7: region $r: joins" joined
	check "7: region $r: the driver gets US" drv_is US
	check "7: region $r: the kernel is asked nothing, as before" absent "$FAKE/reg"
	check "7: region $r: logged, in its place" is "$(order)" "LAUPS"
done
# DE has a list of its own in the driver, NL gets the world list; the driver
# chooses, so both are written as they are.
for r in DE NL JP; do
	country_case $r
	check "7: region $r: joins" joined
	check "7: region $r: the driver gets it" drv_is $r
	check "7: region $r: the kernel has it before the driver, then the world rules and $r again" \
		reg_is "$r driver=;00 driver=$r;$r driver=$r;"
	check "7: region $r: logged once" [ "$(wlogx "regulatory domain set to $r")" = 1 ]
	check "7: region $r: before the supplicant" is "$(order)" "LAUPS"
done
for r in CA MX; do
	country_case $r
	check "7: region $r: joins" joined
	check "7: region $r: the driver keeps the US list" drv_is US
	check "7: region $r: the kernel ends on $r" reg_is "US driver=;00 driver=US;$r driver=US;"
	check "7: region $r: logged once" [ "$(wlogx "regulatory domain set to $r")" = 1 ]
done
# What set-up never writes: US, and nothing of it reaches a command or the log.
for r in "" de De DEU D 0 00 "D E" "DE
FR" 'DE; reboot' '$(reboot)' '[A-Z]' '*' "../x"; do
	newcase
	printf '%s\n' "$r" > "$FX/persist/region"
	run_wifi
	if joined && drv_is US && [ ! -e "$FAKE/reg" ] && [ "$(wlogx "regulatory domain set to US")" = 1 ]; then
		pass "7: a region file holding [$(printf '%s' "$r" | tr '\n' '|')]: US"
	else
		fail "7: a region file holding [$(printf '%s' "$r" | tr '\n' '|')]: US"
	fi
done

newcase
echo DE > "$FX/persist/region"
rm -f "$FAKE/join"
echo 5 > "$FAKE/iw_drop_at"
run_wifi
check "7b: the reload at the last attempt and the one at give-up were taken" sh -c \
	'grep -q "reloading driver" "$1" && grep -q "reloading so it can still be configured" "$1"' _ "$WLOG"
check "7b: the country after each of the three loads" is "$(order | sed 's/S//g')" "LAUPLAUPLAUP"
check "7b: given to the kernel and the driver each time" [ "$(grep -c '^00 driver=DE$' "$FAKE/reg")" = 3 ]

# The driver refuses the write: said so, and the start goes on.
newcase
echo DE > "$FX/persist/region"
rm -f "$FX/proc/net/wlan/country"
ln -s /dev/full "$FX/proc/net/wlan/country"
run_wifi
check "7c: a refused country: joins" joined
check "7c: logged as refused" [ "$(wlogx "regulatory domain: the driver refused DE")" = 1 ]
check "7c: not logged as set" nowlog "regulatory domain set to"
check "7c: the kernel still ends on DE" [ "$(tail -n 1 "$FAKE/reg")" = "DE driver=" ]
# No such file (another driver build): nothing is said, as before.
newcase
echo DE > "$FX/persist/region"
rm -f "$FX/proc/net/wlan/country"
run_wifi
check "7d: no country file: joins" joined
check "7d: nothing logged, nothing asked, no file made" sh -c \
	'! grep -q "regulatory domain" "$1" && [ ! -e "$2" ] && [ ! -e "$3" ]' _ "$WLOG" "$FAKE/reg" "$FX/proc/net/wlan/country"

echo
echo "$passes passed, $fails failed ($JOB_SH)"
[ "$fails" -eq 0 ] || exit 1
exit 0
