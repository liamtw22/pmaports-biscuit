#!/bin/sh
# Assertion 1: both start-up files are gzip and whole, and the second holds
# init_2nd.sh.
#
#     assert-startup.sh BOOTDIR
#
# BOOTDIR holds `initramfs` (stage 1) and `initramfs-extra` (stage 2), as
# /boot does. Stage 1 unpacks the second with `gzip -d | cpio`, so a file that
# is not gzip, or that is cut short, leaves the Echo at its logo.
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/lib.sh"
canary_init startup-files
[ $# -eq 1 ] || canary_usage "assert-startup.sh BOOTDIR"
canary_need_dir "$1"

ok_gz=""
for f in initramfs initramfs-extra; do
	p=$1/$f
	if [ ! -f "$p" ]; then
		canary_bad "$f is missing"
		continue
	fi
	if why=$(canary_whole_gzip "$p"); then
		ok_gz="$ok_gz $f"
	else
		canary_bad "$f $why"
	fi
done

case "$ok_gz" in
*initramfs-extra*)
	# A newc archive writes each name straight after the 8 hex digits of the
	# last header field and ends it with a NUL; turning the NULs into new lines
	# makes the name the end of a line.
	if ! gzip -dc "$1/initramfs-extra" 2>/dev/null | tr '\0' '\n' |
		grep -Eq '[0-9A-Fa-f]{8}(\./)?init_2nd\.sh$'; then
		canary_bad "initramfs-extra holds no init_2nd.sh"
	fi ;;
esac
canary_done
