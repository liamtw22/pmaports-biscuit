# Shared by the install and stock-restore zips only, sourced after
# functions.sh. What lets them be stopped at any point and run again. It is a
# file of its own so that the backup, restore and boot-repair zips, which
# carry functions.sh, keep their bytes. A function here of the same name as
# one in functions.sh replaces it in these two zips.

# As in functions.sh. A table that does not read is, after a cut install or
# stock-restore, the two copies of the table written one and not the other:
# a state no zip can finish, which INSTALL.md's last resort repairs.
read_layout() {
	info=$($BT gpt-kind $DISK 2>&1) ||
		abort "Cannot read the partition table: $info. If an install or stock-restore was cut while it wrote the table, see INSTALL.md, \"Last resort\"."
	set -- $info
	KIND=$1
	TOTAL=$2
	LAST=$3
}

# The kernel's buffers for the eMMC written out and dropped, so that the next
# read comes from the eMMC itself, not from what is still in memory.
flush_disk() {
	$BB blockdev --flushbufs $DISK >> "$LOG" 2>&1 ||
		echo "(blockdev --flushbufs failed: the next read-back may come from memory)" >> "$LOG"
}

# As in functions.sh, but read from the eMMC itself: write_range checks each
# write with this, so a write the eMMC did not keep is caught.
sha_of_range() {   # FIRST COUNT
	flush_disk
	$BB dd if=$DISK bs=512 skip="$1" count="$2" 2>/dev/null | $BB sha256sum | cut -d' ' -f1
}

# As in functions.sh, and one level deeper too: "adb push DIR DEST" onto a
# DEST that already exists puts DIR inside it, so pushing biscuit-backup/<serial>
# to /tmp/biscuit-backup/<serial> a second time leaves it in
# /tmp/biscuit-backup/<serial>/<serial>.
find_backup() {
	for d in "$BACKUP_ROOT_TMP/$SERIAL" "$BACKUP_ROOT_TMP/$SERIAL/$SERIAL" "$BACKUP_ROOT_TMP" "$BACKUP_ROOT_SDCARD/$SERIAL"; do
		if [ -f "$d/SHA256SUMS" ] && [ -f "$d/info.txt" ]; then
			echo "$d"
			return 0
		fi
	done
	return 1
}

# Zeroes sectors FIRST..LAST of the eMMC, a MiB at a time where it can (FIRST
# is a MiB boundary). Stops on any failure.
zero_range() {   # FIRST LAST
	span=$(($2 + 1 - $1))
	mib=$((span / 2048))
	rest=$((span - mib * 2048))
	$BB dd if=/dev/zero of=$DISK bs=1048576 seek=$(($1 / 2048)) count=$mib conv=notrunc,fsync 2>>"$LOG" ||
		abort "Could not clear sectors $1 to $2."
	[ $rest = 0 ] || $BB dd if=/dev/zero of=$DISK bs=512 seek=$(($1 + mib * 2048)) count=$rest conv=notrunc,fsync 2>>"$LOG" ||
		abort "Could not clear sectors $1 to $2."
}

# Whether sectors FIRST..LAST of the eMMC all read as zeroes. Reads only, and
# stops at the first byte that is not zero; a read that fails counts as not
# zero.
is_zero_range() {   # FIRST LAST
	span=$(($2 + 1 - $1))
	mib=$((span / 2048))
	rest=$((span - mib * 2048))
	flush_disk
	n=$( { $BB dd if=$DISK bs=1048576 skip=$(($1 / 2048)) count=$mib 2>/dev/null || echo unread
		$BB dd if=$DISK bs=512 skip=$(($1 + mib * 2048)) count=$rest 2>/dev/null || echo unread
		} | $BB tr -d '\000' | $BB head -c 1 | $BB wc -c)
	case "$n" in *1*) return 1 ;; *0*) return 0 ;; esac
	return 1
}

# After a stock-restore: Fire OS 6 from Amazon's update, as amonet's guide
# installs it.
fireos_steps() {
	# userdata is zeroes: it has no filesystem, so TWRP has no /sdcard until
	# "format data" makes one ("wipe data" expects one it can mount). The
	# update goes to /tmp, which a restart of TWRP empties, so it is pushed
	# each time.
	ui_print "Now install Fire OS 6 as amonet's guide does, from Amazon's update:"
	ui_print "  adb reboot recovery"
	ui_print "  adb shell twrp wipe cache"
	ui_print "  adb shell twrp format data"
	ui_print "  adb push update-kindle-biscuit_<version>.bin /tmp/update.zip"
	ui_print "  adb shell twrp install /tmp/update.zip"
	ui_print "  adb reboot recovery"
	ui_print "  adb push update-kindle-biscuit_<version>.bin /tmp/update.zip"
	ui_print "  adb shell twrp install /tmp/update.zip"
	ui_print "  adb reboot"
	ui_print "(Twice, because the Echo has two system slots.)"
}

# The stock layout, with this Echo's checked backup at hand. stock-restore
# writes the table last, so a run of this zip that got here finished: persist,
# boot_a, boot_b and misc are the backup's, and system, cache and userdata are
# clear. One from before stock-restore v3 wrote the table first and could be
# cut before any of that; Fire OS installed since changes it too. Says what it
# finds and the way on, and writes nothing. Only an Echo exactly as a finished
# stock-restore leaves it gets "nothing is left".
stock_left() {   # BACKUP
	bk=$1
	left=
	store=
	ui_print " "
	ui_print "This Echo has the stock layout. Against this Echo's backup:"
	for name in persist boot_a boot_b misc; do
		set -- $(prefix_range $name)
		if [ "$(sha_of_range $1 $(($2 - $1 + 1)))" = "$(sha_of_file "$bk/raw/$name.img")" ]; then
			ui_print "  $name: the backup's"
			continue
		fi
		left="$left $name"
		note=
		# An ext4 superblock's volume name, 120 bytes into its second sector.
		if [ $name = persist ] &&
			[ "$($BB dd if=$DISK bs=512 skip=$(($1 + 2)) count=1 2>/dev/null | $BB dd bs=1 skip=120 count=11 2>/dev/null)" = biscuit-opt ]; then
			store=1
			note=": postmarketOS's settings store"
		fi
		ui_print "  $name: not the backup's$note"
	done
	if [ -z "$left" ]; then
		ui_print "Checking that system, cache and userdata are clear ..."
		if is_zero_range $MERGED_FIRST $LAST; then
			ui_print "  system, cache and userdata: clear"
			ui_print " "
			ui_print "That is how a finished stock-restore leaves it:"
			ui_print "nothing is left for this zip to do. Nothing was changed."
			ui_print " "
			fireos_steps
			exit 0
		fi
		ui_print "  system, cache and userdata: not clear"
		abort "Either Fire OS was installed here since (or its steps begun), and this zip has nothing to do; or a stock-restore from before version 3 was cut while it cleared system, cache and userdata: then install postmarketOS again and run this zip again (INSTALL.md, \"Going back to Fire OS\"). Nothing was changed."
	fi
	[ -n "$store" ] &&
		abort "persist still holds postmarketOS's settings store: a stock-restore from before version 3 was cut after it wrote the table. Install postmarketOS again and run this zip again (INSTALL.md, \"Going back to Fire OS\"). Nothing was changed."
	abort "Either Fire OS was installed here since, and this zip has nothing to do; or a stock-restore from before version 3 was cut before it had put these back: then install postmarketOS again and run this zip again (INSTALL.md, \"Going back to Fire OS\"). Nothing was changed."
}
