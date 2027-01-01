#!/bin/sh
# Host test of the update steps in biscuit-voice-assistant.initd's start_pre()
# (LVA v1.x to v2.0.0): the copy of the wake words Home Assistant sent from
# site-packages/local/external_wake_words to wakewords/downloaded/microwakeword,
# and the one backup of the v1.x preferences file as
# voice-assistant-prefs.json.v1. Also the three v2.0.0 options in command_args,
# and the run watchdog's --run-stall-seconds (VA_RUN_STALL_S: 120, or conf.d's).
# And --wake-model: okay_nabu by default (v1.1), or conf.d's WAKE_MODEL.
# Not packaged.
#
# Also the encrypted connection (N-1): --enable-encryption and
# --encryption-key-file only with a key file that is not empty, and
# --require-encryption beside them when the flag file is there (also a
# dangling link); no option without a key; start_pre and the package's install
# scripts never make a key.
#
#     dash tools/tests/test-voice-initd.sh
#     busybox sh tools/tests/test-voice-initd.sh
#     sh tools/tests/test-voice-initd.sh "busybox sh"
#
# The argument is the shell the init script is read by; without one, the shell
# running this test (read from /proc/$$/exe; busybox means "busybox sh"). Needs
# a Linux host (or WSL); installs nothing; refuses to run as root. Temporary
# files go under BISCUIT_TEST_TMP, else TMPDIR, else /tmp. VOICE_INITD=<path>
# runs the cases against another copy of the init script.
#
# The installed script has its paths written in (the assistant's
# site-packages, /opt/persist, /run/pipewire/pulse/native, /var/log), so the
# test reads a copy made by sed that swaps those for paths in a temporary tree;
# the real ones are never looked at. checkpath, ewarn, eerror and sleep are
# stubs that write to a file (so the bounded wait for the PulseAudio socket
# costs no time and its sleeps are counted), and start_pre() is called after
# the copy has been sourced. Every case runs start_pre() twice: the steps must
# give the same result the second time (idempotent). The cases:
#   a v1.x Echo: two words in local/          both copied, a stray file not;
#                                             the .v1 backup made, same bytes
#                                             and times; nothing changes when
#                                             local/ and the file change later
#   a word already in downloaded/             kept, never overwritten
#   a dangling link in downloaded/            kept, nothing written through it
#   preferences already migrated              no backup
#   .v1 is a dangling symbolic link           not followed, nothing made
#   no local/ and no preferences file         nothing happens
#   downloaded/microwakeword is missing       the copy fails quietly
#   in every case                             start_pre returns 0, says nothing
#                                             new, sleeps only in the bounded
#                                             PulseAudio wait (none when the
#                                             socket is there)
# Prints PASS or FAIL per check, and NOT RUN for what the host cannot show: the
# socket case where it cannot make a Unix socket. The copy step uses no cp -n,
# so its checks run under any cp (also Ubuntu's BusyBox 1.30.1). Exits 1 if any
# check failed.

LC_ALL=C
export LC_ALL
HERE=$(cd "$(dirname "$0")" && pwd)
PKG=$HERE/../../device/testing/device-amazon-biscuit
INITD=${VOICE_INITD:-$PKG/biscuit-voice-assistant.initd}
[ -f "$INITD" ] || { echo "no $INITD" >&2; exit 2; }
[ "$(id -u)" = 0 ] && { echo "refusing to run as root" >&2; exit 2; }
if [ $# -gt 0 ]; then
	SH=$1
else
	_exe=$(readlink /proc/$$/exe 2>/dev/null) || _exe=
	case ${_exe##*/} in
	"") SH=sh ;;
	busybox) SH="$_exe sh" ;;
	*) SH=$_exe ;;
	esac
fi
echo "shell under test: $SH"

T=$(mktemp -d "${BISCUIT_TEST_TMP:-${TMPDIR:-/tmp}}/voice-initd.XXXXXX") || exit 2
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

SITE=/usr/lib/linux-voice-assistant/lib/python3.15/site-packages
SP=$T/sp
P=$T/persist
LOCAL=$SP/local/external_wake_words
DL=$SP/wakewords/downloaded/microwakeword
PREFS=$P/voice-assistant-prefs.json

# The copy with its paths moved.
sed -e "s|$SITE|$SP|g" \
	-e "s|/opt/persist|$P|g" \
	-e "s|/run/pipewire/pulse/native|$T/pulse/native|g" \
	-e "s|/var/log|$T/log|g" "$INITD" > "$T/initd"

# What the script does with its paths is only tested if none of the real ones
# is left in the copy.
no_real_paths() {
	! grep -e "$SITE" -e '/opt/persist' -e '/run/pipewire/pulse/native' -e '/var/log' \
		"$T/initd" >/dev/null
}
check "no installed path is left in the copy" no_real_paths

# The runner the shell under test reads: stubs, the copy, then start_pre.
cat > "$T/run.sh" <<EOF
checkpath() { echo "checkpath \$*" >> "$T/calls"; }
ewarn() { echo "WARN: \$*" >> "$T/out"; }
eerror() { echo "ERROR: \$*" >> "$T/out"; }
sleep() { echo "sleep \$*" >> "$T/calls"; }
. "$T/initd"
start_pre
echo "rc=\$?" >> "$T/out"
EOF

# Syntax, in the shell under test, of the script as shipped and of the copy.
syntax_ok() { $SH -n "$1"; }
check "the init script reads in $SH" syntax_ok "$INITD"
check "the moved copy reads in $SH" syntax_ok "$T/initd"

# command_args: the three options of v2.0.0 the script gives explicitly, once each.
args_of() {
	$SH -c '. "$1" && printf "%s\n" "$command_args"' sh "$T/initd" 2>/dev/null | tr ' ' '\n' > "$T/args"
}
once() {
	# once OPTION VALUE: OPTION is in the arguments once, followed by VALUE
	[ "$(grep -c -x -e "$1" "$T/args")" = 1 ] && grep -x -A1 -e "$1" "$T/args" | tail -n 1 | grep -q -x -e "$2"
}
args_of
check "command_args: --enable-remote-unmute 1" once --enable-remote-unmute 1
check "command_args: --enable-sendspin-bridge 0" once --enable-sendspin-bridge 0
check "command_args: --refractory-seconds 2" once --refractory-seconds 2
# The run watchdog: 120 s unless conf.d sets VA_RUN_STALL_S (0 is off).
check "command_args: --run-stall-seconds 120 by default" once --run-stall-seconds 120
(VA_RUN_STALL_S=0; export VA_RUN_STALL_S; args_of)
check "command_args: VA_RUN_STALL_S=0 gives --run-stall-seconds 0" once --run-stall-seconds 0
args_of
# The wake word: Okay Nabu by default from v1.1; WAKE_MODEL=alexa in conf.d keeps Alexa.
check "command_args: --wake-model okay_nabu by default" once --wake-model okay_nabu
(WAKE_MODEL=alexa; export WAKE_MODEL; args_of)
check "command_args: WAKE_MODEL=alexa gives --wake-model alexa" once --wake-model alexa
args_of
no_cp_n() { ! grep -q "cp -n" "$INITD"; }
check "start_pre does not use cp -n (older BusyBox has none)" no_cp_n
# The encrypted connection (N-1): the options only with a key file that is not
# empty, --require-encryption only beside them and only with the flag file.
absent() { ! grep -q -x -e "$1" "$T/args"; }
no_enc() { absent --enable-encryption && absent --encryption-key-file && absent --require-encryption; }
KEYTEXT=AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=
mkdir -p "$P"
rm -f "$P/encryption.key" "$P/voice-require-encryption"
args_of
check "command_args: no key file, no encryption option" no_enc
touch "$P/voice-require-encryption"
args_of
check "command_args: the require flag without a key file, no encryption option" no_enc
rm -f "$P/voice-require-encryption"
: > "$P/encryption.key"
args_of
check "command_args: an empty key file, no encryption option" no_enc
# The Require flag means nothing without a key (an empty key file is none).
touch "$P/voice-require-encryption"
args_of
check "command_args: the require flag with an empty key file, no encryption option" no_enc
rm -f "$P/voice-require-encryption"
printf '%s\n' "$KEYTEXT" > "$P/encryption.key"
args_of
check "command_args: a key gives --enable-encryption" once --enable-encryption --encryption-key-file
check "command_args: a key gives --encryption-key-file and its path" once --encryption-key-file "$P/encryption.key"
check "command_args: a key without the flag, no --require-encryption" absent --require-encryption
printf '1\n' > "$P/voice-require-encryption"
args_of
check "command_args: key and flag give --enable-encryption" once --enable-encryption --encryption-key-file
check "command_args: key and flag give --require-encryption" \
	[ "$(grep -c -x -e --require-encryption "$T/args")" = 1 ]
rm -f "$P/voice-require-encryption"
ln -s "$T/nowhere" "$P/voice-require-encryption"
args_of
check "command_args: a key and a dangling link as the flag give --require-encryption" \
	[ "$(grep -c -x -e --require-encryption "$T/args")" = 1 ]
check "command_args: reading the script leaves the key file as it was" \
	[ "$(cat "$P/encryption.key")" = "$KEYTEXT" ]
rm -f "$P/encryption.key" "$P/voice-require-encryption"
args_of
check "command_args: the key removed, no encryption option again" no_enc
# An update never makes a key: the package's install scripts do not name it.
not_named() { [ -f "$PKG/device-amazon-biscuit.$1" ] && ! grep -q encryption "$PKG/device-amazon-biscuit.$1"; }
for _s in post-install post-upgrade pre-upgrade; do
	check "device-amazon-biscuit.$_s does not name the key file" not_named "$_s"
done

# The copy step tests, then copies (no cp -n), so its checks run under every cp.
copy_check() { check "$@"; }

fresh() {
	rm -rf "$SP" "$P" "$T/pulse" "$T/log" "$T/out" "$T/calls" "$T/elsewhere"
	mkdir -p "$DL" "$P" "$T/pulse" "$T/log"
	: > "$T/out"
	: > "$T/calls"
}
run() {
	: > "$T/out"
	: > "$T/calls"
	$SH "$T/run.sh" 2>"$T/err"
}
same() { cmp -s "$1" "$2"; }
same_times() { [ ! "$1" -nt "$2" ] && [ ! "$2" -nt "$1" ]; }
returned_0() { grep -q -x 'rc=0' "$T/out"; }
quiet() {
	# nothing on stderr, and no warning but the PulseAudio one
	[ ! -s "$T/err" ] && ! grep -v -e '^rc=' -e '^WARN: pipewire-pulse socket not ready' "$T/out" | grep -q .
}
sleeps() { grep -c '^sleep' "$T/calls"; }
bounded_wait() {
	# no socket: the old bounded wait, 20 sleeps and its warning; nothing else sleeps
	[ "$(sleeps)" = 20 ] && grep -q -x 'WARN: pipewire-pulse socket not ready after 20s; continuing' "$T/out"
}
listing() { (cd "$1" && ls -A | tr '\n' ' '); }
no_v1() { [ ! -e "$PREFS.v1" ] && [ ! -L "$PREFS.v1" ]; }
no_warning() { [ ! -s "$T/err" ] && ! grep -q '^WARN' "$T/out"; }
started_ok() {
	# started_ok CASE PASS: the checks every run makes
	check "$1 (run $2): start_pre returns 0" returned_0
	check "$1 (run $2): nothing on stderr, no new warning" quiet
	check "$1 (run $2): sleeps only in the bounded PulseAudio wait" bounded_wait
}

# A v1.x Echo: two words HA sent, a stray file and a directory named like a word.
v1_echo() {
	mkdir -p "$LOCAL/dir.json"
	printf '{"wake_word": "Hey Biscuit", "model": "hey_biscuit.tflite"}\n' > "$LOCAL/hey_biscuit.json"
	printf 'model-1' > "$LOCAL/hey_biscuit.tflite"
	printf '{"wake_word": "Ok Echo", "model": "ok_echo.tflite"}\n' > "$LOCAL/ok_echo.json"
	printf 'model-2' > "$LOCAL/ok_echo.tflite"
	printf 'notes' > "$LOCAL/notes.txt"
	printf '{"active_wake_words": ["hey_biscuit"], "volume": 0.5}\n' > "$PREFS"
	touch -t 202601020304 "$PREFS"
}
fresh
v1_echo
cp "$PREFS" "$T/prefs.orig"
for pass in 1 2; do
	run
	started_ok "v1.x Echo" $pass
	check "v1.x Echo (run $pass): start_pre makes no key file" [ ! -e "$P/encryption.key" ]
	copy_check "v1.x Echo (run $pass): the four word files are in downloaded/, nothing else" \
		[ "$(listing "$DL")" = "hey_biscuit.json hey_biscuit.tflite ok_echo.json ok_echo.tflite " ]
	copy_check "v1.x Echo (run $pass): same bytes as in local/" \
		same "$LOCAL/hey_biscuit.json" "$DL/hey_biscuit.json"
	copy_check "v1.x Echo (run $pass): same bytes as in local/ (model)" \
		same "$LOCAL/ok_echo.tflite" "$DL/ok_echo.tflite"
	check "v1.x Echo (run $pass): local/ is left as it was" \
		[ "$(listing "$LOCAL")" = "dir.json hey_biscuit.json hey_biscuit.tflite notes.txt ok_echo.json ok_echo.tflite " ]
	check "v1.x Echo (run $pass): the .v1 backup has the file's bytes" same "$T/prefs.orig" "$PREFS.v1"
	check "v1.x Echo (run $pass): the .v1 backup keeps the file's time (cp -p)" same_times "$PREFS" "$PREFS.v1"
	check "v1.x Echo (run $pass): the preferences file itself is untouched" same "$T/prefs.orig" "$PREFS"
	check "v1.x Echo (run $pass): checkpath made the log and /opt/persist" \
		[ "$(grep -c '^checkpath' "$T/calls")" = 2 ]
done
# Later: v2.0.0 rewrote the preferences (without "applied_migrations" here, as if
# it had not run yet) and local/ changed; neither the copies nor the backup move.
printf 'model-new' > "$LOCAL/hey_biscuit.tflite"
printf '{"volume": 0.1}\n' > "$PREFS"
for pass in 3 4; do
	run
	started_ok "v1.x Echo, later" $pass
	copy_check "v1.x Echo, later (run $pass): a copied word is never overwritten" \
		[ "$(cat "$DL/hey_biscuit.tflite" 2>/dev/null)" = model-1 ]
	check "v1.x Echo, later (run $pass): the .v1 backup is never replaced" same "$T/prefs.orig" "$PREFS.v1"
done

# A word that is already in downloaded/ (v2.0.0 downloaded it again) is kept.
fresh
v1_echo
printf 'model-from-v2' > "$DL/hey_biscuit.tflite"
for pass in 1 2; do
	run
	started_ok "word already in downloaded/" $pass
	check "word already in downloaded/ (run $pass): kept" [ "$(cat "$DL/hey_biscuit.tflite" 2>/dev/null)" = model-from-v2 ]
	copy_check "word already in downloaded/ (run $pass): its other file copied" same "$LOCAL/hey_biscuit.json" "$DL/hey_biscuit.json"
done

# A dangling symbolic link in downloaded/ where a word file would be copied: kept as it is,
# nothing written through it (what cp -n did; the copy step's -L test).
fresh
v1_echo
mkdir "$T/elsewhere"
ln -s "$T/elsewhere/target" "$DL/hey_biscuit.tflite"
for pass in 1 2; do
	run
	started_ok "dangling link in downloaded/" $pass
	check "dangling link in downloaded/ (run $pass): still the link" [ -L "$DL/hey_biscuit.tflite" ]
	check "dangling link in downloaded/ (run $pass): nothing written through it" [ ! -e "$T/elsewhere/target" ]
	copy_check "dangling link in downloaded/ (run $pass): the other files are copied" 		same "$LOCAL/ok_echo.tflite" "$DL/ok_echo.tflite"
done

# Preferences that v2.0.0 has already migrated: no backup.
fresh
printf '{"applied_migrations": [591, 644], "volume": 0.5}\n' > "$PREFS"
for pass in 1 2; do
	run
	started_ok "migrated preferences" $pass
	check "migrated preferences (run $pass): no .v1 backup" no_v1
done

# .v1 is a dangling symbolic link: not followed, nothing made through it.
fresh
v1_echo
ln -s "$T/elsewhere/target" "$PREFS.v1"
mkdir "$T/elsewhere"
for pass in 1 2; do
	run
	started_ok "dangling .v1 link" $pass
	check "dangling .v1 link (run $pass): still the link" [ -L "$PREFS.v1" ]
	check "dangling .v1 link (run $pass): nothing written through it" [ ! -e "$T/elsewhere/target" ]
done

# An Echo that never had v1.x's downloads, and no preferences file yet.
fresh
for pass in 1 2; do
	run
	started_ok "no local/, no preferences" $pass
	check "no local/, no preferences (run $pass): downloaded/ stays empty" [ -z "$(listing "$DL")" ]
	check "no local/, no preferences (run $pass): no .v1" no_v1
done

# downloaded/microwakeword is missing (a broken package): the copy fails quietly.
fresh
v1_echo
rm -rf "$SP/wakewords"
for pass in 1 2; do
	run
	started_ok "downloaded/ missing" $pass
	check "downloaded/ missing (run $pass): nothing made in its place" [ ! -e "$SP/wakewords" ]
done

# The PulseAudio socket is there: start_pre does not sleep at all.
fresh
v1_echo
if command -v python3 >/dev/null 2>&1 \
	&& python3 -c 'import socket, sys; socket.socket(socket.AF_UNIX).bind(sys.argv[1])' "$T/pulse/native" 2>/dev/null \
	&& [ -S "$T/pulse/native" ]; then
	for pass in 1 2; do
		run
		check "socket there (run $pass): start_pre returns 0" returned_0
		check "socket there (run $pass): no warning at all" no_warning
		check "socket there (run $pass): no sleep" [ "$(sleeps)" = 0 ]
		check "socket there (run $pass): the backup is made" same "$PREFS" "$PREFS.v1"
	done
else
	echo "NOT RUN: socket there (this host cannot make a Unix socket in $T)"
fi

[ "$FAILED" = 0 ] && echo "all checks passed" || echo "SOME CHECKS FAILED"
exit "$FAILED"
