#!/bin/sh
# Host test of the install and stock-restore zips against a stand-in eMMC: a
# sparse file of 7,634,944 sectors with the stock amonet v2 geometry, whose
# partition tables make-fixture.py draws with random GUIDs each run (never a
# unit's own). The real update-binary sections run, from `banner` to the end
# (the part TWRP runs after the unpack, cut out by marker as shtest.sh does),
# with a host biscuit-tool built from zip/biscuit-tool.c, the host's busybox
# behind a stand-in for the zip's own, and stand-ins for getprop,
# unmount_all, umount, mount, mount_storage, by_name and mke2fs.
#
#   SHELL installer/tests/disk-fixture.sh [SRC]
#
# SHELL is the shell under test (dash, busybox sh; TWRP's is mksh): the zip
# sections run in it. SRC is the zip folder, installer/zip by default. Needs a
# Linux host with /usr/bin/busybox, /usr/bin/fallocate, python3, gcc and
# zlib's headers, a normal user (it refuses root), and a temp folder
# ($BISCUIT_TEST_TMP, else $TMPDIR, else /tmp) whose file system keeps holes
# and punches them (tmpfs, such as /dev/shm); about 300 MiB of it is used.
# Nothing touches a block device: the stand-in busybox refuses any write
# outside the temp folder or past the end of the stand-in eMMC.
#
# What it shows:
# - the round trip: install on the stock layout, stock-restore, install again
#   (the same bytes as the first install), stock-restore again (the same bytes);
# - each write of each zip, in turn, failed and torn in half: the run ends on
#   a "(!)" line, never on success, and starting again (for the install: the
#   install, or stock-restore and then the install) ends at the bytes of a run
#   that was not stopped. A cut between the two copies of the partition table
#   is the one place that cannot be resumed: only a table write may leave a
#   table no zip reads, and the zips must then say so, pointing to INSTALL.md;
# - refusals, each with the whole disk unchanged and nothing written;
# - stock-restore version 2 (kept in fixtures/), which wrote the table first,
#   cut at each of its writes: on the stock layout it left, this zip says what
#   it finds and the way on and writes nothing, and says that nothing is left
#   only when the disk is a finished restore's, byte for byte;
# - every read-back reads the eMMC, not the cache: blockdev --flushbufs first;
# - stock-restore warns that postmarketOS's data goes before its first write;
# - the fixtures hold nothing that identifies a unit; every $(( )) of the
#   zips' scripts stays inside the 32-bit arithmetic of TWRP's shell.
# Writes are counted per run; zeroes are punched as holes, so the 3.5 GiB
# clearing costs no disk traffic. Prints PASS/FAIL lines, then the count of
# failures; exits 1 if there is any.

HERE=$(cd "$(dirname "$0")" && pwd)
SRC=$(cd "${1:-$HERE/../zip}" && pwd)
PY="python3 -I -B"
MF=$HERE/make-fixture.py
HB=/usr/bin/busybox
SERIAL=TESTSERIAL
TOTAL=7634944
LASTU=$((TOTAL - 34))
MERGED_FIRST=294912

[ "$(id -u)" != 0 ] || { echo "disk-fixture.sh: run it as a normal user, not root"; exit 1; }
for tool in $HB /usr/bin/fallocate; do
	[ -x $tool ] || { echo "disk-fixture.sh: needs $tool"; exit 1; }
done
T=$(mktemp -d "${BISCUIT_TEST_TMP:-${TMPDIR:-/tmp}}/dfx.XXXXXX") || exit 1
trap 'rm -rf "$T"' EXIT
trap 'exit 1' INT TERM
: > $T/probe
truncate -s 1048576 $T/probe && /usr/bin/fallocate -p -o 0 -l 4096 $T/probe 2>/dev/null ||
	{ echo "disk-fixture.sh: $T does not punch holes; set BISCUIT_TEST_TMP to a tmpfs folder"; exit 1; }
rm -f $T/probe

fails=0
pass() { echo "PASS $1"; }
fail() { echo "FAIL $1"; fails=$((fails + 1)); }
check() {   # NAME COMMAND...: PASS if the command succeeds
	name=$1
	shift
	if "$@"; then pass "$name"; else fail "$name"; fi
}
verdict() {   # STATUS NAME: PASS if STATUS is 0 (for conditions of several commands)
	if [ "$1" = 0 ]; then pass "$2"; else fail "$2"; fi
}

# cut FILE START_RE END_RE: the lines from the first START match to the next END match
cut_section() {
	awk -v s="$2" -v e="$3" 'f == 0 && $0 ~ s { f = 1 } f == 1 { print } f == 1 && $0 ~ e { exit }' "$1"
}

# --- the fixtures ------------------------------------------------------------------
mkdir -p $T/bin $T/tmp/biscuit-backup $T/sdcard
$PY $MF disk $T/stock.img && $PY $MF disk $T/stock2.img &&
	$PY $MF backup $T/stock.img $T/backup --serial $SERIAL &&
	$PY $MF payload $T/payload && $PY $MF store $T/store.img || { echo "disk-fixture.sh: no fixtures"; exit 1; }
# The backup as it is after "adb pull" and the COPIED step (COPIED is not in
# SHA256SUMS, as on the Echo).
touch $T/backup/COPIED
${CC:-gcc} -O2 -o $T/biscuit-tool $SRC/biscuit-tool.c -lz || { echo "disk-fixture.sh: cannot build biscuit-tool"; exit 1; }

BT=$T/biscuit-tool
kind_of() { k=$($BT gpt-kind "$1" 2>/dev/null) && echo "${k%% *}" || echo unreadable; }
digest() { $PY $MF digest "$1"; }
copy() { $PY $MF copy "$1" "$2"; }
range_sha() { dd if="$1" bs=512 skip="$2" count="$3" 2>/dev/null | sha256sum | cut -d' ' -f1; }
file_sha() { sha256sum < "$1" | cut -d' ' -f1; }

check "fixture: the stock geometry, as biscuit-tool reads it" \
	[ "$($BT gpt-kind $T/stock.img)" = "v2_stock_geometry $TOTAL $LASTU" ]
check "fixture: its tables are drawn anew each run (two builds differ), never a unit's" \
	[ "$(kind_of $T/stock2.img)" = v2_stock_geometry -a "$(range_sha $T/stock.img 0 34)" != "$(range_sha $T/stock2.img 0 34)" ]
rm -f $T/stock2.img
out=$($PY $MF scan $HERE/fixtures $T/backup $T/payload 2>&1)
verdict $? "fixture: no address, serial, e-mail or private name in the fixtures ($out)"
out=$($PY $MF arith $SRC/*/update-binary $SRC/common/*.sh 2>&1)
st=$?
verdict $st "the zips' arithmetic stays inside 32 bits: $(echo "$out" | tail -1)"
[ $st = 0 ] || echo "$out"

# --- the stand-ins -----------------------------------------------------------------
# The zip's busybox: the host's, except for the stand-in eMMC ($FIX_DISK).
# Each write to it is counted and logged in $FIX_OPS as
#   W <n> <byte offset> <bytes> <console lines so far>
# and the n-th one ($FIX_FAULT_N) fails ($FIX_FAULT_MODE=fail: nothing written)
# or is torn (tear: the first half written) as an I/O error, or is lost (lost:
# the first half written, and success reported, as by an eMMC that did not keep
# the rest). Zeroes are punched as holes. Reads of the eMMC are logged as R,
# blockdev --flushbufs as F.
cat > $T/bin/busybox <<'EOF'
#!/bin/sh
HB=/usr/bin/busybox
ops() { echo "$*" >> "$FIX_OPS"; }
case "$1" in
blockdev)
	if [ "$3" = "$FIX_DISK" ]; then
		case "$2" in
		--flushbufs) ops F; exit 0 ;;
		--rereadpt) ops P; exit 0 ;;
		--getsz) echo $(($($HB stat -c %s "$FIX_DISK") / 512)); exit 0 ;;
		esac
	fi
	ops "X blockdev $*"
	exit 1 ;;
dd) shift ;;
*) exec $HB "$@" ;;
esac
IF= OF= BS=512 SEEK=0 SKIP=0 COUNT=
for a in "$@"; do
	case "$a" in
	if=*) IF=${a#if=} ;;
	of=*) OF=${a#of=} ;;
	bs=*) BS=${a#bs=} ;;
	seek=*) SEEK=${a#seek=} ;;
	skip=*) SKIP=${a#skip=} ;;
	count=*) COUNT=${a#count=} ;;
	esac
done
if [ "$OF" != "$FIX_DISK" ]; then
	[ "$IF" = "$FIX_DISK" ] && ops "R $((SKIP * BS)) $((${COUNT:-0} * BS))"
	case "$OF" in
	''|"$FIX_T"/*) exec $HB dd "$@" ;;
	esac
	ops "X a write outside the test folder: $OF"
	echo "busybox stand-in: no write outside the test folder" >&2
	exit 1
fi
n=$(($($HB cat "$FIX_COUNT") + 1))
echo $n > "$FIX_COUNT"
src=$IF
if [ -z "$IF" ]; then
	src=$FIX_T/stdin.$n
	$HB cat > "$src"
fi
if [ "$IF" = /dev/zero ]; then
	len=$((${COUNT:?} * BS))
else
	len=$(($($HB stat -c %s "$src") - SKIP * BS))
	[ -n "$COUNT" ] && [ $((COUNT * BS)) -lt $len ] && len=$((COUNT * BS))
fi
off=$((SEEK * BS))
ops "W $n $off $len $($HB wc -l < "$FIX_CONSOLE")"
if [ $((off + len)) -gt $($HB stat -c %s "$FIX_DISK") ] || [ $((off % 512)) != 0 ] || [ $((len % 512)) != 0 ]; then
	ops "X write $n: past the end of the disk, or not whole sectors"
	exit 1
fi
torn=
if [ "$n" = "${FIX_FAULT_N:-0}" ]; then
	if [ "$FIX_FAULT_MODE" = fail ]; then
		ops "fault $n fail"
		echo "dd: I/O error" >&2
		exit 1
	fi
	len=$((len / 1024 * 512))
	ops "fault $n $FIX_FAULT_MODE $len"
	torn=$FIX_FAULT_MODE
fi
if [ "$IF" = /dev/zero ]; then
	[ $len = 0 ] || /usr/bin/fallocate -p -o $off -l $len "$FIX_DISK" || exit 1
elif [ -n "$torn" ] || [ -z "$IF" ]; then
	[ $len = 0 ] || $HB dd if="$src" of="$FIX_DISK" bs=512 skip=$((SKIP * BS / 512)) seek=$((off / 512)) \
		count=$((len / 512)) conv=notrunc 2>/dev/null || exit 1
else
	$HB dd "$@" || exit 1
fi
[ -z "$IF" ] && rm -f "$src"
[ "$torn" != tear ] || { echo "dd: I/O error" >&2; exit 1; }
exit 0
EOF
# TWRP's mke2fs, for the install's settings store: the store image, written
# through the stand-in busybox, so it is a counted write like the others.
cat > $T/bin/mke2fs <<'EOF'
#!/bin/sh
for last; do :; done
[ "$last" = /dev/block/mmcblk0p9 ] || { echo "mke2fs stand-in: not persist: $last" >&2; exit 1; }
case " $* " in *" -L biscuit-opt "*) ;; *) echo "mke2fs stand-in: no biscuit-opt label" >&2; exit 1 ;; esac
exec "$FIX_BB" dd if="$FIX_STORE" of="$FIX_DISK" bs=512 seek=131072 conv=notrunc,fsync
EOF
chmod 755 $T/bin/busybox $T/bin/mke2fs $BT

zip_name() { case $1 in install) echo pmos-amazon-biscuit ;; *) echo amazon-biscuit-${1%-v2} ;; esac; }
# A zip's update-binary. stock-restore-v2 is stock-restore version 2's, the
# one before the table was written last, kept to make the states it left.
ub_of() { case $1 in stock-restore-v2) echo $HERE/fixtures/stock-restore-v2.update-binary ;; *) echo $SRC/$1/update-binary ;; esac; }
# The common/ files an update-binary sources, in its order.
sourced() { sed -n 's|^\. \$WORK/common/\([a-z-]*\.sh\)$|\1|p' $(ub_of $1); }
for z in install stock-restore stock-restore-v2; do
	UB=$(ub_of $z)
	cut_section $UB '^banner$' 'NO-END-MARKER' > $T/section-$z.sh
	[ "$(head -1 $T/section-$z.sh)" = banner ] && [ "$(tail -1 $T/section-$z.sh)" = "exit 0" ] &&
		pass "$z: section cut from banner to the end" || fail "$z: section cut"
	missing=
	for c in $(sourced $z); do
		grep -q "^unzip -o \"\$ZIP\" .*common/$c" $UB && grep -q "^for f in .*common/$c" $UB || missing="$missing $c"
	done
	check "$z: unpacks and checks every common file it sources ($(sourced $z | tr '\n' ' '))" [ -z "$missing" ]
done
# The functions file the zips carry, where the eMMC is a block device; here it is a file.
sed 's/\[ -b \$DISK \]/[ -f $DISK ]/' $SRC/common/functions.sh > $T/functions.sh
# Compared line by line with awk, not diff: busybox sh runs BusyBox's own diff,
# whose output is unified, not GNU's default.
check "functions.sh differs from the zips' only in the eMMC test" \
	awk 'NR == FNR { a[FNR] = $0; n = FNR; next } { if ($0 != a[FNR]) d++; m = FNR } END { exit !(n == m && d == 1) }' \
	$SRC/common/functions.sh $T/functions.sh

# run_zip ZIP DISK [N MODE]: the zip's section against DISK, with this Echo's
# backup wherever the test left it. RC is its exit status; its console (what
# TWRP shows) is $RUN/zip.txt, the eMMC operations $RUN/ops.
RUN=$T/run
run_zip() {
	z=$1
	WORK=$T/work
	rm -rf $RUN $WORK
	mkdir -p $RUN $WORK/bin $WORK/common
	cp $T/bin/busybox $WORK/bin/busybox
	cp $BT $WORK/bin/biscuit-tool
	for c in $(sourced $z); do cp $SRC/common/$c $WORK/common/; done
	cp $T/functions.sh $WORK/common/functions.sh
	printf 'ZIP_NAME=%s\nZIP_VERSION=vTEST\n' "$(zip_name $z)" > $WORK/zip.prop
	if [ $z = install ]; then
		mkdir -p $WORK/payload
		cp $T/payload/boot.img $T/payload/SHA256SUMS $WORK/payload/
	fi
	echo 0 > $RUN/count
	: > $RUN/ops
	FIX_DISK=$2 FIX_T=$T FIX_OPS=$RUN/ops FIX_COUNT=$RUN/count FIX_CONSOLE=$RUN/zip.txt
	FIX_FAULT_N=${3:-0} FIX_FAULT_MODE=${4:-none} FIX_BB=$WORK/bin/busybox FIX_STORE=$T/store.img
	export FIX_DISK FIX_T FIX_OPS FIX_COUNT FIX_CONSOLE FIX_FAULT_N FIX_FAULT_MODE FIX_BB FIX_STORE
	(
		OUTFD=3
		ZIP=$T/payload/install.zip
		LOG=$RUN/zip.log
		: > $LOG
		for c in $(sourced $z); do . $WORK/common/$c; done
		DISK=$FIX_DISK
		BACKUP_ROOT_TMP=$T/tmp/biscuit-backup
		BACKUP_ROOT_SDCARD=$T/sdcard/biscuit-backup
		MKE2FS=$T/bin/mke2fs
		getprop() {
			case "$1" in
			ro.product.device) echo biscuit ;;
			ro.twrp.version) echo 3.0.0-fixture ;;
			ro.boot.serialno) echo $SERIAL ;;
			esac
		}
		unmount_all() { :; }
		umount() { :; }
		mount() { mkdir -p "$4"; }   # mount -t ext4 DEV DIR: a plain folder
		mount_storage() { return 1; }   # no /sdcard
		by_name() { [ "$1" = persist ] && echo /dev/block/mmcblk0p9; }
		. $T/section-$z.sh
	) 3>>$RUN/outfd >$RUN/stdout 2>&1
	RC=$?
}
# The last thing the zip said, leaving out blank lines and abort's log pointer.
last_msg() { grep -v '^ *$' $RUN/zip.txt | grep -v '^Log: ' | tail -1; }
said() { grep -qF -- "$1" $RUN/zip.txt; }
writes() { grep -c '^W ' $RUN/ops; }
clean_ops() { ! grep -q '^X' $RUN/ops; }
# The backup where INSTALL.md has it pushed: /tmp/biscuit-backup/<serial>
# (DEPTH 2: pushed once more onto an existing folder, one level too deep).
put_backup() {   # [DIR] [DEPTH]
	rm -rf $T/tmp/biscuit-backup
	d=$T/tmp/biscuit-backup
	i=0
	while [ $i -lt ${2:-1} ]; do d=$d/$SERIAL; i=$((i + 1)); done
	mkdir -p ${d%/*}
	ln -s ${1:-$T/backup} $d
}
# A changed copy of the backup, with its SHA256SUMS made again unless KEEP_SUMS=1.
variant() {   # SED_SCRIPT_FOR_INFO | -
	rm -rf $T/variant
	cp -r $T/backup $T/variant
	[ "$1" = - ] || sed -i "$1" $T/variant/info.txt
}
resum() { $PY $MF sums $T/variant; }

# --- the uninterrupted round trip -------------------------------------------------
put_backup
copy $T/stock.img $T/disk.img
run_zip install $T/disk.img
cp $RUN/ops $T/ops-install
N_IN=$(writes)
[ $RC = 0 ] && said "postmarketOS is installed." && clean_ops
verdict $? "install on the stock layout: done ($(last_msg))"
cp $WORK/boot-owner.img $T/boot-owner.img
check "install: postmarketOS's table" [ "$(kind_of $T/disk.img)" = v2_merged_geometry ]
bad=
for p in kb:2048:4095 dkb:4096:6143 lk_a:32768:34815 tee1:49152:59391 lk_b:65536:67583 tee2:81920:92159 \
	expdb:98304:118783 misc:118784:119808 recovery:229376:262143; do
	set -- $(echo $p | tr : ' ')
	[ "$(range_sha $T/disk.img $2 $(($3 - $2 + 1)))" = "$(range_sha $T/stock.img $2 $(($3 - $2 + 1)))" ] || bad="$bad $1"
done
check "install: partitions 1-8 and recovery untouched${bad:+ (changed:$bad)}" [ -z "$bad" ]
check "install: persist holds the settings store" [ "$(range_sha $T/disk.img 131072 32768)" = "$(file_sha $T/store.img)" ]
ob=$(($(stat -c %s $T/boot-owner.img) / 512))
check "install: boot_a and boot_b hold the boot image with this Echo's firmware" \
	[ "$(range_sha $T/disk.img 163840 $ob)" = "$(file_sha $T/boot-owner.img)" -a "$(range_sha $T/disk.img 196608 $ob)" = "$(file_sha $T/boot-owner.img)" ]
img=$(($(stat -c %s $T/payload/pmos.img) / 512))
[ "$(range_sha $T/disk.img $MERGED_FIRST $img)" = "$(file_sha $T/payload/pmos.img)" ] && $PY $MF zero $T/disk.img $((MERGED_FIRST + img)) $LASTU
verdict $? "install: postmarketOS at userdata's first sector, zeroes after it to the end"
D_INST=$(digest $T/disk.img)
copy $T/disk.img $T/installed.img
check "install: $N_IN writes counted" [ "$N_IN" -ge 5 ]

run_zip stock-restore $T/disk.img
cp $RUN/ops $T/ops-restore
cp $RUN/zip.txt $T/console-restore
N_SR=$(writes)
[ $RC = 0 ] && said "The stock layout and this Echo's own partitions are back." && clean_ops
verdict $? "stock-restore of the install: done ($(last_msg))"
check "stock-restore: the stock table, byte for byte the backup's" \
	[ "$(kind_of $T/disk.img)" = v2_stock_geometry -a "$(range_sha $T/disk.img 0 34)" = "$(file_sha $T/backup/raw/gpt-head.bin)" \
	-a "$(range_sha $T/disk.img $((TOTAL - 33)) 33)" = "$(file_sha $T/backup/raw/gpt-tail.bin)" ]
bad=
for p in kb:2048:4095 dkb:4096:6143 lk_a:32768:34815 tee1:49152:59391 lk_b:65536:67583 tee2:81920:92159 \
	expdb:98304:118783 misc:118784:119808 persist:131072:163839 boot_a:163840:196607 boot_b:196608:229375 recovery:229376:262143; do
	set -- $(echo $p | tr : ' ')
	[ "$(range_sha $T/disk.img $2 $(($3 - $2 + 1)))" = "$(file_sha $T/backup/raw/$1.img)" ] || bad="$bad $1"
done
check "stock-restore: partitions 1-12 are the backup's${bad:+ (differ:$bad)}" [ -z "$bad" ]
check "stock-restore: system, cache and userdata are zeroes" $PY $MF zero $T/disk.img $MERGED_FIRST $LASTU
said "adb shell twrp format data" && said "(Twice, because the Echo has two system slots.)" &&
	[ "$(grep -c 'adb push update-kindle-biscuit_<version>.bin /tmp/update.zip' $RUN/zip.txt)" = 2 ]
verdict $? "stock-restore: prints the Fire OS 6 steps"
D_REST=$(digest $T/disk.img)
copy $T/disk.img $T/restored.img

run_zip install $T/disk.img
check "install again after stock-restore: the same bytes as the first install" [ $RC = 0 -a "$(digest $T/disk.img)" = "$D_INST" ]
run_zip stock-restore $T/disk.img
check "stock-restore again: the same bytes as the first" [ $RC = 0 -a "$(digest $T/disk.img)" = "$D_REST" ]

# Read-backs come from the eMMC: a flush between every write and the reads after it.
flushed() {   # OPS_FILE: every read after the first write follows a flush
	awk '$1 == "W" { w = 1 } $1 == "R" && w && prev != "F" { bad = 1 } { prev = $1 } END { exit bad }' "$1"
}
check "install: every read-back after a write is flushed first (blockdev --flushbufs)" flushed $T/ops-install
check "stock-restore: every read-back after a write is flushed first (blockdev --flushbufs)" flushed $T/ops-restore
first_w=$(awk '$1 == "W" { print $5; exit }' $T/ops-restore)
warn=$(grep -n "erases postmarketOS" $T/console-restore | head -1 | cut -d: -f1)
[ -n "$warn" ] && [ "$warn" -le "${first_w:-0}" ]
verdict $? "stock-restore: says that postmarketOS's data is erased, before its first write"

# --- every write failed, and torn ---------------------------------------------------
# The n-th write of the reference run: the partition table's head or tail, or other.
target() {   # OPS_FILE N
	o=$(awk -v n=$2 '$1 == "W" && $2 == n { print $3 }' $1)
	if [ "$o" = 0 ]; then echo head; elif [ "$o" = $(((TOTAL - 33) * 512)) ]; then echo tail; else echo other; fi
}
stopped() {   # what every stopped run must show
	[ $RC != 0 ] && last_msg | grep -q '^(!) ' && ! said "partitions are back." && ! said "postmarketOS is installed." && clean_ops
}
says_half_table() {
	[ $RC = 1 ] && last_msg | grep -q "Cannot read the partition table" && last_msg | grep -q "INSTALL.md" && [ "$(writes)" = 0 ]
}

n=1
while [ $n -le $N_SR ]; do
	tg=$(target $T/ops-restore $n)
	for mode in fail tear; do
		copy $T/installed.img $T/disk.img
		run_zip stock-restore $T/disk.img $n $mode
		check "stock-restore, write $n of $N_SR ($tg) $mode: stops with a (!) line ($(last_msg))" stopped
		k=$(kind_of $T/disk.img)
		run_zip stock-restore $T/disk.img
		if [ $k = unreadable ]; then
			# A cut between the two copies of the table: the one state no zip
			# can resume. Only a table write may leave it.
			case $tg in
			head|tail) check "stock-restore, write $n ($tg) $mode, run again: says the table is half-written ($(last_msg))" says_half_table ;;
			*) fail "stock-restore, write $n ($tg) $mode: left a table no zip reads" ;;
			esac
		else
			check "stock-restore, write $n ($tg) $mode, left $k, run again: ends at the uninterrupted bytes ($(last_msg))" \
				[ $RC = 0 -a "$(digest $T/disk.img)" = "$D_REST" ]
		fi
	done
	n=$((n + 1))
done

n=1
while [ $n -le $N_IN ]; do
	tg=$(target $T/ops-install $n)
	for mode in fail tear; do
		copy $T/stock.img $T/disk.img
		run_zip install $T/disk.img $n $mode
		check "install, write $n of $N_IN ($tg) $mode: stops with a (!) line ($(last_msg))" stopped
		k=$(kind_of $T/disk.img)
		run_zip install $T/disk.img
		case $k in
		v2_stock_geometry)
			check "install, write $n ($tg) $mode, run again: ends at the uninterrupted bytes ($(last_msg))" \
				[ $RC = 0 -a "$(digest $T/disk.img)" = "$D_INST" ] ;;
		v2_merged_geometry)
			[ $RC = 1 -a "$(writes)" = 0 ] && last_msg | grep -q "If an earlier install was cut, run amazon-biscuit-stock-restore, then this zip again"
			verdict $? "install, write $n ($tg) $mode, run again: points to stock-restore, writes nothing ($(last_msg))"
			run_zip stock-restore $T/disk.img
			check "install, write $n ($tg) $mode, then stock-restore: the stock bytes ($(last_msg))" [ $RC = 0 -a "$(digest $T/disk.img)" = "$D_REST" ]
			run_zip install $T/disk.img
			check "install, write $n ($tg) $mode, then stock-restore and install: the installed bytes" [ $RC = 0 -a "$(digest $T/disk.img)" = "$D_INST" ] ;;
		unreadable)
			case $tg in
			head|tail) check "install, write $n ($tg) $mode, run again: says the table is half-written ($(last_msg))" says_half_table ;;
			*) fail "install, write $n ($tg) $mode: left a table no zip reads" ;;
			esac ;;
		*) fail "install, write $n ($tg) $mode: left a table that reads '$k'" ;;
		esac
	done
	n=$((n + 1))
done

# The image's write reported done but not kept: the install's whole-image
# check, after the table is written, names stock-restore and then the install,
# and doing that ends at the installed bytes.
n=$(awk -v o=$((MERGED_FIRST * 512)) -v l=$(stat -c %s $T/payload/pmos.img) '$1 == "W" && $3 == o && $4 == l { print $2; exit }' $T/ops-install)
copy $T/stock.img $T/disk.img
run_zip install $T/disk.img ${n:-0} lost
msg=$(last_msg)
[ -n "$n" -a $RC = 1 ] && grep -q "^fault $n lost" $RUN/ops && clean_ops &&
	echo "$msg" | grep -qF "postmarketOS did not read back correctly. Run amazon-biscuit-stock-restore, then this zip again."
st=$?
run_zip stock-restore $T/disk.img
r1=$RC
d1=$(digest $T/disk.img)
run_zip install $T/disk.img
[ $st = 0 -a $r1 = 0 -a "$d1" = "$D_REST" -a $RC = 0 ] && [ "$(digest $T/disk.img)" = "$D_INST" ]
verdict $? "install, write ${n:-?} (the image) lost: names stock-restore, then the install, which end at the installed bytes ($msg)"

# --- refusals: nothing written, the whole disk unchanged ----------------------------
refused() {   # ZIP NAME TEXT
	before=$(digest $T/disk.img)
	run_zip $1 $T/disk.img
	[ $RC = 1 -a "$(writes)" = 0 -a "$(digest $T/disk.img)" = "$before" ] && last_msg | grep -qF -- "$3" && clean_ops
	verdict $? "$1 refuses $2 ($(last_msg))"
}
copy $T/installed.img $T/disk.img
variant 's/^serial=.*/serial=OTHERSERIAL/'; resum; put_backup $T/variant
refused stock-restore "another Echo's backup" "belongs to another Echo"
variant -; printf X | dd of=$T/variant/raw/persist.img bs=1 seek=4096 conv=notrunc 2>/dev/null; put_backup $T/variant
refused stock-restore "a backup with a flipped byte" "does not match its SHA256SUMS"
variant -; rm $T/variant/raw/misc.img; resum; put_backup $T/variant
refused stock-restore "a backup without raw/misc.img" "The backup has no raw/misc.img."
# Raw images that verify (SHA256SUMS made again) but are not the size of what
# they are written over. Each from the installed disk, which is put back after
# them, so that one that is not refused leaves the next ones as they were.
variant -; dd if=/dev/zero bs=512 count=1 2>/dev/null >> $T/variant/raw/boot_b.img; resum; put_backup $T/variant
refused stock-restore "a backup whose raw/boot_b.img is a sector too long" "The backup's raw/boot_b.img is not the size of boot_b (32768 sectors)."
copy $T/installed.img $T/disk.img
variant -; printf X >> $T/variant/raw/boot_a.img; resum; put_backup $T/variant
refused stock-restore "a backup whose raw/boot_a.img is a byte too long" "The backup's raw/boot_a.img is not the size of boot_a (32768 sectors)."
copy $T/installed.img $T/disk.img
variant -; dd if=$T/backup/raw/misc.img of=$T/variant/raw/misc.img bs=512 count=1024 2>/dev/null; resum; put_backup $T/variant
refused stock-restore "a backup whose raw/misc.img is a sector short" "The backup's raw/misc.img is not the size of misc (1025 sectors)."
copy $T/installed.img $T/disk.img
variant -; dd if=/dev/zero bs=512 count=1 2>/dev/null >> $T/variant/raw/gpt-head.bin; resum; put_backup $T/variant
refused stock-restore "a backup whose raw/gpt-head.bin is a sector too long" "The backup's raw/gpt-head.bin is not the size of the partition table's copy at the start of the eMMC (34 sectors)."
copy $T/installed.img $T/disk.img
variant 's/^format=.*/format=3/'; resum; put_backup $T/variant
refused stock-restore "a format 3 backup" "is format 3, newer than this zip reads (2)"
$PY $MF disk $T/bigger.img --total $((TOTAL + 2048)) && rm -rf $T/variant && $PY $MF backup $T/bigger.img $T/variant --serial $SERIAL
rm -f $T/bigger.img; put_backup $T/variant
refused stock-restore "the table of a disk of another size" "The backed-up table is not the stock layout for this disk"
rm -rf $T/tmp/biscuit-backup
refused stock-restore "without a backup" "No backup in /tmp"
put_backup $T/backup 3
refused stock-restore "a backup pushed two levels too deep" "No backup in /tmp"
put_backup
for layout in legacy unknown none; do
	$PY $MF disk $T/disk.img --layout $layout
	case $layout in
	legacy) refused stock-restore "a legacy table" "The partition table is 'legacy_or_intermediate_refused'; not restoring over an unknown layout." ;;
	unknown) refused stock-restore "an unknown table" "The partition table is 'unknown_geometry'; not restoring over an unknown layout." ;;
	none) refused stock-restore "a disk without a table" "Cannot read the partition table" ;;
	esac
done
for layout in merged-without-stubs legacy; do
	$PY $MF disk $T/disk.img --layout $layout
	refused install "a $layout table" "The partition table is '"
done
copy $T/installed.img $T/disk.img
refused install "postmarketOS's table" "If an earlier install was cut, run amazon-biscuit-stock-restore, then this zip again"

# The stock layout again: what stock-restore finds there, and says. Each
# partition line it prints must be true of the disk, and so must the line on
# system, cache and userdata, which it prints when all four are the backup's.
found_ok() {
	all=1
	for p in persist:131072:163839 boot_a:163840:196607 boot_b:196608:229375 misc:118784:119808; do
		set -- $(echo $p | tr : ' ')
		if [ "$(range_sha $T/disk.img $2 $(($3 - $2 + 1)))" = "$(file_sha $T/backup/raw/$1.img)" ]; then
			grep -qx "  $1: the backup's" $RUN/zip.txt || return 1
		else
			all=0
			grep -q "^  $1: not the backup's" $RUN/zip.txt || return 1
		fi
	done
	[ $all = 0 ] && return 0
	if $PY $MF zero $T/disk.img $MERGED_FIRST $LASTU > /dev/null 2>&1; then
		grep -qx "  system, cache and userdata: clear" $RUN/zip.txt
	else
		grep -qx "  system, cache and userdata: not clear" $RUN/zip.txt
	fi
}
WAY_ON="postmarketOS again and run this zip again"
copy $T/restored.img $T/disk.img
before=$(digest $T/disk.img)
run_zip stock-restore $T/disk.img
[ $RC = 0 -a "$(writes)" = 0 -a "$(digest $T/disk.img)" = "$before" ] && said "nothing is left for this zip to do" && said "adb shell twrp format data" && found_ok
verdict $? "stock-restore on its own result: says what it found, nothing left, nothing written ($(last_msg))"
dd if=$T/store.img of=$T/disk.img bs=512 seek=131072 conv=notrunc 2>/dev/null
refused stock-restore "the stock layout over postmarketOS's settings store (a cut older zip)" "persist still holds postmarketOS's settings store"
copy $T/restored.img $T/disk.img
printf 'changed' | dd of=$T/disk.img bs=512 seek=131080 conv=notrunc 2>/dev/null
refused stock-restore "the stock layout with a persist that is not the backup's, with the way on" "$WAY_ON"
# As Fire OS installed since may leave it: a boot slot rewritten, or system,
# cache and userdata in use (here their last sector, read last).
copy $T/restored.img $T/disk.img
printf 'changed' | dd of=$T/disk.img bs=512 seek=163850 conv=notrunc 2>/dev/null
refused stock-restore "the stock layout with a boot_a that is not the backup's, with the way on" "$WAY_ON"
check "stock-restore on the stock layout with another boot_a: says what it found" found_ok
copy $T/restored.img $T/disk.img
printf 'changed' | dd of=$T/disk.img bs=512 seek=$LASTU conv=notrunc 2>/dev/null
refused stock-restore "the stock layout with userdata not clear, with the way on" "$WAY_ON"
check "stock-restore on the stock layout with userdata not clear: says what it found" found_ok
rm -rf $T/tmp/biscuit-backup
refused stock-restore "the stock layout without a backup" "already has the stock layout"

# --- stock-restore version 2, cut at each of its writes, then this zip -------------
# Version 2 wrote the table first, then persist, boot_a, boot_b, misc and the
# clearing, so a cut run left the stock layout over a half-restored Echo.
# Each of its cuts, then this zip: on the stock layout it says what it found
# and writes nothing; "nothing is left" only for a finished restore's bytes,
# otherwise the way on (install postmarketOS again, then this zip), which must
# end at the restored bytes.
put_backup
copy $T/installed.img $T/disk.img
run_zip stock-restore-v2 $T/disk.img
cp $RUN/ops $T/ops-v2
N_V2=$(writes)
check "stock-restore 2 (fixture) restores the install to this zip's bytes, in $N_V2 writes" [ $RC = 0 -a "$(digest $T/disk.img)" = "$D_REST" ]
n=1
while [ $n -le $N_V2 ]; do
	tg=$(target $T/ops-v2 $n)
	for mode in fail tear; do
		copy $T/installed.img $T/disk.img
		run_zip stock-restore-v2 $T/disk.img $n $mode
		k=$(kind_of $T/disk.img)
		before=$(digest $T/disk.img)
		run_zip stock-restore $T/disk.img
		cn="stock-restore 2 cut at write $n of $N_V2 ($tg) $mode, left $k, then this zip"
		case $k in
		v2_merged_geometry) check "$cn: ends at the restored bytes ($(last_msg))" [ $RC = 0 -a "$(digest $T/disk.img)" = "$D_REST" ] ;;
		unreadable)
			case $tg in
			head|tail) check "$cn: says the table is half-written ($(last_msg))" says_half_table ;;
			*) fail "$cn: a table no zip reads, after a write that was not the table's" ;;
			esac ;;
		v2_stock_geometry)
			msg=$(last_msg)
			if [ "$before" = "$D_REST" ]; then
				[ $RC = 0 -a "$(writes)" = 0 -a "$(digest $T/disk.img)" = "$before" ] && said "nothing is left for this zip to do" && found_ok && clean_ops
				verdict $? "$cn: a finished restore's bytes: says what it found, nothing is left, writes nothing ($msg)"
			else
				[ $RC = 1 -a "$(writes)" = 0 -a "$(digest $T/disk.img)" = "$before" ] && ! said "nothing is left" &&
					echo "$msg" | grep -qF "$WAY_ON" && found_ok && clean_ops
				st=$?
				run_zip install $T/disk.img
				r1=$RC
				d1=$(digest $T/disk.img)
				run_zip stock-restore $T/disk.img
				[ $st = 0 -a $r1 = 0 -a "$d1" = "$D_INST" -a $RC = 0 ] && [ "$(digest $T/disk.img)" = "$D_REST" ]
				verdict $? "$cn: says what it found and the way on, writes nothing; install then this zip end at the restored bytes ($msg)"
			fi ;;
		*) fail "$cn: a table that reads '$k'" ;;
		esac
	done
	n=$((n + 1))
done

# The backup pushed once more onto its folder, one level too deep: found.
put_backup $T/backup 2
copy $T/installed.img $T/disk.img
run_zip stock-restore $T/disk.img
check "stock-restore finds a backup pushed one level too deep, and restores ($(last_msg))" [ $RC = 0 -a "$(digest $T/disk.img)" = "$D_REST" ]

echo "failures: $fails"
[ $fails = 0 ]
