#!/bin/sh
# Host test of biscuit-hwreport, the hardware report collector: on a fake unit
# it prints each section, takes the light sensor's part from biscuit-als's log
# or probes 0x39 only when that is safe, prints the package feed and the public
# mirrors and of every other repository line only its number and kind, and
# prints nothing that identifies the unit or its owner. Not packaged.
#
#     dash tools/tests/test-hwreport.sh dash
#     busybox sh tools/tests/test-hwreport.sh "busybox sh"
#
# The argument is the shell the report runs under (sh by default). When it is
# busybox, the report also gets busybox's sed, grep, awk and the other tools it
# calls, as on the Echo. Needs a Linux host (or WSL); installs nothing.
#
# Each case builds a fake root (sysfs, /proc, logs, /boot, /etc/apk) and runs
# the real report on it through BISCUIT_HWREPORT_ROOT, with a PATH that holds
# only fakes (id, i2cget, iw, biscuit-boot-update, apk, rc-status,
# bluetoothctl, dmesg, uname, pgrep, timeout, and a sudo and a doas that
# leave a mark file)
# and the plain tools the report needs. The fake root is full of made-up
# values that look private (canaries); none may reach the output.
# Prints PASS or FAIL per case; exits 1 if any case failed.

HERE=$(cd "$(dirname "$0")" && pwd)
PKG=$HERE/../../device/testing/device-amazon-biscuit
# BISCUIT_TEST_HWREPORT runs the cases against another copy of the report.
REPORT=${BISCUIT_TEST_HWREPORT:-$PKG/biscuit-hwreport}
JOB_SH=${1:-sh}
[ -f "$REPORT" ] || { echo "no $REPORT" >&2; exit 2; }
[ "$(id -u)" = 0 ] && { echo "refusing to run as root" >&2; exit 2; }

# The published feed's host, as biscuit-persist writes the feed's line.
FEEDHOST=$(sed -n 's|^FEED_URL=https://\([^/]*\)/.*|\1|p' "$PKG/biscuit-persist.initd" | head -n 1)
[ -n "$FEEDHOST" ] || { echo "no FEED_URL in biscuit-persist.initd" >&2; exit 2; }

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
fails=0

# --- the plain tools --------------------------------------------------------
# Only these are on the report's PATH, besides the fakes: nothing of the host's
# own (its dmesg, its uname) can reach the output.
TOOLS="awk basename cat cut date grep head ls od readlink sed sha256sum sort tail timeout tr uniq wc"
mkdir -p "$T/tools"
case "$JOB_SH" in
busybox*)
	# By its path: a busybox shell answers "command -v busybox" with the
	# applet's bare name, and the fakes run under /bin/sh.
	BB=""
	for d in $(printf '%s' "$PATH" | tr ':' ' '); do
		[ -x "$d/busybox" ] && { BB=$d/busybox; break; }
	done
	[ -n "$BB" ] || { echo "no busybox" >&2; exit 2; }
	for t in $TOOLS; do ln -s "$BB" "$T/tools/$t"; done ;;
*)
	for t in $TOOLS; do
		p=$(command -v "$t") || { echo "no $t" >&2; exit 2; }
		ln -s "$p" "$T/tools/$t"
	done ;;
esac

# --- the fakes --------------------------------------------------------------
# Each logs its call to $FAKE/calls and answers from files in $FAKE.
mkdir -p "$T/fakes"
fake() {   # NAME (script on stdin)
	{ echo '#!/bin/sh'; echo "echo \"$1 \$*\" >> \"\$FAKE/calls\""; cat; } > "$T/fakes/$1"
	chmod +x "$T/fakes/$1"
}
fake id <<'EOF'
[ "${1:-}" = -u ] && { cat "$FAKE/uid"; exit 0; }
echo "uid=$(cat "$FAKE/uid")"
EOF
fake uname <<'EOF'
case ${1:-} in
-r) echo 7.0.0-rc6-test ;;
-m) echo aarch64 ;;
*) echo Linux ;;
esac
EOF
fake i2cget <<'EOF'
f=$FAKE/i2c-$4
if [ -f "$f" ]; then cat "$f"; exit 0; fi
echo "Error: Read failed" >&2
exit 1
EOF
fake iw <<'EOF'
printf 'global\ncountry ZZ: DFS-UNSET\n\t(2402 - 2482 @ 40), (N/A, 20), (N/A)\n'
EOF
fake biscuit-boot-update <<'EOF'
[ "${1:-}" = status ] || exit 2
[ -f "$FAKE/boot-status" ] && { cat "$FAKE/boot-status"; exit 1; }
printf '{"last_apply": null, "unsafe_reason": "", "held_reason": "", "ok": true, "available": "%s", "installed": "%s", "differs": false, "size": 9000000, "built": "2026-11-20 10:00"}\n' \
	0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef \
	0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
EOF
fake apk <<'EOF'
[ "${1:-}" = list ] && [ "${2:-}" = -I ] || exit 1
case $3 in
device-amazon-biscuit) v=6-r340 ;;
linux-amazon-biscuit) v=7.0.0_rc6-r247 ;;
python3) v=3.14.0-r0 ;;
bluez-alsa) exit 0 ;;
*) v=1.2.3-r0 ;;
esac
echo "$3-$v aarch64 {$3} (MIT) [installed]"
EOF
fake rc-status <<'EOF'
printf 'Runlevel: default\n sshd                [  started  ]\n biscuit-als         [  started 01:02:03 (0)  ]\n'
printf ' canary-svc-192.0.2.77-line\nDynamic Runlevel: needed/wanted\n'
EOF
fake bluetoothctl <<'EOF'
cat <<'EOT'
Controller 5A:11:22:33:44:55 (public)
	Manufacturer: 0x0046 (70)
	Version: 0x08 (4.2)
	Name: canary-host-7
	Alias: canary-host-7 Version 2
	Class: 0x00240414
	Powered: yes
	Roles: central
	Roles: peripheral
Advertising Features:
	ActiveInstances: 0x00 (0)
	SupportedInstances: 0x05 (5)
	MaxAdvLen: 31 (5a:11:22:33:44:77)
EOT
EOF
# pgrep finds a biscuit-als.py process when $FAKE/pgrep-match exists.
fake pgrep <<'EOF'
[ -f "$FAKE/pgrep-match" ]
EOF
# timeout logs its call and runs the command.
fake timeout <<'EOF'
shift
exec "$@"
EOF
fake dmesg <<'EOF'
cat "$FAKE/live-dmesg" 2>/dev/null
EOF
# The antenna switch's tools, for biscuit-antenna status: gpiodetect and
# gpioinfo answer; gpioget and gpioset would change the pads and must never
# be called (common() checks the mark).
fake gpiodetect <<'EOF'
echo "gpiochip0 [1000b000.pinctrl] (155 lines)"
EOF
fake gpioinfo <<'EOF'
printf 'gpiochip0 85\tunnamed\toutput consumer="biscuit-antenna"\n'
printf 'gpiochip0 86\tunnamed\toutput consumer="biscuit-antenna"\n'
EOF
for w in gpioget gpioset; do
	fake $w <<EOF
: > "\$FAKE/$w-called"
exit 1
EOF
done
for w in sudo doas; do
	fake $w <<EOF
: > "\$FAKE/$w-called"
exit 1
EOF
done

# --- the fake unit ------------------------------------------------------------
# Canaries: made-up values shaped like the private ones. Every one carries
# "canary" or is one of these addresses, so the output scan finds any of them.
MAC1=5a:11:22:33:44:55
MAC2=5A-66-77-88-99-AA
IP4=192.0.2.77
IP6A=2001:db8:77:0:0:0:0:5
IP6B=fe80::aa:bb
HEX32=deadbeefcafe0123deadbeefcafe0123

U=$T/unit
mkd() { mkdir -p "$U/$1"; }
# put PATH TEXT: TEXT is a printf format (\n, \t, \0 and octal \ddd; no %).
put() { mkdir -p "$(dirname "$U/$1")"; printf "$2" > "$U/$1"; }

# sysfs: I2C devices with their drivers, IIO, SPI, eMMC, Bluetooth, modules.
for drvname in tsl2583 tlv320adc3101 tlv320aic32x4 is31fl3236a fan53555 dough-fpga tsl2540x; do
	mkd sys/bus/i2c/drivers/$drvname
done
i2cdev() {   # BUS-ADDR NAME DRIVER
	put sys/bus/i2c/devices/$1/name "$2\n"
	ln -s ../../drivers/$3 "$U/sys/bus/i2c/devices/$1/driver"
}
i2cdev 0-0029 tsl2583 tsl2583
i2cdev 0-0018 tlv320adc3101 tlv320adc3101
i2cdev 2-0018 tlv320aic32x4 tlv320aic32x4
i2cdev 0-003f is31fl3236a is31fl3236a
i2cdev 1-0060 sym827 fan53555
put "sys/bus/iio/devices/iio:device1/name" "tsl2583\n"
mkd sys/bus/spi/devices/spi0.0
ln -s ../../../i2c/drivers/dough-fpga "$U/sys/bus/spi/devices/spi0.0/driver"
M=sys/block/mmcblk0/device
put $M/name "TEST01\n"; put $M/manfid "0x000099\n"; put $M/oemid "0x0100\n"
put $M/date "01/2020\n"; put $M/fwrev "0x01\n"; put $M/hwrev "0x0\n"; put $M/prv "0x1\n"
put $M/serial "0xcanary51\n"
put $M/cid "canary0cid00112233445566778899aa\n"
put sys/class/bluetooth/hci0/address "$MAC1\n"
mkd sys/module/wlan_drv_gen2
mkd sys/module/snd_soc_core

# /proc: cpuinfo with a serial line, the device tree and IDME, partitions.
put proc/cpuinfo "processor\t: 0\nCPU implementer\t: 0x41\nCPU architecture: 8\nCPU variant\t: 0x0\nCPU part\t: 0xd03\nCPU revision\t: 3\nSerial\t\t: canary000serial7\n"
put proc/device-tree/model "Test MT8163 board\0"
put proc/device-tree/compatible "amazon,biscuit\0mediatek,mt8163\0"
idme() { put "proc/device-tree/idme/$1/value" "$2"; }
idme device_type_id "TESTTYPE01\0"
idme product_name "test_product 192.0.2.78\0"
idme productid "0\0"
idme productid2 "20\0"
idme bootmode "1\0"
idme board_id "canaryboard00123\0"
idme alscal "canaryals1,2,3\0"
for i in 0 1 2 3 4 5 6; do idme miccal.$i "canarymic$i\0"; done
idme serial "CANARYSERIAL0077\0"
idme mac_addr "5a1122334455\0"
idme mac_sec "canarymacsec\0"
idme bt_mac_addr "5a6677889900\0"
idme unlock_code "canaryunlock\0"
idme manufacturing "canarymanufacturing\0"
idme wifi_mfg "canarywifimfg\0"
idme bt_mfg "canarybtmfg\0"
idme charger_det "canarycharger\0"
idme name "canary-host-7\0"
idme locale "canarylocale\0"
put proc/partitions "major minor  #blocks  name\n\n 179        0    3817472 mmcblk0\n 179        1       1024 mmcblk0p1\n 179        2    3500000 mmcblk0p2\n 179        8       4096 mmcblk0boot0\n 179       16       4096 mmcblk0boot1\n"
put proc/modules "snd_soc_core 1 0 - Live 0x0\nwlan_drv_gen2 1 0 - Live 0x0\n"
put proc/asound/cards " 0 [biscuit        ]: mt8163 - test-card\n                      test-card long name\n"
put proc/cmdline "console=ttyS0 androidboot.serialno=CANARYSERIAL0077 ramoops.mem_address=0x1 watchdog\n"
put proc/version "Linux version 7.0.0 (canary-builder@canary-buildhost) #1\n"

# Logs: the saved kernel log, the light sensor service, and two logs the
# report must never open.
DM="[    0.000000] Linux version 7.0.0 (canary-builder@canary-buildhost) #1 SMP
[    0.000000] Machine model: Test MT8163 board
[    0.000000] Kernel command line: console=ttyS0 androidboot.serialno=CANARYSERIAL0077 ramoops.mem_address=0x1 watchdog
[    1.000000] mt6323-regulator mt6323-regulator: Chip ID = 0x2023
[    2.000000] tsl2583 0-0029: tsl2583_probe: failed to read the chip ID register
[    3.000000] WMT: wmt_core: link $MAC1 at $IP4 key $HEX32
[    3.100000] mt8163-stp-bt: peer $IP6A and $IP6B and $MAC2
[    3.200000] WMT: STP TX fragment 1
[    3.300000] WMT: chip addr 5a1122334477 ready
[    3.400000] WMT: two runs 0123456789ab 0123456789ac end
[    3.500000] WMT: three runs aaaaaaaaaaa1,bbbbbbbbbbb2,ccccccccccc3 end
[    3.550000] WMT: four runs aaaaaaaaaaa1 bbbbbbbbbbb2 ccccccccccc3 ddddddddddd4 end
[    3.600000] 0123456789ad WMT: run at the start
[    3.700000] WMT: run at the end 0123456789ae
[    3.800000] WMT: 13 and 11 runs 0123456789abc 0123456789a kept
[    4.000000] watchdog: ssid canary-wifi-net seen
[    5.000000] ramoops: using 0x100000@0x1, ecc: 0
[    6.000000] ramoops: using 0x100000@0x1, ecc: 0
"
put var/log/dmesg "$DM"
put var/log/biscuit-voice-assistant.log "canary-voice-text\n"
put var/log/biscuit-setup.log "canary-setup-text\n"

# /etc: names the report must never read, os-release, the apk files.
put etc/hostname "canary-host-7\n"
put etc/wpa_supplicant/wpa_supplicant.conf "network={\n\tssid=\"canary-wifi-net\"\n\tpsk=\"canarypass\"\n}\n"
put etc/os-release "PRETTY_NAME=\"postmarketOS test\"\nVERSION_ID=v99.1\n"
put etc/apk/repositories "#https://canary-commented.example/alpine/x
https://canaryuser:secret@$FEEDHOST/biscuit-apk/edge
https://dl-cdn.alpinelinux.org/alpine/v3.22/main
   https://canary-mirror.example.lan/alpine/v3.22/community
http://mirror.postmarketos.org/postmarketos/master
@edge https://dl-cdn.alpinelinux.org/alpine/edge/testing
https://canary-mirror2.example.lan:8443/biscuit-apk/edge

/var/cache/local-test/repo
https://canary-q.example.lan/alpine/main?token=canarytok1
https://dl-cdn.alpinelinux.org/alpine/v3.22/community?token=canarytok2#frag
/home/canaryuser3/repo
/*
https://tok3val@fury3.example.org/acct3name/pkgs3/
http://q4host.example.org/alpine4/edge4/main?user=acct4name&key=tok4val#frag4part
/home/user5name/apk-local5/main
ftp://ftp6host.example.org/pub6dir/
@tag7name https://priv7.example.org/x/
http://mirror.nura.eco/postmarketos/main
https://dl-cdn.alpinelinux.org/alpine/v3.22/releases"
put etc/apk/world "device-amazon-biscuit\npython3~3.14\nbiscuit-test-app=6-r340\nalpine-base\n"
put usr/share/deviceinfo/deviceinfo "deviceinfo_name=\"canary-name\"\ndeviceinfo_initfs_compression=\"gzip\"\ndeviceinfo_initfs_extra_compression=\"zstd\"\n"

# /boot: gzip and zstd magic; firmware and an asset; one firmware file absent.
put boot/initramfs '\037\213\010\000rest'
put boot/initramfs-extra '\050\265\057\375rest'
put lib/firmware/WIFI_RAM_CODE "wifi firmware\n"
put lib/firmware/i2s_to_spi_v34.bin "fpga\n"
put lib/firmware/mediatek/ROMv2_lm_patch_1_0_hdr.bin "patch\n"
put opt/persist/biscuit/assets/speaker/EQ_50.cfg "eq\n"
mkd run

# The antenna switch: the real biscuit-antenna, its paths under the fake root,
# with its choice, this boot's record, the guard's count, its last line and
# the driver's roam values.
mkd usr/libexec
sed \
	-e 's#=/opt/persist/#=${BISCUIT_HWREPORT_ROOT}/opt/persist/#' \
	-e 's#=/run/#=${BISCUIT_HWREPORT_ROOT}/run/#' \
	-e 's#=/etc/wpa_supplicant/#=${BISCUIT_HWREPORT_ROOT}/etc/wpa_supplicant/#' \
	-e 's#^UPTIME=/proc/uptime$#UPTIME=${BISCUIT_HWREPORT_ROOT}/proc/uptime#' \
	-e 's#^ROAM_PARAM=/proc/net/wlan/roam_param$#ROAM_PARAM=${BISCUIT_HWREPORT_ROOT}/proc/net/wlan/roam_param#' \
	-e 's#^SELF=.*#SELF=${BISCUIT_HWREPORT_ROOT}/usr/libexec/biscuit-antenna#' \
	"$PKG/biscuit-antenna" > "$U/usr/libexec/biscuit-antenna"
chmod +x "$U/usr/libexec/biscuit-antenna"
if grep -E '^[A-Z_0-9]+=/(opt|run|etc|proc)/' "$U/usr/libexec/biscuit-antenna" >/dev/null; then
	echo "the biscuit-antenna copy still names a real path" >&2
	exit 2
fi
put opt/persist/antenna "b\n"
put opt/persist/antenna.starting "1\n"
put run/biscuit-antenna.state "choice=b\ntime=41\nchip=gpiochip0\npid=999999999\n"
put run/biscuit-antenna.last "antenna: applied b\n"
put proc/uptime "100.25 50.00\n"
put proc/net/wlan/roam_param "rssiRangeHi:-60\nrssiRangeMed:-67\nrssiRangeLo:-70\npref5GhzHi:20\npref5GhzMed:15\npref5GhzLow:3\nroaming_enable: true\n"

# --- harness ----------------------------------------------------------------

# new_case: a fresh copy of the unit and of the fakes, run as root by default.
new_case() {
	n=$((n + 1))
	C=$T/case$n
	FAKE=$C/fake
	mkdir -p "$FAKE"
	cp -R "$U" "$C/root"
	cp -R "$T/fakes" "$C/bin"
	echo 0 > "$FAKE/uid"
	printf '%s' "$DM" > "$FAKE/live-dmesg"
	errs=""
}
n=0

# The report's shell by its full path: the report's PATH holds no shell.
set -- $JOB_SH
SHBIN=$(command -v "$1") || { echo "no $1" >&2; exit 2; }
shift
SHARGS=$*

runsh() {   # ARGS... (to the shell under test, with the case's PATH and root)
	env -i PATH="$C/bin:$T/tools" FAKE="$FAKE" BISCUIT_HWREPORT_ROOT="$C/root" \
		"$SHBIN" $SHARGS "$@"
}

# A busybox built to run its own applets in preference to PATH (Ubuntu's, in
# WSL) would run the real id, uname, dmesg and i2cget; Alpine's, on the Echo
# and the build VM, does not. When the shell prefers applets the fakes are put
# in front of it as shell functions instead, and the report is sourced after
# them. A function cannot make "command -v" miss an applet, so the case with
# no i2cget is not run there.
WRAP=no
new_case
if [ "$(runsh -c 'command -v id; command -v uname; command -v dmesg; command -v i2cget' | tr '\n' ' ')" != \
	"$C/bin/id $C/bin/uname $C/bin/dmesg $C/bin/i2cget " ]; then
	case "$JOB_SH" in
	busybox*) ;;
	*) echo "the shell under test does not find the fakes first" >&2; exit 2 ;;
	esac
	WRAP=yes
	echo "note: $JOB_SH prefers its own applets; the fakes are shell functions here"
fi

report() {
	if [ "$WRAP" = yes ]; then
		# (A name with a hyphen cannot be a function here; none is an applet.)
		for f in "$C"/bin/*; do
			case "${f##*/}" in
			*-*) ;;
			*) echo "${f##*/}() { \"$f\" \"\$@\"; }" ;;
			esac
		done > "$C/fakefns.sh"
		runsh -c ". '$C/fakefns.sh'; . '$REPORT'" > "$C/out" 2> "$C/err"
	else
		runsh "$REPORT" > "$C/out" 2> "$C/err"
	fi
	echo $? > "$C/rc"
}

expect() {   # WHAT TEST...
	_what=$1
	shift
	"$@" || errs="$errs; $_what"
}
has() { grep -qF -- "$1" "$C/out"; }
lacks() { ! grep -qiF -- "$1" "$C/out"; }
line() { grep -qxF -- "$1" "$C/out"; }
called() { grep -q -- "^$1" "$FAKE/calls" 2>/dev/null; }
not_called() { ! called "$1"; }
calls_of() { grep -c -- "^$1" "$FAKE/calls" 2>/dev/null; }

# What every case checks: exit 0, nothing on stderr, no sudo or doas, and an
# output with no canary and nothing shaped like a private value.
common() {
	expect "exit 0" [ "$(cat "$C/rc")" = 0 ]
	expect "stderr empty" [ ! -s "$C/err" ]
	expect "end of report" line "end of report"
	expect "no sudo call" [ ! -e "$FAKE/sudo-called" ]
	expect "no doas call" [ ! -e "$FAKE/doas-called" ]
	expect "no gpioget call" [ ! -e "$FAKE/gpioget-called" ]
	expect "no gpioset call" [ ! -e "$FAKE/gpioset-called" ]
	expect "no canary" lacks canary
	expect "no secret" lacks secret
	expect "no serial value" lacks CANARYSERIAL0077
	expect "no MAC" sh -c '! grep -qE "([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}" "$1"' _ "$C/out"
	expect "no IPv4" sh -c '! grep -qE "[0-9]{1,3}(\.[0-9]{1,3}){3}" "$1"' _ "$C/out"
	expect "no IPv6" sh -c '! grep -qE "[0-9A-Fa-f]{1,4}(:[0-9A-Fa-f]{0,4}){3,7}|::" "$1"' _ "$C/out"
	expect "no IPv6 canary" lacks "$IP6B"
	expect "no 24-hex run" sh -c '! grep -qE "[0-9A-Fa-f]{24,}" "$1"' _ "$C/out"
	expect "no 12-hex run" sh -c '! grep -qE "(^|[^0-9A-Fa-f])[0-9A-Fa-f]{12}([^0-9A-Fa-f]|\$)" "$1"' _ "$C/out"
	expect "no UUID" sh -c '! grep -qE "[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}" "$1"' _ "$C/out"
	expect "no locale line" lacks locale
	expect "no banner line" lacks "Linux version"
	expect "no boot arguments" lacks "command line"
}

result() {   # NAME
	common
	if [ -z "$errs" ]; then
		echo "PASS $1"
	else
		echo "FAIL $1:${errs#;}"
		fails=$((fails + 1))
	fi
}

# --- the script's own text ---------------------------------------------------
new_case
for w in sudo doas voice setup cmdline hostname wpa_supplicant /proc/version \
	idme/serial mac_addr mac_sec unlock_code manufacturing wifi_mfg bt_mfg charger_det \
	device/serial device/cid /etc/hostname locale; do
	expect "script names $w" sh -c '! grep -qiF -- "$1" "$2"' _ "$w" "$REPORT"
done
expect "dash -n" dash -n "$REPORT"
expect "busybox sh -n" busybox sh -n "$REPORT"
if [ -z "$errs" ]; then
	echo "PASS script text: no sudo or doas, no voice or setup log, no unread key named; parses under dash and busybox sh"
else
	echo "FAIL script text:${errs#;}"
	fails=$((fails + 1))
fi

# --- root: every section -----------------------------------------------------
new_case
report
for s in software "soc and board" emmc "bound drivers" "light sensor part" radio firmware layout \
	"boot and update" "kernel log"; do
	expect "section $s" grep -q "^== $s" "$C/out"
done
expect "regdom in the header" grep -q '^#.*regulatory domain' "$C/out"
expect "no normal-user note" lacks "needs root"
expect "device package" line "device-amazon-biscuit-6-r340"
expect "kernel package" line "linux-amazon-biscuit-7.0.0_rc6-r247"
expect "absent package" line "bluez-alsa not installed"
expect "uname" line "kernel-release 7.0.0-rc6-test machine aarch64"
expect "os" line "os postmarketOS test"
expect "dt model" line "dt-model Test MT8163 board"
expect "cpu part" has "CPU part"
expect "idme model code" line "idme.device_type_id TESTTYPE01"
expect "idme productid2" line "idme.productid2 20"
expect "idme line scrubbed" line "idme.product_name test_product <ipv4>"
expect "board_id withheld" line "idme.board_id present, 16 characters (value withheld)"
expect "alscal withheld" line "idme.alscal present, 15 bytes (value withheld)"
expect "miccal.6 withheld" has "idme.miccal.6 present"
expect "pmic line" has "Chip ID = 0x2023"
expect "emmc name" line "mmc.name TEST01"
expect "emmc size" line "size-kib mmcblk0 3817472"
expect "als driver" line "i2c 0-0029 tsl2583 driver=tsl2583"
expect "regulator driver" line "i2c 1-0060 sym827 driver=fan53555"
expect "iio" line "iio iio:device1 tsl2583"
expect "spi driver" line "spi spi0.0 driver=dough-fpga"
expect "bt version" line "bt Version: 0x08 (4.2)"
expect "bt instances" line "bt SupportedInstances: 0x05 (5)"
expect "bt alias left out" lacks "Alias"
expect "bt line scrubbed" line "bt MaxAdvLen: 31 (<mac>)"
expect "bt under timeout" called "timeout 10 bluetoothctl show"
expect "wlan module" has "wlan_drv_gen2"
expect "regdom" line "regdom ZZ"
for l in "antenna.setting b" "antenna.setting_file ok" "antenna.applied b" "antenna.applied_at 41" \
	"antenna.chip gpiochip0" "antenna.holder ended" "antenna.held yes" "antenna.trial none" \
	"antenna.boot_count 1" "antenna.boot_limit 3" "antenna.tools ok" "antenna.last antenna: applied b" \
	"antenna.roam_5g -60,-67,-70,20,15,3"; do
	expect "$l" line "$l"
done
expect "antenna status under timeout" called "timeout 10 $C/root/usr/libexec/biscuit-antenna status"
expect "antenna: gpioinfo asked, read only" called "gpioinfo -c gpiochip0 85 86"
expect "firmware hash" sh -c 'grep -qE "^WIFI_RAM_CODE 14 [0-9a-f]{16}$" "$1"' _ "$C/out"
expect "firmware missing" line "mediatek/ROMv2_lm_patch_1_1_hdr.bin missing"
expect "asset" line "asset speaker/EQ_50.cfg 3"
expect "boot status" has 'boot-update-status {"last_apply": null'
expect "boot status ok" has '"ok": true'
expect "gzip" line "/boot/initramfs starts 1f8b0800 (gzip)"
expect "zstd" line "/boot/initramfs-extra starts 28b52ffd (zstd)"
expect "deviceinfo" line '/usr/share/deviceinfo/deviceinfo deviceinfo_initfs_extra_compression="zstd"'
expect "deviceinfo other key left out" lacks "deviceinfo_name"
expect "world pin" line "world-pin python3~3.14"
expect "world pin =" line "world-pin biscuit-test-app=6-r340"
expect "world unpinned left out" lacks "world-pin alpine-base"
expect "rc-status" line "rc sshd [ started ]"
expect "rc-status runlevel" line "rc Runlevel: default"
expect "rc-status odd line left out" lacks "svc"
expect "kernel log selection" has "tsl2583_probe: failed to read the chip ID register"
expect "kernel log scrub" has "link <mac> at <ipv4> key <hex>"
expect "kernel log ipv6 scrub" has "peer <ipv6> and <ipv6> and <mac>"
expect "kernel log 12-hex scrub" has "WMT: chip addr <hex> ready"
expect "two 12-hex runs one apart" has "WMT: two runs <hex> <hex> end"
expect "three 12-hex runs one apart" has "WMT: three runs <hex>,<hex>,<hex> end"
expect "four 12-hex runs one apart" has "WMT: four runs <hex> <hex> <hex> <hex> end"
expect "12-hex run at the line's start" grep -qE '^ *1 <hex> WMT: run at the start$' "$C/out"
expect "12-hex run at the line's end" grep -qE ' WMT: run at the end <hex>$' "$C/out"
expect "13-hex and 11-hex runs kept" has "WMT: 13 and 11 runs 0123456789abc 0123456789a kept"
expect "line in both logs counted once" grep -qE '^ *1 tsl2583 0-0029: tsl2583_probe' "$C/out"
expect "repeat at another time counted twice" grep -qE '^ *2 ramoops: using' "$C/out"
expect "kernel log filtered" lacks "STP TX"
expect "kernel log ssid line" lacks "seen"
expect "probe called once" [ "$(calls_of "i2cget")" = 1 ]
expect "probe register 0x92" called "i2cget -y 0 0x39 0x92 b"
expect "probe answer shown" has "als-probe 0x39 register 0x92 (TSL2540 ID, 0xe4): Error: Read failed"
expect "boot tool called" called "biscuit-boot-update status"
result "root: every section, values withheld where they identify the unit"

# --- repository lines ----------------------------------------------------------
# (the same run's output)
C=$T/case$n
errs=""
expect "feed printed" line "repository https://$FEEDHOST/biscuit-apk/edge"
expect "alpine printed" line "repository https://dl-cdn.alpinelinux.org/alpine/v3.22/main"
expect "tagged alpine printed" line "repository @edge https://dl-cdn.alpinelinux.org/alpine/edge/testing"
expect "pmos mirror printed" line "repository http://mirror.postmarketos.org/postmarketos/master"
expect "pmos mirror under its new name printed" line "repository http://mirror.nura.eco/postmarketos/main"
expect "private host as other" line "other repository line 4 (https)"
expect "feed on another host as other" line "other repository line 7 (https)"
expect "local path as other" line "other repository line 9 (path)"
expect "query left out" line "other repository line 10 (https)"
expect "query left out of a shown line" line "repository https://dl-cdn.alpinelinux.org/alpine/v3.22/community"
expect "home directory as other" line "other repository line 12 (path)"
expect "glob line as other" line "other repository line 13 (path)"
expect "token before the host, account in the path" line "other repository line 14 (https)"
expect "query and fragment" line "other repository line 15 (http)"
expect "path under a home directory" line "other repository line 16 (path)"
expect "another scheme" line "other repository line 17 (other)"
expect "tagged line as other" line "other repository line 18 (https)"
expect "last line without a newline" line "repository https://dl-cdn.alpinelinux.org/alpine/v3.22/releases"
expect "other lines: number and kind only" sh -c \
	'! grep "^other repository line" "$1" | grep -qvxE "other repository line [0-9]+ \((https|http|path|other)\)"' _ "$C/out"
expect "no ends part" lacks "ends "
for p in tok3val fury3 example.org acct3name pkgs3 q4host alpine4 edge4 user= acct4name key= tok4val \
	frag4part /home user5name apk-local5 ftp6host pub6dir tag7name priv7; do
	expect "no $p" lacks "$p"
done
expect "no token" lacks "token"
expect "no fragment" lacks "frag"
expect "commented line not counted as a repository" lacks "other repository line 1 "
expect "no user name" lacks "canaryuser"
expect "no private host" lacks "example.lan"
expect "no commented line" lacks "commented"
result "repository lines: feed without its password, public mirrors, every other line by its number and kind only"

# --- normal user -------------------------------------------------------------
new_case
echo 1000 > "$FAKE/uid"
chmod 000 "$C/root/var/log/dmesg" "$C/root/lib/firmware/WIFI_RAM_CODE" "$C/root/boot/initramfs-extra" \
	"$C/root/proc/device-tree/idme/board_id/value" "$C/root/proc/device-tree/idme/alscal/value" \
	"$C/root/sys/block/mmcblk0/device/name" "$C/root/proc/device-tree/idme/device_type_id/value"
: > "$FAKE/live-dmesg"
report
expect "user note" has "Run as a normal user"
expect "probe needs root" line "als-probe: needs root"
expect "boot status needs root" line "boot-update-status: needs root"
expect "rc-status needs root" line "rc-status: needs root"
expect "dmesg needs root" has "/var/log/dmesg: needs root"
expect "unreadable boot file" line "/boot/initramfs-extra: needs root"
expect "unreadable firmware" line "WIFI_RAM_CODE not readable"
expect "unreadable board_id" line "idme.board_id not readable"
expect "unreadable alscal" line "idme.alscal present, ? bytes (value withheld)"
expect "unreadable emmc attribute" line "mmc.name ?"
expect "unreadable idme model key" line "idme.device_type_id ?"
expect "readable parts still printed" line "i2c 0-0029 tsl2583 driver=tsl2583"
expect "i2cget never called" not_called i2cget
expect "boot tool never called" not_called biscuit-boot-update
expect "rc-status never called" not_called rc-status
result "normal user: root parts say so, unreadable files do not stop it, i2cget never called"
chmod -R u+rwX "$C/root"

# --- light sensor: when the probe does not run --------------------------------
new_case
mkdir -p "$C/root/sys/bus/i2c/devices/0-0039"
printf 'tsl2540\n' > "$C/root/sys/bus/i2c/devices/0-0039/name"
ln -s ../../drivers/tsl2540x "$C/root/sys/bus/i2c/devices/0-0039/driver"
report
expect "why" line "als-probe not run: driver tsl2540x is bound at 0-0039"
expect "no probe" not_called i2cget
result "a driver bound at 0x39: no probe"

if [ "$WRAP" = yes ]; then
	echo "SKIP i2cget missing: $JOB_SH has its own i2cget applet"
else
	new_case
	rm "$C/bin/i2cget"
	report
	expect "why" line "als-probe not run: i2cget not available"
	result "i2cget missing: says so, no error"
fi

new_case
printf 'biscuit-als: TSL2584TSV (tsl2583), gain 16, 200 ms (stock settings)\nbiscuit-als: sensor read failed\nbiscuit-als: TSL2540 rev 0x61 at 0x39, gain 4, 100 ms (stock settings)\nbiscuit-als: sensor read failed\n' \
	> "$C/root/var/log/biscuit-als.log"
mkdir -p "$C/root/proc/4242"
echo 4242 > "$C/root/run/biscuit-als.pid"
report
expect "last start line" line "als-log-start TSL2540 rev 0x61 at 0x39, gain 4, 100 ms (the last start line in the biscuit-als log, maybe from an earlier boot)"
expect "earlier part left out" lacks "TSL2584TSV"
expect "why" line "als-probe not run: biscuit-als has logged a start line"
expect "no probe" not_called i2cget
result "part logged by biscuit-als: its last start line, no probe"

new_case
printf 'biscuit-als: sensor at gain 16, 200 ms (stock settings)\nbiscuit-als: sensor read failed\n' \
	> "$C/root/var/log/biscuit-als.log"
report
expect "start line" line "als-log-start sensor at gain 16, 200 ms (the last start line in the biscuit-als log, maybe from an earlier boot)"
expect "not called a part" lacks "als-part"
expect "why" line "als-probe not run: biscuit-als has logged a start line"
expect "no probe" not_called i2cget
result "start line in the format that names no part: shown as a start line, no probe"

new_case
printf 'biscuit-als: sensor read failed\n' > "$C/root/var/log/biscuit-als.log"
mkdir -p "$C/root/proc/4242"
echo 4242 > "$C/root/run/biscuit-als.pid"
report
expect "why" line "als-probe not run: biscuit-als is running"
expect "no start line" lacks "als-log-start"
expect "no probe" not_called i2cget
result "biscuit-als running with nothing logged: no probe"

new_case
: > "$C/root/run/biscuit-als.pid"
report
expect "why" line "als-probe not run: biscuit-als is running"
expect "no probe" not_called i2cget
result "biscuit-als pidfile without a pid: counted as running, no probe"

new_case
: > "$FAKE/pgrep-match"
report
expect "why" line "als-probe not run: biscuit-als is running"
expect "pgrep asked" called "pgrep -f biscuit-als"
expect "no probe" not_called i2cget
result "biscuit-als.py run by hand, no pidfile: counted as running, no probe"

# --- boot image status with an error ------------------------------------------
new_case
printf '%s\n' '{"ok": false, "error": "pmos_root_uuid is 01234567-89ab-cdef-0123-456789abcdef, but / is 76543210-fedc-ba98-7654-3210FEDCBA98", "last_apply": {"damaged": {"error": "pmos_boot_uuid is 0a1b2c3d-0000-1111-2222-333344445555, but /boot is None"}}}' \
	'second status line, never shown' > "$FAKE/boot-status"
report
expect "error words kept" has '"error": "pmos_root_uuid is <uuid>, but / is <uuid>"'
expect "damaged error scrubbed" has 'pmos_boot_uuid is <uuid>, but /boot is None'
expect "first line only" lacks "second status line"
result "boot image status with an error: UUIDs blanked, first line only"

# --- light sensor: the probe ---------------------------------------------------
new_case
echo 4242 > "$C/root/run/biscuit-als.pid"
echo 0xe4 > "$FAKE/i2c-0x92"
echo 0x61 > "$FAKE/i2c-0x91"
report
expect "id" line "als-probe 0x39 register 0x92 (TSL2540 ID, 0xe4): 0xe4"
expect "revision" line "als-probe 0x39 register 0x91 (TSL2540 revision, 0x61): 0x61"
expect "two reads" [ "$(calls_of i2cget)" = 2 ]
expect "read 0x92" called "i2cget -y 0 0x39 0x92 b"
expect "read 0x91" called "i2cget -y 0 0x39 0x91 b"
result "probe answering 0xe4 (stale pidfile): ID and revision read, one byte each"

# --- the antenna switch ---------------------------------------------------------
new_case
printf 'id=100.42\nchoice=a\nprevious=b\ndeadline=190\n' > "$C/root/run/biscuit-antenna.trial"
printf 'antenna: trying a for 90 s; back to b unless kept\n' > "$C/root/run/biscuit-antenna.last"
report
expect "trial" line "antenna.trial a"
expect "trial previous" line "antenna.trial_previous b"
expect "trial left" line "antenna.trial_left 90"
expect "last line with a semicolon" line "antenna.last antenna: trying a for 90 s; back to b unless kept"
result "antenna on trial: the trial, its way back and the time left"

new_case
printf 'auto\n' > "$C/root/opt/persist/antenna"
printf 'antenna: applied a (automatic)\n' > "$C/root/run/biscuit-antenna.last"
printf 'state=stopped\nantenna=a\nsignal=-73\nhold=sound\nlooks=4\nchanges=2\nresult=lost\nresult_at=60\nlost=3\n' \
	> "$C/root/run/biscuit-antenna.auto"
report
expect "setting" line "antenna.setting auto"
for l in "antenna.auto stopped" "antenna.auto_signal -73" "antenna.auto_hold sound" "antenna.auto_looks 4" \
	"antenna.auto_changes 2" "antenna.auto_lost 3" "antenna.auto_result lost" \
	"antenna.last antenna: applied a (automatic)"; do
	expect "$l" line "$l"
done
result "antenna, automatic: its state, signal, counts and last result"

new_case
rm "$C/bin/gpiodetect" "$C/bin/gpioinfo" "$C/bin/gpioget" "$C/bin/gpioset"
rm "$C/root/run/biscuit-antenna.state"
printf 'antenna: not selected (gpio tools missing)\n' > "$C/root/run/biscuit-antenna.last"
report
expect "tools missing" line "antenna.tools missing"
expect "its line" line "antenna.last antenna: not selected (gpio tools missing)"
expect "nothing applied" line "antenna.applied none"
expect "held unknown" line "antenna.held unknown"
result "antenna: gpio tools missing, as the helper says it"

new_case
printf 'antenna: joined canary-wifi-net at %s\n' "$IP4" > "$C/root/run/biscuit-antenna.last"
printf 'choice=b\ntime=41\nchip=gpiochip0canary\npid=1\n' > "$C/root/run/biscuit-antenna.state"
printf 'rssiRangeHi:-60\nrssiRangeMed:-67\n' > "$C/root/proc/net/wlan/roam_param"
report
expect "last line out of the helper's words withheld" line "antenna.last (unexpected value withheld)"
expect "chip out of shape withheld" line "antenna.chip (unexpected value withheld)"
expect "roam values short: unreadable" line "antenna.roam_5g unreadable"
result "antenna: a last line or a record that is not the helper's is withheld"

new_case
cat > "$C/root/usr/libexec/biscuit-antenna" <<EOF
#!/bin/sh
printf 'setting=canary\nssid=canary-wifi-net\nnetwork=canary-wifi-net\nroam_5g=1,2,3\nboot_count=12a\nheld=maybe\ntrial_left=99999999999\n'
printf 'auto=canary\nauto_hold=canary\nauto_result=canary\nauto_signal=73\nauto_lost=x\nauto_ap=canary\n'
printf 'last=antenna: applied a $MAC1\nroam_5g=-60,-67,-70,20,15,3 $IP4\nlast=\n'
EOF
report
expect "setting withheld" line "antenna.setting (unexpected value withheld)"
expect "unknown keys left out" sh -c '! grep -qE "^antenna\.(ssid|network)" "$1"' _ "$C/out"
expect "roam short withheld" grep -qx "antenna.roam_5g (unexpected value withheld)" "$C/out"
expect "count withheld" line "antenna.boot_count (unexpected value withheld)"
expect "held withheld" line "antenna.held (unexpected value withheld)"
expect "long number withheld" line "antenna.trial_left (unexpected value withheld)"
for k in auto auto_hold auto_result auto_signal auto_lost; do
	expect "$k withheld" line "antenna.$k (unexpected value withheld)"
done
expect "an unknown key of the automatic choice left out" sh -c '! grep -q "^antenna\.auto_ap" "$1"' _ "$C/out"
expect "address in the last line withheld" sh -c \
	'[ "$(grep -c "^antenna.last (unexpected value withheld)$" "$1")" = 1 ] && grep -qx "antenna.last none" "$1"' _ "$C/out"
result "antenna: a status with other keys and odd values: allow-listed, withheld"

new_case
rm "$C/root/usr/libexec/biscuit-antenna"
report
expect "not available" line "antenna: biscuit-antenna not available"
result "antenna: helper missing, says so"

new_case
printf '#!/bin/sh\nexit 1\n' > "$C/root/usr/libexec/biscuit-antenna"
report
expect "no answer" line "antenna: no answer from biscuit-antenna status"
result "antenna: helper silent, says so"

rm -rf "$T"
trap - EXIT
if [ $fails -gt 0 ]; then
	echo "$fails case(s) failed"
	exit 1
fi
echo "all cases passed"
