#!/bin/sh
# Host test of biscuit-net-follow, the DHCP hook that restarts the services
# which keep an old Wi-Fi address: the Bluetooth proxy and the music speaker
# (v1.1: not the voice assistant, which follows the address itself). Not packaged.
#
#     dash tools/tests/test-net-follow.sh dash
#     busybox sh tools/tests/test-net-follow.sh "busybox sh"
#
# The argument is the shell the hook runs under. The hook runs for real with
# its paths moved into a temporary tree, a settle time of 1 s, and fakes for
# ip (by its path: some busybox shells take their own ip first) and rc-service (notes its call; with
# $T/slow takes 2 s; with $T/move the address moves during the first call;
# fails for the service named in $T/fail). Installs nothing.
# Prints PASS or FAIL per check; exits 1 if any check failed.
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=$HERE/../../device/testing/device-amazon-biscuit/biscuit-net-follow
[ -f "$SRC" ] || { echo "no $SRC" >&2; exit 2; }
SH=${1:-sh}
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir "$T/bin" "$T/init.d"
{ echo "#!/usr/bin/env -S $SH"; sed -e 1d \
	-e "s#^RUN=.*#RUN=$T/run#" -e "s#^LOG=.*#LOG=$T/log#" \
	-e "s#ip -4 addr#$T/bin/ip -4 addr#" -e 's#^SETTLE=.*#SETTLE=1#' -e "s#/etc/init.d/#$T/init.d/#" "$SRC"; } > "$T/hook"
cat > "$T/bin/ip" <<X
#!/bin/sh
[ -s "$T/addr" ] || exit 0
echo "3: wlan0: <UP>"
echo "    inet \$(cat "$T/addr")/24 brd 0.0.0.0 scope global wlan0"
X
cat > "$T/bin/rc-service" <<X
#!/bin/sh
echo "\$*" >> "$T/calls"
[ -e "$T/slow" ] && sleep 2
[ -e "$T/move" ] && { cat "$T/move" > "$T/addr"; rm "$T/move"; }
[ "\$(cat "$T/fail" 2>/dev/null)" = "\$2" ] && exit 1
exit 0
X
chmod +x "$T/hook" "$T/bin/"*
touch "$T/init.d/biscuit-voice-assistant" "$T/init.d/biscuit-btproxy" "$T/init.d/biscuit-sendspin"
PATH=$T/bin:$PATH
export PATH
bad=0
ok() { if [ "$2" = "$3" ]; then echo "PASS $1"; else echo "FAIL $1: wanted '$3', got '$2'"; bad=1; fi; }
bound() { echo "$1" > "$T/addr"; interface=wlan0 "$T/hook" bound; }
calls() { [ -f "$T/calls" ] && wc -l < "$T/calls" | tr -d ' ' || echo 0; }
# Until no copy works any more, at most 30 s.
settle() { sleep 0.5; n=0; while [ -d "$T/run/lock" ] && [ $n -lt 60 ]; do sleep 0.5; n=$((n + 1)); done; sleep 0.3; }

bound 10.0.0.2; ok "the hook itself returns 0" $? 0
settle
ok "the first address restarts nothing" "$(calls)" 0
bound 10.0.0.2; settle
ok "the same address again restarts nothing" "$(calls)" 0
bound 10.0.1.9; settle
ok "a new address restarts the proxy and the music speaker, only if started, and not the voice assistant" "$(tr '\n' ';' < "$T/calls")" \
	"--ifstarted biscuit-btproxy restart;--ifstarted biscuit-sendspin restart;"
ok "the log has no address" "$(grep -c '10\.0' "$T/log")" 0
ok "the log names the restart once" "$(grep -c 'a new address' "$T/log")" 1
ok "the lock is gone" "$([ -e "$T/run/lock" ] && echo there || echo gone)" gone
: > "$T/calls"
bound 10.0.2.2; bound 10.0.2.2; settle; settle
ok "two leases within seconds: one round" "$(calls)" 2
: > "$T/calls"
bound 10.0.3.3; sleep 0.3; bound 10.0.2.2; settle; settle
ok "a short change and back restarts nothing" "$(calls)" 0
: > "$T/calls"; touch "$T/slow"
bound 10.0.4.4; sleep 2; bound 10.0.5.5; settle; settle
rm "$T/slow"
ok "a change during the restarts: a second round" "$(calls)" 4
ok "and the last address is the one noted" "$(cat "$T/run/address")" 10.0.5.5
: > "$T/calls"; echo 10.0.7.7 > "$T/move"
bound 10.0.6.6; settle
ok "a change nobody reports is seen after the restarts" "$(calls)" 4
: > "$T/calls"
interface=usb0 "$T/hook" bound; : > "$T/addr"; interface=wlan0 "$T/hook" bound; settle
ok "another interface, or no address: nothing" "$(calls)" 0
echo biscuit-btproxy > "$T/fail"
bound 10.0.8.8; settle
ok "one that fails is logged and the next is still restarted" \
	"$(calls) $(grep -c 'biscuit-btproxy could not be restarted' "$T/log")" "2 1"
rm "$T/fail"; : > "$T/calls"
mkdir "$T/run/lock"; echo 999999 > "$T/run/lock/pid"
bound 10.0.9.9; settle
ok "a lock whose holder has gone is taken over" "$(calls)" 2
: > "$T/calls"; mkdir "$T/run/lock"
bound 10.0.10.1; settle
ok "a lock without a holder is taken over" "$(calls)" 2
# What the voice assistant's own follow rests on, which this hook no longer
# covers: the init script gives it the interface and no fixed --host, and the
# bundle's main() calls the network module's follow loop with the endpoint, or,
# when it listens on every address (VA_BIND_IFACE=any, --listen-all-addresses),
# with the announcement alone: the listener on 0.0.0.0 needs no move.
# A change in either shows here, and the hook then has to restart the assistant again.
DEV=$HERE/../../device/testing/device-amazon-biscuit
ok "the voice init script passes --network-interface" \
	"$(grep -c -e '--network-interface \${VA_IFACE}' "$DEV/biscuit-voice-assistant.initd")" 1
ok "and no fixed --host" "$(grep -v '^[[:space:]]*#' "$DEV/biscuit-voice-assistant.initd" | grep -c -e ' --host')" 0
ok "the voice assistant follows the address itself" \
	"$(grep -c 'await follow_interface_address(' "$DEV/lva-src/__main__.py")" 1
ok "with the endpoint that moves the listener and the announcement" \
	"$(grep -c 'apply=.*endpoint\.apply' "$DEV/lva-src/__main__.py")" 1
ok "or, listening on every address, with the announcement alone" \
	"$(grep -c 'apply=announce_address if args\.listen_all_addresses else endpoint\.apply' "$DEV/lva-src/__main__.py")" 1
ok "which the bundle's main() defines" \
	"$(grep -c 'async def announce_address(' "$DEV/lva-src/__main__.py")" 1
exit $bad
