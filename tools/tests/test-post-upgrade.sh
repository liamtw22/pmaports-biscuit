#!/bin/sh
# Host test of device-amazon-biscuit.post-upgrade, the script apk runs after
# every update of the core package: its removal of the Bluetooth proxy's old
# mDNS record (CS12), and that the script still ends with status 0. Not
# packaged.
#
#     dash tools/tests/test-post-upgrade.sh dash
#     busybox sh tools/tests/test-post-upgrade.sh "busybox sh"
#
# The argument is the shell the script runs under (apk runs it with /bin/sh,
# busybox ash on the Echo). Needs a Linux host (or WSL); installs nothing;
# refuses to run as root. POST_UPGRADE=<path> runs the cases against another
# copy of the script (for example the 81db8a8 one, which keeps the record).
#
# The script names its system paths in full (/etc/..., /var/log/apk.log,
# /run/openrc/softlevel, /usr/bin/biscuit-import-assets), so the test runs a
# copy made by sed that moves each of them under a temporary root; the real
# ones are never looked at. rc-update and rc-service are stubs first in PATH
# that only note their arguments. The cases:
#   v1.0.x's record, with a changed port      removed, status 0
#   a record the proxy wrote itself           removed, status 0
#   no record                                 status 0
#   no avahi folder at all                    status 0
#   a folder where the record would be        left, status 0
#   a record in a folder it cannot change     left, status 0
# In every case: another service file in the folder stays, nothing is written
# to stderr, and the script gets to its end. TMPDIR must not be under /etc,
# /var, /run or /usr (the check for paths left unmoved would trip).
# Prints PASS or FAIL per check; exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
PKG=$HERE/../../device/testing/device-amazon-biscuit
SCRIPT=${POST_UPGRADE:-$PKG/device-amazon-biscuit.post-upgrade}
[ -f "$SCRIPT" ] || { echo "no $SCRIPT" >&2; exit 2; }
[ "$(id -u)" = 0 ] && { echo "refusing to run as root" >&2; exit 2; }
SH=${1:-sh}

T=$(mktemp -d)
case "$T" in
/etc/*|/var/*|/run/*|/usr/*) echo "TMPDIR is under a system path: $T" >&2; rm -rf "$T"; exit 2 ;;
esac
trap 'chmod -R u+w "$T" 2>/dev/null; rm -rf "$T"' EXIT
trap 'exit 130' INT TERM
R=$T/root
REC=$R/etc/avahi/services/biscuit-btproxy.service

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

# The copy with its paths moved.
sed -e "s|/etc/|$R/etc/|g" \
	-e "s|/var/log/apk.log|$R/var/log/apk.log|g" \
	-e "s|/run/openrc/softlevel|$R/run/openrc/softlevel|g" \
	-e "s|/usr/bin/biscuit-import-assets|$R/usr/bin/biscuit-import-assets|g" \
	"$SCRIPT" > "$T/post-upgrade"

# Outside comments, no system path is left that is not under the root.
no_real_paths() {
	! grep -v '^[[:space:]]*#' "$T/post-upgrade" |
		grep -E "(^|[ \"'=])/(etc|var|run|usr)/" >/dev/null
}
check "no installed path is left in the copy" no_real_paths

syntax_ok() { $SH -n "$1"; }
check "the script reads in $SH" syntax_ok "$SCRIPT"
check "the moved copy reads in $SH" syntax_ok "$T/post-upgrade"

# The stubs. rc-service is reached only on a running system, which the root
# is not (no softlevel file); it is here in case.
mkdir -p "$T/bin"
for _c in rc-update rc-service; do
	printf '#!/bin/sh\necho "%s $*" >> "%s/calls"\nexit 0\n' "$_c" "$T" > "$T/bin/$_c"
	chmod 755 "$T/bin/$_c"
done
stubs_first() { [ "$(PATH="$T/bin:$PATH" command -v rc-update)" = "$T/bin/rc-update" ]; }
check "the rc-update stub comes first in PATH" stubs_first

OLD_RECORD='<?xml version="1.0" standalone='"'"'no'"'"'?>
<!DOCTYPE service-group SYSTEM "avahi-service.dtd">
<service-group>
  <name replace-wildcards="yes">%h Bluetooth Proxy</name>
  <service>
    <type>_esphomelib._tcp</type>
    <port>6055</port>
  </service>
</service-group>'

NEW_RECORD='<?xml version="1.0" standalone='"'"'no'"'"'?>
<!DOCTYPE service-group SYSTEM "avahi-service.dtd">
<!-- Written by biscuit-btproxy, removed while it is off. -->
<service-group>
  <name replace-wildcards="yes">%h Bluetooth Proxy</name>
  <service>
    <type>_esphomelib._tcp</type>
    <port>6054</port>
    <txt-record>version=2026.5.1</txt-record>
    <txt-record>mac=020000000001</txt-record>
    <txt-record>friendly_name=test-echo Bluetooth Proxy</txt-record>
    <txt-record>network=wifi</txt-record>
  </service>
</service-group>'

# fresh: a root with a host name (every Echo has one; the script reads it
# under set -e), the avahi folder and another service in it.
fresh() {
	chmod -R u+w "$R" 2>/dev/null
	rm -rf "$R" "$T/out" "$T/err" "$T/calls"
	mkdir -p "$R/etc/avahi/services" "$R/var/log" "$R/run"
	echo test-echo > "$R/etc/hostname"
	echo '<service-group/>' > "$R/etc/avahi/services/other.service"
}

# run: the copy, as apk runs it (new and old version as arguments).
run() {
	PATH="$T/bin:$PATH" $SH "$T/post-upgrade" 6-r353 6-r341 > "$T/out" 2> "$T/err"
	echo $? > "$T/rc"
}

status_0() { [ "$(cat "$T/rc")" = 0 ]; }
quiet() { [ ! -s "$T/err" ]; }
no_record() { [ ! -e "$REC" ]; }
other_kept() { [ -f "$R/etc/avahi/services/other.service" ]; }
# The rc-update calls are the script's last commands before the record's
# section that run in every root, so they show it went on past the
# Bluetooth and rc.conf sections.
reached_rc_update() { grep -q '^rc-update -u' "$T/calls" 2>/dev/null; }

common() {
	check "$1: status 0" status_0
	check "$1: nothing on stderr" quiet
	check "$1: the script went on to its rc-update calls" reached_rc_update
}

fresh
printf '%s\n' "$OLD_RECORD" > "$REC"
run
common "v1.0.x's record"
check "v1.0.x's record (port changed to 6055): removed" no_record
check "v1.0.x's record: the other service file stays" other_kept

fresh
printf '%s\n' "$NEW_RECORD" > "$REC"
run
common "the proxy's own record"
check "the proxy's own record: removed (the proxy writes it again at its next start)" no_record
check "the proxy's own record: the other service file stays" other_kept

fresh
run
common "no record"
check "no record: still none" no_record
check "no record: the other service file stays" other_kept

fresh
rm -rf "$R/etc/avahi"
run
common "no avahi folder"
no_folder_made() { [ ! -e "$R/etc/avahi" ]; }
check "no avahi folder: none made" no_folder_made

fresh
mkdir "$REC"
: > "$REC/x"
run
common "a folder at the record's path"
folder_left() { [ -d "$REC" ] && [ -f "$REC/x" ]; }
check "a folder at the record's path: left as it was" folder_left

fresh
printf '%s\n' "$OLD_RECORD" > "$REC"
chmod 555 "$R/etc/avahi/services"
run
chmod 755 "$R/etc/avahi/services"
common "a folder it cannot change"
record_left() { [ -f "$REC" ]; }
check "a folder it cannot change: the record is left" record_left

if [ "$FAILED" = 0 ]; then
	echo "all post-upgrade checks passed ($SH)"
else
	echo "SOME post-upgrade CHECKS FAILED ($SH)"
fi
exit "$FAILED"
