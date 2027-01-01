#!/bin/sh
# Host test of the start check in biscuit-sendspin.initd: what start_pre() puts
# on the command line for the stream format (N-2) and for the server address
# (N-3 and the tightened pattern), whatever the two files in /opt/persist/sendspin
# and the conf.d values say. Not packaged.
#
#     dash tools/tests/test-sendspin-initd.sh dash
#     busybox sh tools/tests/test-sendspin-initd.sh "busybox sh"
#
# The argument is the shell the init script is read by. Needs a Linux host (or
# WSL); installs nothing; refuses to run as root; never runs sudo. SENDSPIN_INITD=<path>
# runs the cases against another copy of the init script.
#
# The installed script has its paths written in (/opt/persist/sendspin, /run/...,
# /usr/bin/biscuit-sendspin-server), so the test reads a copy made by sed that
# swaps them for paths in a temporary tree; the real ones are never looked at.
# checkpath, ewarn, einfo, eerror and sleep are stubs (OpenRC supplies the first
# four); the server finder is a stub that prints a URL from a file. start_pre() is
# called after the copy has been sourced, and the command_args it leaves and the
# warnings it wrote are what the cases look at. Values are synthetic. Output
# prints counts and PASS/FAIL lines, never the text under test.
# Prints PASS or FAIL per check; exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
PKG=$HERE/../../device/testing/device-amazon-biscuit
INITD=${SENDSPIN_INITD:-$PKG/biscuit-sendspin.initd}
[ -f "$INITD" ] || { echo "no $INITD" >&2; exit 2; }
[ "$(id -u)" = 0 ] && { echo "refusing to run as root" >&2; exit 2; }
SH=${1:-sh}

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
trap 'exit 130' INT TERM

FAILED=0
NCHECK=0
check() {
	# check DESCRIPTION CONDITION-COMMAND...
	_d=$1
	shift
	NCHECK=$((NCHECK + 1))
	if "$@"; then
		echo "PASS: $_d"
	else
		echo "FAIL: $_d"
		FAILED=1
	fi
}

P=$T/persist
R=$T/run
sed -e "s|/opt/persist/sendspin|$P|g" \
	-e "s|/run/biscuit-sendspin|$R|g" \
	-e "s|/usr/bin/biscuit-sendspin-server|$T/bin/server|g" \
	-e "s|/run/pipewire/pulse/native|$T/no-socket|g" \
	-e "s|/var/log/sendspin.log|$T/log|g" "$INITD" > "$T/initd"

no_real_paths() {
	! grep -e '/opt/persist/sendspin' -e '/run/biscuit-sendspin' \
		-e '/usr/bin/biscuit-sendspin-server' -e '/run/pipewire/pulse/native' \
		-e '/var/log/sendspin.log' "$T/initd" >/dev/null
}
check "no installed path is left in the copy" no_real_paths

# No eval anywhere in the script (a comment may say the word).
no_eval() { ! grep -v '^[[:space:]]*#' "$INITD" | grep -w eval >/dev/null; }
check "the init script never calls eval" no_eval

syntax_ok() { $SH -n "$1"; }
check "the init script reads in $SH" syntax_ok "$INITD"
check "the moved copy reads in $SH" syntax_ok "$T/initd"

mkdir "$T/bin"
# The server finder: prints the contents of $T/found (nothing if absent) and
# records that it was asked.
cat > "$T/bin/server" <<EOF
#!/bin/sh
echo asked >> "$T/asked"
cat "$T/found" 2>/dev/null
[ -s "$T/found" ]
EOF
chmod +x "$T/bin/server"

# The runner the shell under test reads: stubs, the hand-set values of the
# case ($T/pre, sourced first like conf.d), the copy, start_pre, then what it
# left.
cat > "$T/run.sh" <<EOF
ewarn() {
	# The wait for the PipeWire socket always ends in its own warning here
	# (no socket in the test tree); it is not what the cases count.
	case "\$*" in
	"pipewire-pulse socket"*) return 0 ;;
	esac
	echo "WARN" >> "$T/warn"
}
einfo() { echo "INFO: \$*" >> "$T/info"; }
eerror() { echo "ERROR" >> "$T/warn"; }
sleep() { :; }
checkpath() {
	for _a; do _last=\$_a; done
	case "\$1" in
	-d) mkdir -p "\$_last" ;;
	-f) : >> "\$_last" ;;
	esac
}
. "$T/pre"
. "$T/initd"
start_pre
echo "rc=\$?" >> "$T/rc"
printf '%s\n' "\$command_args" > "$T/args"
EOF

fresh() {
	rm -rf "$P" "$R" "$T/warn" "$T/info" "$T/rc" "$T/args" "$T/asked" "$T/found" "$T/pre"
	mkdir -p "$P"
	: > "$T/pre"
	: > "$T/warn"
}
run() { $SH "$T/run.sh" 2>"$T/err"; }
nwarn() { grep -c '^WARN' "$T/warn"; }
warned() { [ "$(nwarn)" = "$1" ]; }
# How many times a word is on the command line (whole words).
nargs() { tr ' ' '\n' < "$T/args" | grep -c -x -e "$1"; }
fmt_is() {
	# fmt_is VALUE: --audio-format is on the line once, followed by VALUE.
	[ "$(nargs --audio-format)" = 1 ] && grep -q -e " --audio-format $1\$" -e " --audio-format $1 " "$T/args"
}
no_fmt() { [ "$(nargs --audio-format)" = 0 ]; }
url_is() { [ "$(nargs --url)" = 1 ] && grep -q -e " --url $1\$" -e " --url $1 " "$T/args"; }
no_url() { [ "$(nargs --url)" = 0 ]; }
rc0() { grep -q '^rc=0$' "$T/rc"; }
file_absent() { [ ! -e "$1" ]; }
file_is() { [ "$(cat "$1" 2>/dev/null)" = "$2" ]; }

# --- the line the daemon is started with, before any case ---------------------
fresh
run
check "env list: XDG_RUNTIME_DIR and PULSE_RUNTIME_PATH and PYTHONDONTWRITEBYTECODE=1 first" \
	grep -q '^XDG_RUNTIME_DIR=/run/pipewire PULSE_RUNTIME_PATH=/run/pipewire/pulse PYTHONDONTWRITEBYTECODE=1 /usr/lib/sendspin/bin/sendspin daemon ' "$T/args"
check "the start returns 0" rc0

# --- N-2: the stream format ---------------------------------------------------
fresh
run
check "format: no file -> mono" fmt_is flac:48000:16:1
check "format: no file -> no warning" warned 0

fmtcase() {
	# fmtcase DESCRIPTION FILE-CONTENT-PRINTF-FORMAT EXPECTED-FORMAT WARNINGS
	fresh
	printf "$2" > "$P/audio-format"
	run
	check "format: $1" fmt_is "$3"
	check "format: $1 -> $4 warning(s)" warned "$4"
}
fmtcase "mono" 'mono\n' flac:48000:16:1 0
fmtcase "stereo" 'stereo\n' flac:48000:16:2 0
fmtcase "player" 'player\n' flac:48000:24:2 0
fmtcase "no final newline" 'stereo' flac:48000:16:2 0
fmtcase "second line ignored" 'stereo\nplayer\n' flac:48000:16:2 0
fmtcase "opus" 'opus\n' flac:48000:16:1 1
fmtcase "a full format string" 'flac:44100:16:2\n' flac:48000:16:1 1
fmtcase "upper case" 'STEREO\n' flac:48000:16:1 1
fmtcase "trailing CR" 'stereo\r\n' flac:48000:16:1 1
fmtcase "trailing space" 'stereo \n' flac:48000:16:1 1
fmtcase "empty file" '' flac:48000:16:1 1
fmtcase "blank first line" '\nstereo\n' flac:48000:16:1 1
fmtcase "NUL inside" 'ste\000reo\n' flac:48000:16:1 1
fmtcase "binary junk" '\377\376\001\002\003\n' flac:48000:16:1 1
fmtcase "a quote and a semicolon" 'mono; rm\n' flac:48000:16:1 1
fmtcase "a command substitution" '$(id)\n' flac:48000:16:1 1

fresh
i=0
while [ $i -lt 40 ]; do printf 'a'; i=$((i + 1)); done > "$P/audio-format"
echo >> "$P/audio-format"
run
check "format: a long line (40 bytes) -> mono" fmt_is flac:48000:16:1
check "format: a long line -> 1 warning" warned 1

fresh
{ printf 'stereo'; i=0; while [ $i -lt 5000 ]; do printf ' '; i=$((i + 1)); done; echo; } > "$P/audio-format"
run
check "format: stereo then 5000 spaces -> mono, not stereo" fmt_is flac:48000:16:1

# The junk never reaches the line: nothing but the three fixed words and the default.
fresh
printf 'x $(touch %s/pwned) y\n' "$T" > "$P/audio-format"
run
check "format: injection text is not on the command line" sh -c "! grep -q -e pwned -e touch '$T/args'"

# A hand-set value wins, as written, and the file is not read.
fresh
echo "SENDSPIN_AUDIO_FORMAT='flac:44100:16:2'" > "$T/pre"
printf 'player\n' > "$P/audio-format"
run
check "format: hand-set value wins over the file" fmt_is flac:44100:16:2
check "format: hand-set value -> no warning" warned 0

fresh
echo "SENDSPIN_AUDIO_FORMAT=''" > "$T/pre"
printf 'player\n' > "$P/audio-format"
run
check "format: an empty hand-set value -> no --audio-format at all" no_fmt
check "format: an empty hand-set value -> no warning" warned 0

fresh
echo "SENDSPIN_AUDIO_FORMAT='flac:48000:24:2'" > "$T/pre"
run
check "format: hand-set value with no file" fmt_is flac:48000:24:2

fresh
echo "SENDSPIN_AUDIO_FORMAT='flac:48000:16:2'" > "$T/pre"
printf 'junk!\n' > "$P/audio-format"
run
check "format: hand-set value, junk file -> no warning (file not read)" warned 0

# --- N-3: the typed server address, and the tightened pattern ----------------
# A pre value that leaves the search to find nothing: found absent, known absent.
urlcase() {
	# urlcase DESCRIPTION MANUAL-FILE-PRINTF-FORMAT EXPECTED-URL-OR-"-"
	fresh
	printf "$2" > "$P/server-url.manual"
	run
	if [ "$3" = "-" ]; then
		check "manual: $1 -> refused, no --url" no_url
		check "manual: $1 -> the search ran" [ -f "$T/asked" ]
		check "manual: $1 -> one warning" warned 1
	else
		check "manual: $1 -> used" url_is "$3"
		check "manual: $1 -> no search" file_absent "$T/asked"
		check "manual: $1 -> no warning" warned 0
		check "manual: $1 -> server-url untouched (absent)" file_absent "$P/server-url"
		check "manual: $1 -> published for the watchdog" file_is "$R/server-url" "$3"
	fi
}
urlcase "plain" 'ws://192.0.2.5:8927/sendspin\n' ws://192.0.2.5:8927/sendspin
urlcase "host name, no final newline" 'ws://music.example:8927/a/b-c_d.e' ws://music.example:8927/a/b-c_d.e
urlcase "path of one slash" 'ws://h:1/\n' ws://h:1/
urlcase "port 65535" 'ws://h:65535/x\n' ws://h:65535/x
urlcase "second line ignored" 'ws://h:80/x\nws://other:81/y\n' ws://h:80/x
urlcase "port 0" 'ws://h:0/x\n' -
urlcase "port 65536" 'ws://h:65536/x\n' -
urlcase "port 99999999999999999999" 'ws://h:99999999999999999999/x\n' -
urlcase "port with letters" 'ws://host:80abc/x\n' -
urlcase "port with a leading zero" 'ws://h:080/x\n' -
urlcase "no port" 'ws://host/x\n' -
urlcase "empty port" 'ws://host:/x\n' -
urlcase "no path" 'ws://host:80\n' -
urlcase "empty host" 'ws://:80/x\n' -
urlcase "a space" 'ws://host:80/a b\n' -
urlcase "a trailing space" 'ws://host:80/x \n' -
urlcase "a CR" 'ws://host:80/x\r\n' -
urlcase "a double quote" 'ws://host:80/x"y\n' -
urlcase "a single quote" "ws://host:80/x'y\\n" -
urlcase "a command substitution" 'ws://host:80/$(id)\n' -
urlcase "a backquote" 'ws://host:80/`id`\n' -
urlcase "a semicolon" 'ws://host:80/x;id\n' -
urlcase "an ampersand" 'ws://host:80/x&y\n' -
urlcase "a pipe" 'ws://host:80/x|y\n' -
urlcase "a query" 'ws://host:80/x?y=1\n' -
urlcase "a user part" 'ws://u@host:80/x\n' -
urlcase "an upper-case scheme" 'WS://host:80/x\n' -
urlcase "wss" 'wss://host:80/x\n' -
urlcase "http" 'http://host:80/x\n' -
urlcase "an IPv6 address" 'ws://[::1]:80/x\n' -
urlcase "a bare IPv6 address" 'ws://::1:80/x\n' -
urlcase "a colon in the path" 'ws://host:80/a:b\n' -
urlcase "an empty first line" '\nws://host:80/x\n' -
urlcase "an empty file" '' -
urlcase "a NUL" 'ws://host:80/x\000y\n' -
urlcase "binary junk" '\377\376\001\n' -
urlcase "a leading space" ' ws://host:80/x\n' -
urlcase "a tab" 'ws://host:80/x\ty\n' -

fresh
{ printf 'ws://h:80/'; i=0; while [ $i -lt 300 ]; do printf 'a'; i=$((i + 1)); done; echo; } > "$P/server-url.manual"
run
check "manual: a 300-byte line -> refused" no_url

# A bad manual file: the search goes on and its answer is used and remembered.
fresh
printf 'ws://h:0/x\n' > "$P/server-url.manual"
printf 'ws://found.example:8927/sendspin\n' > "$T/found"
run
check "manual bad + search answers -> the found one" url_is ws://found.example:8927/sendspin
check "manual bad -> found one remembered" file_is "$P/server-url" ws://found.example:8927/sendspin

# No manual file: as before.
fresh
printf 'ws://found.example:8927/sendspin\n' > "$T/found"
run
check "no manual file: the search answer is used" url_is ws://found.example:8927/sendspin
check "no manual file: the search answer is remembered" file_is "$P/server-url" ws://found.example:8927/sendspin
check "no manual file: no warning" warned 0

# The manual file wins over a remembered server and leaves it as it is.
fresh
printf 'ws://old.example:8927/sendspin\n' > "$P/server-url"
printf 'ws://typed.example:9000/sendspin\n' > "$P/server-url.manual"
printf 'ws://found.example:8927/sendspin\n' > "$T/found"
run
check "manual wins over a found server" url_is ws://typed.example:9000/sendspin
check "manual: server-url keeps its old content" file_is "$P/server-url" ws://old.example:8927/sendspin
check "manual: the manual file is not rewritten" file_is "$P/server-url.manual" ws://typed.example:9000/sendspin

# No answer from mDNS: the last one found, as before; nothing: listen.
fresh
printf 'ws://old.example:8927/sendspin\n' > "$P/server-url"
run
check "no answer: the last found is used" url_is ws://old.example:8927/sendspin
check "no answer: one warning (the last-found notice)" warned 1
fresh
run
check "no answer, none known: listens" no_url
check "no answer, none known: no published address" file_absent "$R/server-url"

# A hand-set SENDSPIN_SERVER_URL other than auto wins over the manual file.
fresh
echo "SENDSPIN_SERVER_URL='ws://hand.example:7000/x'" > "$T/pre"
printf 'ws://typed.example:9000/sendspin\n' > "$P/server-url.manual"
run
check "hand-set URL wins over the manual file" url_is ws://hand.example:7000/x
check "hand-set URL: no search" file_absent "$T/asked"
check "hand-set URL: server-url untouched" file_absent "$P/server-url"

fresh
echo "SENDSPIN_SERVER_URL=''" > "$T/pre"
printf 'ws://typed.example:9000/sendspin\n' > "$P/server-url.manual"
run
check "hand-set empty URL (listen) wins over the manual file" no_url
check "hand-set empty URL: no search" file_absent "$T/asked"

# The tightened pattern on the other sources.
fresh
echo "SENDSPIN_SERVER_URL='ws://host:80abc/x'" > "$T/pre"
run
check "hand-set ws://host:80abc/x is refused" no_url
check "hand-set ws://host:80abc/x -> one warning" warned 1

fresh
echo "SENDSPIN_SERVER_URL='ws://host:80/x;id'" > "$T/pre"
run
check "hand-set URL with a semicolon is refused" no_url

fresh
echo "SENDSPIN_SERVER_URL='ws://host:70000/x'" > "$T/pre"
run
check "hand-set URL with port 70000 is refused" no_url

fresh
echo "SENDSPIN_SERVER_URL='ws://host:80/ok'" > "$T/pre"
run
check "hand-set plain URL is used" url_is ws://host:80/ok

fresh
printf 'ws://host:80abc/x\n' > "$T/found"
run
check "a found URL with a bad port is refused" no_url
check "a found URL with a bad port -> one warning" warned 1

fresh
printf 'ws://host:80/x y\n' > "$T/found"
run
check "a found URL with a space is refused" no_url

fresh
printf 'ws://host:80/x\nws://other:81/y\n' > "$T/found"
run
check "a found answer of two lines is refused" no_url

fresh
printf 'ws://old.example:abc/x\n' > "$P/server-url"
run
check "a remembered URL with a bad port is refused" no_url

# --- the order on the line ---------------------------------------------------
fresh
printf 'player\n' > "$P/audio-format"
printf 'ws://typed.example:9000/sendspin\n' > "$P/server-url.manual"
run
once_each() { [ "$(nargs --audio-format)" = 1 ] && [ "$(nargs --url)" = 1 ]; }
check "both files: format and url each once" once_each
check "both files: format" fmt_is flac:48000:24:2
check "both files: url" url_is ws://typed.example:9000/sendspin

echo "$NCHECK checks, $( [ $FAILED = 0 ] && echo 'all passed' || echo 'SOME FAILED')"
exit $FAILED
