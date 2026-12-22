#!/bin/sh
# The log-file changes of device-amazon-biscuit, without a device: the init
# scripts create the voice and setup logs 0640 root:wheel, pair-session.sh and
# wifi.start tighten their logs, and the post-upgrade line that replaces the
# build host's home path in apk's own log changes only that and can never stop
# the script. Standard shell only; run from the repository root:
#
#   busybox sh tools/tests/test-log-modes.sh [SHELL...]
#
# SHELL is the interpreter the extracted lines run under (default: busybox sh
# when there is one, else sh). The lines are cut out of the shipped files, so a
# changed line is what is tested.

DEV=device/testing/device-amazon-biscuit
[ -d "$DEV" ] || { echo "run from the repository root" >&2; exit 2; }

if [ $# -gt 0 ]; then
	SH="$*"
elif command -v busybox >/dev/null 2>&1; then
	SH="busybox sh"
else
	SH=sh
fi

W=$(mktemp -d "${TMPDIR:-/tmp}/log-modes.XXXXXX") || exit 2
trap 'rm -rf "$W"' EXIT INT TERM

fails=0
ok() { echo "PASS $1"; }
bad() { echo "FAIL $1"; fails=$((fails + 1)); }
# check NAME CMD...: run the command, PASS when it succeeds.
check() { n=$1; shift; if "$@" >/dev/null 2>&1; then ok "$n"; else bad "$n"; fi; }
mode_of() { ls -ld "$1" | cut -c1-10; }

# -- 1. the init scripts ------------------------------------------------------
check "voice initd sets 0640 root:wheel" \
	grep -q 'checkpath -f -m 0640 -o root:wheel /var/log/biscuit-voice-assistant.log' "$DEV/biscuit-voice-assistant.initd"
check "setup initd sets 0640 root:wheel" \
	grep -q 'checkpath -f -m 0640 -o root:wheel /var/log/biscuit-setup.log' "$DEV/biscuit-setup.initd"
n=$(grep -c '0640 -o root:wheel' "$DEV/biscuit-voice-assistant.initd" "$DEV/biscuit-setup.initd" | awk -F: '{ s += $2 } END { print s }')
[ "$n" = 2 ] && ok "exactly two 0640 root:wheel lines in the init scripts" || bad "0640 root:wheel lines: $n"
if grep -n 'biscuit-voice-assistant.log\|biscuit-setup.log' "$DEV/biscuit-voice-assistant.initd" "$DEV/biscuit-setup.initd" | grep 'checkpath' | grep -q '0644'; then
	bad "an init script still creates a log 0644"
else
	ok "no init script creates a log 0644"
fi

# -- 2. syntax ----------------------------------------------------------------
for f in biscuit-voice-assistant.initd biscuit-setup.initd pair-session.sh wifi.start device-amazon-biscuit.post-upgrade; do
	check "sh -n $f" $SH -n "$DEV/$f"
done

# -- 3. pair-session.sh and wifi.start tighten their logs ----------------------
# The one line each file has, cut out and run with LOG pointing at a scratch
# file. pair-session.sh runs under set -e, so it is run that way; wifi.start
# does not use set -e.
for f in pair-session.sh wifi.start; do
	if grep -q '^set -e' "$DEV/$f"; then E="set -e;"; else E=""; fi
	line=$(grep -F '{ touch "$LOG"; chmod 640 "$LOG"; chgrp wheel "$LOG"; } 2>/dev/null' "$DEV/$f")
	if [ -z "$line" ]; then bad "$f has the log-mode line"; continue; fi
	ok "$f has the log-mode line"
	n=$(grep -c 'chmod 640 "\$LOG"' "$DEV/$f")
	[ "$n" = 1 ] && ok "$f: the line appears once" || bad "$f: the line appears $n times"
	# a log that exists with the old mode
	LOG="$W/$f.old.log"; : > "$LOG"; chmod 644 "$LOG"; echo old > "$LOG"
	$SH -c "$E LOG='$LOG'; $line; echo reached" >"$W/out" 2>&1
	[ "$(cat "$W/out")" = reached ] && ok "$f: runs on under set -e" || bad "$f: stopped: $(cat "$W/out")"
	[ "$(mode_of "$LOG")" = "-rw-r-----" ] && ok "$f: an existing log becomes 0640" || bad "$f: mode is $(mode_of "$LOG")"
	[ "$(cat "$LOG")" = old ] && ok "$f: its content is kept" || bad "$f: content changed"
	# a log that does not exist yet
	LOG="$W/$f.new.log"
	$SH -c "$E LOG='$LOG'; $line; echo reached" >"$W/out" 2>&1
	[ "$(mode_of "$LOG")" = "-rw-r-----" ] && ok "$f: a new log is 0640" || bad "$f: new log mode is $(mode_of "$LOG" 2>&1)"
done
# pair-session.sh: the line must also survive a log it cannot change.
line=$(grep -F '{ touch "$LOG"; chmod 640 "$LOG"; chgrp wheel "$LOG"; } 2>/dev/null || true' "$DEV/pair-session.sh")
mkdir "$W/adir"
$SH -c "set -e; LOG='$W/adir'; $line; echo reached" >"$W/out" 2>&1
[ "$(cat "$W/out")" = reached ] && ok "pair-session.sh: an unchangeable log does not stop it" || bad "pair-session.sh: stopped: $(cat "$W/out")"
# the line comes before the log is opened
a=$(grep -n 'chmod 640 "\$LOG"' "$DEV/pair-session.sh" | cut -d: -f1)
b=$(grep -n 'nohup bluetoothctl --agent' "$DEV/pair-session.sh" | cut -d: -f1)
[ -n "$a" ] && [ -n "$b" ] && [ "$a" -lt "$b" ] && ok "pair-session.sh: the mode is set before bluetoothctl opens the log" || bad "pair-session.sh: order ($a, $b)"
a=$(grep -n 'chmod 640 "\$LOG"' "$DEV/wifi.start" | cut -d: -f1)
b=$(grep -n '^log()' "$DEV/wifi.start" | cut -d: -f1)
[ -n "$a" ] && [ -n "$b" ] && [ "$a" -lt "$b" ] && ok "wifi.start: the mode is set before the first log line" || bad "wifi.start: order ($a, $b)"

# -- 4. post-upgrade: the build host's path in apk's log ----------------------
line=$(grep -F "/var/log/apk.log" "$DEV/device-amazon-biscuit.post-upgrade" | grep '^sed -i')
if [ -z "$line" ]; then
	bad "post-upgrade has the apk.log line"
else
	ok "post-upgrade has the apk.log line"
	case "$line" in *'|| true') ok "the line ends in || true" ;; *) bad "the line does not end in || true" ;; esac
	# After the other work, before the SSH rules: so before exit 0, and not
	# inside an if.
	a=$(grep -n '^sed -i .*apk.log' "$DEV/device-amazon-biscuit.post-upgrade" | cut -d: -f1)
	b=$(grep -n '^if \[ -e /run/openrc/softlevel \]' "$DEV/device-amazon-biscuit.post-upgrade" | cut -d: -f1)
	[ -n "$a" ] && [ -n "$b" ] && [ "$a" -lt "$b" ] && ok "it comes before the SSH-rules block" || bad "order ($a, $b)"
	run_line() { # LOGPATH: the shipped line, aimed at LOGPATH, under set -e
		fixed=$(printf '%s\n' "$line" | sed "s#/var/log/apk.log#$1#")
		$SH -c "set -e; $fixed; echo reached" 2>&1
	}
	# A host's real-looking path: made up here, the pattern is what is tested.
	cat > "$W/apk.log" <<'EOF'
[2026-01-01 00:00:00] Installing foo
[2026-01-01 00:00:01] fetch /home/someone/.local/var/pmbootstrap/packages/edge/aarch64/foo-1.apk
[2026-01-01 00:00:02] /home/someone/.local/var/pmbootstrap/cache_apk_aarch64 and /home/someone/.local/var/pmbootstrap/apk.static
[2026-01-01 00:00:03] user data in /home/other/documents stays
[2026-01-01 00:00:04] /home/a b/.local/var/pmbootstrap is not a path of one component
EOF
	chmod 644 "$W/apk.log"
	out=$(run_line "$W/apk.log")
	[ "$out" = reached ] && ok "the line runs on under set -e" || bad "stopped: $out"
	[ "$(grep -c '/home/someone' "$W/apk.log")" = 0 ] && ok "the build host's home path is gone" || bad "the path is still there"
	[ "$(grep -c '<build>/packages/edge/aarch64/foo-1.apk' "$W/apk.log")" = 1 ] && ok "it became <build>" || bad "no <build> in the log"
	[ "$(grep -c '<build>/cache_apk_aarch64 and <build>/apk.static' "$W/apk.log")" = 1 ] && ok "every occurrence on a line is replaced" || bad "second occurrence kept"
	[ "$(grep -c '/home/other/documents stays' "$W/apk.log")" = 1 ] && ok "another home path is not touched" || bad "another path changed"
	[ "$(grep -c '/home/a b/' "$W/apk.log")" = 1 ] && ok "a path with a space is not touched" || bad "the space case changed"
	[ "$(wc -l < "$W/apk.log" | tr -d ' ')" = 5 ] && ok "no line was lost" || bad "line count changed"
	[ "$(mode_of "$W/apk.log")" = "-rw-r--r--" ] && ok "the log keeps its mode" || bad "mode is $(mode_of "$W/apk.log")"
	# It can be run again (the next update) and changes nothing.
	cp "$W/apk.log" "$W/apk.log.1"; run_line "$W/apk.log" >/dev/null
	cmp -s "$W/apk.log" "$W/apk.log.1" && ok "a second run changes nothing" || bad "a second run changed the log"
	# Never stops the update: no log, a log that is a directory, an empty one.
	out=$(run_line "$W/no-such-dir/apk.log")
	[ "$out" = reached ] && ok "no log: the script goes on" || bad "no log: $out"
	out=$(run_line "$W/adir")
	[ "$out" = reached ] && ok "a log that cannot be rewritten: the script goes on" || bad "unwritable: $out"
	: > "$W/empty.log"
	out=$(run_line "$W/empty.log")
	[ "$out" = reached ] && ok "an empty log: the script goes on" || bad "empty: $out"
fi

echo
if [ "$fails" -eq 0 ]; then echo "all log-mode checks passed"; else echo "$fails check(s) failed"; fi
[ "$fails" -eq 0 ]
