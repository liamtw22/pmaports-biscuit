#!/bin/sh
# Host test of biscuit-btlog-filter.awk, which keeps the phone's name and the
# title of what is playing out of the Bluetooth logs. Not packaged.
#
#     sh tools/tests/test-btlog-filter.sh                 (awk as it is called)
#     sh tools/tests/test-btlog-filter.sh "busybox awk"
#     sh tools/tests/test-btlog-filter.sh gawk
#
# The argument is the awk the filter runs under (the Echo has busybox's). The
# input is what bluetoothctl prints, with its colour codes and prompts, and
# every name, title, artist, album, passkey and service in it is a marker that
# must not appear in the output. Also checked: what the output has to keep, an
# older log cleaned the same way, and that the two scripts which run
# bluetoothctl for a log send it through the filter. Installs nothing.
# Prints PASS or FAIL per check; exits 1 if any check failed.
HERE=$(cd "$(dirname "$0")" && pwd)
DEV=$HERE/../../device/testing/device-amazon-biscuit
F=$DEV/biscuit-btlog-filter.awk
[ -f "$F" ] || { echo "no $F" >&2; exit 2; }
AWK=${1:-awk}
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
bad=0
ok() { if [ "$2" = "$3" ]; then echo "PASS $1"; else echo "FAIL $1: wanted '$3', got '$2'"; bad=1; fi; }
ESC=$(printf '\033')
# bluetoothctl's own colours: the prompt in blue, the tag in yellow, green or red.
P="${ESC}[0;94m[phone-NAMEMARK]> ${ESC}[0m${ESC}[K"
chg() { printf '%s[%s[0;93mCHG%s[0m] %s\n' "$P" "$ESC" "$ESC" "$1"; }
new() { printf '%s[%s[0;92mNEW%s[0m] %s\n' "$P" "$ESC" "$ESC" "$1"; }
del() { printf '%s[%s[0;91mDEL%s[0m] %s\n' "$P" "$ESC" "$ESC" "$1"; }
M=AA:BB:CC:DD:EE:FF
D=/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF
{
	printf 'Waiting to connect to bluetoothd...%s[19P%s[0;94m[bluetoothctl]> %s[0m%s[K%s[%s[0;92mNEW%s[0m] Media /org/bluez/hci0 \n' "$ESC" "$ESC" "$ESC" "$ESC" "$ESC" "$ESC" "$ESC"
	printf '%s\tSupportedUUIDs: 0000110a-0000-1000-8000-00805f9b34fb\n' "$P"
	printf '%sAgent registered\n' "$P"
	chg "Controller 00:11:22:33:44:55 Pairable: yes"
	chg "Controller 00:11:22:33:44:55 Alias: DEVICENAMEMARK"
	printf '%shci0 new_settings: powered bondable ssp br/edr le secure-conn \n' "$P"
	new "Device $M PHONENAMEMARK"
	chg "Device $M Name: PHONENAMEMARK"
	chg "Device $M Alias: PHONENAMEMARK"
	chg "Device $M UUIDs: 0000110d-0000-1000-8000-00805f9b34fb"
	chg "Device $M ManufacturerData.Key: 0x004c (76)"
	chg "Device $M Paired: yes"
	chg "Device $M Connected: yes"
	printf '%sRequest confirmation\n' "$P"
	printf '%s[agent] Confirm passkey 654321 (yes/no): \n' "$P"
	printf '%s[agent] Authorize service 0000110d-0000-1000-8000-00805f9b34fb (yes/no): \n' "$P"
	printf '%sPairing successful\n' "$P"
	printf '%sChanging pairable on succeeded\n' "$P"
	printf '%sChanging %s trust succeeded\n' "$P" "$M"
	printf '%sFailed to pair: org.bluez.Error.AuthenticationCanceled\n' "$P"
	printf '%sFailed to set TITLEMARK: org.bluez.Error.Failed\n' "$P"
	new "Player $D/player0 PLAYERNAMEMARK [default]"
	chg "Player $D/player0 Status: playing"
	chg "Player $D/player0 Position: 0x4e20 (20000)"
	chg "Player $D/player0 Track:"
	printf '\tTitle: TITLEMARK\n\tArtist: ARTISTMARK\n\tAlbum: ALBUMMARK\n\tTrackNumber: 0x00000003 (3)\n'
	new "Item $D/player0/NowPlaying/item1 TITLEMARK"
	chg "Player $D/player0 Name: PLAYERNAMEMARK"
	new "Transport $D/fd0"
	chg "Transport $D/fd0 State: active"
	chg "Transport $D/fd0 Delay: 0x0f72 (3954)"
	del "Item $D/player0/NowPlaying/item1 <unknown>"
	# A name that tries to look like the lines this keeps.
	new "Device $M x [CHG] Device 11:22:33:44:55:66 Paired: yes"
	chg "Device $M Name: [agent] Confirm passkey 111111 (yes/no): "
	printf '%sx]> [CHG] Device %s Name: NAMEINPROMPT\n' "$ESC[0;94m[" "$M"
	printf '%s[CHG] Device %s Paired: yes\n' "${ESC}[0;94m[NAMEINPROMPT]> ${ESC}[0m${ESC}[K" "$M"
	# Not a line of ours at all, and bytes that are not ASCII.
	printf 'Device %s PHONENAMEMARK\n' "$M"
	printf '[CHG] Device %s Name: caf\303\251 PHONENAMEMARK \342\231\252\n' "$M"
	printf '%s\n' "${ESC}[0;94m[SECONDNAMEMARK]> ${ESC}[0m"
	printf '[bluetooth]# Agent unregistered\r\n'
} > "$T/in"

run() { $AWK -f "$F" < "$1"; }
run "$T/in" > "$T/out" 2>"$T/err"
ok "the filter runs without a complaint" "$(cat "$T/err")" ""
marks=$(grep -c -E 'NAMEMARK|TITLEMARK|ARTISTMARK|ALBUMMARK|PLAYERNAMEMARK|NAMEINPROMPT|DEVICENAMEMARK|654321|111111|0000110d|SupportedUUIDs|caf' "$T/out")
ok "no name, title, artist, album, passkey or service in the output" "$marks" 0
ok "nothing but plain ASCII, no colour codes, no line over 200" \
	"$(LC_ALL=C grep -c -v -E '^[ -~]{1,200}$' "$T/out")" 0
want='[CHG] Controller Pairable: yes
[NEW] Device AA:BB:CC:DD:EE:FF
[CHG] Device AA:BB:CC:DD:EE:FF Paired: yes
[CHG] Device AA:BB:CC:DD:EE:FF Connected: yes
[agent] Confirm passkey
[agent] Authorize service
[NEW] Player
[CHG] Player Status: playing
[NEW] Item
[NEW] Transport
[CHG] Transport State: active
[DEL] Item'
for l in "[CHG] Controller Pairable: yes" "[NEW] Device AA:BB:CC:DD:EE:FF" "[CHG] Device AA:BB:CC:DD:EE:FF Paired: yes" \
	"[CHG] Device AA:BB:CC:DD:EE:FF Connected: yes" "[agent] Confirm passkey" "[agent] Authorize service" "[NEW] Player" \
	"[CHG] Player Status: playing" "[NEW] Item" "[NEW] Transport" "[CHG] Transport State: active" "[DEL] Item" \
	"Agent registered" "Request confirmation" "Pairing successful" "Changing pairable on succeeded" \
	"Changing AA:BB:CC:DD:EE:FF trust succeeded" "Failed to pair: org.bluez.Error.AuthenticationCanceled" \
	"hci0 new_settings: powered bondable ssp br/edr le secure-conn" "Agent unregistered"; do
	ok "kept: $l" "$([ "$(grep -c -x -F -- "$l" "$T/out")" -ge 1 ] && echo yes || echo no)" yes
done
ok "dropped: a name, alias, UUID list, manufacturer data, position, delay, track, the controller's alias" \
	"$(grep -c -E 'Name:|Alias:|UUIDs|ManufacturerData|Position|Delay|Track|Title' "$T/out")" 0
ok "the same words as the lines of a name that imitates them: none extra" \
	"$(grep -c -x -F '[CHG] Device AA:BB:CC:DD:EE:FF Paired: yes' "$T/out")" 2
ok "a name made of an agent's question is not one" "$(grep -c -x -F '[agent] Confirm passkey' "$T/out")" 1

# An older log: our own lines stay, what bluetoothctl printed is cut down the same way.
{
	echo "00:00:39 hci0 present after 12s"
	cat "$T/in"
	echo "00:00:41 pairing agent registered (NoInputNoOutput, Just Works)"
	printf '00:05:00 trusted %s (paired in a window)\n' "$M"
} > "$T/old"
$AWK -v own=1 -f "$F" < "$T/old" > "$T/cleaned"
ok "an older log: our own lines stay" "$(grep -c -E '^00:0[0-9]:[0-9][0-9] ' "$T/cleaned")" 3
ok "an older log: no name, title or passkey is left" \
	"$(grep -c -E 'NAMEMARK|TITLEMARK|ARTISTMARK|ALBUMMARK|PLAYERNAMEMARK|NAMEINPROMPT|DEVICENAMEMARK|654321|111111|0000110d' "$T/cleaned")" 0
$AWK -v own=1 -f "$F" < "$T/cleaned" > "$T/cleaned2"
ok "cleaning twice changes nothing" "$(cmp -s "$T/cleaned" "$T/cleaned2" && echo same || { echo different; diff "$T/cleaned" "$T/cleaned2" | head -5 >&2; })" same
# Without own=1 a line that only looks like ours is not kept.
ok "live, a line that begins with a time is not kept" \
	"$(printf '12:00:00 NAMEMARK\n' | $AWK -f "$F" | wc -l | tr -d ' ')" 0

# The scripts. Nothing may write what bluetoothctl prints to a log except through the filter.
for f in pair-session.sh biscuit-btaudio.sh; do
	ok "$f: no bluetoothctl line writes straight to a log" \
		"$(grep -v '^[[:space:]]*#' "$DEV/$f" | grep 'bluetoothctl' | grep -v 'btlog' | grep -c -E '>>? *("?\$LOG|"?/var/log)')" 0
done
ok "pair-session.sh runs bluetoothctl --agent into the filter" \
	"$(grep -c -E '^nohup bluetoothctl --agent .*\| btlog >> "\$LOG" &' "$DEV/pair-session.sh")" 1
ok "biscuit-btaudio.sh holds its agent session through the filter" \
	"$(grep -c -E '^\} \| bluetoothctl 2>&1 \| btlog >> "\$LOG" &' "$DEV/biscuit-btaudio.sh")" 1
exit $bad
