#!/bin/sh
# Assertion 6: every option and command the port's scripts pass to
# bluealsa-aplay, bluealsactl and bluealsad is in that tool's help.
#
#     assert-bluealsa-options.sh HELPDIR ROOT LISTFILE
#
# HELPDIR    holds bluealsa-aplay.txt, bluealsactl.txt and bluealsad.txt: what
#            each tool's --help printed in the upgraded root (stdout and
#            stderr). Only the tools the scripts use need a help file.
# ROOT       the upgraded root; LISTFILE names files in it, one path a line
#            (the files of the device packages, as `apk info -L` lists them).
#            Binary files, files over 2 MiB and files that name none of the
#            tools are skipped.
# In each line that names a tool (by its bare name or a path), every word
# after it up to the first | ; & < or > counts: --long options (the value after
# = is ignored), and for bluealsactl its first plain word, the command
# (`list-pcms`, `codec`, `volume`, `monitor`). Comment lines are skipped.
# bluez-alsa 5.0.0 renamed bluealsa-cli to bluealsactl and the daemon to
# bluealsad; this is what would have caught it.
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/lib.sh"
canary_init bluealsa-options
[ $# -eq 3 ] || canary_usage "assert-bluealsa-options.sh HELPDIR ROOT LISTFILE"
canary_need_dir "$1"
canary_need_dir "$2"
canary_need_file "$3"
HELP=$1
ROOT=$2

tmp=$(mktemp)
trap 'rm -f "$tmp" "$tmp.u"' EXIT
nfiles=0
while read -r path; do
	[ -n "$path" ] || continue
	f=$ROOT/${path#/}
	[ -f "$f" ] && [ ! -L "$f" ] || continue
	# Scripts are small text files: skip big files, and anything that holds a
	# NUL byte (busybox's grep -I does not tell).
	[ "$(wc -c < "$f")" -le 2097152 ] || continue
	grep -q -e bluealsa-aplay -e bluealsactl -e bluealsad "$f" 2>/dev/null || continue
	[ "$(wc -c < "$f")" -eq "$(tr -d '\000' < "$f" | wc -c)" ] || continue
	nfiles=$((nfiles + 1))
	for tool in bluealsa-aplay bluealsactl bluealsad; do
		grep -q "$tool" "$f" || continue
		awk -v tool="$tool" -f "$HERE/bluealsa-uses.awk" "$f" >> "$tmp"
	done
done < "$3"

sort -u "$tmp" > "$tmp.u"
mv "$tmp.u" "$tmp"
if [ ! -s "$tmp" ]; then
	canary_bad "no use of any bluealsa tool was found in $nfiles text file(s): the file list or the parser is wrong"
fi
[ ! -s "$tmp" ] || for tool in bluealsa-aplay bluealsactl bluealsad; do
	grep -q "^$tool " "$tmp" || continue
	if [ ! -s "$HELP/$tool.txt" ]; then
		canary_bad "$tool is used by the scripts but $tool.txt is missing or empty"
		continue
	fi
	while read -r _t kind word; do
		grep -Eq -- "(^|[^A-Za-z0-9-])$word([^A-Za-z0-9-]|\$)" "$HELP/$tool.txt" ||
			canary_bad "$tool $kind $word is not in its help"
	done <<LIST
$(grep "^$tool " "$tmp")
LIST
done
canary_note "$nfiles text file(s) read, $(grep -c . "$tmp") distinct use(s) found"
canary_done
