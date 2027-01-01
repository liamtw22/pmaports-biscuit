#!/bin/sh
# Host test of biscuit-pkgjob.sh's update bookkeeping: when it says "Restart to
# finish" (after a failure too, when apk's commit went on to its end and
# changed the installed packages), how it reads apk's progress lines, which
# world entries it takes out, when it takes out the Python hold, and how it
# tells an error count left by an earlier run's broken package from a failure
# of this run. Not packaged.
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
	for t in awk cat cp cut date grep head mkdir mv rm sed sleep stat tail timeout touch tr wc; do
		ln -s "$BB" "$T/bb/$t"
	done
	BBPATH=$T/bb: ;;
esac

# --- the fakes -------------------------------------------------------------

# apk. Answers from $FAKE: installed (apk info), depends-NAME (apk info -R),
# have (apk info -e: "name" and "name=ver" lines for what is installed after the
# run; info-e-silent makes it exit 0 and print nothing), version.out (apk version; version-after.out once a commit has run),
# simulate.out, add.out / add.rc, upgrade.out / upgrade.rc, del.out / del.rc,
# query.out (apk query, the feed's descriptions as apk-tools 3 prints them),
# update.out / update.rc (apk update; with neither, nothing printed and exit 0).
# A commit replaces the installed database with db-after, and the release file
# with release-after, when there is one. A real `apk add name=ver` writes
# name=ver into the world file; so does this one.
# --progress-fd N (after --wait) is taken off before the call is noted in
# calls, so the cases' patterns keep their meaning; it is noted as
# "COMMAND fd=N" in progress-calls, and one line "1/1 COMMAND" is written to
# that descriptor, the form of apk's own "<done>/<total> <stage>" lines.
cat > "$T/bin/apk" <<'EOF'
#!/bin/sh
[ "${1:-}" = --wait ] && shift 2
pfd=""
[ "${1:-}" = --progress-fd ] && { pfd=$2; shift 2; }
echo "apk $*" >> "$FAKE/calls"
cmd=$1
shift
if [ -n "$pfd" ]; then
	echo "$cmd fd=$pfd" >> "$FAKE/progress-calls"
	case $pfd in
	*[!0-9]*) ;;
	*) eval "echo \"1/1 \$cmd\" >&$pfd" 2>/dev/null ;;
	esac
fi
case $cmd in
update)
	cat "$FAKE/update.out" 2>/dev/null
	exit "$(cat "$FAKE/update.rc" 2>/dev/null || echo 0)" ;;
query)
	cat "$FAKE/query.out" 2>/dev/null
	exit 0 ;;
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
		[ -f "$FAKE/release-after" ] && cp "$FAKE/release-after" "$BISCUIT_RELEASE_FILE"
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
	# A numbered answer per call: the k-th call answers from $f.out.k and
	# $f.rc.k when $f.out.k is there, otherwise from $f.out and $f.rc.
	k=$(( $(cat "$FAKE/n-$f" 2>/dev/null || echo 0) + 1 ))
	echo "$k" > "$FAKE/n-$f"
	out=$FAKE/$f.out rc=$FAKE/$f.rc
	[ -f "$FAKE/$f.out.$k" ] && out=$FAKE/$f.out.$k rc=$FAKE/$f.rc.$k
	cat "$out" 2>/dev/null
	exit "$(cat "$rc" 2>/dev/null || echo 0)" ;;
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
# sleep: returns at once. Each wait is noted in $FAKE/sleeps, and the status
# the job left for it is kept as status-at-sleep.N (the N-th wait). busybox
# sh runs its own sleep applet whatever PATH says, so under it the job's waits
# are real (the cases then wait 0 s) and what this fake notes is checked under
# the other shells only (BB_SLEEP).
cat > "$T/bin/sleep" <<'EOF'
#!/bin/sh
echo "$1" >> "$FAKE/sleeps"
n=$(grep -c . "$FAKE/sleeps")
cp "$BISCUIT_PKGJOB_RUNDIR/status" "$FAKE/status-at-sleep.$n" 2>/dev/null
exit 0
EOF
# rc-service: every call is noted in $FAKE/rc-calls; it exits with the number
# in $FAKE/rc.rc, 1 when there is none (what a missing command did before this
# fake: a service that cannot be started). No service is ever touched.
cat > "$T/bin/rc-service" <<'EOF'
#!/bin/sh
echo "$*" >> "$FAKE/rc-calls"
exit "$(cat "$FAKE/rc.rc" 2>/dev/null || echo 1)"
EOF
# wget, for the release notes: each URL is noted in $FAKE/wget-calls; it
# prints $FAKE/notes.body, or notes.size bytes of "a" (to try the cap), and
# exits wget.rc. No network is ever asked. The job is given it by its whole
# path (BISCUIT_WGET): a busybox built to prefer its own applets would run
# its own wget for the name alone, PATH or not, as it does sleep.
cat > "$T/bin/wget" <<'EOF'
#!/bin/sh
for a in "$@"; do url=$a; done
echo "$url" >> "$FAKE/wget-calls"
if [ -f "$FAKE/notes.size" ]; then
	head -c "$(cat "$FAKE/notes.size")" /dev/zero | tr '\000' a
else
	cat "$FAKE/notes.body" 2>/dev/null
fi
exit "$(cat "$FAKE/wget.rc" 2>/dev/null || echo 0)"
EOF
chmod +x "$T/bin/apk" "$T/bin/biscuit-boot-update" "$T/bin/sleep" "$T/bin/wget" "$T/bin/rc-service"
BB_SLEEP=""
case "$JOB_SH" in busybox*) BB_SLEEP=1 ;; esac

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

# A package's post-upgrade script failed in the middle of a commit, and apk
# went on to its end: the other changes, the triggers (the guard passed, the
# boot image was built) and, on its own line, the closing tally. apk-tools 3
# lines from the replay of N-6's route R4 (candidate 1, 6-r354, run F4b),
# shortened; that test package's post-upgrade exits 1 on purpose.
OUT_SYS_SCRIPT='Downloading 174 packages...
(  1/174) Downloading alpine-baselayout-data-3.8.0-r0
(174/174) Downloading umpv-0.42.0-r0
Proceeding with upgrade...
(  1/179) Upgrading alpine-baselayout-data (3.7.2-r1 -> 3.8.0-r0)
(  3/179) Upgrading busybox (1.38.0-r7 -> 1.38.0-r9)
  Executing busybox-1.38.0-r9.post-upgrade
( 13/179) Upgrading biscuit-replay-r4test (1-r0 -> 1-r1)
  Executing biscuit-replay-r4test-1-r1.post-upgrade
  * replay R4: this post-upgrade fails on purpose (1-r1 from 1-r0)
ERROR: lib/apk/exec/biscuit-replay-r4test-1-r1.post-upgrade: exited with error 1
( 19/179) Upgrading postmarketos-mkinitfs (2.11.1-r0 -> 2.12.2-r1)
  Executing postmarketos-mkinitfs-2.12.2-r1.post-upgrade
(179/179) Upgrading umpv (0.41.0-r5 -> 0.42.0-r0)
Executing busybox-1.38.0-r9.trigger
Executing postmarketos-mkinitfs-2.12.2-r1.trigger
* biscuit-guard: saved the /boot set boot_a was built from (cd48de120fba)
* biscuit-guard: passed: initramfs and initramfs-extra are gzip and complete, boot-deploy has the MediaTek fix
* ==> initramfs: creating boot.img
* ==> Installing: /boot/boot.img
Executing fontconfig-2.18.4-r0.trigger'
TALLY_SYS='1 error; 520.5 MiB in 360 packages'
MSG_SYS_SCRIPT='The system update did not complete: ERROR: lib/apk/exec/biscuit-replay-r4test-1-r1.post-upgrade: exited with error 1.'
# The Update button's run (apk add name=ver), the core's post-upgrade failing
# the same way.
OUT_OURS_SCRIPT='(1/3) Purging device-amazon-biscuit-pulseaudio (6-r295)
(2/3) Upgrading boot-deploy (0.24.0-r1 -> 0.25.0-r10)
(3/3) Upgrading device-amazon-biscuit (6-r295 -> 6-r320)
  Executing device-amazon-biscuit-6-r320.pre-upgrade
  Executing device-amazon-biscuit-6-r320.post-upgrade
ERROR: lib/apk/exec/device-amazon-biscuit-6-r320.post-upgrade: exited with error 1
Executing busybox-1.38.0-r7.trigger
Executing postmarketos-mkinitfs-2.11.1-r0.trigger
* ==> Installing: /boot/initramfs-extra
* ==> Installing: /boot/boot.img
Executing postmarketos-base-76-r0.trigger'
TALLY_OURS='1 error; 508.0 MiB in 350 packages'
MSG_OURS_SCRIPT='The update did not complete: lib/apk/exec/device-amazon-biscuit-6-r320.post-upgrade: exited with error 1.'
# What such a failure adds when apk's commit went on to its end.
CHANGED="This Echo's software changed all the same."
NOT_SAFE_END="Do not restart. Check for updates again later; the Updates page says when restarting is safe."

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
	: > "$C/null"; chmod 666 "$C/null"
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

# apk's database before and after an Update whose changes went in: those of
# OUT_UPDATE and OUT_OURS_SCRIPT (the pulseaudio package purged, boot-deploy
# and the core upgraded). The marks a failed script leaves are left out: the
# job does not read them on a run with an ERROR line.
db_ours() {   # before|after
	if [ "$1" = before ]; then
		db_pkg device-amazon-biscuit-pulseaudio 6-r295
		db_pkg boot-deploy 0.24.0-r1
		db_pkg device-amazon-biscuit 6-r295
	else
		db_pkg boot-deploy 0.25.0-r10
		db_pkg device-amazon-biscuit 6-r320
	fi
}

# The same for an Update all with OUT_SYS_SCRIPT's changes (four of them).
db_sys() {   # before|after
	db_pkg device-amazon-biscuit 6-r295
	if [ "$1" = before ]; then
		db_pkg busybox 1.38.0-r7
		db_pkg biscuit-replay-r4test 1-r0
		db_pkg postmarketos-mkinitfs 2.11.1-r0
		db_pkg umpv 0.41.0-r5
	else
		db_pkg busybox 1.38.0-r9
		db_pkg biscuit-replay-r4test 1-r1
		db_pkg postmarketos-mkinitfs 2.12.2-r1
		db_pkg umpv 0.42.0-r0
	fi
}

# RMAX and RWAIT, when a case sets them, are the job's retry limits
# (BISCUIT_PKGJOB_RETRY_MAX and _WAIT); empty means the job's own defaults.
# ORIG is who started it (BISCUIT_PKGJOB_ORIGIN); the release file is the
# case's own, absent unless the case writes it. The job's exit status is
# kept in $C/job.rc.
job() {   # ACTION [PACKAGE...]
	env PATH="$T/bin:$BBPATH$PATH" FAKE="$FAKE" \
		BISCUIT_PKGJOB_RUNDIR="$RUN" BISCUIT_PKGJOB_LOG="$C/pkgjob.log" \
		BISCUIT_APK_WORLD="$WORLDF" APK_REPOSITORIES="$C/repositories" \
		BISCUIT_APK_INSTALLED="$DB" \
		BISCUIT_BOOT_UPDATE="$T/bin/biscuit-boot-update" \
		BISCUIT_STATE_DIR="$STATE" BISCUIT_BOOT_SYNC_LOG="$C/boot-sync.log" \
		BISCUIT_PKGJOB_RETRY_MAX="${RMAX:-}" BISCUIT_PKGJOB_RETRY_WAIT="${RWAIT:-}" \
		BISCUIT_RELEASE_FILE="$C/release" BISCUIT_PKGJOB_ORIGIN="${ORIG:-}" \
		BISCUIT_WGET="$T/bin/wget" \
		BISCUIT_DEVNULL="$C/null" \
		$JOB_SH "$JOB" "$@" > "$C/job.out" 2>&1
	echo $? > "$C/job.rc"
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
msg_is() { [ "$(field message)" = "$1" ]; }
rc_is() { [ "$(cat "$C/job.rc")" = "$1" ]; }
no_flag() { [ ! -e "$RUN/reboot-required" ]; }
called() { grep -qx "$1" "$FAKE/boot-calls" 2>/dev/null; }
world_lacks_hold() { ! grep -q "^python3[~=<>]" "$WORLDF"; }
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
expect "message" msg_has "Updated to r320. Restart to finish."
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
expect "message" msg_has "Updated to r320. Restart to finish."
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
expect "message" msg_has "Updated to r320. The new start-up files were not installed: initramfs-extra is not gzip"
expect "Restart to finish" msg_has "This Echo still starts from the previous ones. Restart to finish."
result "update, only the mkinitfs trigger failed and the guard left its note: Restart to finish"

new_case
printf '%s\n%s\nERROR: busybox-1.38.0-r8.post-upgrade: script exited with error 1\n' "$OUT_UPDATE" "$TRIG_FAIL" > "$FAKE/add.out"
echo 1 > "$FAKE/add.rc"
echo "$HELD_NOTE" > "$STATE/boot-held"
db_ours before > "$DB"
db_ours after > "$FAKE/db-after"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "did not complete" msg_has "The update did not complete"
expect "changed all the same, the guard's note, Restart to finish" msg_has "$CHANGED $HELD_NOTE Restart to finish."
expect "reboot-required" test -e "$RUN/reboot-required"
result "update, the trigger and another error: did not complete, changed all the same: the guard's note, Restart to finish"

new_case
printf '%s\n%s\n' "$OUT_UPDATE" "$TRIG_FAIL" > "$FAKE/add.out"
echo 1 > "$FAKE/add.rc"
db_ours before > "$DB"
db_ours after > "$FAKE/db-after"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "did not complete" msg_has "The update did not complete: lib/apk/exec/postmarketos-mkinitfs"
expect "changed all the same, Restart to finish" msg_has "exited with error 1. $CHANGED Restart to finish."
expect "reboot-required" test -e "$RUN/reboot-required"
result "update, trigger failed without the guard's note, the boot tool says in step: did not complete, changed all the same: Restart to finish"

# --- Update all: count, Python hold ----------------------------------------

new_case
printf '%s\n' "$OUT_SYSUPDATE" > "$FAKE/upgrade.out"
job sysupdate
expect "state ok" state_is ok
expect "count" msg_has "Updated 8 system packages and installed 1 new one they need. Restart to finish."
result "sysupdate counts padded Upgrading and Downgrading lines (8) and the new package apart (1)"

# The same words for the other shapes of a run: one update; one update and one
# new package; new packages only; one new package.
for shape in "1 0" "1 1" "2 1" "0 2" "0 1"; do
	set -- $shape
	new_case
	{ echo 'Proceeding with upgrade...'
	  i=0; while [ $i -lt "$1" ]; do i=$((i + 1)); echo "($i/9) Upgrading musl$i (1.2.6-r4 -> 1.2.6-r6)"; done
	  k=0; while [ $k -lt "$2" ]; do k=$((k + 1)); echo "($((i + k))/9) Installing c-ares$k (1.34.9-r0)"; done
	} > "$FAKE/upgrade.out"
	job sysupdate
	expect "state ok" state_is ok
	case $shape in
	"1 0") want="Updated 1 system package. Restart to finish." ;;
	"1 1") want="Updated 1 system package and installed 1 new one it needs. Restart to finish." ;;
	"2 1") want="Updated 2 system packages and installed 1 new one they need. Restart to finish." ;;
	"0 2") want="Installed 2 new system packages. Restart to finish." ;;
	"0 1") want="Installed 1 new system package. Restart to finish." ;;
	esac
	expect "words" msg_is "$want"
	expect "reboot-required" test -e "$RUN/reboot-required"
	result "sysupdate says what changed: $1 updated, $2 new"
done

# What an update to the system packages must put right at once (see
# repair_after_system_update): sshd reloaded after an OpenSSH update, and
# /dev/null back to mode 666.
SSH_UP='Proceeding with upgrade...
(1/3) Upgrading openssh-server-common (10.5_p1-r1 -> 10.6_p2-r0)
(2/3) Upgrading openssh-server-pam (10.5_p1-r1 -> 10.6_p2-r0)
(3/3) Upgrading musl (1.2.6-r4 -> 1.2.6-r6)'
modeof() { stat -c %a "$1"; }
rc_calls() { grep -c . "$FAKE/rc-calls" 2>/dev/null || echo 0; }

new_case
printf '%s\n' "$SSH_UP" > "$FAKE/upgrade.out"
echo 0 > "$FAKE/rc.rc"
job sysupdate
expect "state ok" state_is ok
expect "sshd reloaded, once, and only if it runs" test "$(cat "$FAKE/rc-calls")" = "--ifstarted sshd reload"
expect "logged" grep -q 'sshd reloaded for the OpenSSH update' "$C/pkgjob.log"
expect "/dev/null untouched at 666" test "$(modeof "$C/null")" = 666
expect "no mode line in the log" sh -c "! grep -q 'put back to 666' '$C/pkgjob.log'"
result "sysupdate with an OpenSSH update: sshd is reloaded (--ifstarted), /dev/null left alone"

new_case
printf '%s\n' "$SSH_UP" > "$FAKE/upgrade.out"
echo 1 > "$FAKE/rc.rc"
job sysupdate
expect "state ok though the reload failed" state_is ok
expect "msg the same" msg_is "Updated 3 system packages. Restart to finish."
expect "logged" grep -q 'sshd could not be reloaded after the OpenSSH update' "$C/pkgjob.log"
result "sysupdate, the sshd reload fails: the update still succeeds, the log says so"

new_case
printf '%s\n' "$OUT_SYSUPDATE" > "$FAKE/upgrade.out"
job sysupdate
expect "state ok" state_is ok
expect "sshd not asked for anything" test "$(rc_calls)" = 0
result "sysupdate with no OpenSSH update: sshd is left alone"

new_case
printf '%s\n' "$OUT_SYSUPDATE" > "$FAKE/upgrade.out"
chmod 2755 "$C/null"
job sysupdate
expect "state ok" state_is ok
expect "/dev/null is 666 again" test "$(modeof "$C/null")" = 666
expect "logged, with the mode it had" grep -q 'had mode 2755 after the update; put back to 666' "$C/pkgjob.log"
result "sysupdate leaving /dev/null at 2755: put back to 666 and logged"

# apk changed things and then failed: the same repairs.
new_case
printf '%s\n%s\n' "$SSH_UP" "$TRIG_FAIL" > "$FAKE/upgrade.out"
echo 1 > "$FAKE/upgrade.rc"
echo 0 > "$FAKE/rc.rc"
chmod 2755 "$C/null"
job sysupdate
expect "state failed" state_is failed
expect "sshd reloaded" test "$(cat "$FAKE/rc-calls")" = "--ifstarted sshd reload"
expect "/dev/null is 666 again" test "$(modeof "$C/null")" = 666
result "sysupdate that failed after changing OpenSSH and /dev/null: both put right"

new_case
printf '%s\n%s\n' "$OUT_SYSUPDATE" "$TRIG_FAIL" > "$FAKE/upgrade.out"
echo 1 > "$FAKE/upgrade.rc"
echo "$HELD_NOTE" > "$STATE/boot-held"
job sysupdate
expect "state ok" state_is ok
expect "message" msg_has "Updated 8 system packages and installed 1 new one they need. The new start-up files were not installed"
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
expect "hold out, python3 in" world_is "$(printf 'device-amazon-biscuit\nalpine-base\npython3')"
result "sysupdate, no app installed: the hold is taken out"

# The same before an app is added and before our own update: a hold from v1.0
# would refuse apps built for the next Python (3.15 since 26 December 2026).
new_case
printf 'device-amazon-biscuit\npython3~3.14\nalpine-base\n' > "$WORLDF"
job add device-amazon-biscuit-voice
expect "hold out, python3 in" world_is "$(printf 'device-amazon-biscuit\nalpine-base\npython3')"
result "add with no app installed: the hold is taken out first"

new_case
printf 'device-amazon-biscuit\npython3~3.14\nalpine-base\n' > "$WORLDF"
printf 'device-amazon-biscuit\ndevice-amazon-biscuit-voice\n' > "$FAKE/installed"
printf 'device-amazon-biscuit=6-r367\npython3~3.14\nso:libmpv.so.2\n' > "$FAKE/depends-device-amazon-biscuit-voice"
job update device-amazon-biscuit
expect "no hold left" world_lacks_hold
result "update, the installed app declares python3~: the hold is taken out"

new_case
printf 'device-amazon-biscuit\npython3~3.14\nalpine-base\n' > "$WORLDF"
printf 'device-amazon-biscuit\ndevice-amazon-biscuit-voice\n' > "$FAKE/installed"
printf 'device-amazon-biscuit=6-r295\n' > "$FAKE/depends-device-amazon-biscuit-voice"
job update device-amazon-biscuit
expect "hold kept" grep -qx 'python3~3.14' "$WORLDF"
result "update, one app from before r320 (no python3~): the hold stays"

new_case
printf 'device-amazon-biscuit\npython3~3.14\nalpine-base\n' > "$WORLDF"
job check device-amazon-biscuit
expect "hold kept" world_is "$(printf 'device-amazon-biscuit\npython3~3.14\nalpine-base')"
result "check: the hold is left alone"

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

# From v1.1 the tool puts the previous start-up files back as well when it
# kept them, and its record says so: the job's message says both are back.
ST_ROLLED_SET='{"last_apply": {"sha256": "bbbb", "when": 1764000000, "kernel": "k2", "previous_kernel": "k1", "rolled_back": {"sha256": "cccc", "when": 1764900000, "set_restored": true, "newer_saved": true}}, "unsafe_reason": null, "held_reason": null, "ok": true, "available": "cccc", "installed": "cccc", "kernel_differs": false, "initramfs_differs": false, "differs": false, "slots_agree": true, "damaged": false, "rolled_back": true, "install_again": null, "safe": true, "size": 10799104, "built": "2026-11-14 14:19", "rollback": {"available": true, "kernel_differs": false, "modules_missing": true}}'

new_case
printf '%s\n' "$ST_ROLLED_SET" > "$FAKE/status.json"
job bootrollback
expect "state ok" state_is ok
expect "both back" msg_has "The previous boot image and start-up files are back. Restart to use it."
expect "reboot-required" test -e "$RUN/reboot-required"
result "Put back that put the start-up files back too: the image and start-up files are back"

new_case
printf '%s\n' "$ST_ROLLED_SET" | sed 's/"set_restored": true/"set_restored": false/' > "$FAKE/status.json"
job bootrollback
expect "state ok" state_is ok
expect "the image only" msg_has "The previous boot image is back. Restart to use it."
expect "no start-up files" msg_lacks "start-up files are back"
result "Put back with no saved start-up files: the previous boot image is back"

# --- apk's own progress, for the settings page -----------------------------
#
# Every apk call that downloads or installs writes its progress to the
# descriptor --progress-fd names, which the job sends to $RUN/progress afresh
# for each call; the --simulate call is not one of them. A job starts by
# removing the last job's file.

progress_calls_are() { [ "$(cat "$FAKE/progress-calls" 2>/dev/null)" = "$1" ]; }
progress_is() { [ "$(cat "$RUN/progress" 2>/dev/null)" = "$1" ]; }

new_case
printf '%s\n' "$OUT_SYSUPDATE" > "$FAKE/upgrade.out"
echo "99/100 download" > "$RUN/progress"
job sysupdate
expect "state ok" state_is ok
expect "update and upgrade with fd 3" progress_calls_are "$(printf 'update fd=3\nupgrade fd=3')"
expect "the progress file holds the last call's lines only" progress_is "1/1 upgrade"
result "sysupdate: apk update and apk upgrade report progress to fd 3, the file is new for each call"

new_case
printf '%s\n' "$OUT_SYSUPDATE" > "$FAKE/add.out"
job sysupdate musl
expect "update and add -u with fd 3" progress_calls_are "$(printf 'update fd=3\nadd fd=3')"
expect "the add's line" progress_is "1/1 add"
result "sysupdate of named packages: apk add -u reports progress to fd 3"

new_case
printf '%s\n' "$OUT_UPDATE" > "$FAKE/add.out"
job update device-amazon-biscuit
expect "state ok" state_is ok
expect "update and add with fd 3" progress_calls_are "$(printf 'update fd=3\nadd fd=3')"
expect "the add's line" progress_is "1/1 add"
result "update: apk update and apk add name=ver report progress to fd 3"

new_case
printf '(1/1) Installing py3-numpy (2.4.1-r0)\n' > "$FAKE/simulate.out"
printf '(1/1) Installing py3-numpy (2.4.1-r0)\n' > "$FAKE/add.out"
job add device-amazon-biscuit-voice
expect "state ok" state_is ok
expect "simulate ran" grep -q '^apk add --simulate' "$FAKE/calls"
expect "the real add only with fd 3" progress_calls_are "$(printf 'update fd=3\nadd fd=3')"
result "add: the install reports progress to fd 3, the --simulate call does not"

new_case
echo "99/100 install" > "$RUN/progress"
printf '%s\n' "$ST_ROLLED" > "$FAKE/status.json"
job bootrollback
expect "no apk call with progress" eval '[ ! -e "$FAKE/progress-calls" ]'
expect "the last job's progress removed" eval '[ ! -e "$RUN/progress" ]'
result "a job that runs no apk with progress (Put back): the last job's progress file is removed at its start"

new_case
echo "99/100 install" > "$RUN/progress"
printf '(1/1) Purging device-amazon-biscuit-voice (6-r321)\n' > "$FAKE/del.out"
job del device-amazon-biscuit-voice
expect "state ok" state_is ok
expect "the last job's progress removed" eval '[ ! -e "$RUN/progress" ]'
result "del: the last job's progress file is removed at its start"

# --- Update all: a download that did not arrive is tried again -------------
#
# apk downloads every package before it installs any, and a run whose every
# ERROR is a transfer failure, with nothing installed, is run again: at most
# three runs, after 60 s and then 240 s (RWAIT=0 in most cases; the fake
# sleep returns at once, and under busybox sh, where the real sleep runs, every
# case waits 0 s). The fake apk answers each call from upgrade.out.N.

# A run that stopped in its download phase: two downloads failed, nothing
# installed, no closing line (apk-tools 3's form for a failed predownload).
OUT_DL_FAIL='Downloading 165 packages...
(  1/165) Downloading musl-1.2.6-r6
( 41/165) Downloading boot-deploy-0.25.0-r0
ERROR: boot-deploy-0.25.0-r0: I/O error
(165/165) Downloading mpv-libs-0.41.0-r9
ERROR: mpv-libs-0.41.0-r9: I/O error'
OUT_DL_FAIL2='Downloading 2 packages...
(1/2) Downloading boot-deploy-0.25.0-r0
ERROR: boot-deploy-0.25.0-r0: Connection reset by peer
(2/2) Downloading mpv-libs-0.41.0-r9
ERROR: mpv-libs-0.41.0-r9: HTTP 503: Service Unavailable'

upgrade_calls() { grep -c '^apk upgrade' "$FAKE/calls" 2>/dev/null; }
calls_are() { [ "$(upgrade_calls)" = "$1" ]; }
reason_is() { [ "$(field reason)" = "$1" ]; }
sleeps_are() { [ "$(cat "$FAKE/sleeps" 2>/dev/null)" = "$1" ]; }
at_sleep() { sed -n "s/^$2=//p" "$FAKE/status-at-sleep.$1" 2>/dev/null; }
# What the fake sleep noted: checked where it is the sleep that runs.
expect_slept() { [ -n "$BB_SLEEP" ] || expect "$@"; }

new_case
RWAIT=0
printf '%s\n' "$OUT_DL_FAIL" > "$FAKE/upgrade.out.1"
echo 99 > "$FAKE/upgrade.rc.1"
printf '%s\n' "$OUT_SYSUPDATE" > "$FAKE/upgrade.out.2"
job sysupdate
expect "two runs" calls_are 2
expect "state ok" state_is ok
expect "count of the second run" msg_has "Updated 8 system packages and installed 1 new one they need. Restart to finish."
expect "reboot-required" test -e "$RUN/reboot-required"
expect "each run reports progress" progress_calls_are "$(printf 'update fd=3\nupgrade fd=3\nupgrade fd=3')"
expect_slept "the wait's status is running" eval '[ "$(at_sleep 1 state)" = running ]'
expect_slept "the wait's phase" eval '[ "$(at_sleep 1 phase)" = wait ]'
expect_slept "the wait's message" eval '[ "$(at_sleep 1 message)" = "2 of 165 downloads did not arrive. Nothing has been installed yet. Trying again in 0 min (try 2 of 3)." ]'
expect "no phase after the wait" eval '[ -z "$(field phase)" ]'
expect "the first run's output kept" grep -q 'ERROR: mpv-libs-0.41.0-r9: I/O error' "$RUN/sysupdate.out.1"
expect "logged" grep -q 'sysupdate: 2 of 165 downloads failed, nothing installed; run 2 of 3 in 0s' "$C/pkgjob.log"
result "sysupdate, downloads failed then arrived: a second run, Updated"
RWAIT=""

new_case
# Under busybox sh the waits would be real: 0 s there.
[ -z "$BB_SLEEP" ] || RWAIT=0
printf '%s\n' "$OUT_DL_FAIL" > "$FAKE/upgrade.out.1"
echo 99 > "$FAKE/upgrade.rc.1"
printf '%s\n' "$OUT_DL_FAIL2" > "$FAKE/upgrade.out"
echo 99 > "$FAKE/upgrade.rc"
{ db_pkg busybox 1.38.0-r7 S; db_pkg postmarketos-mkinitfs 2.11.1-r0 s; } > "$DB"
{ db_pkg busybox 1.38.0-r7 S; db_pkg postmarketos-mkinitfs 2.11.1-r0; } > "$FAKE/db-after"
job sysupdate
expect "three runs" calls_are 3
expect "state failed" state_is failed
expect "reason download" reason_is download
expect "message" msg_has "The system update did not complete: 2 package(s) could not be downloaded after 3 tries (Connection reset by peer). Nothing was installed. Update all continues from what was already downloaded."
expect "no reboot-required" eval '[ ! -e "$RUN/reboot-required" ]'
expect_slept "waits of 60 s and 240 s" sleeps_are "$(printf '60\n240')"
expect_slept "first wait: 1 min" eval '[ "$(at_sleep 1 message)" = "2 of 165 downloads did not arrive. Nothing has been installed yet. Trying again in 1 min (try 2 of 3)." ]'
expect_slept "second wait: 4 min" eval '[ "$(at_sleep 2 message)" = "2 of 2 downloads did not arrive. Nothing has been installed yet. Trying again in 4 min (try 3 of 3)." ]'
expect_slept "both waits phase=wait" eval '[ "$(at_sleep 1 phase)$(at_sleep 2 phase)" = waitwait ]'
expect "broken.before taken once, before the first run" grep -qx postmarketos-mkinitfs "$RUN/broken.before"
result "sysupdate, downloads still missing after three runs (default waits): reason download, no restart"
RWAIT=""

new_case
RWAIT=0
printf 'Downloading 165 packages...\n(  1/170) Upgrading apk-tools (3.0.8-r0 -> 3.0.9-r0)\nERROR: mpv-libs-0.41.0-r9: I/O error\nERROR: boot-deploy-0.25.0-r0: I/O error\n' > "$FAKE/upgrade.out"
echo 99 > "$FAKE/upgrade.rc"
job sysupdate
expect "one run" calls_are 1
expect "state failed" state_is failed
expect "no reason" reason_is ""
expect "the usual message" msg_is "The system update did not complete: ERROR: mpv-libs-0.41.0-r9: I/O error."
expect "no reboot-required (no closing tally: the main run never committed)" no_flag
expect_slept "no wait" eval '[ ! -e "$FAKE/sleeps" ]'
result "sysupdate, an Upgrading line and I/O errors: something was installed, no second run, no reboot-required"
RWAIT=""

new_case
RWAIT=0
printf 'Downloading 165 packages...\n(165/165) Downloading mpv-libs-0.41.0-r9\nERROR: mpv-libs-0.41.0-r9: TLS: server certificate not trusted\n' > "$FAKE/upgrade.out"
echo 99 > "$FAKE/upgrade.rc"
job sysupdate
expect "one run" calls_are 1
expect "state failed" state_is failed
expect "no reason" reason_is ""
expect "the usual message" msg_is "The system update did not complete: ERROR: mpv-libs-0.41.0-r9: TLS: server certificate not trusted."
expect "no reboot-required" no_flag
result "sysupdate, a TLS error: no second run, no reboot-required"
RWAIT=""

new_case
RWAIT=0
printf 'Downloading 165 packages...\n( 41/165) Downloading boot-deploy-0.25.0-r0\nERROR: boot-deploy-0.25.0-r0: HTTP 404: Not Found\n(165/165) Downloading mpv-libs-0.41.0-r9\nERROR: mpv-libs-0.41.0-r9: I/O error\n' > "$FAKE/upgrade.out"
echo 99 > "$FAKE/upgrade.rc"
job sysupdate
expect "one run" calls_are 1
expect "no reason" reason_is ""
expect "the first error" msg_is "The system update did not complete: ERROR: boot-deploy-0.25.0-r0: HTTP 404: Not Found."
expect "no reboot-required" no_flag
result "sysupdate, a 404 beside an I/O error (route F3): no second run, no reboot-required"
RWAIT=""

new_case
RWAIT=0
printf 'Preupgrading:\nDownloading 1 packages...\n(1/1) Downloading apk-tools-3.0.9-r0\nERROR: apk-tools-3.0.9-r0: I/O error\n' > "$FAKE/upgrade.out.1"
echo 99 > "$FAKE/upgrade.rc.1"
printf '%s\n' "$OUT_SYSUPDATE" > "$FAKE/upgrade.out.2"
job sysupdate
expect "two runs" calls_are 2
expect "state ok" state_is ok
expect_slept "the wait's message" eval '[ "$(at_sleep 1 message)" = "1 of 1 downloads did not arrive. Nothing has been installed yet. Trying again in 0 min (try 2 of 3)." ]'
result "sysupdate, Preupgrading: and its download failed: a second run"
RWAIT=""

new_case
RWAIT=0
printf '%s\n' "$OUT_SYSUPDATE" > "$FAKE/upgrade.out"
job sysupdate
expect "one run" calls_are 1
expect "state ok" state_is ok
expect_slept "no wait" eval '[ ! -e "$FAKE/sleeps" ]'
result "sysupdate, apk exit 0: one run"
RWAIT=""

new_case
RWAIT=0
printf 'Downloading 165 packages...\n  Executing busybox-1.38.0-r8.pre-upgrade\nERROR: mpv-libs-0.41.0-r9: I/O error\n' > "$FAKE/upgrade.out"
echo 99 > "$FAKE/upgrade.rc"
job sysupdate
expect "one run" calls_are 1
expect "no reboot-required (no change line)" no_flag
result "sysupdate, a script ran and an I/O error: no second run, no reboot-required"
RWAIT=""

new_case
RWAIT=0
printf 'ERROR: Unable to lock database: Resource temporarily unavailable\nERROR: Failed to open apk database: Resource temporarily unavailable\n' > "$FAKE/upgrade.out"
echo 99 > "$FAKE/upgrade.rc"
job sysupdate
expect "one run" calls_are 1
expect "reason busy" reason_is busy
expect "the busy message" msg_is "Another package operation was using this Echo's package database, so nothing was done."
expect "no reboot-required" no_flag
result "sysupdate, another apk had the database: one run, busy as before, no reboot-required"
RWAIT=""

new_case
RWAIT=0
RMAX=1
printf '%s\n' "$OUT_DL_FAIL" > "$FAKE/upgrade.out"
echo 99 > "$FAKE/upgrade.rc"
job sysupdate
expect "one run" calls_are 1
expect "state failed" state_is failed
expect "reason download" reason_is download
expect "after 1 try" msg_has "2 package(s) could not be downloaded after 1 try (I/O error)."
expect "no reboot-required" no_flag
expect_slept "no wait" eval '[ ! -e "$FAKE/sleeps" ]'
result "sysupdate, the retry turned off (RETRY_MAX=1): one run, no reboot-required"
RWAIT=""
RMAX=""

new_case
RWAIT=0
printf '%s\n' "$OUT_DL_FAIL" > "$FAKE/add.out.1"
echo 99 > "$FAKE/add.rc.1"
printf '%s\n' "$OUT_SYSUPDATE" > "$FAKE/add.out.2"
job sysupdate musl
expect "two runs of apk add -u" eval '[ "$(grep -c "^apk add --no-progress -u musl" "$FAKE/calls")" = 2 ]'
expect "state ok" state_is ok
result "sysupdate of named packages, downloads failed then arrived: a second run"
RWAIT=""

# Two more of N-6's fault routes, as the replay of candidate 1 recorded them.
new_case
RWAIT=0
printf 'ERROR: Unable to lock database: Interrupted system call\nERROR: Failed to open apk database: Interrupted system call\n' > "$FAKE/update.out"
echo 99 > "$FAKE/update.rc"
job sysupdate
expect "no upgrade run" calls_are 0
expect "state failed" state_is failed
expect "reason busy" reason_is busy
expect "the busy message" msg_is "Another package operation was using this Echo's package database, so nothing was done."
expect "no reboot-required" no_flag
result "sysupdate, the index refresh found apk's lock held past its wait (route F5): busy, no upgrade run, no reboot-required"
RWAIT=""

new_case
RWAIT=0
printf 'Downloading 174 packages...\n( 74/174) Downloading llvm23-libs-23.1.7-r0\nERROR: llvm23-libs-23.1.7-r0: unexpected end of file\n' > "$FAKE/upgrade.out.1"
echo 99 > "$FAKE/upgrade.rc.1"
printf '%s\n' "$OUT_SYSUPDATE" > "$FAKE/upgrade.out.2"
job sysupdate
expect "two runs" calls_are 2
expect "state ok" state_is ok
expect "words" msg_is "Updated 8 system packages and installed 1 new one they need. Restart to finish."
expect "reboot-required" test -e "$RUN/reboot-required"
result "sysupdate, a body cut short, then whole (route F6): a second run, Updated, reboot-required"
RWAIT=""

# --- a script failed, but apk's commit went on to its end -------------------
#
# apk counts a failed package script and goes on: every other change, the
# triggers and the commit hooks run, and the closing tally comes last. The job
# still fails, in apk's words, but sets reboot-required, records the boot
# status, and says "Restart to finish" - or "Do not restart", with the
# markers, while restarting is not safe. A run with no change line, with no
# closing tally (apk stopped part-way), or after which apk's database lists
# the same packages as before (every change failed to unpack), ends as
# before. Each case gives apk's database before the run (DB) and after its
# commit (db-after).

new_case
RWAIT=0
printf '%s\n%s\n' "$OUT_SYS_SCRIPT" "$TALLY_SYS" > "$FAKE/upgrade.out"
echo 1 > "$FAKE/upgrade.rc"
db_sys before > "$DB"
db_sys after > "$FAKE/db-after"
# The last check's record, from before the update: the slots differed then.
printf '%s\n' "$ST_DIFF" > "$RUN/boot-status.json"
job sysupdate
expect "one run" calls_are 1
expect "exit 1" rc_is 1
expect "state failed" state_is failed
expect "no reason" reason_is ""
expect "words" msg_is "$MSG_SYS_SCRIPT $CHANGED Restart to finish."
expect "reboot-required" test -e "$RUN/reboot-required"
expect "the boot status asked now" eval '[ "$(cat "$RUN/boot-status.json")" = "$ST_SAME" ]'
expect "no apply" eval '! called apply'
expect "restart not held" eval '[ ! -e "$STATE/boot-unsafe" ] && [ ! -e "$RUN/boot-unsafe" ]'
expect "logged" grep -q 'apk changed the installed set before it failed: restart needed$' "$C/pkgjob.log"
result "sysupdate, a post-upgrade script failed and apk's commit went on (route F4b): fails, reboot-required, the boot status recorded, Restart to finish"
RWAIT=""

new_case
RWAIT=0
printf '%s\n%s\n' "$OUT_SYS_SCRIPT" "$TALLY_SYS" > "$FAKE/add.out"
echo 1 > "$FAKE/add.rc"
db_sys before > "$DB"
db_sys after > "$FAKE/db-after"
job sysupdate musl
expect "one run of apk add -u" eval '[ "$(grep -c "^apk add --no-progress -u musl" "$FAKE/calls")" = 1 ]'
expect "state failed" state_is failed
expect "words" msg_is "$MSG_SYS_SCRIPT $CHANGED Restart to finish."
expect "reboot-required" test -e "$RUN/reboot-required"
result "sysupdate of named packages, a script failed after the commit: fails, reboot-required, Restart to finish"
RWAIT=""

new_case
printf '%s\n%s\n' "$OUT_OURS_SCRIPT" "$TALLY_OURS" > "$FAKE/add.out"
echo 1 > "$FAKE/add.rc"
db_ours before > "$DB"
db_ours after > "$FAKE/db-after"
printf '%s\n' "$ST_DIFF" > "$RUN/boot-status.json"
job update device-amazon-biscuit
expect "exit 1" rc_is 1
expect "state failed" state_is failed
expect "no reason" reason_is ""
expect "words" msg_is "$MSG_OURS_SCRIPT $CHANGED Restart to finish."
expect "reboot-required" test -e "$RUN/reboot-required"
expect "the boot status asked now" eval '[ "$(cat "$RUN/boot-status.json")" = "$ST_SAME" ]'
expect "no apply" eval '! called apply'
expect "world unpinned after apk" world_is "$(printf 'alpine-base\ndevice-amazon-biscuit')"
result "update, the core's post-upgrade script failed and apk's commit went on: fails, reboot-required, the boot status recorded, Restart to finish"

new_case
printf '%s\n%s\n' "$OUT_OURS_SCRIPT" "$TALLY_OURS" > "$FAKE/add.out"
echo 1 > "$FAKE/add.rc"
db_ours before > "$DB"
db_ours after > "$FAKE/db-after"
printf '%s\n' "$ST_REFUSED" > "$FAKE/status.json"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "words" msg_is "$MSG_OURS_SCRIPT This Echo's software changed all the same, but restarting is not safe yet: /boot/initramfs-extra is not gzip; stage 1 could not unpack it. $NOT_SAFE_END"
expect "no Restart to finish" msg_lacks "estart to finish"
expect "reboot-required" test -e "$RUN/reboot-required"
expect "persistent marker" grep -qs "/boot/initramfs-extra is not gzip" "$STATE/boot-unsafe"
expect "run marker" test -e "$RUN/boot-unsafe"
expect "boot-damaged" test -e "$RUN/boot-damaged"
expect "no apply" eval '! called apply'
result "update, a script failed after the commit and the boot build is refused: fails, reboot-required, Do not restart, the markers Restart is refused on"

new_case
RWAIT=0
printf '%s\n%s\n' "$OUT_SYS_SCRIPT" "$TALLY_SYS" > "$FAKE/upgrade.out"
echo 1 > "$FAKE/upgrade.rc"
db_sys before > "$DB"
db_sys after > "$FAKE/db-after"
printf '%s\n' "$ST_DIFF" > "$FAKE/status.json"
printf '%s\n' "$ST_SAME" > "$FAKE/status-after.json"
job sysupdate
expect "state failed" state_is failed
expect "words" msg_is "$MSG_SYS_SCRIPT This Echo's software changed all the same, but restarting is not safe yet: the boot partitions do not hold what /boot builds. $NOT_SAFE_END"
expect "reboot-required" test -e "$RUN/reboot-required"
expect "no boot image written on this path" eval '! called apply'
expect "persistent marker" test -e "$STATE/boot-unsafe"
result "sysupdate, a script failed after the commit and the slots differ from /boot: fails, reboot-required, nothing written, Do not restart"
RWAIT=""

# The same runs without apk's closing tally: apk stopped part-way, so neither
# /boot nor the boot partitions can be taken as finished. The database shows
# the changes, so the tally alone decides here.
new_case
RWAIT=0
printf '%s\n' "$OUT_SYS_SCRIPT" > "$FAKE/upgrade.out"
echo 1 > "$FAKE/upgrade.rc"
db_sys before > "$DB"
db_sys after > "$FAKE/db-after"
printf '%s\n' "$ST_DIFF" > "$RUN/boot-status.json"
job sysupdate
expect "one run" calls_are 1
expect "state failed" state_is failed
expect "the words as before" msg_is "$MSG_SYS_SCRIPT"
expect "no reboot-required" no_flag
expect "the last check's boot record left" eval '[ "$(cat "$RUN/boot-status.json")" = "$ST_DIFF" ]'
result "sysupdate, a script failed and apk printed no closing tally: fails as before, no reboot-required"
RWAIT=""

new_case
printf '%s\n' "$OUT_OURS_SCRIPT" > "$FAKE/add.out"
echo 1 > "$FAKE/add.rc"
db_ours before > "$DB"
db_ours after > "$FAKE/db-after"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "the words as before" msg_is "$MSG_OURS_SCRIPT"
expect "no reboot-required" no_flag
result "update, a script failed and apk printed no closing tally: fails as before, no reboot-required"

# Change lines and the tally, but nothing installed. apk prints a change line
# before it tries the change; a package it cannot unpack (here: no space left)
# is taken out again and the old version stays installed, and apk goes on to
# its tally (apk-tools 3, database.c: "failed to extract", then the package's
# own error line). The database lists the same packages after the run (no
# db-after), so the run ends as before.
OUT_OURS_NOSPACE='(1/1) Upgrading device-amazon-biscuit (6-r295 -> 6-r320)
ERROR: device-amazon-biscuit-6-r320: failed to extract usr/share/biscuit/release: No space left on device
ERROR: device-amazon-biscuit-6-r320: No space left on device
1 error; 508.0 MiB in 350 packages'
OUT_SYS_NOSPACE='Downloading 2 packages...
(1/2) Downloading musl-1.2.6-r6
(2/2) Downloading boot-deploy-0.25.0-r0
Proceeding with upgrade...
(1/2) Upgrading musl (1.2.6-r4 -> 1.2.6-r6)
ERROR: musl-1.2.6-r6: failed to extract lib/ld-musl-aarch64.so.1: No space left on device
ERROR: musl-1.2.6-r6: No space left on device
(2/2) Upgrading boot-deploy (0.24.0-r1 -> 0.25.0-r0)
ERROR: boot-deploy-0.25.0-r0: failed to extract usr/bin/boot-deploy: No space left on device
ERROR: boot-deploy-0.25.0-r0: No space left on device
2 errors; 508.0 MiB in 350 packages'

new_case
printf '%s\n' "$OUT_OURS_NOSPACE" > "$FAKE/add.out"
echo 1 > "$FAKE/add.rc"
db_ours before > "$DB"
printf '%s\n' "$ST_DIFF" > "$RUN/boot-status.json"
job update device-amazon-biscuit
expect "exit 1" rc_is 1
expect "state failed" state_is failed
expect "no reason" reason_is ""
expect "the words as before" msg_is "The update did not complete: device-amazon-biscuit-6-r320: failed to extract usr/share/biscuit/release: No space left on device."
expect "no reboot-required" no_flag
expect "the last check's boot record left" eval '[ "$(cat "$RUN/boot-status.json")" = "$ST_DIFF" ]'
expect "restart not held" eval '[ ! -e "$STATE/boot-unsafe" ] && [ ! -e "$RUN/boot-unsafe" ]'
result "update, its one change could not be unpacked and the database lists the same packages: fails as before, no reboot-required"

new_case
RWAIT=0
printf '%s\n' "$OUT_SYS_NOSPACE" > "$FAKE/upgrade.out"
echo 2 > "$FAKE/upgrade.rc"
{ db_pkg musl 1.2.6-r4; db_pkg boot-deploy 0.24.0-r1; } > "$DB"
printf '%s\n' "$ST_DIFF" > "$RUN/boot-status.json"
job sysupdate
expect "one run" calls_are 1
expect "state failed" state_is failed
expect "no reason" reason_is ""
expect "the words as before" msg_is "The system update did not complete: ERROR: musl-1.2.6-r6: failed to extract lib/ld-musl-aarch64.so.1: No space left on device."
expect "no reboot-required" no_flag
expect "the last check's boot record left" eval '[ "$(cat "$RUN/boot-status.json")" = "$ST_DIFF" ]'
result "sysupdate, every change could not be unpacked and the database lists the same packages: fails as before, no reboot-required"
RWAIT=""

# A file that another package owns is skipped instead, and the package is
# installed, marked broken (database.c, "trying to overwrite"): the database
# lists the new version, so the run changed the installed set.
new_case
RWAIT=0
printf 'Downloading 1 packages...\n(1/1) Downloading musl-1.2.6-r6\nProceeding with upgrade...\n(1/1) Upgrading musl (1.2.6-r4 -> 1.2.6-r6)\nERROR: musl-1.2.6-r6: trying to overwrite lib/ld-musl-aarch64.so.1 owned by musl-compat-1.0-r0.\n1 error; 508.0 MiB in 350 packages\n' > "$FAKE/upgrade.out"
echo 1 > "$FAKE/upgrade.rc"
{ db_pkg musl 1.2.6-r4; db_pkg musl-compat 1.0-r0; } > "$DB"
{ db_pkg musl 1.2.6-r6 f; db_pkg musl-compat 1.0-r0; } > "$FAKE/db-after"
job sysupdate
expect "state failed" state_is failed
expect "apk's words" msg_has "The system update did not complete: ERROR: musl-1.2.6-r6: trying to overwrite lib/ld-musl-aarch64.so.1 owned by musl-compat-1.0-r0."
expect "changed all the same, Restart to finish" eval 'case "$(field message)" in *" $CHANGED Restart to finish.") ;; *) false ;; esac'
expect "reboot-required" test -e "$RUN/reboot-required"
expect "boot status recorded" test -e "$RUN/boot-status.json"
result "sysupdate, a file another package owns: the package installed, marked broken: fails, reboot-required, Restart to finish"
RWAIT=""

# apk could not write its database: the files are installed, but the database
# still lists the old set. apk's lines decide then: a change went in when its
# line is Purging, or when apk did not take that package out again (its own
# line "ERROR: <name>-<version>: <reason>"; apk-tools 3, database.c).
DBFAIL='ERROR: System state may be inconsistent: failed to write database: No space left on device'
new_case
printf '%s\n%s\n1 error; 508.0 MiB in 350 packages\n' "$(printf '%s\n' "$OUT_UPDATE" | sed '$d')" "$DBFAIL" > "$FAKE/add.out"
echo 1 > "$FAKE/add.rc"
db_ours before > "$DB"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "words" msg_is "The update did not complete: System state may be inconsistent: failed to write database: No space left on device. $CHANGED Restart to finish."
expect "reboot-required" test -e "$RUN/reboot-required"
result "update, apk could not write its database after its changes: fails, reboot-required, Restart to finish"

# A full disk: no change could be unpacked, and then apk could not write its
# database either. Nothing was installed, so these end as before.
new_case
printf '%s\n%s\n2 errors; 508.0 MiB in 350 packages\n' "$(printf '%s\n' "$OUT_OURS_NOSPACE" | sed '$d')" "$DBFAIL" > "$FAKE/add.out"
echo 2 > "$FAKE/add.rc"
db_ours before > "$DB"
printf '%s\n' "$ST_DIFF" > "$RUN/boot-status.json"
job update device-amazon-biscuit
expect "exit 1" rc_is 1
expect "state failed" state_is failed
expect "no reason" reason_is ""
expect "the words as before" msg_is "The update did not complete: device-amazon-biscuit-6-r320: failed to extract usr/share/biscuit/release: No space left on device."
expect "no reboot-required" no_flag
expect "the last check's boot record left" eval '[ "$(cat "$RUN/boot-status.json")" = "$ST_DIFF" ]'
expect "restart not held" eval '[ ! -e "$STATE/boot-unsafe" ] && [ ! -e "$RUN/boot-unsafe" ]'
result "update, its one change could not be unpacked and apk could not write its database: fails as before, no reboot-required"

new_case
RWAIT=0
printf '%s\n%s\n3 errors; 508.0 MiB in 350 packages\n' "$(printf '%s\n' "$OUT_SYS_NOSPACE" | sed '$d')" "$DBFAIL" > "$FAKE/upgrade.out"
echo 3 > "$FAKE/upgrade.rc"
{ db_pkg musl 1.2.6-r4; db_pkg boot-deploy 0.24.0-r1; } > "$DB"
printf '%s\n' "$ST_DIFF" > "$RUN/boot-status.json"
job sysupdate
expect "one run" calls_are 1
expect "state failed" state_is failed
expect "no reason" reason_is ""
expect "the words as before" msg_is "The system update did not complete: ERROR: musl-1.2.6-r6: failed to extract lib/ld-musl-aarch64.so.1: No space left on device."
expect "no reboot-required" no_flag
expect "the last check's boot record left" eval '[ "$(cat "$RUN/boot-status.json")" = "$ST_DIFF" ]'
result "sysupdate, every change could not be unpacked and apk could not write its database: fails as before, no reboot-required"
RWAIT=""

# The same with a new package and a package from a tagged repository: apk's
# ERROR line names the package without the tag.
new_case
RWAIT=0
printf 'Downloading 2 packages...\n(1/2) Downloading c-ares-1.34.9-r0\n(2/2) Downloading musl-1.2.6-r6\nProceeding with upgrade...\n(1/2) Installing c-ares (1.34.9-r0)\nERROR: c-ares-1.34.9-r0: failed to extract usr/lib/libcares.so.2.19.4: No space left on device\nERROR: c-ares-1.34.9-r0: No space left on device\n(2/2) Upgrading musl@edge (1.2.6-r4 -> 1.2.6-r6)\nERROR: musl-1.2.6-r6: failed to extract lib/ld-musl-aarch64.so.1: No space left on device\nERROR: musl-1.2.6-r6: No space left on device\n%s\n3 errors; 508.0 MiB in 350 packages\n' "$DBFAIL" > "$FAKE/upgrade.out"
echo 3 > "$FAKE/upgrade.rc"
db_pkg musl 1.2.6-r4 > "$DB"
job sysupdate
expect "one run" calls_are 1
expect "state failed" state_is failed
expect "the words as before" msg_is "The system update did not complete: ERROR: c-ares-1.34.9-r0: failed to extract usr/lib/libcares.so.2.19.4: No space left on device."
expect "no reboot-required" no_flag
result "sysupdate, a new package and a tagged one could not be unpacked and apk could not write its database: fails as before, no reboot-required"
RWAIT=""

# Some changes went in before the database write failed: a restart is needed.
new_case
RWAIT=0
printf 'Downloading 2 packages...\n(1/2) Downloading musl-1.2.6-r6\n(2/2) Downloading boot-deploy-0.25.0-r0\nProceeding with upgrade...\n(1/2) Upgrading musl (1.2.6-r4 -> 1.2.6-r6)\nERROR: musl-1.2.6-r6: failed to extract lib/ld-musl-aarch64.so.1: No space left on device\nERROR: musl-1.2.6-r6: No space left on device\n(2/2) Upgrading boot-deploy (0.24.0-r1 -> 0.25.0-r0)\n%s\n2 errors; 508.0 MiB in 350 packages\n' "$DBFAIL" > "$FAKE/upgrade.out"
echo 2 > "$FAKE/upgrade.rc"
{ db_pkg musl 1.2.6-r4; db_pkg boot-deploy 0.24.0-r1; } > "$DB"
printf '%s\n' "$ST_DIFF" > "$RUN/boot-status.json"
job sysupdate
expect "one run" calls_are 1
expect "state failed" state_is failed
expect "words" msg_is "The system update did not complete: ERROR: musl-1.2.6-r6: failed to extract lib/ld-musl-aarch64.so.1: No space left on device. $CHANGED Restart to finish."
expect "reboot-required" test -e "$RUN/reboot-required"
expect "the boot status asked now" eval '[ "$(cat "$RUN/boot-status.json")" = "$ST_SAME" ]'
expect "no apply" eval '! called apply'
result "sysupdate, one change could not be unpacked, the other went in, and apk could not write its database: fails, reboot-required, Restart to finish"
RWAIT=""

new_case
printf '(1/3) Purging device-amazon-biscuit-pulseaudio (6-r295)\n(2/3) Upgrading boot-deploy (0.24.0-r1 -> 0.25.0-r10)\nERROR: boot-deploy-0.25.0-r10: failed to extract usr/bin/boot-deploy: No space left on device\nERROR: boot-deploy-0.25.0-r10: No space left on device\n(3/3) Upgrading device-amazon-biscuit (6-r295 -> 6-r320)\nERROR: device-amazon-biscuit-6-r320: failed to extract usr/share/biscuit/release: No space left on device\nERROR: device-amazon-biscuit-6-r320: No space left on device\n%s\n3 errors; 508.0 MiB in 349 packages\n' "$DBFAIL" > "$FAKE/add.out"
echo 3 > "$FAKE/add.rc"
db_ours before > "$DB"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "words" msg_is "The update did not complete: boot-deploy-0.25.0-r10: failed to extract usr/bin/boot-deploy: No space left on device. $CHANGED Restart to finish."
expect "reboot-required" test -e "$RUN/reboot-required"
result "update, a package purged, the upgrades could not be unpacked, and apk could not write its database: fails, reboot-required, Restart to finish"

# A file that another package owns leaves that package installed (marked
# broken); apk's line about the file is not the line that takes a package out.
new_case
RWAIT=0
printf 'Downloading 2 packages...\n(1/2) Downloading musl-1.2.6-r6\n(2/2) Downloading boot-deploy-0.25.0-r0\nProceeding with upgrade...\n(1/2) Upgrading musl (1.2.6-r4 -> 1.2.6-r6)\nERROR: musl-1.2.6-r6: trying to overwrite lib/ld-musl-aarch64.so.1 owned by musl-compat-1.0-r0.\n(2/2) Upgrading boot-deploy (0.24.0-r1 -> 0.25.0-r0)\nERROR: boot-deploy-0.25.0-r0: failed to extract usr/bin/boot-deploy: No space left on device\nERROR: boot-deploy-0.25.0-r0: No space left on device\n%s\n3 errors; 508.0 MiB in 351 packages\n' "$DBFAIL" > "$FAKE/upgrade.out"
echo 3 > "$FAKE/upgrade.rc"
{ db_pkg musl 1.2.6-r4; db_pkg musl-compat 1.0-r0; db_pkg boot-deploy 0.24.0-r1; } > "$DB"
job sysupdate
expect "state failed" state_is failed
expect "apk's words" msg_has "The system update did not complete: ERROR: musl-1.2.6-r6: trying to overwrite lib/ld-musl-aarch64.so.1 owned by musl-compat-1.0-r0."
expect "changed all the same, Restart to finish" eval 'case "$(field message)" in *" $CHANGED Restart to finish.") ;; *) false ;; esac'
expect "reboot-required" test -e "$RUN/reboot-required"
result "sysupdate, a file another package owns, the other change could not be unpacked, and apk could not write its database: fails, reboot-required, Restart to finish"
RWAIT=""

# The list of installed packages is taken once, before the first run: a retry
# compares with what was installed before any run.
new_case
RWAIT=0
printf '%s\n' "$OUT_DL_FAIL" > "$FAKE/upgrade.out.1"
echo 99 > "$FAKE/upgrade.rc.1"
printf '%s\n%s\n' "$OUT_SYS_SCRIPT" "$TALLY_SYS" > "$FAKE/upgrade.out.2"
echo 1 > "$FAKE/upgrade.rc.2"
db_sys before > "$DB"
db_sys after > "$FAKE/db-after"
job sysupdate
expect "two runs" calls_are 2
expect "state failed" state_is failed
expect "words" msg_is "$MSG_SYS_SCRIPT $CHANGED Restart to finish."
expect "reboot-required" test -e "$RUN/reboot-required"
result "sysupdate, downloads failed, then a script failed after the commit: compared with the packages before the first run, Restart to finish"
RWAIT=""

# Update's own failures that install nothing end as before.
new_case
printf 'ERROR: Unable to lock database: Interrupted system call\nERROR: Failed to open apk database: Interrupted system call\n' > "$FAKE/add.out"
echo 99 > "$FAKE/add.rc"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "reason busy" reason_is busy
expect "no reboot-required" no_flag
result "update, another apk had the database: busy, no reboot-required"

new_case
printf '(1/1) Downloading device-amazon-biscuit-6-r320\nERROR: device-amazon-biscuit-6-r320: I/O error\n' > "$FAKE/add.out"
echo 99 > "$FAKE/add.rc"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "words" msg_is "The update did not complete: device-amazon-biscuit-6-r320: I/O error."
expect "no reboot-required" no_flag
result "update, its download failed: fails as before, no reboot-required"

new_case
printf 'ERROR: unable to select packages:\n  device-amazon-biscuit-6-r320:\n    breaks: world[device-amazon-biscuit=6-r320]\n' > "$FAKE/add.out"
echo 1 > "$FAKE/add.rc"
job update device-amazon-biscuit
expect "state failed" state_is failed
expect "no reboot-required" no_flag
result "update, apk could not select the packages: fails as before, no reboot-required"

# --- an earlier refusal left apk's error count behind ----------------------
#
# The guard refused once, so apk marked postmarketos-mkinitfs broken (f:s), and
# every later commit ends "1 error" and exits 1 with no ERROR line, until a
# newer mkinitfs is installed. A later update or app job that did everything,
# with the boot partitions in step, is a success in the usual words. Each route
# runs that case, then one twin per piece of evidence the job relies on, each
# of which must still fail. An app job's twins offer no restart. An update's
# twins changed packages (apk's database lists other versions after the run)
# and took apk's commit to its end, so they set reboot-required and say to
# restart, or not to while restarting is not safe; only the twin with no
# closing tally and the one whose database cannot be read (nothing shows that
# the installed set changed) offer no restart. The boot-side twins
# that an app install or removal does not depend on (boot-held, a Put back,
# the older layout) are successes on those two routes.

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
# only how its checksums are stored, which apk does not count. RELEASE is the
# device packages' (6-r321, as after OUT_NEXT; 6-r320 before it).
db_marked() {   # [RELEASE]
	db_pkg busybox 1.38.0-r7 S
	db_pkg postmarketos-mkinitfs 2.11.1-r0 s
	db_pkg device-amazon-biscuit "${1:-6-r321}"
	db_pkg device-amazon-biscuit-nonfree-firmware "${1:-6-r321}"
}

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
# sysnamed is a system update of named packages (apk add -u NAME...). On the
# update routes the database lists the run's changes after its commit: the
# device packages one release on (update), or musl (sysupdate, sysnamed).
b2_case() {   # update|sysupdate|sysnamed|add|del
	new_case
	R=$1
	case $R in
	update)
		db_marked 6-r320 > "$DB"
		db_marked > "$FAKE/db-after" ;;
	sysupdate|sysnamed)
		{ db_marked; db_pkg musl 1.2.6-r4; } > "$DB"
		{ db_marked; db_pkg musl 1.2.6-r6; } > "$FAKE/db-after" ;;
	*)
		db_marked > "$DB" ;;
	esac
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
	update) expect "usual words" msg_is "Updated to r321. Restart to finish." ;;
	sysupdate|sysnamed) expect "usual words" msg_is "Updated 3 system packages. Restart to finish." ;;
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

# On an update route, a twin whose apk run changed packages and took its
# commit to the end (change lines, the closing tally, and other versions in
# apk's database) still fails, but sets reboot-required and says to restart -
# or, while restarting is not safe, not to (failed_after_commit). An app
# install or removal fails as before.
b2_restart() {   # NAME
	expect "state failed" state_is failed
	expect "did not complete" msg_has "did not complete"
	expect "changed all the same" msg_has "$CHANGED"
	expect "Restart to finish" eval 'case "$(field message)" in *"Restart to finish.") ;; *) false ;; esac'
	expect "reboot-required" test -e "$RUN/reboot-required"
	expect "boot status recorded" test -e "$RUN/boot-status.json"
	expect "no apply" eval '! called apply'
	result "$R after an earlier refusal, twin: $1: fails, changed all the same: Restart to finish"
}

b2_hold() {   # NAME
	expect "state failed" state_is failed
	expect "did not complete" msg_has "did not complete"
	expect "not safe" msg_has "This Echo's software changed all the same, but restarting is not safe yet: "
	expect "Do not restart" eval 'case "$(field message)" in *"$NOT_SAFE_END") ;; *) false ;; esac'
	expect "no restart offered" msg_lacks "estart to finish"
	expect "reboot-required" test -e "$RUN/reboot-required"
	expect "restart held" eval '[ -e "$STATE/boot-unsafe" ] || [ -e "$RUN/boot-unsafe" ]'
	expect "no apply" eval '! called apply'
	result "$R after an earlier refusal, twin: $1: fails, changed all the same: Do not restart"
}

b2_fail() {   # NAME [unsafe]
	case $R in
	add|del) b2_bad "$1" ;;
	*) if [ -n "${2:-}" ]; then b2_hold "$1"; else b2_restart "$1"; fi ;;
	esac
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
	b2_fail "a package left behind"

	# 4. apk info -e exiting 0 and printing nothing does not show a package
	# installed; nor does apk version without its header show none behind.
	case $R0 in
	update|sysnamed|add)
		b2_case $R0
		touch "$FAKE/info-e-silent"
		b2_run
		b2_fail "apk info -e exits 0 and prints nothing"
	esac
	case $R0 in
	sysupdate|sysnamed)
		b2_case $R0
		: > "$FAKE/version-after.out"
		b2_run
		b2_fail "apk version prints no header"
	esac
	case $R0 in
	sysnamed)
		b2_case $R0
		printf 'musl\nca-certificates-bundle\n' > "$FAKE/have"
		b2_run
		b2_fail "a named package not installed"
	esac

	# 1. this run's own error.
	b2_case $R0
	printf '%s\n%s\n%s\n' "$BODY" "$ERR_OTHER" "$TALLY1" > "$FAKE/$OUTF.out"
	b2_run
	b2_fail "an ERROR line"

	# 2. no tally, or an exit status that is not the tally.
	b2_case $R0
	printf '%s\n' "$BODY" > "$FAKE/$OUTF.out"
	b2_run
	b2_bad "no closing tally"

	b2_case $R0
	echo 3 > "$FAKE/$OUTF.rc"
	b2_run
	b2_fail "exit status 3, tally 1"

	# 3. more errors than marks, or the mark was this run's to clear.
	b2_case $R0
	printf '%s\n%s\n' "$BODY" "$TALLY2" > "$FAKE/$OUTF.out"
	echo 2 > "$FAKE/$OUTF.rc"
	b2_run
	b2_fail "2 errors, 1 mark"

	b2_case $R0
	{ db_pkg busybox 1.38.0-r7 S; db_pkg postmarketos-mkinitfs 2.11.1-r0; } > "$FAKE/db-after"
	b2_run
	b2_fail "the mark gone after the run, 1 error counted"

	b2_case $R0
	{ db_pkg busybox 1.38.0-r7 S; db_pkg postmarketos-mkinitfs 2.11.1-r0; db_pkg device-amazon-biscuit 6-r320; } > "$DB"
	{ db_pkg busybox 1.38.0-r7 S; db_pkg postmarketos-mkinitfs 2.11.1-r0 s; db_pkg device-amazon-biscuit 6-r321; } > "$FAKE/db-after"
	b2_run
	b2_fail "the mark new in this run"

	b2_case $R0
	printf '%s\n%s\n%s\n%s\n' "$BODY" "$UP_MKINITFS" "$WARN_MKINITFS" "$TALLY1" > "$FAKE/$OUTF.out"
	db_remarked > "$FAKE/db-after"
	b2_run
	b2_fail "the marked package installed again by this run, marked again (WARNING only)"

	# Unreadable before and after the run: nothing shows the installed set
	# changed, so an update's twin offers no restart either.
	b2_case $R0
	rm -f "$DB" "$FAKE/db-after"
	b2_run
	b2_bad "apk's database unreadable"

	# 5. the boot side.
	b2_case $R0
	printf '%s\n' "$ST_REFUSED" > "$FAKE/status.json"
	b2_run
	b2_fail "boot status not ok" unsafe

	b2_case $R0
	printf '%s\n' "$ST_DAMAGED" > "$FAKE/status.json"
	b2_run
	b2_fail "boot status not safe" unsafe

	b2_case $R0
	printf '%s\n' "$ST_DIFF" > "$FAKE/status.json"
	printf '%s\n' "$ST_SAME" > "$FAKE/status-after.json"
	b2_run
	b2_fail "boot status differs" unsafe

	# An update needs the boot partitions shown in step with what it
	# installed. An app install or removal only needs restarting not to be
	# unsafe, as after an exit 0: the refusal that left the mark leaves
	# boot-held too, and a Put back or the older layout stands.
	b2_case $R0
	printf '%s\n' "$ST_UNSUPPORTED" > "$FAKE/status.json"
	b2_run
	case $R0 in
	add|del) b2_good "boot status unsupported (older layout): success" ;;
	*) b2_restart "boot status unsupported (older layout)" ;;
	esac

	b2_case $R0
	printf '%s\n' "$ST_ROLLED" > "$FAKE/status.json"
	b2_run
	case $R0 in
	add|del) b2_good "a Put back stands (ok, safe, differs): success" ;;
	*) b2_restart "a Put back stands (ok, safe, differs)" ;;
	esac

	b2_case $R0
	echo 1 > "$FAKE/status.rc"
	b2_run
	b2_fail "boot status unreadable" unsafe

	b2_case $R0
	echo "$HELD_NOTE" > "$STATE/boot-held"
	b2_run
	case $R0 in
	add|del) b2_good "boot-held standing (the refusal's own note): success" ;;
	*) b2_restart "boot-held standing" ;;
	esac

	b2_case $R0
	echo "The boot partitions could not be checked after the update: timeout" > "$STATE/boot-unsafe"
	b2_run
	b2_fail "boot-unsafe standing" unsafe

	b2_case $R0
	echo "The boot partitions could not be checked after the update: timeout" > "$RUN/boot-unsafe"
	b2_run
	b2_fail "boot-unsafe standing in the run directory only" unsafe

	b2_case $R0
	touch "$RUN/boot-damaged"
	b2_run
	b2_fail "boot-damaged standing" unsafe
done

# Two marks, two errors: both are accounted for.
b2_case update
db_pkg busybox-extras 1.38.0-r7 fs >> "$DB"
db_pkg busybox-extras 1.38.0-r7 fs >> "$FAKE/db-after"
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

# --- the release a newer build is, and its notes (CS14) --------------------

NOTES_MD='### Fixes

- The ring no longer **stays** lit.
- `Check now` works again.'
QUERY_V11='- name: device-amazon-biscuit
  version: 6-r295
  description: Amazon Echo Dot (2nd gen), release v1.0.1
- name: device-amazon-biscuit
  version: 6-r320
  description: Amazon Echo Dot (2nd gen), release v1.1'
NOTES_URL=https://example.org/biscuit-apk/notes/v1.1.md

# notes_case: a check finds 6-r320, whose description on the feed names v1.1;
# the feed's line is in the repositories file (after a comment that also
# names it), and the fake wget serves NOTES_MD.
notes_case() {
	new_case
	printf '%s\n' "$QUERY_V11" > "$FAKE/query.out"
	printf '%s\n' '#https://example.org/biscuit-apk/old/edge' 'https://example.org/postmarketos/edge' \
		'https://example.org/biscuit-apk/edge' > "$C/repositories"
	printf '%s\n' "$NOTES_MD" > "$FAKE/notes.body"
}
upd_field() { sed -n "s/^$1=//p" "$RUN/updates"; }
no_notes() { ! ls "$RUN" | grep -q '^release-notes'; }
no_temp() { ! ls "$RUN" | grep -q 'tmp'; }
fetches() { grep -c . "$FAKE/wget-calls" 2>/dev/null || echo 0; }

notes_case
job check device-amazon-biscuit
expect "available" msg_has "An update is available."
expect "target_release" eval '[ "$(upd_field target_release)" = v1.1 ]'
expect "upd line" eval '[ "$(upd_field upd)" = "device-amazon-biscuit 6-r295 6-r320" ]'
expect "apk query" grep -qx 'apk query --format yaml --fields name,version,description --available device-amazon-biscuit' "$FAKE/calls"
expect "one fetch, beside the feed" eval '[ "$(cat "$FAKE/wget-calls")" = "$NOTES_URL" ]'
expect "notes kept" eval '[ "$(cat "$RUN/release-notes-v1.1.md")" = "$NOTES_MD" ]'
expect "no temp file" no_temp
result "check: target_release= from the feed's description, notes fetched through wget"

job check device-amazon-biscuit
expect "not fetched again" eval '[ "$(fetches)" = 1 ]'
expect "still kept" test -s "$RUN/release-notes-v1.1.md"
result "check again: notes already there are not fetched again"

echo "$VER_HEAD" > "$FAKE/version.out"
job check device-amazon-biscuit
expect "up to date" msg_has "Up to date."
expect "no target_release" eval '! grep -q "^target_release=" "$RUN/updates"'
expect "old notes removed" no_notes
result "check, nothing newer any more: no target_release, the old notes removed"

notes_case
echo 65537 > "$FAKE/notes.size"
job check device-amazon-biscuit
expect "target_release" eval '[ "$(upd_field target_release)" = v1.1 ]'
expect "no notes" no_notes
expect "says why" grep -qF "no release notes for v1.1: larger than 65536 bytes" "$C/pkgjob.log"
expect "no temp file" no_temp
expect "check unharmed" msg_has "An update is available."
result "check, notes over 65536 bytes: refused, the check unharmed"

notes_case
echo 65536 > "$FAKE/notes.size"
job check device-amazon-biscuit
expect "kept" eval '[ "$(wc -c < "$RUN/release-notes-v1.1.md" | tr -d " ")" = 65536 ]'
result "check, notes of exactly 65536 bytes: kept"

notes_case
printf 'caf\303\251\tdone\r\n- \342\200\224 and more\n' > "$FAKE/notes.body"
job check device-amazon-biscuit
expect "kept" test -s "$RUN/release-notes-v1.1.md"
expect "byte for byte" cmp -s "$FAKE/notes.body" "$RUN/release-notes-v1.1.md"
result "check, notes with UTF-8, a tab and CR LF: kept as they are"

for kind in nul escape del html empty 404; do
	notes_case
	case $kind in
	nul) printf 'one\000two\n' > "$FAKE/notes.body"; why="not text" ;;
	escape) printf 'ok\n\033[31mred\n' > "$FAKE/notes.body"; why="not text" ;;
	del) printf 'ok\177\n' > "$FAKE/notes.body"; why="not text" ;;
	html) printf '<!DOCTYPE html>\n<html><body>Not here</body></html>\n' > "$FAKE/notes.body"; why="an HTML page" ;;
	empty) : > "$FAKE/notes.body"; why="empty" ;;
	404) printf 'Not Found\n' > "$FAKE/notes.body"; echo 1 > "$FAKE/wget.rc"; why="not fetched (exit 1)" ;;
	esac
	job check device-amazon-biscuit
	expect "no notes" no_notes
	expect "says why" grep -qF "no release notes for v1.1: $why" "$C/pkgjob.log"
	expect "no temp file" no_temp
	expect "target_release" eval '[ "$(upd_field target_release)" = v1.1 ]'
	expect "check unharmed" msg_has "An update is available."
	result "check, a malformed note ($kind): refused"
done

for desc in 'Amazon Echo Dot (2nd gen)' 'Amazon Echo Dot (2nd gen), release v1..1' \
		'Amazon Echo Dot (2nd gen), release v12' 'Amazon Echo Dot (2nd gen), release 1.1' \
		'Amazon Echo Dot (2nd gen), release v1.1-JR' 'Amazon Echo Dot (2nd gen), release v1.1beta' \
		'Amazon Echo Dot (2nd gen), release v1.1/../x' 'Amazon Echo Dot (2nd gen), release v1.1;id' \
		'Amazon Echo Dot (2nd gen), release v1.1-jr2'; do
	notes_case
	printf '%s\n' '- name: device-amazon-biscuit' '  version: 6-r320' "  description: $desc" > "$FAKE/query.out"
	job check device-amazon-biscuit
	expect "available" msg_has "An update is available."
	expect "no target_release" eval '! grep -q "^target_release=" "$RUN/updates"'
	expect "nothing fetched" eval '[ "$(fetches)" = 0 ]'
	result "check, description \"$desc\": no target_release, nothing fetched"
done

# The release word is taken where it ends: at the end of the line or before a blank.
for pair in 'release v1.1|v1.1' 'release v1.1-jr|v1.1-jr' 'release v1.1 (beta)|v1.1' 'release v1.0.1|v1.0.1'; do
	notes_case
	printf '%s\n' '- name: device-amazon-biscuit' '  version: 6-r320' \
		"  description: Amazon Echo Dot (2nd gen), ${pair%%|*}" > "$FAKE/query.out"
	job check device-amazon-biscuit
	expect "target_release" eval "[ \"\$(upd_field target_release)\" = '${pair#*|}' ]"
	result "check, description \"${pair%%|*}\": target_release ${pair#*|}"
done

notes_case
printf '%s\n' '- name: device-amazon-biscuit' '  version: 6-r319' \
	'  description: Amazon Echo Dot (2nd gen), release v1.1' > "$FAKE/query.out"
job check device-amazon-biscuit
expect "no target_release" eval '! grep -q "^target_release=" "$RUN/updates"'
result "check, the feed names a release only for another build: no target_release"

notes_case
echo 'https://example.org/postmarketos/edge' > "$C/repositories"
job check device-amazon-biscuit
expect "target_release" eval '[ "$(upd_field target_release)" = v1.1 ]'
expect "nothing fetched" eval '[ "$(fetches)" = 0 ]'
expect "no notes" no_notes
result "check, no feed line in the repositories file: target_release, no fetch"

# --- an update is named by the release it installed -------------------------

for c in 'v1.0.1 6-r295|v1.1 6-r320|Updated to v1.1. Restart to finish.' \
		'v1.1 6-r295|v1.1 6-r320|Updated to v1.1 (r320). Restart to finish.' \
		'v1.0.1 6-r295|v1.1 6-r999|Updated to r320. Restart to finish.' \
		'v1.0.1 6-r295|v1.1;x 6-r320|Updated to r320. Restart to finish.' \
		'|v1.5-jr 6-r320|Updated to v1.5. Restart to finish.'; do
	new_case
	printf '%s\n' "$OUT_UPDATE" > "$FAKE/add.out"
	before=${c%%|*} rest=${c#*|}
	after=${rest%%|*} want=${rest#*|}
	[ -n "$before" ] && printf 'release=%s\nbuild=%s\n' ${before} > "$C/release"
	printf 'release=%s\nbuild=%s\n' ${after} > "$FAKE/release-after"
	job update device-amazon-biscuit
	expect "state ok" state_is ok
	expect "words" msg_is "$want"
	result "update from [$before] installing [$after]: \"$want\""
done

# --- Home Assistant may only check --------------------------------------------

for a in update sysupdate boot bootrollback add del; do
	new_case
	printf '%s\n' "$OUT_UPDATE" > "$FAKE/add.out"
	ORIG=ha
	job "$a" device-amazon-biscuit
	ORIG=
	expect "exit 2" eval '[ "$(cat "$C/job.rc")" = 2 ]'
	expect "no apk" eval '[ ! -e "$FAKE/calls" ]'
	expect "no boot tool" eval '[ ! -e "$FAKE/boot-calls" ]'
	expect "no status" eval '[ ! -e "$RUN/status" ]'
	expect "logged" grep -qF "refused: $a asked for by Home Assistant" "$C/pkgjob.log"
	result "$a said to come from Home Assistant: refused before anything runs"
done

new_case
ORIG=ha
job check device-amazon-biscuit
ORIG=
expect "exit 0" eval '[ "$(cat "$C/job.rc")" = 0 ]'
expect "available" msg_has "An update is available."
expect "origin" eval '[ "$(field origin)" = ha ]'
expect "no install" eval '! grep -q "^apk add" "$FAKE/calls"'
result "check for Home Assistant: runs, recorded as origin=ha, installs nothing"

rm -rf "$T"
trap - EXIT
if [ $fails -gt 0 ]; then
	echo "$fails case(s) failed"
	exit 1
fi
echo "all cases passed"
