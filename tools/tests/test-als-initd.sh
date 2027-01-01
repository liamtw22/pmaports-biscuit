#!/bin/sh
# Host test of the start check in biscuit-als.initd: what start_pre() says and
# returns for each mix of the light sensor's two possible parts. Not packaged.
#
#     dash tools/tests/test-als-initd.sh dash
#     busybox sh tools/tests/test-als-initd.sh "busybox sh"
#
# The argument is the shell the init script is read by. Needs a Linux host (or
# WSL); installs nothing; refuses to run as root. ALS_INITD=<path> runs the
# cases against another copy of the init script (for example the 6-r340 one).
#
# The installed script has its paths written in (/usr/bin/biscuit-als.py,
# /sys/bus/iio/devices/iio:device1, /dev/i2c-0), so the test reads a copy made
# by sed that swaps those three for paths in a temporary tree; the real ones are
# never looked at. ewarn and eerror are stubs that write to a file, and
# start_pre() is called after the copy has been sourced. The cases:
#   the IIO directory only              no warning
#   the I2C device only                 no warning
#   both                                no warning
#   neither                             one warning, and the start goes on
#   the service script missing          an error and a failed start
# Prints PASS or FAIL per check; exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
PKG=$HERE/../../device/testing/device-amazon-biscuit
INITD=${ALS_INITD:-$PKG/biscuit-als.initd}
[ -f "$INITD" ] || { echo "no $INITD" >&2; exit 2; }
[ "$(id -u)" = 0 ] && { echo "refusing to run as root" >&2; exit 2; }
SH=${1:-sh}

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
trap 'exit 130' INT TERM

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
sed -e "s|/usr/bin/biscuit-als.py|$T/bin/biscuit-als.py|g" \
	-e "s|/sys/bus/iio/devices/iio:device1|$T/iio|g" \
	-e "s|/dev/i2c-0|$T/i2c-0|g" "$INITD" > "$T/initd"

# What the script does with its paths is only tested if none of the real ones
# is left in the copy.
no_real_paths() {
	! grep -e '/usr/bin/biscuit-als.py' -e '/sys/bus/iio' -e '/dev/i2c-0' \
		"$T/initd" >/dev/null
}
check "no installed path is left in the copy" no_real_paths

# The runner the shell under test reads: stubs, the copy, then the check.
cat > "$T/run.sh" <<EOF
ewarn() { echo "WARN: \$*" >> "$T/out"; }
eerror() { echo "ERROR: \$*" >> "$T/out"; }
. "$T/initd"
start_pre
echo "rc=\$?" >> "$T/out"
EOF

# Syntax, in the shell under test, of the script as shipped and of the copy.
syntax_ok() { $SH -n "$1"; }
check "the init script reads in $SH" syntax_ok "$INITD"
check "the moved copy reads in $SH" syntax_ok "$T/initd"

fresh() {
	rm -rf "$T/iio" "$T/i2c-0" "$T/bin" "$T/out"
	mkdir "$T/bin"
	: > "$T/bin/biscuit-als.py"
	: > "$T/out"
}
run() { $SH "$T/run.sh" 2>"$T/err"; }
count() { grep -c "^$1" "$T/out"; }
has() { grep -q "$1" "$T/out"; }
none_of() { [ "$(count "$1")" = 0 ]; }
one_of() { [ "$(count "$1")" = 1 ]; }
returned() { has "^rc=$1\$"; }

fresh
mkdir "$T/iio"
run
check "IIO directory only: no warning" none_of WARN
check "IIO directory only: no error" none_of ERROR
check "IIO directory only: start goes on" returned 0

fresh
: > "$T/i2c-0"
run
check "I2C device only: no warning" none_of WARN
check "I2C device only: no error" none_of ERROR
check "I2C device only: start goes on" returned 0

fresh
mkdir "$T/iio"
: > "$T/i2c-0"
run
check "both: no warning" none_of WARN
check "both: start goes on" returned 0

fresh
run
check "neither: one warning" one_of WARN
check "neither: it says the service will exit" has "WARN:.*biscuit-als will exit"
check "neither: no error" none_of ERROR
check "neither: start goes on" returned 0

fresh
rm -f "$T/bin/biscuit-als.py"
mkdir "$T/iio"
run
check "script missing: an error" one_of ERROR
check "script missing: it names the script" has "ERROR: biscuit-als.py is not installed"
check "script missing: no warning" none_of WARN
check "script missing: start fails" returned 1

[ "$FAILED" = 0 ] && echo "all checks passed" || echo "SOME CHECKS FAILED"
exit "$FAILED"
