#!/bin/sh
# Host test of the zips' shell logic: backup format, ring animations, asset
# profiles, the install's order, the boot repair. Usage: SHELL tests/shtest.sh [SRC]
# SRC is the zip folder, installer/zip by default. Needs a Linux host with
# /usr/bin/busybox; run it under dash, busybox ash and bash --posix.
# Sources SRC/common/functions.sh with the host busybox, then runs the real
# update-binary sections (cut out by marker) against fabricated backups.
SRC=$(cd "${1:-$(dirname "$0")/../zip}" && pwd)
T=$(mktemp -d)
WORK=$T/work
mkdir -p $WORK/bin $WORK/common
cp /usr/bin/busybox $WORK/bin/busybox
cp $SRC/common/functions.sh $WORK/common/
printf 'ZIP_NAME=amazon-biscuit-restore\nZIP_VERSION=v1\n' > $WORK/zip.prop
LOG=$T/test.log
OUTFD=1
SERIAL=TESTSERIAL
. $WORK/common/functions.sh
umount() { :; }
# Whether "Fire OS here" still holds ring animations: FOS_LED=1 or 0.
FOS_LED=0
fireos_has_led() { [ "$FOS_LED" = 1 ]; }
KIND=v2_merged_geometry
fails=0
pass() { echo "PASS $1"; }
fail() { echo "FAIL $1"; fails=$((fails + 1)); }

# cut FILE START_RE END_RE: the lines from the first START match to the next END match
cut_section() {
	awk -v s="$2" -v e="$3" 'f == 0 && $0 ~ s { f = 1 } f == 1 { print } f == 1 && $0 ~ e { exit }' "$1"
}

# mk_backup DIR FORMAT(none|value) LED(yes|no|empty) [SERIAL]
# A format 2 backup gets led_count= as the backup zip writes it, unless
# NOCOUNT=1; LEDCOUNT=n overrides the number.
mk_backup() {
	d=$1
	rm -rf "$d"
	mkdir -p "$d/raw" "$d/assets/firmware/mediatek" "$d/earcon"
	echo fw > "$d/assets/firmware/WIFI_RAM_CODE"
	if [ "${SPEAKER:-0}" = 1 ]; then
		mkdir -p "$d/assets/speaker"
		echo "-0.001," > "$d/assets/speaker/EQ_50.cfg"
	fi
	echo src > "$d/assets/SOURCES"
	echo snd > "$d/earcon/wake.mp3"
	case "$3" in
		yes)
			mkdir -p "$d/led"
			for n in a b+c.x volume_step-01 volume-muted act_listening fx_preview; do
				echo "anim $n new" > "$d/led/$n.animation"
			done
			echo notes > "$d/led/layers.txt" ;;
		empty) mkdir -p "$d/led" ;;
	esac
	{
		echo "serial=${4:-$SERIAL}"
		case "$2" in
			none) ;;
			dup) echo "format=2"; echo "format=2" ;;
			*) echo "format=$2" ;;
		esac
		[ "$2" = none ] || echo "made_by=amazon-biscuit-backup v1"
		if [ "$2" = 2 ] && [ "${NOCOUNT:-0}" = 0 ]; then
			echo "led_count=${LEDCOUNT:-$(ls "$d/led" 2>/dev/null | wc -l | tr -d ' ')}"
		fi
		echo "layout=v2_stock_geometry"
	} > "$d/info.txt"
	( cd "$d" && find . -type f ! -name SHA256SUMS | sort | xargs sha256sum > SHA256SUMS )
}

# expect NAME RC OUTPUT_SUBSTRING -- command...
expect() {
	name=$1 want=$2 grepfor=$3
	shift 4
	out=$( ( "$@" ) 2>&1 )
	rc=$?
	if [ $rc = "$want" ] && echo "$out" | grep -q -- "$grepfor"; then pass "$name"; else fail "$name (rc=$rc): $out"; fi
}

check_fmt() {   # DIR
	verify_backup "$1"
	echo "FORMAT=$FORMAT"
	if backup_has_led "$1"; then echo LED=1; else echo LED=0; fi
}

B=$T/bk
mk_backup $B none no;    expect "format 1 (no line), no led" 0 "FORMAT=1" -- check_fmt $B
out=$( ( check_fmt $B ) 2>&1 ); echo "$out" | grep -q "LED=0" && echo "$out" | grep -q "the settings store keeps" && pass "format 1 on postmarketOS's layout: store keeps its own" || fail "format 1 merged message: $out"
mk_backup $B none yes;   expect "r292-style backup (no format line, led files) uses them" 0 "LED=1" -- check_fmt $B
out=$( ( KIND=v2_stock_geometry; FOS_LED=1; check_fmt $B ) 2>&1 ); echo "$out" | grep -q "LED=1" && pass "r292-style backup on stock with Fire OS animations: used, no stop" || fail "r292 stock: $out"
mk_backup $B 2 yes;      expect "format 2 with led" 0 "LED=1" -- check_fmt $B
out=$( ( check_fmt $B ) 2>&1 ); echo "$out" | grep -q "backup format 2, made by amazon-biscuit-backup v1" && pass "format 2 prints made_by" || fail "made_by: $out"
mk_backup $B 2 empty;    expect "format 2 with empty led (led_count=0) on postmarketOS's layout" 0 "LED=0" -- check_fmt $B
mk_backup $B 2 empty; rmdir $B/led
                         expect "format 2 whose empty led was dropped by the copy proceeds" 0 "LED=0" -- check_fmt $B
NOCOUNT=1; mk_backup $B 2 empty; rmdir $B/led; NOCOUNT=0
                         expect "format 2 without led_count or led proceeds" 0 "LED=0" -- check_fmt $B
LEDCOUNT=5; mk_backup $B 2 empty; unset LEDCOUNT
                         expect "format 2 counting 5 but listing none aborts" 1 "counts 5 ring animations but lists none. Copy it again" -- check_fmt $B
LEDCOUNT=x5; mk_backup $B 2 empty; unset LEDCOUNT
                         expect "format 2 with unreadable led_count aborts" 1 "unreadable led_count line: 'x5'" -- check_fmt $B
mk_backup $B 3 yes;      expect "format 3 aborts" 1 "newer than this zip reads (2). Use a newer amazon-biscuit-restore" -- check_fmt $B
mk_backup $B abc yes;    expect "non-numeric format aborts" 1 "unreadable format line: 'abc'" -- check_fmt $B
mk_backup $B 2x yes;     expect "format 2x aborts" 1 "unreadable format line" -- check_fmt $B
mk_backup $B 0 yes;      expect "format 0 aborts" 1 "unreadable format line: '0'" -- check_fmt $B
mk_backup $B dup yes;    expect "two format lines abort" 1 "unreadable format line" -- check_fmt $B
mk_backup $B "" yes;     expect "empty format= is format 1" 0 "FORMAT=1" -- check_fmt $B
mk_backup $B 2 yes OTHER; expect "another Echo's backup aborts" 1 "belongs to another Echo" -- check_fmt $B
mk_backup $B 2 yes; echo tampered >> $B/led/a.animation
                         expect "tampered backup aborts" 1 "does not match its SHA256SUMS" -- check_fmt $B
mk_backup $B 2 yes; rm -r $B/led
                         expect "format 2 whose listed led files are gone aborts" 1 "does not match its SHA256SUMS" -- check_fmt $B

# --- the install's stop: no animations in the backup, Fire OS still has them ---
stock_fmt() {   # DIR FOS_LED
	KIND=v2_stock_geometry
	FOS_LED=$2
	check_fmt "$1"
}
mk_backup $B none no
out=$( ( stock_fmt $B 1 ) 2>&1 ); rc=$?
if [ $rc = 1 ] && echo "$out" | grep -q "(!) The backup has no ring animations. Nothing was changed." &&
   echo "$out" | grep -q "flash amazon-biscuit-backup again now" &&
   echo "$out" | grep -q "adb shell touch /sdcard/biscuit-backup/TESTSERIAL/COPIED" &&
   echo "$out" | grep -q "adb shell touch $B/NO_LED_OK" && ! echo "$out" | grep -q "LED="; then
	pass "format 1 without led on stock with Fire OS animations: stops, says what to do"
else
	fail "format 1 stock stop (rc=$rc): $out"
fi
touch $B/NO_LED_OK
out=$( ( stock_fmt $B 1 ) 2>&1 ); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "LED=0" && echo "$out" | grep -q "NO_LED_OK: installing without" &&
	pass "same with NO_LED_OK: proceeds without them" || fail "NO_LED_OK (rc=$rc): $out"
mk_backup $B none no
out=$( ( stock_fmt $B 0 ) 2>&1 ); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "LED=0" && echo "$out" | grep -q "Fire OS here has none" && echo "$out" | grep -q "Files from stock" &&
	pass "reinstall after stock-restore (stock layout, no Fire OS animations): proceeds" || fail "stock no fos (rc=$rc): $out"
out=$( ( KIND=v2_merged_geometry; FOS_LED=1; check_fmt $B ) 2>&1 ); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "LED=0" && echo "$out" | grep -q "the settings store keeps" &&
	pass "reinstall on postmarketOS's layout: proceeds, never looks at Fire OS" || fail "merged (rc=$rc): $out"
mk_backup $B 2 empty
out=$( ( stock_fmt $B 0 ) 2>&1 ); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "LED=0" && pass "format 2, empty led, led_count=0, stock: proceeds" || fail "fmt2 empty stock (rc=$rc): $out"
expect "format 2 empty led while Fire OS has animations: stops" 1 "Nothing was changed" -- stock_fmt $B 1
# A backup in /tmp is read before a new one on /sdcard: the stop says to remove it.
BACKUP_ROOT_TMP=$T
mk_backup $B none no
expect "a /tmp backup's stop says to remove it" 1 "adb shell rm -r $B (this zip reads /tmp first)" -- stock_fmt $B 1
BACKUP_ROOT_TMP=/tmp/biscuit-backup
KIND=v2_merged_geometry
FOS_LED=0

# --- fireos_has_led itself, with by_name and mount faked ---------------------------
fos_test() {   # A_CONTENT B_CONTENT  (led|none|bad)
	F=$T/fos
	rm -rf $F
	for s in system_a system_b; do
		mkdir -p $F/$s
		case $s in system_a) c=$1 ;; *) c=$2 ;; esac
		case $c in
			led) mkdir -p $F/$s/system/etc/led-resources; echo x > $F/$s/system/etc/led-resources/wake.animation ;;
			led2) mkdir -p $F/$s/etc/led-resources; echo x > $F/$s/etc/led-resources/wake.animation ;;
			other) mkdir -p $F/$s/system/etc/led-resources; echo x > $F/$s/system/etc/led-resources/readme.txt ;;
			bad) echo bad > $F/$s/BAD ;;
		esac
	done
	by_name() { echo "$T/fos/$1"; }
	mount() { [ -e "$5/BAD" ] && return 1; cp -r "$5"/. "$6"/; }
	umount() { rm -rf "$1"; mkdir -p "$1"; }
	. $WORK/common/functions.sh
	unset -f by_name
	by_name() { echo "$T/fos/$1"; }
	fireos_has_led
}
( fos_test led none ) && pass "fireos_has_led: system_a/system/etc" || fail "fireos_has_led system_a"
( fos_test bad led2 ) && pass "fireos_has_led: system_b/etc, system_a unmountable" || fail "fireos_has_led system_b"
( fos_test none other ) && fail "fireos_has_led: no .animation files" || pass "fireos_has_led: none without .animation files"
( fos_test bad bad ) && fail "fireos_has_led: nothing mounts" || pass "fireos_has_led: none when nothing mounts"

for n in a.animation b+c.x.animation; do led_wanted "/x/led/$n" && pass "led_wanted $n" || fail "led_wanted $n"; done
for n in act_mute.animation fx_off.animation volume_step-03.animation volume-muted.animation layers.txt; do
	led_wanted "/x/led/$n" && fail "led_wanted refuses $n" || pass "led_wanted refuses $n"
done

# --- the backup zip's info.txt: led_count ------------------------------------------
INFO_SEC=$T/backup-info.sh
cut_section $SRC/backup/update-binary '^leds=' '^} > "[$]PART/info.txt"' > $INFO_SEC
grep -q 'led_count=' $INFO_SEC && pass "backup info section cut" || fail "backup info section cut"
getprop() { echo 3.2.3; }
for n in 0 3; do
	PART=$T/part
	rm -rf $PART; mkdir -p $PART/led
	i=0; while [ $i -lt $n ]; do echo x > $PART/led/l$i.animation; i=$((i + 1)); done
	out=$( ( ZIP_NAME=amazon-biscuit-backup; BACKUP_FORMAT=2; . $INFO_SEC ) 2>&1 )
	grep -qx "led_count=$n" $PART/info.txt && echo "$out" | grep -q "ring animations: $n file(s)" &&
		pass "backup writes led_count=$n" || fail "backup led_count=$n: $out / $(cat $PART/info.txt)"
done
unset -f getprop

# --- the restore zip's store section ---------------------------------------------
RESTORE=$T/restore-section.sh
cut_section $SRC/restore/update-binary '^S=[$]WORK/opt/persist' 'ring animations: ' > $RESTORE
grep -q 'led.new' $RESTORE && pass "restore section cut" || fail "restore section cut"

mk_store() {
	rm -rf $WORK/opt
	mkdir -p $WORK/opt/persist/biscuit/led $WORK/opt/persist/biscuit/assets/firmware $WORK/opt/persist/earcon
	echo oldfw > $WORK/opt/persist/biscuit/assets/firmware/WIFI_RAM_CODE
	echo oldsnd > $WORK/opt/persist/earcon/old.mp3
	echo "anim a old" > $WORK/opt/persist/biscuit/led/a.animation
	echo "fos5 only" > $WORK/opt/persist/biscuit/led/extra-fos5.animation
	echo stale > $WORK/opt/persist/biscuit/led/volume_step-09.animation
}
run_restore() {   # BACKUP LED
	BACKUP=$1
	LED=$2
	. $RESTORE
	echo "restore done"
}
L=$WORK/opt/persist/biscuit/led
mk_backup $B 2 yes; mk_store
out=$( ( run_restore $B 1 ) 2>&1 )
if echo "$out" | grep -q "restore done" &&
   [ "$(cat $L/a.animation)" = "anim a new" ] &&
   [ -f "$L/b+c.x.animation" ] && [ "$(cat $L/extra-fos5.animation)" = "fos5 only" ] &&
   [ ! -e $L/volume_step-09.animation ] && [ ! -e $L/volume_step-01.animation ] &&
   [ ! -e $L/act_listening.animation ] && [ ! -e $L/fx_preview.animation ] && [ ! -e $L/volume-muted.animation ] &&
   [ ! -e $L/layers.txt ] &&
   [ "$(cat $WORK/opt/persist/biscuit/assets/firmware/WIFI_RAM_CODE)" = fw ] &&
   [ ! -e $WORK/opt/persist/biscuit/assets/SOURCES ] &&
   [ -z "$(ls -d $WORK/opt/persist/biscuit/*.new $WORK/opt/persist/biscuit/*.old $WORK/opt/persist/*.new $WORK/opt/persist/*.old 2>/dev/null)" ] &&
   echo "$out" | grep -q "ring animations: 3 file(s)"; then
	pass "restore format 2: led swapped in, filtered, extras kept, stale ramp dropped"
else
	fail "restore format 2: $out / $(ls -a $L)"
fi

mk_backup $B none yes; mk_store
out=$( ( verify_backup $B; backup_has_led $B && LED=1 || LED=0; run_restore $B $LED ) 2>&1 )
if echo "$out" | grep -q "restore done" && [ "$(cat $L/a.animation)" = "anim a new" ] && [ -f "$L/b+c.x.animation" ]; then
	pass "restore r292-style backup: its led is used"
else
	fail "restore r292-style: $out"
fi

mk_backup $B none no; mk_store
out=$( ( run_restore $B 0 ) 2>&1 )
if echo "$out" | grep -q "restore done" && [ "$(cat $L/a.animation)" = "anim a old" ] &&
   [ -f $L/volume_step-09.animation ] && [ ! -e $WORK/opt/persist/biscuit/led.new ]; then
	pass "restore format 1: the store's led is left alone"
else
	fail "restore format 1: $out"
fi

mk_backup $B 2 empty; mk_store
out=$( ( verify_backup $B; backup_has_led $B && LED=1 || LED=0; run_restore $B $LED ) 2>&1 )
if echo "$out" | grep -q "restore done" && [ "$(cat $L/a.animation)" = "anim a old" ] && [ ! -e $WORK/opt/persist/biscuit/led.new ]; then
	pass "restore format 2 with an empty led: the store's led is left alone"
else
	fail "restore empty led: $out"
fi

mk_backup $B 2 yes; echo corrupt >> "$B/led/b+c.x.animation"; mk_store
out=$( ( run_restore $B 1 ) 2>&1 )
rc=$?
if [ $rc = 1 ] && echo "$out" | grep -q "led/b+c.x.animation did not copy correctly; the store was not changed" &&
   [ "$(cat $L/a.animation)" = "anim a old" ] && [ "$(cat $WORK/opt/persist/biscuit/assets/firmware/WIFI_RAM_CODE)" = oldfw ] &&
   [ ! -e $WORK/opt/persist/biscuit/led.new ] && [ ! -e $WORK/opt/persist/biscuit/assets.new ]; then
	pass "restore: a led file that does not match aborts and cleans up"
else
	fail "restore mismatch (rc=$rc): $out"
fi

# --- the install zip's staging and led store sections ----------------------------
STAGE_SEC=$T/install-stage.sh
cut_section $SRC/install/update-binary '^STAGE=[$]WORK/stage' 'sha256sum -c >> [$]LOG' > $STAGE_SEC
cut_section $SRC/install/update-binary '^if . -d .STAGE/led' '^fi$' >> $STAGE_SEC
grep -q 'dirs=' $STAGE_SEC && grep -q 'led_wanted' $STAGE_SEC && pass "install sections cut" || fail "install sections cut"
run_install() {   # BACKUP LED
	BACKUP=$1
	LED=$2
	rm -rf $WORK/stage $WORK/opt
	mkdir -p $WORK/opt/persist/biscuit
	. $STAGE_SEC
	echo "stage done"
}
mk_backup $B 2 yes
out=$( ( run_install $B 1 ) 2>&1 )
if echo "$out" | grep -q "stage done" && [ -f "$L/b+c.x.animation" ] && [ -f $L/a.animation ] &&
   [ "$(ls $L | wc -l)" = 2 ]; then
	pass "install format 2: led staged, checked and stored with the filter"
else
	fail "install format 2: $out / $(ls $L 2>&1)"
fi
mk_backup $B none yes
out=$( ( KIND=v2_stock_geometry; FOS_LED=1; verify_backup $B; backup_has_led $B && LED=1 || LED=0; run_install $B $LED ) 2>&1 )
if echo "$out" | grep -q "stage done" && [ -f "$L/b+c.x.animation" ] && [ -f $L/a.animation ] && [ "$(ls $L | wc -l)" = 2 ]; then
	pass "install r292-style backup: its led is staged and stored"
else
	fail "install r292-style: $out / $(ls $L 2>&1)"
fi
mk_backup $B none no; touch $B/NO_LED_OK
out=$( ( KIND=v2_stock_geometry; FOS_LED=1; verify_backup $B; backup_has_led $B && LED=1 || LED=0; run_install $B $LED ) 2>&1 )
if echo "$out" | grep -q "stage done" && [ ! -d $WORK/stage/led ] && [ ! -d $L ]; then
	pass "install format 1 with NO_LED_OK: no ring animations, checks pass"
else
	fail "install NO_LED_OK: $out"
fi
mk_backup $B 2 empty
out=$( ( KIND=v2_stock_geometry; verify_backup $B; backup_has_led $B && LED=1 || LED=0; run_install $B $LED ) 2>&1 )
if echo "$out" | grep -q "stage done" && [ ! -d $L ]; then
	pass "install format 2 with an empty led: checks pass, nothing stored"
else
	fail "install empty led: $out"
fi
mk_backup $B 2 yes; echo corrupt >> $B/led/a.animation
out=$( ( run_install $B 1 ) 2>&1 )
[ $? = 1 ] && echo "$out" | grep -q "does not match the backup" && pass "install: a led file that does not match aborts" || fail "install mismatch: $out"

# --- r294: the speaker correction curve (speaker profile, EQ_50.cfg) --------------
# The backup's collection section, run against a fake Fire OS 6 system_a whose
# audio-algorithms holds EQ_50.cfg and the identical EQ_60.cfg, and an
# assets.list with a speaker line as build_zips makes it from the manifest.
COLLECT=$T/backup-collect.sh
cut_section $SRC/backup/update-binary '^sizes=[$][(]cut' '^ui_print "  ring animations' > $COLLECT
grep -q 'take()' $COLLECT && grep -q 'speaker' $COLLECT && pass "backup collect section cut" || fail "backup collect section cut"
collect_test() {
	F=$T/fos6
	rm -rf $F $T/part
	mkdir -p $F/system_a/system/vendor/etc/audio-algorithms $F/system_a/system/vendor/firmware $F/system_b
	A=$F/system_a/system/vendor/etc/audio-algorithms
	i=0; while [ $i -lt 40 ]; do echo "0.0$i,"; i=$((i + 1)); done > $A/EQ_50.cfg
	cp $A/EQ_50.cfg $A/EQ_60.cfg
	echo "unrelated" > $A/AFE_other.cfg
	echo wifi > $F/system_a/system/vendor/firmware/WIFI_RAM_CODE
	eqsz=$(wc -c < $A/EQ_50.cfg | tr -d ' '); eqh=$(sha256sum < $A/EQ_50.cfg | cut -d' ' -f1)
	fwsz=$(wc -c < $F/system_a/system/vendor/firmware/WIFI_RAM_CODE | tr -d ' ')
	fwh=$(sha256sum < $F/system_a/system/vendor/firmware/WIFI_RAM_CODE | cut -d' ' -f1)
	printf 'firmware|WIFI_RAM_CODE|%s|%s\nspeaker|EQ_50.cfg|%s|%s\n' $fwsz $fwh $eqsz $eqh > $WORK/assets.list
	PART=$T/part
	mkdir -p $PART/raw $PART/assets $PART/earcon $PART/led
	by_name() { case $1 in system_a|system_b) echo "$T/fos6/$1" ;; *) return 1 ;; esac; }
	mount() { cp -r "$5"/. "$6"/; }
	umount() { rm -rf "$1"; }
	BT=false
	. $COLLECT
}
out=$( ( collect_test ) 2>&1 )
P=$T/part/assets
if [ -f $P/speaker/EQ_50.cfg ] && cmp -s $P/speaker/EQ_50.cfg $T/fos6/system_a/system/vendor/etc/audio-algorithms/EQ_50.cfg &&
   [ "$(ls $P/speaker)" = EQ_50.cfg ] && [ -f $P/firmware/WIFI_RAM_CODE ] &&
   grep -q '^speaker/EQ_50.cfg <- system_a:/system/vendor/etc/audio-algorithms/EQ_' $P/SOURCES &&
   ! grep -q AFE_other $P/SOURCES &&
   echo "$out" | grep -q "speaker: 1 file(s)" && echo "$out" | grep -q "firmware: 1 file(s)"; then
	pass "backup collects EQ_50.cfg (by content, once) into assets/speaker and reports it"
else
	fail "backup speaker collect: $out / $(ls -R $P 2>&1) / $(cat $P/SOURCES 2>&1)"
fi
# The same with an assets.list that has no speaker line (an r293 manifest):
# nothing is taken and nothing reported.
out=$( ( collect_test; true ) >/dev/null 2>&1; F=$T/fos6; A=$F/system_a/system/vendor/etc/audio-algorithms
	grep -v '^speaker|' $WORK/assets.list > $T/al; cp $T/al $WORK/assets.list
	rm -rf $T/part; PART=$T/part; mkdir -p $PART/raw $PART/assets $PART/earcon $PART/led
	by_name() { case $1 in (system_a|system_b) echo "$T/fos6/$1" ;; (*) return 1 ;; esac; }
	mount() { cp -r "$5"/. "$6"/; }; umount() { rm -rf "$1"; }; BT=false
	( . $COLLECT ) 2>&1 )
[ ! -e $T/part/assets/speaker ] && ! echo "$out" | grep -q "speaker:" && pass "backup without a speaker line in assets.list takes no curve" ||
	fail "backup old manifest: $out"

# restore puts assets/speaker back and reports it
SPEAKER=1; mk_backup $B 2 yes; SPEAKER=0; mk_store
out=$( ( run_restore $B 1 ) 2>&1 )
if echo "$out" | grep -q "restore done" && echo "$out" | grep -q "speaker: 1 file(s)" &&
   [ "$(cat $WORK/opt/persist/biscuit/assets/speaker/EQ_50.cfg)" = "-0.001," ]; then
	pass "restore: speaker/EQ_50.cfg lands in persist/biscuit/assets/speaker and is reported"
else
	fail "restore speaker: $out"
fi
mk_backup $B 2 yes; mk_store
out=$( ( run_restore $B 1 ) 2>&1 )
echo "$out" | grep -q "restore done" && ! echo "$out" | grep -q "speaker:" &&
	pass "restore: a backup without the curve reports no speaker line" || fail "restore no speaker: $out"

# r294b: an asset profile the backup lacks is kept from the store (merge, not
# replace). An r293 backup has no assets/speaker; the store's curve, put there
# by the r294 pre-upgrade or an import, must survive a restore from it.
A=$WORK/opt/persist/biscuit/assets
mk_store_speaker() {
	mk_store
	mkdir -p $A/speaker $A/fireos6/sub
	echo "store curve" > $A/speaker/EQ_50.cfg
	echo "store fos6" > $A/fireos6/sub/AFE.cfg
}
mk_backup $B 2 yes; mk_store_speaker
out=$( ( run_restore $B 1 ) 2>&1 )
if echo "$out" | grep -q "restore done" &&
   [ "$(cat $A/speaker/EQ_50.cfg 2>/dev/null)" = "store curve" ] &&
   [ "$(cat $A/fireos6/sub/AFE.cfg 2>/dev/null)" = "store fos6" ] &&
   [ "$(cat $A/firmware/WIFI_RAM_CODE)" = fw ] &&
   echo "$out" | grep -q "speaker: 1 file(s)" &&
   echo "$out" | grep -q "kept from the store, not in the backup: fireos6 speaker" &&
   [ -z "$(ls -d $WORK/opt/persist/biscuit/*.new $WORK/opt/persist/biscuit/*.old 2>/dev/null)" ]; then
	pass "restore from a backup without the curve keeps the store's speaker (and any other missing profile, whole)"
else
	fail "restore keep speaker: $out / $(ls -R $A 2>&1)"
fi
# A profile the backup does hold replaces the store's copy whole.
SPEAKER=1; mk_backup $B 2 yes; SPEAKER=0; mk_store_speaker
echo "old extra" > $A/firmware/OLD_ONLY
out=$( ( run_restore $B 1 ) 2>&1 )
if echo "$out" | grep -q "restore done" &&
   [ "$(cat $A/speaker/EQ_50.cfg)" = "-0.001," ] && [ ! -e $A/firmware/OLD_ONLY ] &&
   echo "$out" | grep -q "kept from the store, not in the backup: fireos6$"; then
	pass "restore: a profile in the backup replaces the store's, missing ones are kept"
else
	fail "restore replace speaker: $out / $(ls -R $A 2>&1)"
fi
# Nothing to keep: no "kept" line.
mk_backup $B 2 yes; mk_store
out=$( ( run_restore $B 1 ) 2>&1 )
echo "$out" | grep -q "restore done" && ! echo "$out" | grep -q "kept from the store" &&
	pass "restore: nothing kept, nothing said" || fail "restore no kept line: $out"
# A kept profile is never checked against the backup's SHA256SUMS, and a
# failure later in the staging still leaves the store as it was.
mk_backup $B 2 yes; echo corrupt >> "$B/led/a.animation"; mk_store_speaker
out=$( ( run_restore $B 1 ) 2>&1 ); rc=$?
if [ $rc = 1 ] && [ "$(cat $A/speaker/EQ_50.cfg)" = "store curve" ] && [ ! -e $WORK/opt/persist/biscuit/assets.new ]; then
	pass "restore: a refused backup leaves the store's speaker in place"
else
	fail "restore refused keep (rc=$rc): $out"
fi
# The store is too small to keep a profile: the restore gives up, unchanged.
mk_backup $B 2 yes; mk_store_speaker
out=$( ( cp() { case "$*" in (*assets/speaker*) return 1 ;; esac; command cp "$@"; }; run_restore $B 1 ) 2>&1 ); rc=$?
if [ $rc = 1 ] && echo "$out" | grep -q "too small to keep speaker; the store was not changed" &&
   [ "$(cat $A/speaker/EQ_50.cfg)" = "store curve" ] && [ "$(cat $A/firmware/WIFI_RAM_CODE)" = oldfw ] &&
   [ ! -e $WORK/opt/persist/biscuit/assets.new ]; then
	pass "restore: a profile that cannot be kept stops the restore, store unchanged"
else
	fail "restore keep fails (rc=$rc): $out"
fi

# install stages assets/speaker with the rest (checked against the backup's sums)
SPEAKER=1; mk_backup $B 2 yes; SPEAKER=0
out=$( ( run_install $B 1; ls $WORK/stage/assets/speaker ) 2>&1 )
echo "$out" | grep -q "stage done" && echo "$out" | grep -qx "EQ_50.cfg" &&
	pass "install: speaker/EQ_50.cfg staged and checked" || fail "install speaker: $out"
grep -q 'cp -r $STAGE/assets/\* $WORK/opt/persist/biscuit/assets/' $SRC/install/update-binary &&
	pass "install copies every assets profile (speaker included) to persist/biscuit/assets" || fail "install assets copy line changed"

# r294b: the install builds the owner boot image (biscuit-tool owner-boot, which
# refuses a kernel without the MediaTek header) BEFORE the first write.
IU=$SRC/install/update-binary
ob=$(grep -n 'owner-boot' $IU | head -1 | cut -d: -f1)
gm=$(grep -n 'gpt-merge' $IU | head -1 | cut -d: -f1)
fw=$(grep -n 'write_range\|dd if=/dev/zero\|MKE2FS' $IU | head -1 | cut -d: -f1)
[ -n "$ob" ] && [ -n "$gm" ] && [ "$ob" -lt "$gm" ] && [ "$ob" -lt "$fw" ] &&
   [ "$(grep -c 'owner-boot' $IU)" = 1 ] &&
	pass "install: owner-boot runs before gpt-merge and every write" || fail "install order: owner-boot $ob, gpt-merge $gm, first write $fw"
OB_SEC=$T/install-ownerboot.sh
cut_section $IU '^# --- the boot image, built in memory' '^done$' > $OB_SEC
grep -q 'owner-boot' $OB_SEC && grep -q 'boot_sectors' $OB_SEC && pass "install owner-boot section cut" || fail "install owner-boot section cut"
run_ob() {   # FAKE-TOOL-BEHAVIOUR: fail | size BYTES
	STAGE=$WORK/stage
	mkdir -p $WORK/payload
	echo boot > $WORK/payload/boot.img
	BT=$T/fake-tool
	case $1 in
		fail) printf '#!/bin/sh\necho "biscuit-tool: the kernel has no MediaTek header; the image would bootloop" >&2\nexit 1\n' > $BT ;;
		size) printf '#!/bin/sh\nhead -c %s /dev/zero > "$3"\n' "$2" > $BT ;;
	esac
	chmod 755 $BT
	. $OB_SEC
	echo "owner-boot ok"
}
out=$( ( run_ob fail ) 2>&1 ); rc=$?
[ $rc = 1 ] && echo "$out" | grep -q "Could not build the boot image. Nothing was changed: biscuit-tool: the kernel has no MediaTek header" &&
	pass "install: a boot image without the MediaTek header stops before anything is written" || fail "install ob fail (rc=$rc): $out"
out=$( ( run_ob size 16777216 ) 2>&1 ); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "owner-boot ok" && pass "install: a 16 MiB boot image fits boot_a and boot_b" || fail "install ob fits (rc=$rc): $out"
out=$( ( run_ob size 16777217 ) 2>&1 ); rc=$?
[ $rc = 1 ] && echo "$out" | grep -q "larger than boot_a. Nothing was changed" &&
	pass "install: a boot image larger than the slot stops before anything is written" || fail "install ob too big (rc=$rc): $out"

# stock-restore's printed Fire OS steps, run: format data, the update from
# /tmp, pushed twice. They are disk-safe.sh's fireos_steps, which stock-restore
# runs once it has finished. (disk-fixture.sh runs the whole zip against a
# stand-in eMMC.)
SR=$SRC/stock-restore/update-binary
out=$( ( . $SRC/common/disk-safe.sh; : > "$CONSOLE"; fireos_steps > /dev/null; cat "$CONSOLE" ) 2>&1 )
[ "$(echo "$out" | grep -c '^  adb push update-kindle-biscuit_<version>.bin /tmp/update.zip$')" = 2 ] &&
   [ "$(echo "$out" | grep -c '^  adb shell twrp install /tmp/update.zip$')" = 2 ] &&
   echo "$out" | grep -q '^  adb shell twrp format data$' && ! echo "$out" | grep -q 'twrp wipe data' &&
   ! echo "$out" | grep -q '/sdcard/update.zip' &&
   [ "$(sed -n '/partitions are back\./,$p' $SR | grep -c '^fireos_steps$')" = 1 ] &&
	pass "stock-restore prints format data and /tmp pushes" || fail "stock-restore steps: $out"
# disk-safe.sh: in exactly the zips that source it.
users=$(grep -l '^\. \$WORK/common/disk-safe\.sh$' $SRC/*/update-binary | sed "s|^$SRC/||; s|/update-binary$||" | sort | tr '\n' ' ')
listed=$(sed -n 's/^DISK_SAFE = (\(.*\))$/\1/p' $SRC/build_zips.py | tr -d '",' | tr ' ' '\n' | grep . | sort | tr '\n' ' ')
[ -n "$users" ] && [ "$users" = "$listed" ] &&
	pass "build_zips.py puts disk-safe.sh in exactly the zips that source it ($users)" ||
	fail "disk-safe.sh: sourced by '$users', put in '$listed'"

# --- the boot repair zip ------------------------------------------------------------
# The real update-binary, from its layout check to the end, against a fake
# eMMC (a sparse file with boot_a and boot_b at their sectors) and a fake
# userdata whose two nested filesystems are folders. losetup, blkid and mknod
# (through a stand-in for the zip's busybox), mount, umount, e2fsck and the
# root filesystem reader are stand-ins that copy those folders in and out, so
# neither root nor a loop device is needed. The boot images are built here: an
# Android header, a kernel with or without MediaTek's header, and a gzip cpio
# ramdisk whose init_functions.sh stands for v1.0's first stage; V10_STAGE1 is
# set to its checksum.
BR=$T/br
export BR
mkdir -p $BR
UBIN=$SRC/boot-repair/update-binary
REPAIR=$T/repair-section.sh
cut_section $UBIN '^[[] "[$]KIND" = v2_merged_geometry' '^NO-END-MARKER$' > $REPAIR
grep -q '^V10_STAGE1=' $REPAIR && grep -q 'mode previous' $REPAIR && pass "boot-repair section cut" || fail "boot-repair section cut"
V10_FAKE=$(printf 'v1.0 stage one\n' | sha256sum | cut -d' ' -f1)
sed "s/^V10_STAGE1=.*/V10_STAGE1=$V10_FAKE/" $REPAIR > $REPAIR.t && mv $REPAIR.t $REPAIR
# The loop device nodes it looks for are under $BR, and a "block device" is a
# file there (made by the fake mknod, or by a test).
sed -e 's/\[ -b /[ -f /g' -e "s|/dev/block/loop|$BR/dev/block/loop|g" -e "s|/sys/block/loop|$BR/sys/block/loop|g" $REPAIR > $REPAIR.t && mv $REPAIR.t $REPAIR
grep -q "$BR/dev/block/loop" $REPAIR && grep -q "$BR/sys/block/loop" $REPAIR && ! grep -q '\[ -b ' $REPAIR &&
	pass "boot-repair loop node paths redirected" || fail "boot-repair loop node paths redirected"
# The mode is chosen once, before the unzip; the run below uses those lines.
MODESEL=$T/repair-mode.sh
cut_section $UBIN '^MODE=extra$' 'MODE=previous$' > $MODESEL
[ "$(wc -l < $MODESEL | tr -d ' ')" = 2 ] && pass "boot-repair mode lines cut" || fail "boot-repair mode lines cut: $(cat $MODESEL)"
out=$( PREVIOUS_FLAG=$BR/no-flag; . $MODESEL; echo $MODE; : > $BR/a-flag; PREVIOUS_FLAG=$BR/a-flag; . $MODESEL; echo $MODE; rm -f $BR/a-flag )
[ "$out" = "extra
previous" ] && pass "boot-repair: the flag file chooses mode previous, its absence mode extra" || fail "boot-repair mode choice: $out"
# Each mode unpacks only what it uses; mode extra exactly what it always did.
MEMSEC=$T/repair-members.sh
cut_section $UBIN '^MEMBERS="zip.prop' '^fi$' > $MEMSEC
RFS_LIST=$(cd $SRC/boot-repair && find rfs -type f | sort | tr '\n' ' ')
ext=$( MODE=extra; . $MEMSEC; echo $MEMBERS )
prv=$( MODE=previous; . $MEMSEC; for m in $MEMBERS; do echo $m; done | sort | tr '\n' ' ' )
want_prv=$(for m in zip.prop bin/busybox bin/biscuit-tool common/functions.sh $RFS_LIST; do echo $m; done | sort | tr '\n' ' ')
[ "$ext" = "zip.prop bin/busybox bin/biscuit-tool common/functions.sh payload/initramfs-extra-v1.0 payload/SHA256SUMS" ] &&
   [ "$prv" = "$want_prv" ] && [ "$(echo $RFS_LIST | wc -w)" = 10 ] &&
	pass "boot-repair unpacks: extra its payload, previous the ten reader files in the repository" ||
	fail "boot-repair members: extra '$ext' / previous '$prv' / want '$want_prv'"
for m in $RFS_LIST NOTICE.rootfs-reader; do grep -qF "\"$m\"" $SRC/build_zips.py || echo "$m"; done > $T/rfs-missing
[ ! -s $T/rfs-missing ] && pass "build_zips.py puts every reader file and its notice in the boot repair zip" ||
	fail "build_zips.py lacks: $(cat $T/rfs-missing)"
# The banner says which mode runs and why.
BANSEC=$T/repair-banner.sh
cut_section $UBIN '^case [$]MODE in$' '^esac$' > $BANSEC
out=$( ( MODE=previous; PREVIOUS_FLAG=/tmp/biscuit-repair-previous; . $BANSEC ) 2>&1 )
echo "$out" | grep -q "ui_print Mode previous (/tmp/biscuit-repair-previous exists)" &&
   echo "$out" | grep -q "For mode extra instead: adb shell rm /tmp/biscuit-repair-previous, then run this zip again" &&
	pass "boot-repair banner: mode previous, why, and how to get mode extra" || fail "boot-repair banner previous: $out"
out=$( ( MODE=extra; PREVIOUS_FLAG=/tmp/biscuit-repair-previous; . $BANSEC ) 2>&1 )
echo "$out" | grep -q "ui_print Mode extra (the default: /tmp/biscuit-repair-previous does not exist)" && ! echo "$out" | grep -q "Mode previous" &&
	pass "boot-repair banner: mode extra and why" || fail "boot-repair banner extra: $out"

le32b() { printf "$(printf '\\%03o\\%03o\\%03o\\%03o' $(($1 % 256)) $(($1 / 256 % 256)) $(($1 / 65536 % 256)) $(($1 / 16777216 % 256)))"; }
pad2048() { s=$(wc -c < "$1"); head -c $(( (2048 - s % 2048) % 2048 )) /dev/zero >> "$1"; }
# mk_boot OUT STAGE1_TEXT [nomtk]: a boot image as the install and
# biscuit-boot-update write it, the Echo's firmware as a second gzip member.
mk_boot() {
	rm -rf $BR/rd $BR/fw
	mkdir -p $BR/rd $BR/fw/lib/firmware
	echo "$2" > $BR/rd/init_functions.sh
	echo '#!/bin/sh' > $BR/rd/init
	echo fw > $BR/fw/lib/firmware/i2s_to_spi_v34.bin
	( cd $BR/rd && find . | sort | cpio -o -H newc 2>/dev/null | gzip -c ) > $BR/rd.gz
	( cd $BR/fw && find . | sort | cpio -o -H newc 2>/dev/null | gzip -c ) >> $BR/rd.gz
	{
		if [ "$3" = nomtk ]; then printf 'XXXX'; else printf '\210\026\210\130'; fi
		le32b 3000; printf 'KERNEL'; head -c 498 /dev/zero; head -c 3000 /dev/zero | tr '\000' k
	} > $BR/kernel
	k=$(wc -c < $BR/kernel); r=$(wc -c < $BR/rd.gz); ss=0
	[ "$4" = second ] && ss=100
	{ printf 'ANDROID!'; le32b $k; le32b 0; le32b $r; le32b 0; le32b $ss; le32b 0; le32b 0; le32b 2048; } > $1
	pad2048 $1
	cat $BR/kernel >> $1; pad2048 $1
	cat $BR/rd.gz >> $1; pad2048 $1
	[ $ss = 0 ] || { head -c $ss /dev/zero | tr '\000' s >> $1; pad2048 $1; }
}
mk_boot $BR/v10.img "v1.0 stage one"
mk_boot $BR/new.img "v1.0.1 stage one"
mk_boot $BR/nomtk.img "v1.0 stage one" nomtk
# An image with a second stage: its length, and so its sha256, includes it.
mk_boot $BR/second.img "v1.0.1 stage one" mtk second
# A header that claims a 16 MiB kernel: more than a slot holds with the rest.
cp $BR/new.img $BR/huge.img; le32b 16777216 | dd of=$BR/huge.img bs=1 seek=8 conv=notrunc 2>/dev/null
# A kernel image too large for a slot.
cp $BR/v10.img $BR/big.img; head -c $((16777216 + 512 - $(wc -c < $BR/v10.img))) /dev/zero >> $BR/big.img
sum_of() { sha256sum < "$1" | cut -d' ' -f1; }
V10_IMG_SHA=$(sum_of $BR/v10.img)
NEW_SHA=$(sum_of $BR/new.img)
OTHER_SHA=$(sum_of $BR/nomtk.img)
N=$(($(wc -c < $BR/v10.img) / 512))
# The zip's payload: v1.0's initramfs-extra and its SHA256SUMS line.
V10X=$BR/extra-v10
printf 'v1.0 initramfs-extra\n' | gzip -c > $V10X
mkdir -p $BR/payload $BR/payload-bad
cp $V10X $BR/payload/initramfs-extra-v1.0
echo "initramfs-extra-v1.0 $(sum_of $V10X) $(wc -c < $V10X | tr -d ' ')" > $BR/payload/SHA256SUMS
cp $BR/payload/* $BR/payload-bad/
echo x >> $BR/payload-bad/initramfs-extra-v1.0
# The saved set's initramfs: a gzip cpio that names its kernel's module folder.
KREL=7.0.0-test
rm -rf $BR/irfs; mkdir -p $BR/irfs/usr/lib/modules/$KREL/kernel; echo ko > $BR/irfs/usr/lib/modules/$KREL/kernel/a.ko; echo good-initramfs > $BR/irfs/init
( cd $BR/irfs && find usr init | sort | cpio -o -H newc 2>/dev/null | gzip -c ) > $BR/good-initramfs

# mk_disk IMAGE: the eMMC up to recovery, IMAGE in both slots, and something
# in persist and recovery to show they are never written.
mk_disk() {
	rm -f $BR/disk
	dd if=/dev/zero of=$BR/disk bs=512 count=1 seek=231423 2>/dev/null
	printf persist | dd of=$BR/disk bs=512 seek=131072 conv=notrunc 2>/dev/null
	printf recovery | dd of=$BR/disk bs=512 seek=229376 conv=notrunc 2>/dev/null
	dd if=$1 of=$BR/disk bs=512 seek=163840 conv=notrunc 2>/dev/null
	dd if=$1 of=$BR/disk bs=512 seek=196608 conv=notrunc 2>/dev/null
}
# mk_userdata EXTRA(zstd|none) [BOOT_LABEL]: /boot as an update left it, and
# / with what biscuit-boot-update keeps in /var/lib/biscuit (its JSON as
# Python's json.dumps writes it): v10.img as the previous image, and the
# /boot set it was built from; /lib -> usr/lib, with the saved initramfs's
# kernel modules. ROOT_LABEL changes the root's label.
mk_userdata() {
	U=$BR/userdata
	rm -rf $U $U.fs $U.labels $BR/lo $BR/dev $BR/sys $BR/mknod.log $BR/rfs.log $BR/mount.log $BR/ops.log $BR/needs-recovery
	: > $U
	printf '1048576 %s\n127926272 %s\n' "${2:-pmOS_boot}" "${ROOT_LABEL:-pmOS_root}" > $U.labels
	B=$U.fs/1048576
	R=$U.fs/127926272
	G=$R/var/lib/biscuit/boot-good
	mkdir -p $B $G $R/etc $R/usr/lib/modules/$KREL
	ln -s usr/lib $R/lib
	echo deviceinfo > $R/etc/deviceinfo
	echo new-bootimg > $B/boot.img
	echo new-initramfs > $B/initramfs
	echo vmlinuz > $B/vmlinuz
	[ "$1" = zstd ] && printf '\050\265\057\375zstd data' > $B/initramfs-extra
	cp $BR/v10.img $R/var/lib/biscuit/boot-previous.img
	echo good-extra > $G/initramfs-extra
	cp $BR/good-initramfs $G/initramfs
	echo good-bootimg > $G/boot.img
	set_record "{\"sha256\": \"$NEW_SHA\", \"when\": 1, \"boot_id\": \"b\", \"appended\": [\"fw\"], \"cmdline\": \"c\", \"kernel\": \"k\", \"previous_kernel\": \"k\", \"previous_sha256\": \"$V10_IMG_SHA\"}"
	set_manifest $V10_IMG_SHA
}
set_record() { printf '%s' "$1" > $BR/userdata.fs/127926272/var/lib/biscuit/boot-installed.json; }
set_manifest() {   # SLOT_SHA256
	g=$BR/userdata.fs/127926272/var/lib/biscuit/boot-good
	printf '{"slot_sha256": "%s", "files": {"initramfs-extra": "%s", "initramfs": "%s", "boot.img": "%s"}, "when": 1}' \
		$1 "$(sum_of $g/initramfs-extra)" "$(sum_of $g/initramfs)" "$(sum_of $g/boot.img)" > $g/manifest.json
}
br_reset() {   # SLOT_IMAGE EXTRA [BOOT_LABEL]
	mk_disk $1
	mk_userdata $2 $3
	rm -rf $BR/out $BR/flag $BR/mounted-rw $BR/fsck-rc $BR/fsck.log
}

# The zip's busybox, with losetup, blkid and mknod replaced: a loop device
# node is a file, empty while the device is free; attached, it names the
# backing file, the offset and whether it is read-only. A filesystem's label is
# looked up by offset in BACKING.labels. What losetup -f prints is set by
# LOOP_F: lo (a node in $BR/lo, as where /dev/loopN exists), devloop
# ($BR/dev/loopN, no node), devloopdir ($BR/dev/loop/N, no node) or bad.
# LOSETUP_FAIL=OFFSET: the attach at that offset fails. A device still
# mounted cannot be detached, as in the kernel. MKNOD_FAIL=1: mknod fails;
# MKNOD_FAKE=1: it says it worked and makes nothing.
printf '#!/bin/sh\ncase "$1" in losetup|blkid|mknod) c=$1; shift; exec /bin/sh "$BR/fake-$c" "$@" ;; esac\nexec %s "$@"\n' $WORK/bin/busybox > $BR/bb
cat > $BR/fake-losetup <<'EOF'
LO=$BR/lo
mkdir -p $LO
case "$1" in
	-f)
		i=0
		while [ -s $LO/loop$i ] || [ -s $BR/dev/block/loop$i ] || [ -s $BR/work/loop$i ]; do i=$((i + 1)); done
		case ${LOOP_F:-lo} in
			lo) : >> $LO/loop$i; echo $LO/loop$i ;;
			devloop) echo $BR/dev/loop$i ;;
			devloopdir) echo $BR/dev/loop/$i ;;
			bad) echo $BR/dev/loopX ;;
		esac
		exit 0 ;;
	-d)
		[ -s "$2" ] || { echo "losetup: $2: No such device or address" >&2; exit 1; }
		for m in $BR/work/*.mnt; do
			[ -f "$m" ] && [ "$(cut -d' ' -f3 "$m")" = "$2" ] && { echo "losetup: $2: Device or resource busy" >&2; exit 1; }
		done
		: > "$2"; echo "detach $2" >> $BR/ops.log; exit 0 ;;
esac
ro=0
[ "$1" = -r ] && { ro=1; shift; }
[ -n "${LOSETUP_FAIL:-}" ] && [ "$2" = "$LOSETUP_FAIL" ] && exit 1
[ "$1" = -o ] && [ -n "$2" ] && [ -f "$4" ] && [ -f "$3" ] && [ ! -s "$3" ] || exit 1
echo "$4 $2 $ro" > "$3"
EOF
cat > $BR/fake-mknod <<'EOF'
[ "${MKNOD_FAIL:-0}" = 1 ] && { echo "mknod: $1: Operation not permitted" >&2; exit 1; }
[ "${MKNOD_FAKE:-0}" = 1 ] && exit 0
[ "$2" = b ] && [ ! -e "$1" ] || exit 1
: > "$1"
echo "$*" >> $BR/mknod.log
EOF
cat > $BR/fake-blkid <<'EOF'
[ -s "$1" ] || exit 2
set -- "$1" $(cat "$1")
echo "$1: LABEL=\"$(sed -n "s/^$3 //p" "$2.labels")\" TYPE=\"ext2\""
EOF
# The root filesystem reader, called as the zip calls musl's loader:
# LOADER --library-path DIR DEBUGFS -c -R REQUEST DEVICE. It reads the nested
# filesystem the loop device is attached to, and only if attached read-only.
# Like debugfs it exits 0 whatever happens. RFS_EMPTY="PATH ...": a dump of
# one of those leaves an empty file, as a read error would. needs-recovery in
# $BR: the journal has transactions to replay.
cat > $BR/fake-rfs <<'EOF'
echo "rfs $*" >> $BR/rfs.log
echo "debugfs 1.47.4 (6-Mar-2025)" >&2
[ $# = 7 ] && [ "$1" = --library-path ] && [ -d "$2" ] && [ -f "$3" ] && [ "$4" = -c ] && [ "$5" = -R ] ||
	{ echo "rfs: unexpected arguments: $*" >&2; exit 1; }
req=$6 dev=$7
[ -s "$dev" ] || { echo "rfs: $dev: not attached" >&2; exit 0; }
set -- $(cat "$dev")
[ "$3" = 1 ] || { echo "rfs: $dev is attached read-write" >&2; exit 0; }
root=$1.fs/$2
set -- $req
case $1 in
	features)
		nr=; [ -e $BR/needs-recovery ] && nr=" needs_recovery"
		echo "Filesystem features:      has_journal ext_attr resize_inode dir_index orphan_file filetype$nr extent 64bit flex_bg metadata_csum_seed sparse_super large_file huge_file dir_nlink extra_isize metadata_csum" ;;
	dump)
		case " ${RFS_EMPTY:-} " in
			*" $2 "*) : > "$3"; echo "dump: Attempt to read block from filesystem resulted in short read while reading $2" >&2; exit 0 ;;
		esac
		if [ -f "$root$2" ]; then cp "$root$2" "$3"; else echo "dump: File not found by ext2_lookup while looking up $2" >&2; fi ;;
	ls)
		[ "$2" = -p ] && [ -d "$root$3" ] || { echo "$3: File not found by ext2_lookup" >&2; exit 0; }
		echo "/2/040755/0/0/.//"; echo "/2/040755/0/0/..//"
		for e in $(ls "$root$3"); do
			if [ -d "$root$3/$e" ]; then echo "/9/040755/0/0/$e//"; else echo "/9/100644/0/0/$e/1/"; fi
		done ;;
	*) echo "rfs: unknown request: $req" >&2 ;;
esac
exit 0
EOF
printf '#!/bin/sh\necho "e2fsck $*" >> "$BR/fsck.log"\nexit $(cat "$BR/fsck-rc" 2>/dev/null || echo 0)\n' > $BR/e2fsck
chmod 755 $BR/bb $BR/e2fsck

# run_repair: the section with its paths in $BR. PAYLOAD, KIND_TO,
# E2FSCK_TO, CP_FAIL=1 (copying into /boot fails), CP_FAIL=keep (keeping a
# copy in $OUT fails), MOUNT_FAIL=1, UMOUNT_FAIL=1 (/boot cannot be
# unmounted) and RFS_NONE=1 (no reader in the zip) change one thing each.
run_repair() {
	(
		WORK=$BR/work BB=$BR/bb DISK=$BR/disk OUT=$BR/out PREVIOUS_FLAG=$BR/flag E2FSCK=${E2FSCK_TO:-$BR/e2fsck}
		KIND=${KIND_TO:-v2_merged_geometry}
		. $MODESEL
		rm -rf $WORK
		mkdir -p $WORK/payload $WORK/rfs/bin $WORK/rfs/lib
		cp ${PAYLOAD:-$BR/payload}/* $WORK/payload/
		if [ "${RFS_NONE:-0}" != 1 ]; then
			echo debugfs > $WORK/rfs/bin/debugfs
			printf '#!/bin/sh\nexec /bin/sh "$BR/fake-rfs" "$@"\n' > $WORK/rfs/lib/ld-musl-armhf.so.1
			chmod 755 $WORK/rfs/lib/ld-musl-armhf.so.1
		fi
		by_name() { case $1 in (userdata) echo $BR/userdata ;; (*) return 1 ;; esac; }
		mount() {
			[ "${MOUNT_FAIL:-0}" = 1 ] && return 1
			ro=0
			while [ $# -gt 2 ]; do
				case $1 in
					(-t) shift 2 ;;
					(-o) case ,$2, in (*,ro,*) ro=1 ;; esac; shift 2 ;;
					(*) return 1 ;;
				esac
			done
			[ -s "$1" ] || return 1
			set -- "$1" "$2" $(cat "$1")
			[ "$5" = 1 ] && ro=1
			[ -d "$3.fs/$4" ] || return 1
			echo "$3.fs/$4" >> $BR/mount.log
			cp -a "$3.fs/$4"/. "$2"/
			echo "$3.fs/$4 $ro $1" > "$2.mnt"
			[ $ro = 1 ] || echo "$3.fs/$4" >> $BR/mounted-rw
		}
		umount() {
			[ -f "$1.mnt" ] || return 0
			[ "${UMOUNT_FAIL:-0}" = 1 ] && { echo "umount: $1: Device or resource busy" >&2; return 1; }
			set -- "$1" $(cat "$1.mnt")
			if [ "$3" = 0 ]; then rm -rf "$2"; mkdir -p "$2"; cp -a "$1"/. "$2"/; fi
			rm -rf "$1"; mkdir -p "$1"; rm -f "$1.mnt"
			# UMOUNT_FREES=1: umount frees the loop device, as TWRP's does.
			[ "${UMOUNT_FREES:-0}" = 1 ] && : > "$4"
			return 0
		}
		sync() { echo sync >> $BR/ops.log; }
		case ${CP_FAIL:-0} in
			(1) cp() { case "$2" in (*.tmp) return 1 ;; esac; command cp "$@"; } ;;
			(keep) cp() { case "$2" in ("$OUT"/*) return 1 ;; esac; command cp "$@"; } ;;
		esac
		. $REPAIR
	)
}
tree_sum() { ( cd "$1" && find . | sort && find . -type f | sort | xargs sha256sum ) | sha256sum | cut -d' ' -f1; }
# Everything the zip could change: the eMMC and both nested filesystems.
br_state() { echo "$(sum_of $BR/disk) $(tree_sum $BR/userdata.fs/1048576) $(tree_sum $BR/userdata.fs/127926272)"; }
region() { dd if=$BR/disk bs=512 skip=$1 count=$2 2>/dev/null | sha256sum | cut -d' ' -f1; }
# The eMMC outside both slots, and each slot past the previous image's N sectors.
br_rest() { echo "$(region 0 163840) $(region $((163840 + N)) $((32768 - N))) $(region $((196608 + N)) $((32768 - N))) $(region 229376 2048)"; }
no_loops() {
	for f in $BR/lo/* $BR/dev/block/* $BR/work/loop*; do [ -s "$f" ] && return 1; done
	return 0
}
UB=$BR/userdata.fs/1048576
UR=$BR/userdata.fs/127926272
G=$UR/var/lib/biscuit/boot-good

# expect_refused NAME MESSAGE [SAID]: run, refused with MESSAGE and SAID
# ("Nothing was changed" unless given), the eMMC and both filesystems as they
# were, no loop device left. "Nothing was changed" also means /boot was never
# opened: no e2fsck and no read-write mount.
expect_refused() {
	before=$(br_state)
	rm -f $BR/fsck.log $BR/mounted-rw
	out=$(run_repair 2>&1); rc=$?
	if [ $rc = 1 ] && echo "$out" | grep -q -- "$2" && echo "$out" | grep -q "${3:-Nothing was changed}" &&
	   [ "$(br_state)" = "$before" ] && no_loops &&
	   { [ -n "$3" ] || { [ ! -e $BR/fsck.log ] && [ ! -e $BR/mounted-rw ]; }; }; then
		pass "boot-repair: $1"
	else
		fail "boot-repair: $1 (rc=$rc): $out"
	fi
}

# mode extra: an October-stuck v1.0 Echo, its initramfs-extra zstd
br_reset $BR/v10.img zstd
cp $UB/initramfs-extra $BR/zstd-extra
rm -rf $BR/expect; cp -a $UB $BR/expect; cp $V10X $BR/expect/initramfs-extra
disk_before=$(sum_of $BR/disk); root_before=$(tree_sum $UR)
out=$(run_repair 2>&1); rc=$?
if [ $rc = 0 ] && echo "$out" | grep -q "Put back v1.0's initramfs-extra" && echo "$out" | grep -q "starts  *28 b5 2f fd" &&
   [ "$(tree_sum $UB)" = "$(tree_sum $BR/expect)" ] && [ "$(sum_of $UB/initramfs-extra)" = "$(sum_of $V10X)" ] &&
   [ "$(sum_of $BR/disk)" = "$disk_before" ] && [ "$(tree_sum $UR)" = "$root_before" ] &&
   [ "$(ls $BR/out)" = initramfs-extra.before ] && cmp -s $BR/out/initramfs-extra.before $BR/zstd-extra &&
   ! grep -q 127926272 $BR/mount.log && [ ! -e $BR/rfs.log ] && no_loops; then
	pass "boot-repair extra: v1.0's initramfs-extra put back, the old one kept, nothing else changed"
else
	fail "boot-repair extra (rc=$rc): $out"
fi
# The last two operations: the detach, then a sync.
[ "$(tail -n 2 $BR/ops.log | tr '\n' ' ')" = "detach $BR/lo/loop0 sync " ] &&
	pass "boot-repair extra: a sync follows the last detach" || fail "boot-repair extra sync: $(cat $BR/ops.log)"
before=$(br_state)
out=$(run_repair 2>&1); rc=$?
if [ $rc = 0 ] && echo "$out" | grep -q "already holds v1.0's initramfs-extra. No file was changed" && ! echo "$out" | grep -q "Nothing was changed" &&
   [ "$(br_state)" = "$before" ] && [ "$(ls $BR/out)" = initramfs-extra.before ] &&
   cmp -s $BR/out/initramfs-extra.before $BR/zstd-extra && no_loops && [ "$(tail -n 1 $BR/ops.log)" = sync ]; then
	pass "boot-repair extra run twice: the second run changes no file, keeps the first copy, says no file was changed"
else
	fail "boot-repair extra twice (rc=$rc): $out"
fi
br_reset $BR/new.img zstd
expect_refused "extra refuses a slot with another first stage" "boot_a does not hold v1.0's start-up program"
br_reset $BR/nomtk.img zstd
expect_refused "extra refuses a slot without MediaTek's kernel header" "boot_a does not hold a kernel image"
br_reset $BR/v10.img zstd pmOS_other
expect_refused "refuses /boot with another label" "userdata does not hold pmOS_boot where v1.0 put it (found 'pmOS_other')"
br_reset $BR/v10.img zstd
PAYLOAD=$BR/payload-bad; expect_refused "refuses a corrupt payload" "The zip is corrupt"; unset PAYLOAD
br_reset $BR/v10.img zstd
KIND_TO=v2_stock_geometry; expect_refused "refuses the stock layout" "postmarketOS is not installed here"; unset KIND_TO
br_reset $BR/v10.img zstd; echo 4 > $BR/fsck-rc
before=$(br_state)
out=$(run_repair 2>&1); rc=$?
[ $rc = 1 ] && echo "$out" | grep -q "/boot has errors e2fsck could not fix (exit 4). No file was replaced" &&
	[ "$(br_state)" = "$before" ] && no_loops &&
	pass "boot-repair: a /boot e2fsck cannot fix is refused" || fail "boot-repair e2fsck 4 (rc=$rc): $out"
br_reset $BR/v10.img zstd
before=$(br_state)
out=$(CP_FAIL=1 run_repair 2>&1); rc=$?
if [ $rc = 1 ] && echo "$out" | grep -q "Could not write initramfs-extra (the old one is still in place)" &&
   [ "$(br_state)" = "$before" ] && cmp -s $UB/initramfs-extra $BR/zstd-extra && no_loops; then
	pass "boot-repair: a failed copy into /boot leaves the old file, no .tmp, nothing mounted"
else
	fail "boot-repair cp fails (rc=$rc): $out"
fi
# e2fsck corrected something, then the copy in $OUT fails: no claim that nothing changed.
CP_FAIL=keep; export CP_FAIL
br_reset $BR/v10.img zstd; echo 1 > $BR/fsck-rc
expect_refused "after e2fsck, a failed copy in $BR/out says no file was changed" "Could not keep a copy of /boot/initramfs-extra in $BR/out. No file was changed" "No file was changed"
! echo "$out" | grep -q "Nothing was changed" && cmp -s $UB/initramfs-extra $BR/zstd-extra &&
	pass "boot-repair: a refusal after e2fsck never says nothing was changed" || fail "boot-repair keep fails after e2fsck: $out"
unset CP_FAIL
br_reset $BR/v10.img none
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "/boot has no initramfs-extra" && cmp -s $UB/initramfs-extra $V10X && [ -z "$(ls $BR/out)" ] &&
	pass "boot-repair extra: a missing initramfs-extra is put back" || fail "boot-repair extra missing (rc=$rc): $out"
br_reset $BR/v10.img zstd
dd if=$BR/new.img of=$BR/disk bs=512 seek=196608 conv=notrunc 2>/dev/null
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "boot_b holds another start-up program than boot_a" && cmp -s $UB/initramfs-extra $V10X &&
	pass "boot-repair extra: another first stage in boot_b is reported, boot_a's is repaired" ||
	fail "boot-repair extra boot_b (rc=$rc): $out"
br_reset $BR/v10.img zstd
out=$(E2FSCK_TO=$BR/no-e2fsck run_repair 2>&1); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "/boot was not checked for errors" && cmp -s $UB/initramfs-extra $V10X &&
	pass "boot-repair extra: without e2fsck it says /boot was not checked" || fail "boot-repair no e2fsck (rc=$rc): $out"
# /boot does not mount: its loop device is detached, and no file was changed.
br_reset $BR/v10.img zstd
MOUNT_FAIL=1; export MOUNT_FAIL
expect_refused "/boot that does not mount is detached again" "Could not mount /boot. No file was changed" "No file was changed"
! echo "$out" | grep -q "Nothing was changed" && pass "boot-repair: /boot that does not mount: no claim that nothing changed" ||
	fail "boot-repair mount fails message: $out"
unset MOUNT_FAIL
# The attach itself fails.
br_reset $BR/v10.img zstd
LOSETUP_FAIL=1048576; export LOSETUP_FAIL
expect_refused "a failed attach of /boot is refused" "Could not attach pmOS_boot. Nothing was changed"
unset LOSETUP_FAIL
# /boot cannot be unmounted after the file was put back: said plainly, with what to do.
br_reset $BR/v10.img zstd
UMOUNT_FAIL=1; export UMOUNT_FAIL
out=$(run_repair 2>&1); rc=$?
[ $rc = 1 ] && echo "$out" | grep -q "(!) Put back v1.0's initramfs-extra. The replaced file is in $BR/out (adb pull $BR/out). /boot could not be unmounted and is still mounted at $BR/work/boot. Restart TWRP before anything else (adb reboot recovery), then run this zip again" &&
   [ -s $BR/lo/loop0 ] && [ -f $BR/work/boot.mnt ] && cmp -s $BR/work/boot/initramfs-extra $V10X &&
	pass "boot-repair: /boot that cannot be unmounted is reported, with what was done and what to do" || fail "boot-repair umount fails (rc=$rc): $out"
unset UMOUNT_FAIL
br_reset $BR/v10.img zstd
cp $V10X $UB/initramfs-extra
UMOUNT_FAIL=1; export UMOUNT_FAIL
out=$(run_repair 2>&1); rc=$?
[ $rc = 1 ] && echo "$out" | grep -q "(!) /boot already holds v1.0's initramfs-extra. No file was changed. /boot could not be unmounted" &&
	[ -s $BR/lo/loop0 ] && [ "$(cat $BR/ops.log 2>/dev/null)" = sync ] &&
	pass "boot-repair: same when nothing needed doing, written out first, its loop device left attached" ||
	fail "boot-repair umount fails, nothing to do (rc=$rc): $out / $(cat $BR/ops.log 2>/dev/null)"
unset UMOUNT_FAIL

# Loop device nodes: busybox names /dev/loopN, which this recovery may not have.
br_reset $BR/v10.img zstd
mkdir -p $BR/dev/block; : > $BR/dev/block/loop0; : > $BR/dev/block/loop1
export LOOP_F=devloop
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "Put back v1.0's initramfs-extra" && cmp -s $UB/initramfs-extra $V10X &&
	grep -q -- "-fp $BR/dev/block/loop0\$" $BR/fsck.log && [ ! -e $BR/mknod.log ] && no_loops &&
	pass "boot-repair: /dev/loop0 has no node, /dev/block/loop0 is used" || fail "boot-repair /dev/block/loop0 (rc=$rc): $out"
br_reset $BR/v10.img zstd
mkdir -p $BR/dev/block; echo "other 0 0" > $BR/dev/block/loop0; : > $BR/dev/block/loop1
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && cmp -s $UB/initramfs-extra $V10X && grep -q -- "-fp $BR/dev/block/loop1\$" $BR/fsck.log && [ ! -e $BR/mknod.log ] &&
	[ "$(cat $BR/dev/block/loop0)" = "other 0 0" ] && : > $BR/dev/block/loop0 && no_loops &&
	pass "boot-repair: loop0 busy, /dev/block/loop1 is used" || fail "boot-repair /dev/block/loop1 (rc=$rc): $out"
br_reset $BR/v10.img zstd
mkdir -p $BR/dev/block; : > $BR/dev/block/loop0
export LOOP_F=devloopdir
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && cmp -s $UB/initramfs-extra $V10X && [ ! -e $BR/mknod.log ] && no_loops &&
	pass "boot-repair: /dev/loop/0 has no node, /dev/block/loop0 is used" || fail "boot-repair /dev/loop/0 (rc=$rc): $out"
br_reset $BR/v10.img zstd
mkdir -p $BR/sys/block/loop0; echo 7:0 > $BR/sys/block/loop0/dev
export LOOP_F=devloop
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && cmp -s $UB/initramfs-extra $V10X && [ "$(cat $BR/mknod.log 2>/dev/null)" = "$BR/work/loop0 b 7 0" ] && no_loops &&
	pass "boot-repair: no loop node at all, one is made from /sys/block/loop0/dev" || fail "boot-repair mknod (rc=$rc): $out"
# Another index, and numbers that are not 7:N: they are the kernel's, from sysfs.
br_reset $BR/v10.img zstd
mkdir -p $BR/lo $BR/sys/block/loop1; echo "other 0 0" > $BR/lo/loop0; echo 259:9 > $BR/sys/block/loop1/dev
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && cmp -s $UB/initramfs-extra $V10X && [ "$(cat $BR/mknod.log 2>/dev/null)" = "$BR/work/loop1 b 259 9" ] &&
	grep -q -- "-fp $BR/work/loop1\$" $BR/fsck.log && [ "$(cat $BR/lo/loop0)" = "other 0 0" ] && : > $BR/lo/loop0 && no_loops &&
	pass "boot-repair: loop1 made with the numbers in /sys/block/loop1/dev" || fail "boot-repair mknod loop1 (rc=$rc): $out"
br_reset $BR/v10.img zstd
mkdir -p $BR/sys/block/loop0; echo 7:0 > $BR/sys/block/loop0/dev
MKNOD_FAIL=1; export MKNOD_FAIL
expect_refused "a mknod that fails is refused" "Could not attach pmOS_boot: this recovery has no device node for $BR/dev/loop0"
unset MKNOD_FAIL
br_reset $BR/v10.img zstd
mkdir -p $BR/sys/block/loop0; echo 7:0 > $BR/sys/block/loop0/dev
MKNOD_FAKE=1; export MKNOD_FAKE
expect_refused "a mknod that makes no node is refused" "this recovery has no device node for $BR/dev/loop0"
unset MKNOD_FAKE
br_reset $BR/v10.img zstd
expect_refused "no loop node and nothing in /sys/block is refused" "Could not attach pmOS_boot: this recovery has no device node for $BR/dev/loop0"
[ ! -e $BR/mknod.log ] && pass "boot-repair: no node is guessed without /sys/block" || fail "boot-repair: a node was guessed: $(cat $BR/mknod.log)"
br_reset $BR/v10.img zstd
mkdir -p $BR/sys/block/loop0; echo 7 > $BR/sys/block/loop0/dev
expect_refused "a /sys/block dev without major:minor is refused" "has no device node for"
br_reset $BR/v10.img zstd
mkdir -p $BR/dev/block; : > $BR/dev/block/loop0
export LOOP_F=bad
expect_refused "a loop device name without a number is refused" "has no device node for $BR/dev/loopX"
unset LOOP_F
# TWRP's umount frees the loop device itself: the detach after it says nothing.
br_reset $BR/v10.img zstd
export UMOUNT_FREES=1
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && cmp -s $UB/initramfs-extra $V10X && ! echo "$out" | grep -q "No such device" && no_loops &&
	pass "boot-repair: a loop device umount already freed is not reported" || fail "boot-repair umount frees (rc=$rc): $out"
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "already holds v1.0's initramfs-extra" && ! echo "$out" | grep -q "No such device" && no_loops &&
	pass "boot-repair: same, when nothing needs doing" || fail "boot-repair umount frees, second run (rc=$rc): $out"
unset UMOUNT_FREES

# mode previous: the image that did not start (new.img) in both slots, the
# previous one and its /boot set on the root filesystem, read by the reader
br_reset $BR/new.img zstd; touch $BR/flag
: > $LOG
rest_before=$(br_rest); root_before=$(tree_sum $UR)
slot_before=$(region 163840 32768)
out=$(run_repair 2>&1); rc=$?
if [ $rc = 0 ] && echo "$out" | grep -q "Put back the boot image this Echo last started from" &&
   echo "$out" | grep -q "Putting back: initramfs-extra initramfs boot.img boot_a boot_b" &&
   [ "$(region 163840 $N)" = $V10_IMG_SHA ] && [ "$(region 196608 $N)" = $V10_IMG_SHA ] &&
   [ "$(br_rest)" = "$rest_before" ] && [ "$(tree_sum $UR)" = "$root_before" ] &&
   cmp -s $UB/initramfs-extra $G/initramfs-extra && cmp -s $UB/initramfs $G/initramfs && cmp -s $UB/boot.img $G/boot.img &&
   [ "$(cat $UB/vmlinuz)" = vmlinuz ] &&
   [ "$(sum_of $BR/out/boot_a.before)" = "$slot_before" ] && [ "$(sum_of $BR/out/boot_b.before)" = "$slot_before" ] &&
   cmp -s $BR/out/initramfs-extra.before $BR/zstd-extra && [ "$(cat $BR/out/initramfs.before)" = new-initramfs ] &&
   [ "$(cat $BR/out/boot.img.before)" = new-bootimg ] &&
   ! echo "$out" | grep -q "(!)" && ! echo "$out" | grep -q "not shut down cleanly" &&
   ! grep -q 127926272 $BR/mount.log && no_loops; then
	pass "boot-repair previous: slots hold the previous image, /boot its saved set, the replaced ones kept"
else
	fail "boot-repair previous (rc=$rc): $out"
fi
# The root was read by the reader only, through its read-only loop device, never mounted, never as userdata?offset=.
if [ "$(grep -c "^rfs --library-path $BR/work/rfs/lib $BR/work/rfs/bin/debugfs -c -R .* $BR/lo/loop0\$" $BR/rfs.log)" = "$(wc -l < $BR/rfs.log | tr -d ' ')" ] &&
   grep -q "dump /var/lib/biscuit/boot-previous.img $BR/work/boot-previous.img" $BR/rfs.log &&
   grep -q "dump /var/lib/biscuit/boot-good/manifest.json $BR/work/good/manifest.json" $BR/rfs.log &&
   ! grep -q "offset=" $BR/rfs.log && ! grep -q "attached read-write" $LOG &&
   ! grep -q 127926272 $BR/mount.log && [ ! -e $BR/work/boot_a.img ] &&
   grep -q '^Filesystem features: .*metadata_csum_seed' $LOG && grep -q '^debugfs 1.47.4' $LOG; then
	pass "boot-repair previous: the root is read through its read-only loop device, never mounted; the reader's output is logged"
else
	fail "boot-repair previous reader use: $(cat $BR/rfs.log)"
fi
before=$(br_state); kept=$(ls $BR/out | wc -l)
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "already hold the previous image and its files. No file was changed" && ! echo "$out" | grep -q "Nothing was changed" &&
	[ "$(br_state)" = "$before" ] && [ "$(ls $BR/out | wc -l)" = "$kept" ] && no_loops &&
	pass "boot-repair previous run twice: the second run changes nothing" || fail "boot-repair previous twice (rc=$rc): $out"
br_reset $BR/new.img zstd; touch $BR/flag
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "/boot holds the previous start-up files now" &&
	echo "$out" | grep -q "If this stops with an error while boot_b is written, run this zip again: it finishes it" &&
	echo "$out" | grep -q "If it stops while boot_a is written, this zip cannot finish it: keep TWRP running" &&
	[ "$(echo "$out" | sed -n 's/.*ui_print Writing \(boot_.\)\.$/\1/p' | tr '\n' ' ')" = "boot_a boot_b " ] &&
	pass "boot-repair previous: says /boot is done before the slots are written, and which slot it writes" || fail "boot-repair previous order text (rc=$rc): $out"
# A write of boot_a that stopped part-way (P's header over the failed image):
# a rerun refuses before any write, as the console said it would.
br_reset $BR/new.img zstd; touch $BR/flag
for f in initramfs-extra initramfs boot.img; do cp $G/$f $UB/$f; done
dd if=$BR/v10.img of=$BR/disk bs=512 seek=163840 count=4 conv=notrunc 2>/dev/null
expect_refused "previous: a rerun after a torn write of boot_a refuses, as the console says" "The saved records describe an older install than the boot partitions hold"
# Stopped after boot_a was written: only boot_b is left to do.
br_reset $BR/new.img zstd; touch $BR/flag
dd if=$BR/v10.img of=$BR/disk bs=512 seek=163840 conv=notrunc 2>/dev/null
for f in initramfs-extra initramfs boot.img; do cp $G/$f $UB/$f; done
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "Putting back: boot_b\. " && [ "$(region 196608 $N)" = $V10_IMG_SHA ] && [ "$(ls $BR/out)" = boot_b.before ] &&
	pass "boot-repair previous: only what is not in place yet is written" || fail "boot-repair previous partial (rc=$rc): $out"
# Stopped after both slots were written (a rerun after /boot could not be unmounted, say): /boot only.
br_reset $BR/v10.img zstd; touch $BR/flag
slots_before=$(region 163840 65536)
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "Putting back: initramfs-extra initramfs boot.img\. " && [ "$(region 163840 65536)" = "$slots_before" ] &&
	cmp -s $UB/initramfs $G/initramfs && [ -z "$(ls $BR/out | grep boot_)" ] &&
	pass "boot-repair previous: slots already holding the previous image are left, /boot is put back" || fail "boot-repair previous slots done (rc=$rc): $out"
# /boot cannot be unmounted after its files were put back: the slots are not written.
br_reset $BR/new.img zstd; touch $BR/flag
UMOUNT_FAIL=1; export UMOUNT_FAIL
slots_before=$(region 163840 65536)
out=$(run_repair 2>&1); rc=$?
[ $rc = 1 ] && echo "$out" | grep -q "(!) /boot holds the previous start-up files now; the boot partitions were not written yet. /boot could not be unmounted" &&
	[ "$(region 163840 65536)" = "$slots_before" ] &&
	pass "boot-repair previous: /boot that cannot be unmounted stops it before the slots" || fail "boot-repair previous umount fails (rc=$rc): $out"
unset UMOUNT_FAIL
# The slots already hold the previous image; after e2fsck and the read-write
# mount, a copy of a /boot file cannot be kept: no file was changed.
br_reset $BR/v10.img zstd; touch $BR/flag
CP_FAIL=keep; export CP_FAIL
expect_refused "previous: after e2fsck, a failed copy in $BR/out says no file was changed" "Could not keep a copy of /boot/initramfs-extra in $BR/out. No file was changed" "No file was changed"
! echo "$out" | grep -q "Nothing was changed" && [ -s $BR/fsck.log ] && cmp -s $UB/initramfs-extra $BR/zstd-extra &&
	pass "boot-repair previous: a refusal after e2fsck never says nothing was changed" || fail "boot-repair previous keep fails after e2fsck: $out"
unset CP_FAIL
# Two attaches in one run with nodes made by mknod: the second reuses the first's node.
br_reset $BR/new.img zstd; touch $BR/flag
mkdir -p $BR/sys/block/loop0; echo 7:0 > $BR/sys/block/loop0/dev
export LOOP_F=devloop
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && [ "$(region 163840 $N)" = $V10_IMG_SHA ] && [ "$(cat $BR/mknod.log)" = "$BR/work/loop0 b 7 0" ] &&
	grep -q " $BR/work/loop0\$" $BR/rfs.log && no_loops &&
	pass "boot-repair previous: the node made for the root is used again for /boot" || fail "boot-repair previous mknod twice (rc=$rc): $out"
unset LOOP_F
# The journal has transactions to replay: a note, and the run goes on.
br_reset $BR/new.img zstd; touch $BR/flag; touch $BR/needs-recovery
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "The root filesystem was not shut down cleanly. Its journal is not replayed here: the files are read as they were last written out, which can be older than what the Echo wrote in its last seconds" &&
	[ "$(region 163840 $N)" = $V10_IMG_SHA ] &&
	pass "boot-repair previous: a root journal to replay is noted, not refused" || fail "boot-repair previous needs_recovery (rc=$rc): $out"
# The root has no modules for the kernel being put back: a warning, and the run goes on.
br_reset $BR/new.img zstd; touch $BR/flag
rm -rf $UR/usr/lib/modules/$KREL; mkdir -p $UR/usr/lib/modules/7.3.4-other
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "(!) The root filesystem has no modules for the kernel being put back ($KREL): the Echo may start without Wi-Fi or sound. Going on" &&
	[ "$(region 163840 $N)" = $V10_IMG_SHA ] && cmp -s $UB/initramfs $G/initramfs &&
	pass "boot-repair previous: a kernel without modules on the root is warned about" || fail "boot-repair previous modules (rc=$rc): $out"
# The modules only in a /lib that is a folder of its own: both folders are listed.
br_reset $BR/new.img zstd; touch $BR/flag
rm -rf $UR/usr/lib/modules/$KREL $UR/lib; mkdir -p $UR/lib/modules/$KREL
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && ! echo "$out" | grep -q "no modules for the kernel" && [ "$(region 163840 $N)" = $V10_IMG_SHA ] &&
	pass "boot-repair previous: modules in /lib/modules count as well as in /usr/lib/modules" || fail "boot-repair previous /lib/modules (rc=$rc): $out"
# No module folder can be listed: logged only, no warning, the run goes on.
br_reset $BR/new.img zstd; touch $BR/flag
rm -rf $UR/usr/lib/modules; : > $LOG
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && ! echo "$out" | grep -q "no modules for the kernel" && grep -q "(the root's module folders could not be listed)" $LOG &&
	[ "$(region 163840 $N)" = $V10_IMG_SHA ] &&
	pass "boot-repair previous: module folders that cannot be listed are logged, not warned about" || fail "boot-repair previous no module folders (rc=$rc): $out"
# The saved initramfs names no kernel release: logged only, the run goes on.
br_reset $BR/new.img zstd; touch $BR/flag
rm -rf $UR/usr/lib/modules/$KREL
gzip -c < $BR/v10.img > $G/initramfs; set_manifest $V10_IMG_SHA; : > $LOG
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && ! echo "$out" | grep -q "no modules for the kernel" && grep -q "(the saved initramfs names no kernel release)" $LOG &&
	cmp -s $UB/initramfs $G/initramfs &&
	pass "boot-repair previous: a saved initramfs that names no kernel release is logged, not warned about" || fail "boot-repair previous no release (rc=$rc): $out"
# boot_a's image has a second stage: the bytes hashed are the header's whole length, as biscuit-boot-update's.
br_reset $BR/second.img zstd; touch $BR/flag
set_record "{\"sha256\": \"$(sum_of $BR/second.img)\", \"when\": 1, \"previous_sha256\": \"$V10_IMG_SHA\"}"
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && [ "$(region 163840 $N)" = $V10_IMG_SHA ] && grep -q "boot_a's image: $(sum_of $BR/second.img) ($(wc -c < $BR/second.img | tr -d ' ') bytes)" $LOG &&
	pass "boot-repair previous: boot_a's image is hashed over its header's whole length, second stage included" ||
	fail "boot-repair previous second stage (rc=$rc): $out"
# The record says what a Put back on the settings page wrote: it is what the slots hold.
br_reset $BR/new.img zstd; touch $BR/flag
set_record "{\"sha256\": \"$OTHER_SHA\", \"when\": 1, \"previous_sha256\": \"$V10_IMG_SHA\", \"rolled_back\": {\"sha256\": \"$NEW_SHA\", \"when\": 2}}"
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && [ "$(region 163840 $N)" = $V10_IMG_SHA ] &&
	pass "boot-repair previous: a record whose Put back is what the slots hold is accepted" || fail "boot-repair previous rolled_back (rc=$rc): $out"

# The files-only repair: the slots hold the image the saved set was built from
# (an update stopped while it replaced /boot). Only /boot is put back.
br_reset $BR/new.img zstd; touch $BR/flag
set_manifest $NEW_SHA
slots_before=$(region 163840 65536); rest_before=$(br_rest); root_before=$(tree_sum $UR)
out=$(run_repair 2>&1); rc=$?
if [ $rc = 0 ] && echo "$out" | grep -q "The boot partitions hold the image the saved start-up files were built from ($(echo $NEW_SHA | cut -c1-12)): only /boot is put back" &&
   echo "$out" | grep -q "Putting back: initramfs-extra initramfs boot.img\. " &&
   echo "$out" | grep -q "Put back the start-up files the image in the boot partitions was built from" &&
   [ "$(region 163840 65536)" = "$slots_before" ] && [ "$(br_rest)" = "$rest_before" ] && [ "$(tree_sum $UR)" = "$root_before" ] &&
   cmp -s $UB/initramfs-extra $G/initramfs-extra && cmp -s $UB/initramfs $G/initramfs && cmp -s $UB/boot.img $G/boot.img &&
   [ "$(ls $BR/out | wc -l | tr -d ' ')" = 3 ] && [ -f $BR/out/boot.img.before ] && [ -f $BR/out/initramfs.before ] &&
   [ -f $BR/out/initramfs-extra.before ] && no_loops; then
	pass "boot-repair previous, files only: /boot gets the set of the image in the slots, the slots are left"
else
	fail "boot-repair previous files only (rc=$rc): $out"
fi
before=$(br_state)
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "/boot already holds the start-up files of the image in the boot partitions. No file was changed" &&
	[ "$(br_state)" = "$before" ] && no_loops &&
	pass "boot-repair previous, files only, run twice: nothing more changes" || fail "boot-repair previous files only twice (rc=$rc): $out"
# The same on an Echo whose record names no previous image (the first update from v1.0).
br_reset $BR/new.img zstd; touch $BR/flag
set_record "{\"sha256\": \"$NEW_SHA\", \"when\": 1, \"appended\": 0, \"cmdline\": \"c\"}"
set_manifest $NEW_SHA
slots_before=$(region 163840 65536)
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && [ "$(region 163840 65536)" = "$slots_before" ] && cmp -s $UB/initramfs $G/initramfs &&
	pass "boot-repair previous, files only: needs no previous image" || fail "boot-repair previous files only, no previous (rc=$rc): $out"
br_reset $BR/new.img zstd; touch $BR/flag
set_manifest $NEW_SHA
dd if=$BR/v10.img of=$BR/disk bs=512 seek=196608 conv=notrunc 2>/dev/null
slots_before=$(region 163840 65536)
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "(!) boot_b holds another start-up program than boot_a" && [ "$(region 163840 65536)" = "$slots_before" ] &&
	cmp -s $UB/initramfs $G/initramfs &&
	pass "boot-repair previous, files only: another image in boot_b is reported and left" || fail "boot-repair previous files only, boot_b (rc=$rc): $out"
# boot_b holds another image with the same first stage: compared as an image, not by its first stage.
br_reset $BR/new.img zstd; touch $BR/flag
set_manifest $NEW_SHA
dd if=$BR/second.img of=$BR/disk bs=512 seek=196608 conv=notrunc 2>/dev/null
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "(!) boot_b holds another start-up program than boot_a" &&
	[ "$(region 196608 $(($(wc -c < $BR/second.img) / 512)))" = "$(sum_of $BR/second.img)" ] && cmp -s $UB/initramfs $G/initramfs &&
	pass "boot-repair previous, files only: boot_b with the same first stage but another image is reported" ||
	fail "boot-repair previous files only, boot_b same stage 1 (rc=$rc): $out"
# boot_b holds the same image: no note.
br_reset $BR/new.img zstd; touch $BR/flag
set_manifest $NEW_SHA
out=$(run_repair 2>&1); rc=$?
[ $rc = 0 ] && ! echo "$out" | grep -q "boot_b holds another" &&
	pass "boot-repair previous, files only: no boot_b note when boot_b holds the same image" ||
	fail "boot-repair previous files only, boot_b same (rc=$rc): $out"
br_reset $BR/new.img zstd; touch $BR/flag
set_manifest $NEW_SHA; echo x >> $G/boot.img
expect_refused "previous, files only, refuses a damaged saved file" "The saved boot.img is damaged"

# Refusals of mode previous
br_reset $BR/new.img zstd; touch $BR/flag
set_manifest $OTHER_SHA
expect_refused "previous refuses a saved set of another image" "The saved start-up files do not belong to the previous image"
br_reset $BR/new.img zstd; touch $BR/flag
set_record "{\"sha256\": \"$NEW_SHA\", \"when\": 1, \"previous_sha256\": null}"
expect_refused "previous refuses when no previous image was recorded" "No checked previous boot image"
! echo "$out" | grep -q "mode extra repairs" && pass "boot-repair previous: no pointer to mode extra when boot_a is not v1.0's" ||
	fail "boot-repair previous: mode extra pointer on a new image: $out"
# This Echo tonight: v1.0 in both slots, v1.0's record (no previous image), no saved set.
br_reset $BR/v10.img zstd; touch $BR/flag
set_record "{\"sha256\": \"$V10_IMG_SHA\", \"when\": 1, \"boot_id\": \"b\", \"appended\": 0, \"cmdline\": \"c\"}"
rm -rf $G
expect_refused "previous on a v1.0 Echo refuses and points to mode extra" "No checked previous boot image on this Echo. Nothing was changed. boot_a holds v1.0's start-up program, which mode extra repairs: adb shell rm $BR/flag, then run this zip again."
br_reset $BR/new.img zstd; touch $BR/flag
echo x >> $UR/var/lib/biscuit/boot-previous.img
expect_refused "previous refuses a previous image that does not match its record" "No checked previous boot image"
br_reset $BR/new.img zstd; touch $BR/flag
echo x >> $G/initramfs
expect_refused "previous refuses a damaged saved file" "The saved initramfs is damaged"
br_reset $BR/nomtk.img zstd; touch $BR/flag
expect_refused "previous refuses a slot without a kernel image" "boot_a does not hold a kernel image"
br_reset $BR/huge.img zstd; touch $BR/flag
expect_refused "previous refuses a slot whose header claims more than a slot holds" "boot_a's image header claims more than a boot partition holds"
# The record is older than the slots (a power cut left the root's older state).
br_reset $BR/new.img zstd; touch $BR/flag
set_record "{\"sha256\": \"$V10_IMG_SHA\", \"when\": 1, \"previous_sha256\": \"$OTHER_SHA\"}"
expect_refused "previous refuses records older than the boot partitions" "The saved records describe an older install than the boot partitions hold. Nothing was changed"
br_reset $BR/new.img zstd; touch $BR/flag
set_record "{\"sha256\": \"$OTHER_SHA\", \"when\": 1, \"previous_sha256\": \"$V10_IMG_SHA\", \"damaged\": {\"sha256\": \"$NEW_SHA\", \"when\": 2, \"error\": \"x\"}}"
expect_refused "previous: a damage record's image does not count as installed" "The saved records describe an older install"
br_reset $BR/new.img zstd; touch $BR/flag
set_record "{\"when\": 1, \"previous_sha256\": \"$V10_IMG_SHA\", \"rolled_back\": {\"sha256\": \"$OTHER_SHA\", \"when\": 2}}"
expect_refused "previous: a Put back of another image does not count" "The saved records describe an older install"
# The previous image is not one to write.
br_reset $BR/new.img zstd; touch $BR/flag
cp $BR/nomtk.img $UR/var/lib/biscuit/boot-previous.img; set_manifest $OTHER_SHA
set_record "{\"sha256\": \"$NEW_SHA\", \"when\": 1, \"previous_sha256\": \"$OTHER_SHA\"}"
expect_refused "previous refuses a previous image that is not a kernel image" "The previous image is not a kernel image"
br_reset $BR/new.img zstd; touch $BR/flag
BIG_SHA=$(sum_of $BR/big.img)
cp $BR/big.img $UR/var/lib/biscuit/boot-previous.img; set_manifest $BIG_SHA
set_record "{\"sha256\": \"$NEW_SHA\", \"when\": 1, \"previous_sha256\": \"$BIG_SHA\"}"
expect_refused "previous refuses a previous image larger than a slot" "The previous image does not fit a boot partition"
# Files the reader could not read: their own message, never "No checked previous boot image".
br_reset $BR/new.img zstd; touch $BR/flag
rm $UR/var/lib/biscuit/boot-installed.json; : > $LOG
expect_refused "previous: a record the root does not give is reported as unreadable" "/var/lib/biscuit/boot-installed.json could not be read from the root filesystem (see the log)"
grep -q "File not found by ext2_lookup while looking up /var/lib/biscuit/boot-installed.json" $LOG &&
	pass "boot-repair previous: the reader's own message is in the log" || fail "boot-repair previous: reader message not logged: $(cat $LOG)"
br_reset $BR/new.img zstd; touch $BR/flag
RFS_EMPTY=/var/lib/biscuit/boot-previous.img; export RFS_EMPTY
expect_refused "previous: a previous image the reader could not read is reported as unreadable" "/var/lib/biscuit/boot-previous.img could not be read from the root filesystem (see the log)"
br_reset $BR/new.img zstd; touch $BR/flag
RFS_EMPTY=/var/lib/biscuit/boot-good/initramfs
expect_refused "previous: a saved file the reader could not read is reported as unreadable" "/var/lib/biscuit/boot-good/initramfs could not be read from the root filesystem (see the log)"
br_reset $BR/new.img zstd; touch $BR/flag
RFS_EMPTY=/var/lib/biscuit/boot-good/manifest.json
expect_refused "previous: a manifest the reader could not read is reported as unreadable" "/var/lib/biscuit/boot-good/manifest.json could not be read from the root filesystem (see the log)"
unset RFS_EMPTY
br_reset $BR/new.img zstd; touch $BR/flag
RFS_NONE=1; export RFS_NONE
expect_refused "previous: a reader that does not start reads nothing, and says so" "/var/lib/biscuit/boot-installed.json could not be read from the root filesystem"
unset RFS_NONE
br_reset $BR/new.img zstd; touch $BR/flag
ROOT_LABEL=pmOS_other; mk_userdata zstd; unset ROOT_LABEL
expect_refused "previous refuses a root filesystem with another label" "userdata does not hold pmOS_root where v1.0 put it (found 'pmOS_other')"
br_reset $BR/new.img zstd; touch $BR/flag
LOSETUP_FAIL=127926272; export LOSETUP_FAIL
expect_refused "previous: a failed attach of the root is refused" "Could not attach pmOS_root. Nothing was changed"
unset LOSETUP_FAIL

banner_out=$( ( banner ) 2>&1 )
echo "$banner_out" | grep -q "ui_print amazon-biscuit-restore v1" && echo "$banner_out" | grep -q "ui_print =======================" &&
	pass "banner" || fail "banner: $banner_out"

rm -rf $T
echo "failures: $fails"
[ $fails = 0 ]
