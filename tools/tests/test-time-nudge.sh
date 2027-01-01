#!/bin/sh
# Host test of the two time files of the device package. Not packaged.
#
#   50-biscuit-time.sources  the time servers the Echo asks besides Alpine's
#                            (installed in /etc/chrony/sources.d)
#   biscuit-time-nudge       the udhcpc hook that tells chronyd a lease is
#                            bound (installed in /etc/udhcpc/post-bound)
#
#     dash tools/tests/test-time-nudge.sh dash
#     busybox sh tools/tests/test-time-nudge.sh "busybox sh"
#
# The argument is the shell the hook runs under. Needs a Linux host (or WSL)
# with python3 or perl (to make a Unix socket); installs nothing; refuses to
# run as root.
#
# The hook runs for real, on a copy whose two paths (chronyd's socket and
# chronyc) point into a temporary tree. chronyc is a fake that writes down how
# it was called; chronyd is not run. What this cannot show: that chronyd acts
# on "onoffline" as its source says, and that busybox's udhcpc script runs the
# hook on an Echo. Both need an Echo.
# Prints PASS or FAIL per check; exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
PKG=$HERE/../../device/testing/device-amazon-biscuit
HOOK=$PKG/biscuit-time-nudge
SRC=$PKG/50-biscuit-time.sources
APKBUILD=$PKG/APKBUILD
for f in "$HOOK" "$SRC" "$APKBUILD"; do
	[ -f "$f" ] || { echo "no $f" >&2; exit 2; }
done
[ "$(id -u)" = 0 ] && { echo "refusing to run as root" >&2; exit 2; }

JOB_SH=${1:-sh}

T=$(mktemp -d)
cleanup() {
	pkill -f "$T/bin/" 2>/dev/null
	rm -rf "$T"
}
trap cleanup EXIT
trap 'exit 130' INT TERM
mkdir -p "$T/bin" "$T/run"
fails=0
pass() { echo "PASS $1"; }
fail() { echo "FAIL $1"; fails=$((fails + 1)); }
check() { # description command...
	_d=$1
	shift
	if "$@"; then pass "$_d"; else fail "$_d"; fi
}
is() { [ "$1" = "$2" ]; }
CR=$(printf '\r')

# --- the files as they are ---------------------------------------------------

for s in sh dash "busybox sh"; do
	command -v "${s%% *}" >/dev/null 2>&1 || continue
	check "hook: syntax ($s -n)" $s -n "$HOOK"
done
check "hook: no CR bytes" is "$(grep -c "$CR" "$HOOK")" 0
check "sources: no CR bytes" is "$(grep -c "$CR" "$SRC")" 0
check "hook: starts with #!/bin/sh" is "$(head -n 1 "$HOOK")" "#!/bin/sh"
# The last statement is "exit 0", so a failed test above it cannot become the
# hook's status.
check "hook: ends with exit 0" is "$(grep -v '^[[:space:]]*$' "$HOOK" | tail -n 1)" "exit 0"
# One command, to chronyd's socket only, in the background, nothing inherited.
check "hook: one chronyc call" is "$(grep -c '^"$CHRONYC" ' "$HOOK")" 1
check "hook: the call is onoffline through the socket, detached" \
	sh -c "grep -v '^[[:space:]]*#' '$HOOK' | grep -q '^\"\$CHRONYC\" -h \"\$SOCK\" onoffline </dev/null >/dev/null 2>&1 &\$'"
check "hook: the socket is chronyd's" is "$(grep -c '^SOCK=/run/chrony/chronyd.sock$' "$HOOK")" 1
check "hook: chronyc by its full path" is "$(grep -c '^CHRONYC=/usr/bin/chronyc$' "$HOOK")" 1

# chrony reads a .sources file line by line and stops at a line that has no
# newline; a comment is a whole line (conf.c, load_source_file).
check "sources: the last line ends with a newline" is "$(tail -c 1 "$SRC" | od -An -c | tr -d ' ')" '\n'
_lines=$(grep -v '^[[:space:]]*#' "$SRC" | grep -v '^[[:space:]]*$')
check "sources: only pool, server and peer lines" \
	sh -c "! printf '%s\n' \"\$1\" | grep -Ev '^(pool|server|peer) '" x "$_lines"
check "sources: no comment at the end of a line" \
	sh -c "! printf '%s\n' \"\$1\" | grep -q '#'" x "$_lines"
check "sources: two lines" is "$(printf '%s\n' "$_lines" | wc -l | tr -d ' ')" 2
check "sources: the pool's name with IPv6 addresses, two servers of it" \
	is "$(printf '%s\n' "$_lines" | sed -n 1p)" "pool 2.pool.ntp.org iburst maxsources 2"
check "sources: a second operator" \
	is "$(printf '%s\n' "$_lines" | sed -n 2p)" "server time.cloudflare.com iburst"
check "sources: no line of 2048 bytes or more" \
	sh -c "! awk 'length(\$0) >= 2047 { f = 1 } END { exit !f }' '$SRC'"

# --- the package -------------------------------------------------------------

check "APKBUILD: both files are sources" \
	sh -c "grep -qx '	50-biscuit-time.sources' '$APKBUILD' && grep -qx '	biscuit-time-nudge' '$APKBUILD'"
check "APKBUILD: the sources file goes to chrony's sources.d, mode 644" \
	sh -c "grep -A1 'install -Dm644 \"\$srcdir\"/50-biscuit-time.sources' '$APKBUILD' | grep -q '\"\$pkgdir\"/etc/chrony/sources.d/50-biscuit-time.sources\$'"
# busybox's udhcpc script runs only files that are executable.
check "APKBUILD: the hook goes to udhcpc's post-bound, mode 755" \
	sh -c "grep -A1 'install -Dm755 \"\$srcdir\"/biscuit-time-nudge' '$APKBUILD' | grep -q '\"\$pkgdir\"/etc/udhcpc/post-bound/50-biscuit-time\$'"
for f in 50-biscuit-time.sources biscuit-time-nudge; do
	_want=$(sha512sum "$PKG/$f" | cut -d' ' -f1)
	check "APKBUILD: the checksum of $f is the file's" \
		is "$(grep -c "^$_want  $f\$" "$APKBUILD")" 1
done

# --- the hook, run -----------------------------------------------------------

sed \
	-e "s|^SOCK=/run/chrony/chronyd.sock\$|SOCK=$T/run/chronyd.sock|" \
	-e "s|^CHRONYC=/usr/bin/chronyc\$|CHRONYC=$T/bin/chronyc|" \
	"$HOOK" > "$T/hook.sh"
check "the copy's two paths were moved" \
	is "$(grep -c "^SOCK=$T/run/chronyd.sock\$\|^CHRONYC=$T/bin/chronyc\$" "$T/hook.sh")" 2

# The fake chronyc: writes its arguments and what its three files are, then
# does what $T/mode says.
fake() { # mode
	cat > "$T/bin/chronyc" <<EOF
#!/bin/sh
echo "\$*" >> "$T/calls"
# Read before anything is redirected: a redirection on a loop would change
# this shell's own files while the loop runs.
f0=\$(readlink "/proc/\$\$/fd/0")
f1=\$(readlink "/proc/\$\$/fd/1")
f2=\$(readlink "/proc/\$\$/fd/2")
printf '%s\n' "\$f0" "\$f1" "\$f2" >> "$T/fds"
case "$1" in
fail) exit 1 ;;
slow) sleep 4; echo done >> "$T/slow.done" ;;
esac
exit 0
EOF
	chmod 755 "$T/bin/chronyc"
}
mksock() {
	rm -f "$T/run/chronyd.sock"
	if command -v python3 >/dev/null 2>&1; then
		python3 -c 'import socket, sys; socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM).bind(sys.argv[1])' "$T/run/chronyd.sock"
	elif command -v perl >/dev/null 2>&1; then
		perl -MIO::Socket::UNIX -e 'IO::Socket::UNIX->new(Type => SOCK_DGRAM, Local => $ARGV[0]) or exit 1' "$T/run/chronyd.sock"
	else
		return 1
	fi
	[ -S "$T/run/chronyd.sock" ]
}
run() { # runs the hook as udhcpc's script does: no arguments, the lease in the environment
	rm -f "$T/calls" "$T/fds" "$T/slow.done"
	env interface=wlan0 ip=192.0.2.10 $JOB_SH "$T/hook.sh"
	RC=$?
}
settle() { # waits up to 3 s for the background call to be written down
	_n=0
	while [ ! -s "$T/calls" ] && [ $_n -lt 30 ]; do
		sleep 0.1 2>/dev/null || sleep 1
		_n=$((_n + 1))
	done
}
ncalls() { [ -f "$T/calls" ] && wc -l < "$T/calls" | tr -d ' ' || echo 0; }

# 1. chronyd is not running: no socket.
fake ok
rm -f "$T/run/chronyd.sock"
run
check "1: no socket: exit 0" is "$RC" 0
sleep 1
check "1: no socket: chronyc is not run" is "$(ncalls)" 0

# 2. Something that is not a socket at the socket's path.
: > "$T/run/chronyd.sock"
run
check "2: a plain file at the socket's path: exit 0" is "$RC" 0
sleep 1
check "2: a plain file at the socket's path: chronyc is not run" is "$(ncalls)" 0

if ! mksock; then
	fail "a Unix socket could not be made (python3 or perl is needed); the checks from 3 on did not run"
else
	# 3. No chronyc.
	rm -f "$T/bin/chronyc"
	run
	check "3: no chronyc: exit 0" is "$RC" 0

	# 4. The usual case.
	fake ok
	run
	check "4: chronyd's socket is there: exit 0" is "$RC" 0
	settle
	check "4: chronyc was run once" is "$(ncalls)" 1
	check "4: with chronyd's socket as its host and onoffline, nothing else" \
		is "$(cat "$T/calls" 2>/dev/null)" "-h $T/run/chronyd.sock onoffline"
	check "4: its input, output and errors are /dev/null" \
		is "$(sort -u "$T/fds" 2>/dev/null | tr '\n' ' ')" "/dev/null "

	# 5. chronyc fails (chronyd refuses, or went away).
	fake fail
	run
	check "5: chronyc fails: exit 0" is "$RC" 0
	settle
	check "5: chronyc was run once" is "$(ncalls)" 1

	# 6. chronyd does not answer: chronyc waits. The hook must not, and a
	# caller that reads the hook's output (wifi.start reads the DHCP helper's
	# through a pipe) must not be held by the background call either.
	fake slow
	_t0=$(date +%s)
	rm -f "$T/calls" "$T/fds" "$T/slow.done"
	_out=$(env interface=wlan0 ip=192.0.2.10 $JOB_SH "$T/hook.sh" 2>&1)
	RC=$?
	_t1=$(date +%s)
	check "6: chronyc waits: exit 0" is "$RC" 0
	check "6: the hook and a reader of its output are back within 2 s" [ $((_t1 - _t0)) -le 2 ]
	check "6: the hook printed nothing" is "$_out" ""
	settle
	check "6: chronyc was started" is "$(ncalls)" 1
	check "6: and is still waiting when the hook is back" [ ! -e "$T/slow.done" ]
	sleep 5
	check "6: it ends by itself afterwards" [ -e "$T/slow.done" ]
fi

echo
if [ "$fails" -eq 0 ]; then
	echo "all checks passed ($JOB_SH)"
else
	echo "$fails check(s) FAILED ($JOB_SH)"
	exit 1
fi
