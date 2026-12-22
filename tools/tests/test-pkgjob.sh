#!/bin/sh
# Host test of biscuit-pkgjob.sh's update bookkeeping: when it says "Restart to
# finish", how it reads apk's progress lines, which world entries it takes out,
# when it takes out the Python hold, and how it tells an error count left by an
# earlier run's broken package from a failure of this run. Not packaged.
#
#     dash tools/tests/test-pkgjob.sh dash
#     busybox sh tools/tests/test-pkgjob.sh "busybox sh"
#
# The argument is the shell the job runs under (sh by default). When it is
# busybox, the job also gets busybox's grep, sed, awk and the other tools it
# calls, as on the Echo. Needs a Linux host (or WSL); installs nothing.
#
# Each case runs the real job, one action at a time, in a temporary directory,
# through the job's own override variables (BISCUIT_PKGJOB_RUNDIR and the rest).
# apk and biscuit-boot-update are fakes that answer from files the case writes:
# apk prints canned output, and the boot tool prints a canned status, and for
# apply and sync behaves as the real tool does towards the job (markers, exit
# codes). The apk lines are apk-tools 3 output from real runs on this device's
# packages; the status JSON has the real tool's keys and json.dumps layout.
# Prints PASS or FAIL per case; exits 1 if any case failed.

HERE=$(cd "$(dirname "$0")" && pwd)
# BISCUIT_TEST_JOB runs the cases against another copy of the job, such as an
# earlier release's, to see which cases that copy fails.
JOB=${BISCUIT_TEST_JOB:-$HERE/../../device/testing/device-amazon-biscuit/biscuit-pkgjob.sh}
JOB_SH=${1:-sh}
[ -f "$JOB" ] || { echo "no $JOB" >&2; exit 2; }

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin"
fails=0

# Under busybox: its applets ahead of the host's tools, for the job only.
BBPATH=""
case "$JOB_SH" in
busybox*)
	BB=$(command -v busybox) || { echo "no busybox" >&2; exit 2; }
	mkdir -p "$T/bb"
	for t in awk cat cp cut date grep head mkdir mv rm sed sleep stat tail touch tr wc; do
		ln -s "$BB" "$T/bb/$t"
	done
	BBPATH=$T/bb: ;;
esac

# --- the fakes -------------------------------------------------------------

# apk. Answers from $FAKE: installed (apk info), depends-NAME (apk info -R),
# have (apk info -e: "name" and "name=ver" lines for what is installed after the
# run; info-e-silent makes it exit 0 and print nothing), version.out (apk version; version-after.out once a commit has run),
# simulate.out, add.out / add.rc, upgrade.out / upgrade.rc, del.out / del.rc.
# A commit replaces the installed database with db-after when there is one. A
# real `apk add name=ver` writes name=ver into the world file; so does this one.
cat > "$T/bin/apk" <<'EOF'
#!/bin/sh
[ "${1:-}" = --wait ] && shift 2
echo "apk $*" >> "$FAKE/calls"
cmd=$1
shift
case $cmd in
update) exit 0 ;;
info)
	case "${1:-}" in
	-R) [ -f "$FAKE/depends-$2" ] || exit 0
		echo "$2-6-r320 depends on:"; cat "$FAKE/depends-$2"; echo ;;
	-L) ;;
	-e) shift
		# As apk does with an argument it cannot read: exit 0, nothing printed.
		[ -e "$FAKE/info-e-silent" ] && exit 0
		for a in "$@"; do
			case $a in
			*=*) grep -qxF -- "$a" "$FAKE/have" 2>/dev/null || exit 1 ;;
			*) grep -q "^$a\(=.*\)\{0,1\}\$" "$FAKE/have" 2>/dev/null || exit 1 ;;
			esac
			echo "${a%%=*}"
		done ;;
	*) cat "$FAKE/installed" 2>/dev/null ;;
	esac
	exit 0 ;;
version)
	if [ -e "$FAKE/committed" ] && [ -f "$FAKE/version-after.out" ]; then
		cat "$FAKE/version-after.out"
	else
		cat "$FAKE/version.out" 2>/dev/null
	fi
	exit 0 ;;
add|upgrade|del)
	f=$cmd
	[ "$cmd" = add ] && [ "${1:-}" = --simulate ] && f=simulate
	if [ "$f" != simulate ]; then
		touch "$FAKE/committed"
		[ -f "$FAKE/db-after" ] && cp "$FAKE/db-after" "$BISCUIT_APK_INSTALLED"
	fi
	if [ "$f" = add ]; then
		for a in "$@"; do
			case $a in
			-*) ;;
			*=*) n=${a%%=*}
				grep -v "^$n\([=~<>].*\)\{0,1\}$" "$BISCUIT_APK_WORLD" > "$FAKE/w.tmp"
				echo "$a" >> "$FAKE/w.tmp"
				cat "$FAKE/w.tmp" > "$BISCUIT_APK_WORLD" ;;
			esac
		done
	fi
	cat "$FAKE/$f.out" 2>/dev/null
	exit "$(cat "$FAKE/$f.rc" 2>/dev/null || echo 0)" ;;
esac
exit 0
EOF

# biscuit-boot-update. status prints $FAKE/status.json, or status-after.json
# once apply or sync has installed the image; status.rc makes it fail. apply
# exits apply.rc and, on success, clears the markers as the real apply does.
# sync clears the markers as the real one does once the slots match. rollback
# exits rollback.rc and, like the real one, leaves the markers alone.
cat > "$T/bin/biscuit-boot-update" <<'EOF'
#!/bin/sh
echo "$1" >> "$FAKE/boot-calls"
case $1 in
status)
	[ -f "$FAKE/status.rc" ] && exit "$(cat "$FAKE/status.rc")"
	if [ -e "$FAKE/applied" ] && [ -f "$FAKE/status-after.json" ]; then
		cat "$FAKE/status-after.json"
	else
		cat "$FAKE/status.json"
	fi ;;
apply)
	rc=$(cat "$FAKE/apply.rc" 2>/dev/null || echo 0)
	if [ "$rc" = 0 ]; then
		touch "$FAKE/applied"
		rm -f "$BISCUIT_STATE_DIR/boot-unsafe" "$BISCUIT_PKGJOB_RUNDIR/boot-unsafe" \
			"$BISCUIT_PKGJOB_RUNDIR/boot-damaged"
		echo "wrote the boot image to boot_a and boot_b"
	else
		echo "biscuit-boot-update: refused (fake exit $rc)" >&2
	fi
	exit "$rc" ;;
sync)
	touch "$FAKE/applied"
	rm -f "$BISCUIT_STATE_DIR/boot-unsafe" "$BISCUIT_PKGJOB_RUNDIR/boot-unsafe" \
		"$BISCUIT_PKGJOB_RUNDIR/boot-damaged"
	echo "sync: in-step" ;;
rollback)
	rc=$(cat "$FAKE/rollback.rc" 2>/dev/null || echo 0)
	[ "$rc" = 0 ] && echo "wrote boot_a: 10799104 bytes"
	exit "$rc" ;;
esac
exit 0
EOF
chmod +x "$T/bin/apk" "$T/bin/biscuit-boot-update"

# --- canned status (keys and layout of biscuit-boot-update status) ----------

ST_SAME='{"last_apply": null, "unsafe_reason": null, "held_reason": null, "ok": true, "available": "aaaa", "installed": "aaaa", "kernel_differs": false, "initramfs_differs": false, "differs": false, "slots_agree": true, "damaged": false, "rolled_back": false, "safe": true, "size": 10799104, "built": "2026-11-14 14:19", "rollback": {"available": true, "kernel_differs": false}}'
ST_DIFF='{"last_apply": null, "unsafe_reason": null, "held_reason": null, "ok": true, "available": "aaaa", "installed": "bbbb", "kernel_differs": false, "initramfs_differs": true, "differs": true, "slots_agree": true, "damaged": false, "rolled_back": false, "safe": false, "size": 10799104, "built": "2026-11-14 14:19", "rollback": {"available": true, "kernel_differs": false}}'
ST_ROLLED='{"last_apply": null, "unsafe_reason": null, "held_reason": null, "ok": true, "available": "aaaa", "installed": "cccc", "kernel_differs": false, "initramfs_differs": true, "differs": true, "slots_agree": true, "damaged": false, "rolled_back": true, "safe": true, "size": 10799104, "built": "2026-11-14 14:19", "rollback": {"available": true, "kernel_differs": false}}'
ST_REFUSED='{"last_apply": null, "unsafe_reason": null, "held_reason": null, "ok": false, "error": "/boot/initramfs-extra is not gzip; stage 1 could not unpack it", "differs": null, "safe": false, "damaged": false, "rollback": {"available": false}}'
# As v1.0's tool reported a build it refused: no differs key at all.
ST_OLD_REFUSED='{"ok": false, "error": "initramfs is not gzip", "last_apply": null, "rollback": {"available": false}}'
ST_UNSUPPORTED='{"last_apply": null, "unsafe_reason": null, "held_reason": null, "ok": false, "unsupported": true, "error": "this Echo has the older boot partition layout"}'
# A damage record while the slots read back as /boot builds: ok, no difference, not safe.
ST_DAMAGED='{"last_apply": null, "unsafe_reason": null, "held_reason": null, "ok": true, "available": "aaaa", "installed": "aaaa", "kernel_differs": false, "initramfs_differs": false, "differs": false, "slots_agree": true, "damaged": true, "rolled_back": false, "safe": false, "size": 10799104, "built": "2026-11-14 14:19", "rollback": {"available": true, "kernel_differs": false}}'

# --- canned apk output (real lines) -----------------------------------------

# The settings page's Update (apk add name=ver), as v1.0's job ran it.
OUT_UPDATE='(1/3) Purging device-amazon-biscuit-pulseaudio (6-r295)
(2/3) Upgrading boot-deploy (0.24.0-r1 -> 0.25.0-r10)
(3/3) Upgrading device-amazon-biscuit (6-r295 -> 6-r320)
  Executing device-amazon-biscuit-6-r320.pre-upgrade
  Executing device-amazon-biscuit-6-r320.post-upgrade
Executing busybox-1.38.0-r7.trigger
Executing postmarketos-mkinitfs-2.11.1-r0.trigger
* ==> Installing: /boot/initramfs-extra
* ==> Installing: /boot/boot.img
Executing postmarketos-base-76-r0.trigger
OK: 508.0 MiB in 350 packages'

# The mkinitfs trigger failing because boot-deploy refused, and apk's tally.
TRIG_FAIL='Executing postmarketos-mkinitfs-2.12.2-r0.trigger
* 14:25:07.456149 boot-deploy failed
ERROR: lib/apk/exec/postmarketos-mkinitfs-2.12.2-r0.trigger: exited with error 1
Executing postmarketos-base-78-r0.trigger
1 error; 515.0 MiB in 356 packages'

HELD_NOTE='The new start-up files were not installed: initramfs-extra is not gzip (it starts 28b5). This Echo still starts from the previous ones.'

# apk version's header, with nothing newer under it.
VER_HEAD='Installed:                                Available:'

# apk upgrade: 9 changes, padded and unpadded numbers, after the download list.
OUT_SYSUPDATE='Downloading 165 packages...
(  1/165) Downloading musl-1.2.6-r6
( 41/165) Downloading boot-deploy-0.25.0-r0
(165/165) Downloading mpv-libs-0.41.0-r9
Proceeding with upgrade...
(  1/170) Upgrading musl (1.2.6-r4 -> 1.2.6-r6)
(  9/170) Upgrading ca-certificates-bundle (20260909-r0 -> 20261020-r0)
( 41/170) Upgrading boot-deploy (0.24.0-r1 -> 0.25.0-r0)
( 42/170) Upgrading postmarketos-mkinitfs (2.11.1-r0 -> 2.12.2-r0)
(104/170) Upgrading bluez-alsa (4.3.1-r0 -> 5.0.0-r0)
(144/170) Installing c-ares (1.34.9-r0)
(150/170) Downgrading libsixel (1.10.5-r0 -> 1.8.7_p2-r0)
(164/170) Upgrading py3-multidict (6.8.0-r0 -> 7.2.1-r0)
(170/170) Upgrading mpv-libs (0.41.0-r5 -> 0.41.0-r9)'

# --- harness ----------------------------------------------------------------

# new_case: a fresh job root; FAKE, RUN, STATE and the world in it.
new_case() {
	n=$((n + 1))
	C=$T/case$n
	FAKE=$C/fake RUN=$C/run STATE=$C/state WORLDF=$C/world
	mkdir -p "$FAKE" "$RUN" "$STATE"
	printf 'device-amazon-biscuit\nalpine-base\n' > "$WORLDF"
	echo device-amazon-biscuit > "$FAKE/installed"
	printf 'Installed:                                Available:\ndevice-amazon-biscuit-6-r295 < 6-r320\n' > "$FAKE/version.out"
	printf '%s\n' "$ST_SAME" > "$FAKE/status.json"
	printf 'device-amazon-biscuit\ndevice-amazon-biscuit=6-r320\n' > "$FAKE/have"
	echo "$VER_HEAD" > "$FAKE/version-after.out"
	DB=$C/installed-db
	db_pkg device-amazon-biscuit 6-r295 > "$DB"
	errs=""
}
n=0

# One package's entry in apk's installed database, as apk-tools 3 writes it
# (fields in its order; FLAGS is the f: field, left out when empty).
db_pkg() {   # NAME VERSION [FLAGS]
	printf 'C:Q1abcdefghijklmnopqrstuvwxyz0123=\nP:%s\nV:%s\nA:aarch64\nS:1000\nI:4096\nT:%s\n' "$1" "$2" "$1"
	printf 'U:https://postmarketos.org\nL:GPL-2.0-or-later\no:%s\nm:Maintainer\nt:1790000000\nc:0123456789abcdef\n' "$1"
	[ -n "${3:-}" ] && printf 'f:%s\n' "$3"
	printf 'F:usr/bin\nR:%s\nZ:Q1abcdefghijklmnopqrstuvwxyz0123=\n\n' "$1"
}

job() {   # ACTION [PACKAGE...]
	env PATH="$T/bin:$BBPATH$PATH" FAKE="$FAKE" \
		BISCUIT_PKGJOB_RUNDIR="$RUN" BISCUIT_PKGJOB_LOG="$C/pkgjob.log" \
		BISCUIT_APK_WORLD="$WORLDF" APK_REPOSITORIES="$C/repositories" \
		BISCUIT_APK_INSTALLED="$DB" \
		BISCUIT_BOOT_UPDATE="$T/bin/biscuit-boot-update" \
		BISCUIT_STATE_DIR="$STATE" BISCUIT_BOOT_SYNC_LOG="$C/boot-sync.log" \
		$JOB_SH "$JOB" "$@" > "$C/job.out" 2>&1
}

field() { sed -n "s/^$1=//p" "$RUN/status"; }

expect() {   # WHAT TEST...
	_what=$1
	shift
	"$@" || errs="$errs; $_what"
}
state_is() { [ "$(field state)" = "$1" ]; }
msg_has() { field message | grep -qF -- "$1"; }
msg_lacks() { ! field message | grep -qF -- "$1"; }
called() { grep -qx "$1" "$FAKE/boot-calls" 2>/dev/null; }
world_is() { [ "$(cat "$WORLDF")" = "$1" ]; }

result() {   # NAME
	if [ -z "$errs" ]; then
		echo "PASS $1"
	else
		echo "FAIL $1:${errs#;}"
		echo "     state=$(field state) message=$(field message)"
		fails=$((fails + 1))
	fi
}

# --- after an update: "Restart to finish" only when it is true -------------

new_case
printf '%s\n' "$OUT_UPDATE" > "$FAKE/add.out"
job update device-amazon-biscuit
expect "state ok" state_is ok
expect "message" msg_has "Updated to 6-r320. Restart to finish."
expect "no apply" eval '! called apply'
expect "reboot-required" test -e "$RUN/reboot-required"
expect "world unpinned after apk" world_is "$(printf 'alpine-base\ndevice-amazon-biscuit')"
result "update, slots already hold /boot (the commit hook wrote them): Restart to finish"

new_case
printf '%s\n' "$OUT_UPDATE" > "$FAKE/add.out"
printf '%s\n' "$ST_REFUSED" > "$FAKE/status.json"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "no Restart to finish" msg_lacks "Restart to finish"
expect "says why" msg_has "restarting is not safe yet: /boot/initramfs-extra is not gzip"
expect "Do not restart" msg_has "Do not restart."
expect "no apply" eval '! called apply'
result "update, status ok:false (build refused): no Restart to finish"

new_case
printf '%s\n' "$OUT_UPDATE" > "$FAKE/add.out"
printf '%s\n' "$ST_OLD_REFUSED" > "$FAKE/status.json"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "no Restart to finish" msg_lacks "Restart to finish"
expect "says why" msg_has "initramfs is not gzip"
result "update, status ok:false with no differs key: no Restart to finish"

new_case
printf '%s\n' "$OUT_UPDATE" > "$FAKE/add.out"
echo 1 > "$FAKE/status.rc"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "generic reason" msg_has "the boot partitions do not hold what /boot builds"
result "update, no status at all: no Restart to finish"

new_case
printf '%s\n' "$OUT_UPDATE" > "$FAKE/add.out"
printf '%s\n' "$ST_SAME" > "$RUN/boot-status.json"
echo 1 > "$FAKE/status.rc"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "no Restart to finish" msg_lacks "Restart to finish"
expect "stale status gone" eval '[ ! -e "$RUN/boot-status.json" ]'
result "update, status fails after an earlier safe one: the old status is not taken as safe"

new_case
printf '%s\n' "$OUT_UPDATE" > "$FAKE/add.out"
printf '%s\n' "$ST_DAMAGED" > "$FAKE/status.json"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "no Restart to finish" msg_lacks "Restart to finish"
result "update, status says safe false (damage record): no Restart to finish"

new_case
printf '%s\n' "$OUT_UPDATE" > "$FAKE/add.out"
printf '%s\n' "$ST_REFUSED" > "$FAKE/status.json"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "persistent marker" grep -qs "/boot/initramfs-extra is not gzip" "$STATE/boot-unsafe"
expect "run marker" test -e "$RUN/boot-unsafe"
expect "boot-damaged" test -e "$RUN/boot-damaged"
result "update, unsafe from the status alone (no hook marker): the job writes the markers the server refuses Restart on"

new_case
printf '%s\n' "$OUT_UPDATE" > "$FAKE/add.out"
printf '%s\n' "$ST_DIFF" > "$FAKE/status.json"
printf '%s\n' "$ST_SAME" > "$FAKE/status-after.json"
job update device-amazon-biscuit
expect "state ok" state_is ok
expect "message" msg_has "Updated to 6-r320. Restart to finish."
expect "apply ran" called apply
expect "boot-verified" test -e "$RUN/boot-verified"
result "update, slots differ and the hook did not write them: job applies, then Restart to finish"

new_case
printf '%s\n' "$OUT_UPDATE" > "$FAKE/add.out"
printf '%s\n' "$ST_DIFF" > "$FAKE/status.json"
echo 3 > "$FAKE/apply.rc"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "apply ran" called apply
expect "no Restart to finish" msg_lacks "Restart to finish"
expect "Do not restart" msg_has "Do not restart."
result "update, slots differ and apply refuses (exit 3): Do not restart"

new_case
printf '%s\n' "$OUT_UPDATE" > "$FAKE/add.out"
printf '%s\n' "$ST_DIFF" > "$FAKE/status.json"
echo 4 > "$FAKE/apply.rc"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "boot-damaged" test -e "$RUN/boot-damaged"
expect "Do not restart" msg_has "Do not restart."
result "update, apply may have damaged a slot (exit 4): boot-damaged, Do not restart"

new_case
printf '%s\n' "$OUT_UPDATE" > "$FAKE/add.out"
echo "The start-up files in /boot do not match the boot partitions, and the new boot image cannot be installed: boot.img was not built from /boot/initramfs" > "$STATE/boot-unsafe"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "hook's reason" msg_has "restarting is not safe yet: The start-up files in /boot do not match"
expect "no apply" eval '! called apply'
result "update, commit hook marked restarting unsafe: its reason, no Restart to finish"

new_case
printf '%s\n' "$OUT_UPDATE" > "$FAKE/add.out"
touch "$RUN/boot-damaged"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "no Restart to finish" msg_lacks "Restart to finish"
result "update, boot-damaged in the run directory: no Restart to finish"

new_case
printf '%s\n' "$OUT_UPDATE" > "$FAKE/add.out"
printf '%s\n' "$ST_ROLLED" > "$FAKE/status.json"
job update device-amazon-biscuit
expect "state ok" state_is ok
expect "message" msg_has "Restart to finish."
expect "no apply" eval '! called apply'
result "update, a Put back stands: Restart to finish, nothing written"

new_case
printf '%s\n' "$OUT_UPDATE" > "$FAKE/add.out"
printf '%s\n' "$ST_UNSUPPORTED" > "$FAKE/status.json"
job update device-amazon-biscuit
expect "state ok" state_is ok
expect "no apply" eval '! called apply'
result "update, older hand-flashed layout (unsupported): Restart to finish, nothing written"

# --- the boot-deploy guard refused the new start-up files ------------------

new_case
printf '%s\n%s\n' "$OUT_UPDATE" "$TRIG_FAIL" > "$FAKE/add.out"
echo 1 > "$FAKE/add.rc"
echo "$HELD_NOTE" > "$STATE/boot-held"
job update device-amazon-biscuit
expect "state ok" state_is ok
expect "message" msg_has "Updated to 6-r320. The new start-up files were not installed: initramfs-extra is not gzip"
expect "Restart to finish" msg_has "This Echo still starts from the previous ones. Restart to finish."
result "update, only the mkinitfs trigger failed and the guard left its note: Restart to finish"

new_case
printf '%s\n%s\nERROR: busybox-1.38.0-r8.post-upgrade: script exited with error 1\n' "$OUT_UPDATE" "$TRIG_FAIL" > "$FAKE/add.out"
echo 1 > "$FAKE/add.rc"
echo "$HELD_NOTE" > "$STATE/boot-held"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "did not complete" msg_has "The update did not complete"
result "update, the trigger and another error: did not complete"

new_case
printf '%s\n%s\n' "$OUT_UPDATE" "$TRIG_FAIL" > "$FAKE/add.out"
echo 1 > "$FAKE/add.rc"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "did not complete" msg_has "The update did not complete: lib/apk/exec/postmarketos-mkinitfs"
result "update, trigger failed without the guard's note: did not complete"

# --- Update all: count, Python hold ----------------------------------------

new_case
printf '%s\n' "$OUT_SYSUPDATE" > "$FAKE/upgrade.out"
job sysupdate
expect "state ok" state_is ok
expect "count" msg_has "Updated 9 system package(s). Restart to finish."
result "sysupdate counts padded Upgrading, Installing and Downgrading lines (9)"

new_case
printf '%s\n%s\n' "$OUT_SYSUPDATE" "$TRIG_FAIL" > "$FAKE/upgrade.out"
echo 1 > "$FAKE/upgrade.rc"
echo "$HELD_NOTE" > "$STATE/boot-held"
job sysupdate
expect "state ok" state_is ok
expect "message" msg_has "Updated 9 system package(s). The new start-up files were not installed"
expect "Restart to finish" msg_has "Restart to finish."
result "sysupdate, only the trigger failed with the guard's note: Restart to finish"

new_case
printf '%s\n' "$OUT_SYSUPDATE" > "$FAKE/upgrade.out"
printf 'device-amazon-biscuit\npython3~3.14\nalpine-base\n' > "$WORLDF"
printf 'device-amazon-biscuit\ndevice-amazon-biscuit-voice\ndevice-amazon-biscuit-sendspin\n' > "$FAKE/installed"
printf 'device-amazon-biscuit=6-r320\npython3~3.14\nso:libportaudio.so.2\n' > "$FAKE/depends-device-amazon-biscuit-sendspin"
printf 'device-amazon-biscuit=6-r320\npython3~3.14\nso:libmpv.so.2\n' > "$FAKE/depends-device-amazon-biscuit-voice"
job sysupdate
expect "hold out, python3 in" world_is "$(printf 'device-amazon-biscuit\nalpine-base\npython3')"
result "sysupdate, both apps declare python3~: the hold is taken out"

new_case
printf '%s\n' "$OUT_SYSUPDATE" > "$FAKE/upgrade.out"
printf 'device-amazon-biscuit\npython3~3.14\nalpine-base\n' > "$WORLDF"
printf 'device-amazon-biscuit\ndevice-amazon-biscuit-voice\ndevice-amazon-biscuit-sendspin\n' > "$FAKE/installed"
printf 'device-amazon-biscuit=6-r320\npython3~3.14\nso:libportaudio.so.2\n' > "$FAKE/depends-device-amazon-biscuit-sendspin"
printf 'device-amazon-biscuit=6-r295\n' > "$FAKE/depends-device-amazon-biscuit-voice"
job sysupdate
expect "hold kept" world_is "$(printf 'device-amazon-biscuit\npython3~3.14\nalpine-base')"
result "sysupdate, one app from before r320 (no python3~): the hold stays"

new_case
printf '%s\n' "$OUT_SYSUPDATE" > "$FAKE/upgrade.out"
printf 'device-amazon-biscuit\nalpine-base\n' > "$WORLDF"
job sysupdate
expect "no python3 added" world_is "$(printf 'device-amazon-biscuit\nalpine-base')"
result "sysupdate, no hold in the world file: nothing added"

new_case
printf '%s\n' "$OUT_SYSUPDATE" > "$FAKE/upgrade.out"
printf 'device-amazon-biscuit\npython3~3.14\nalpine-base\n' > "$WORLDF"
job sysupdate
expect "hold kept" world_is "$(printf 'device-amazon-biscuit\npython3~3.14\nalpine-base')"
result "sysupdate, no app installed: the hold stays"

new_case
printf '%s\n' "$OUT_SYSUPDATE" > "$FAKE/upgrade.out"
printf 'device-amazon-biscuit\npython3~3.14\nalpine-base\n' > "$WORLDF"
: > "$FAKE/installed"
job sysupdate
expect "hold kept" world_is "$(printf 'device-amazon-biscuit\npython3~3.14\nalpine-base')"
result "sysupdate, apk info lists nothing: the hold stays"

# --- world pins left behind ------------------------------------------------

new_case
printf 'device-amazon-biscuit=6-r320\ndevice-amazon-biscuit-voice><Q1abcdefghijklmnopqrstuvwxyz0123=\nlinux-amazon-biscuit~7.0\nboot-deploy=0.24.0-r1\npostmarketos-mkinitfs<2.12\npython3~3.14\nnano=8.4-r0\nalpine-base\n' > "$WORLDF"
echo "" > "$FAKE/version.out"
job check device-amazon-biscuit
expect "pins stripped" world_is "$(printf 'device-amazon-biscuit\ndevice-amazon-biscuit-voice\nlinux-amazon-biscuit\nboot-deploy\npostmarketos-mkinitfs\npython3~3.14\nnano=8.4-r0\nalpine-base')"
result "every job starts by taking pins of ours and of the boot tools out of the world file"

# --- an app install that would move this Echo's own packages ---------------

new_case
printf '( 1/46) Installing c-ares (1.34.9-r0)\n( 2/46) Downgrading device-amazon-biscuit (6-r287 -> 6-r286)\n' > "$FAKE/simulate.out"
job add device-amazon-biscuit-voice
expect "state failed" state_is failed
expect "reason version" eval '[ "$(field reason)" = version ]'
expect "which releases" msg_has "older release (r286) than this Echo runs (r287)"
expect "nothing installed" eval '! grep -q "^apk add --no-progress" "$FAKE/calls"'
result "add, apk would downgrade the core, padded number: refused"

new_case
printf '(1/2) Downgrading device-amazon-biscuit (6-r10 -> 6-r9)\n' > "$FAKE/simulate.out"
job add device-amazon-biscuit-voice
expect "reason version" eval '[ "$(field reason)" = version ]'
result "add, apk would downgrade the core, unpadded number: refused"

new_case
printf '(12/46) Upgrading py3-numpy (2.4.1-r0 -> 2.5.4-r0)\n' > "$FAKE/simulate.out"
printf '(12/46) Upgrading py3-numpy (2.4.1-r0 -> 2.5.4-r0)\n(46/46) Upgrading device-amazon-biscuit (6-r295 -> 6-r320)\n' > "$FAKE/add.out"
job add device-amazon-biscuit-voice
expect "state ok" state_is ok
expect "restart" msg_has "This Echo's own software changed with it: restart to finish."
result "add, apk moved the core after all, slots in step: restart to finish"

new_case
printf '(12/46) Upgrading py3-numpy (2.4.1-r0 -> 2.5.4-r0)\n' > "$FAKE/simulate.out"
printf '(46/46) Upgrading device-amazon-biscuit (6-r295 -> 6-r320)\n' > "$FAKE/add.out"
printf '%s\n' "$ST_REFUSED" > "$FAKE/status.json"
job add device-amazon-biscuit-voice
expect "not safe" msg_has "and restarting is not safe yet: /boot/initramfs-extra is not gzip"
expect "no restart to finish" msg_lacks "restart to finish"
result "add, apk moved the core after all, status ok:false: Do not restart"

# --- Check for updates again, while restarting is marked unsafe ------------

new_case
echo "" > "$FAKE/version.out"
echo "The boot partitions could not be checked after the update: timeout" > "$STATE/boot-unsafe"
printf '%s\n' "$ST_DIFF" > "$FAKE/status.json"
printf '%s\n' "$ST_SAME" > "$FAKE/status-after.json"
job check device-amazon-biscuit
expect "sync ran" called sync
expect "marker gone" eval '[ ! -e "$STATE/boot-unsafe" ]'
expect "sync log" grep -qs "sync: in-step" "$C/boot-sync.log"
expect "status after the sync" grep -qs '"differs": false' "$RUN/boot-status.json"
expect "up to date" msg_has "Up to date."
result "check while marked unsafe: runs the sync, then records the status"

new_case
echo "" > "$FAKE/version.out"
job check device-amazon-biscuit
expect "no sync" eval '! called sync'
expect "status" called status
result "check, nothing marked: no sync"

# --- Put back while restarting is marked unsafe ----------------------------

new_case
echo "A boot partition may be damaged: boot_b: test" > "$STATE/boot-unsafe"
echo "A boot partition may be damaged: boot_b: test" > "$RUN/boot-unsafe"
printf '%s\n' "$ST_ROLLED" > "$FAKE/status.json"
job bootrollback
expect "sync ran" called sync
expect "markers gone" eval '[ ! -e "$STATE/boot-unsafe" ] && [ ! -e "$RUN/boot-unsafe" ]'
expect "restart" msg_has "The previous boot image is back. Restart to use it."
result "Put back after a damaged install: the sync clears the mark, Restart to use it"

new_case
echo "The start-up files in /boot do not match the boot partitions" > "$STATE/boot-unsafe"
printf '%s\n' "$ST_DIFF" > "$FAKE/status.json"
job bootrollback
expect "no sync" eval '! called sync'
expect "marker kept" test -e "$STATE/boot-unsafe"
expect "not safe" msg_has "The previous boot image is back. Restarting is not safe yet: The start-up files"
expect "no Restart to use it" msg_lacks "Restart to use it"
result "Put back that the status does not confirm: the mark stays, no Restart to use it"

# --- an earlier refusal left apk's error count behind ----------------------
#
# The guard refused once, so apk marked postmarketos-mkinitfs broken (f:s), and
# every later commit ends "1 error" and exits 1 with no ERROR line, until a
# newer mkinitfs is installed. A later update or app job that did everything,
# with the boot partitions in step, is a success in the usual words. Each route
# runs that case, then one twin per piece of evidence the job relies on, each
# of which must still fail and offer no restart. The boot-side twins that an
# app install or removal does not depend on (boot-held, a Put back, the older
# layout) are successes on those two routes.

# The next release, as apk printed it in the replay of this case.
OUT_NEXT='(1/3) Upgrading device-amazon-biscuit-pulseaudio (6-r320 -> 6-r321)
(2/3) Upgrading device-amazon-biscuit (6-r320 -> 6-r321)
  Executing device-amazon-biscuit-6-r321.pre-upgrade
  Executing device-amazon-biscuit-6-r321.post-upgrade
(3/3) Upgrading device-amazon-biscuit-nonfree-firmware (6-r320 -> 6-r321)
Executing busybox-1.38.0-r7.trigger
Executing postmarketos-mkinitfs-2.11.1-r0.trigger
* biscuit-guard: saved the /boot set boot_a was built from (01c03b7c7fdd)
* biscuit-guard: passed: initramfs and initramfs-extra are gzip and complete, boot-deploy has the MediaTek fix
* ==> Installing: /boot/initramfs-extra
* ==> Installing: /boot/boot.img
Executing postmarketos-base-76-r0.trigger'
OUT_SYS_NEXT='(1/3) Upgrading musl (1.2.6-r4 -> 1.2.6-r6)
(2/3) Upgrading ca-certificates-bundle (20260909-r0 -> 20261020-r0)
(3/3) Upgrading py3-multidict (6.8.0-r0 -> 7.2.1-r0)
Executing busybox-1.38.0-r7.trigger
Executing ca-certificates-20261020-r0.trigger'
OUT_ADD_NEXT='(1/2) Installing py3-numpy (2.4.1-r0)
(2/2) Installing device-amazon-biscuit-voice (6-r321)
  Executing device-amazon-biscuit-voice-6-r321.post-install'
OUT_DEL_NEXT='(1/2) Purging device-amazon-biscuit-voice (6-r321)
(2/2) Purging py3-numpy (2.4.1-r0)'
TALLY1='1 error; 508.0 MiB in 351 packages'
TALLY2='2 errors; 508.0 MiB in 351 packages'
ERR_OTHER='ERROR: device-amazon-biscuit-6-r321.post-upgrade: script exited with error 1'

# The database after the refusal: mkinitfs marked broken (s). busybox's S says
# only how its checksums are stored, which apk does not count.
db_marked() {
	db_pkg busybox 1.38.0-r7 S
	db_pkg postmarketos-mkinitfs 2.11.1-r0 s
	db_pkg device-amazon-biscuit 6-r321
	db_pkg device-amazon-biscuit-nonfree-firmware 6-r321
}

msg_is() { [ "$(field message)" = "$1" ]; }

# A marked package that this run installed again and that apk marked again: a
# failure of this run that apk reports with only a WARNING (a file's owner,
# mode or time that could not be set). The database after the run.
UP_MKINITFS='( 4/4) Upgrading postmarketos-mkinitfs (2.11.1-r0 -> 2.12.2-r0)'
WARN_MKINITFS='WARNING: postmarketos-mkinitfs-2.12.2-r0: failed to preserve usr/share/mkinitfs/hooks/10-biscuit.sh: Operation not permitted'
db_remarked() {
	db_pkg busybox 1.38.0-r7 S
	db_pkg postmarketos-mkinitfs 2.12.2-r0 f
	db_pkg device-amazon-biscuit 6-r321
	db_pkg device-amazon-biscuit-nonfree-firmware 6-r321
}

# The named packages of an Update with names (sysnamed).
SYS_NAMES='musl ca-certificates-bundle py3-multidict'

# b2_case ROUTE: a fresh case in which ROUTE's job did everything it was asked,
# the boot partitions are in step, and apk counted one error for the mark.
# sysnamed is a system update of named packages (apk add -u NAME...).
b2_case() {   # update|sysupdate|sysnamed|add|del
	new_case
	R=$1
	db_marked > "$DB"
	printf 'device-amazon-biscuit\ndevice-amazon-biscuit-nonfree-firmware\ndevice-amazon-biscuit-pulseaudio\n' > "$FAKE/installed"
	case $R in
	update)
		OUTF=add BODY=$OUT_NEXT
		{
			echo "$VER_HEAD"
			echo 'device-amazon-biscuit-6-r320                < 6-r321'
			echo 'device-amazon-biscuit-nonfree-firmware-6-r320 < 6-r321'
			echo 'device-amazon-biscuit-pulseaudio-6-r320     < 6-r321'
		} > "$FAKE/version.out"
		for p in device-amazon-biscuit device-amazon-biscuit-nonfree-firmware device-amazon-biscuit-pulseaudio; do
			printf '%s\n%s=6-r321\n' "$p" "$p"
		done > "$FAKE/have" ;;
	sysupdate)
		OUTF=upgrade BODY=$OUT_SYS_NEXT
		# Not boot-critical, held by the apps: no reason to fail.
		printf '%s\n%s\n' "$VER_HEAD" 'python3-3.14.10-r1                      < 3.15.0-r0' > "$FAKE/version-after.out" ;;
	sysnamed)
		OUTF=add BODY=$OUT_SYS_NEXT
		for p in $SYS_NAMES; do echo "$p"; done > "$FAKE/have" ;;
	add)
		OUTF=add BODY=$OUT_ADD_NEXT
		printf 'device-amazon-biscuit\ndevice-amazon-biscuit=6-r321\ndevice-amazon-biscuit-voice\ndevice-amazon-biscuit-voice=6-r321\n' > "$FAKE/have" ;;
	del)
		OUTF=del BODY=$OUT_DEL_NEXT ;;
	esac
	printf '%s\n%s\n' "$BODY" "$TALLY1" > "$FAKE/$OUTF.out"
	echo 1 > "$FAKE/$OUTF.rc"
}

b2_run() {
	case $R in
	update) job update device-amazon-biscuit ;;
	sysupdate) job sysupdate ;;
	# shellcheck disable=SC2086
	sysnamed) job sysupdate $SYS_NAMES ;;
	add) job add device-amazon-biscuit-voice ;;
	del) job del device-amazon-biscuit-voice ;;
	esac
}

b2_good() {   # NAME
	expect "state ok" state_is ok
	case $R in
	update) expect "usual words" msg_is "Updated to 6-r321. Restart to finish." ;;
	sysupdate|sysnamed) expect "usual words" msg_is "Updated 3 system package(s). Restart to finish." ;;
	add) expect "usual words" msg_is "Installed." ;;
	del) expect "usual words" msg_is "Removed." ;;
	esac
	case $R in
	update|sysupdate|sysnamed)
		expect "reboot-required" test -e "$RUN/reboot-required"
		expect "no apply" eval '! called apply' ;;
	esac
	result "$R after an earlier refusal: $1"
}

b2_bad() {   # NAME
	expect "state failed" state_is failed
	expect "no restart offered" msg_lacks "estart to finish"
	expect "no reboot-required" eval '[ ! -e "$RUN/reboot-required" ]'
	result "$R after an earlier refusal, twin: $1: fails"
}

for R0 in update sysupdate sysnamed add del; do
	b2_case $R0
	b2_run
	b2_good "apk exit 1, \"1 error\", no ERROR line, everything done, boot in step: success"

	# 4. something asked for is not there.
	b2_case $R0
	case $R in
	update) printf 'device-amazon-biscuit\ndevice-amazon-biscuit=6-r321\ndevice-amazon-biscuit-nonfree-firmware\ndevice-amazon-biscuit-nonfree-firmware=6-r321\ndevice-amazon-biscuit-pulseaudio\ndevice-amazon-biscuit-pulseaudio=6-r320\n' > "$FAKE/have" ;;
	sysupdate) printf '%s\n%s\n' "$VER_HEAD" 'postmarketos-mkinitfs-2.11.1-r0         < 2.12.2-r0' > "$FAKE/version-after.out" ;;
	# Named, so behind counts though musl is not boot-critical.
	sysnamed) printf '%s\n%s\n' "$VER_HEAD" 'musl-1.2.6-r4                           < 1.2.6-r6' > "$FAKE/version-after.out" ;;
	add) printf 'device-amazon-biscuit\ndevice-amazon-biscuit=6-r321\n' > "$FAKE/have" ;;
	del) db_pkg device-amazon-biscuit-voice 6-r321 >> "$DB" ;;
	esac
	b2_run
	b2_bad "a package left behind"

	# 4. apk info -e exiting 0 and printing nothing does not show a package
	# installed; nor does apk version without its header show none behind.
	case $R0 in
	update|sysnamed|add)
		b2_case $R0
		touch "$FAKE/info-e-silent"
		b2_run
		b2_bad "apk info -e exits 0 and prints nothing"
	esac
	case $R0 in
	sysupdate|sysnamed)
		b2_case $R0
		: > "$FAKE/version-after.out"
		b2_run
		b2_bad "apk version prints no header"
	esac
	case $R0 in
	sysnamed)
		b2_case $R0
		printf 'musl\nca-certificates-bundle\n' > "$FAKE/have"
		b2_run
		b2_bad "a named package not installed"
	esac

	# 1. this run's own error.
	b2_case $R0
	printf '%s\n%s\n%s\n' "$BODY" "$ERR_OTHER" "$TALLY1" > "$FAKE/$OUTF.out"
	b2_run
	b2_bad "an ERROR line"

	# 2. no tally, or an exit status that is not the tally.
	b2_case $R0
	printf '%s\n' "$BODY" > "$FAKE/$OUTF.out"
	b2_run
	b2_bad "no closing tally"

	b2_case $R0
	echo 3 > "$FAKE/$OUTF.rc"
	b2_run
	b2_bad "exit status 3, tally 1"

	# 3. more errors than marks, or the mark was this run's to clear.
	b2_case $R0
	printf '%s\n%s\n' "$BODY" "$TALLY2" > "$FAKE/$OUTF.out"
	echo 2 > "$FAKE/$OUTF.rc"
	b2_run
	b2_bad "2 errors, 1 mark"

	b2_case $R0
	{ db_pkg busybox 1.38.0-r7 S; db_pkg postmarketos-mkinitfs 2.11.1-r0; } > "$FAKE/db-after"
	b2_run
	b2_bad "the mark gone after the run, 1 error counted"

	b2_case $R0
	{ db_pkg busybox 1.38.0-r7 S; db_pkg postmarketos-mkinitfs 2.11.1-r0; } > "$DB"
	{ db_pkg busybox 1.38.0-r7 S; db_pkg postmarketos-mkinitfs 2.11.1-r0 s; } > "$FAKE/db-after"
	b2_run
	b2_bad "the mark new in this run"

	b2_case $R0
	printf '%s\n%s\n%s\n%s\n' "$BODY" "$UP_MKINITFS" "$WARN_MKINITFS" "$TALLY1" > "$FAKE/$OUTF.out"
	db_remarked > "$FAKE/db-after"
	b2_run
	b2_bad "the marked package installed again by this run, marked again (WARNING only)"

	b2_case $R0
	rm -f "$DB"
	b2_run
	b2_bad "apk's database unreadable"

	# 5. the boot side.
	b2_case $R0
	printf '%s\n' "$ST_REFUSED" > "$FAKE/status.json"
	b2_run
	b2_bad "boot status not ok"

	b2_case $R0
	printf '%s\n' "$ST_DAMAGED" > "$FAKE/status.json"
	b2_run
	b2_bad "boot status not safe"

	b2_case $R0
	printf '%s\n' "$ST_DIFF" > "$FAKE/status.json"
	printf '%s\n' "$ST_SAME" > "$FAKE/status-after.json"
	b2_run
	b2_bad "boot status differs"

	# An update needs the boot partitions shown in step with what it
	# installed. An app install or removal only needs restarting not to be
	# unsafe, as after an exit 0: the refusal that left the mark leaves
	# boot-held too, and a Put back or the older layout stands.
	b2_case $R0
	printf '%s\n' "$ST_UNSUPPORTED" > "$FAKE/status.json"
	b2_run
	case $R0 in
	add|del) b2_good "boot status unsupported (older layout): success" ;;
	*) b2_bad "boot status unsupported (older layout)" ;;
	esac

	b2_case $R0
	printf '%s\n' "$ST_ROLLED" > "$FAKE/status.json"
	b2_run
	case $R0 in
	add|del) b2_good "a Put back stands (ok, safe, differs): success" ;;
	*) b2_bad "a Put back stands (ok, safe, differs)" ;;
	esac

	b2_case $R0
	echo 1 > "$FAKE/status.rc"
	b2_run
	b2_bad "boot status unreadable"

	b2_case $R0
	echo "$HELD_NOTE" > "$STATE/boot-held"
	b2_run
	case $R0 in
	add|del) b2_good "boot-held standing (the refusal's own note): success" ;;
	*) b2_bad "boot-held standing" ;;
	esac

	b2_case $R0
	echo "The boot partitions could not be checked after the update: timeout" > "$STATE/boot-unsafe"
	b2_run
	b2_bad "boot-unsafe standing"

	b2_case $R0
	echo "The boot partitions could not be checked after the update: timeout" > "$RUN/boot-unsafe"
	b2_run
	b2_bad "boot-unsafe standing in the run directory only"

	b2_case $R0
	touch "$RUN/boot-damaged"
	b2_run
	b2_bad "boot-damaged standing"
done

# Two marks, two errors: both are accounted for.
b2_case update
db_pkg busybox-extras 1.38.0-r7 fs >> "$DB"
printf '%s\n%s\n' "$BODY" "$TALLY2" > "$FAKE/add.out"
echo 2 > "$FAKE/add.rc"
b2_run
b2_good "two marks, \"2 errors\", exit 2: success"

# This run's refusal on top of the old mark: the guard's note is the message.
b2_case update
printf '%s\n%s\n' "$OUT_UPDATE" "$TRIG_FAIL" > "$FAKE/add.out"
echo "$HELD_NOTE" > "$STATE/boot-held"
b2_run
expect "state ok" state_is ok
expect "held note" msg_has "The new start-up files were not installed"
expect "Restart to finish" msg_has "Restart to finish."
result "update after an earlier refusal, refused again: the guard's note, Restart to finish"

rm -rf "$T"
trap - EXIT
if [ $fails -gt 0 ]; then
	echo "$fails case(s) failed"
	exit 1
fi
echo "all cases passed"
