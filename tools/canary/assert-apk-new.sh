#!/bin/sh
# Assertion 7: no *.apk-new for a file the port owns.
#
#     assert-apk-new.sh NEWLIST OWNEDLIST
#
# NEWLIST    the *.apk-new files found in the upgraded root, one path a line
#            (`find / -xdev -name '*.apk-new'`), empty when there are none.
# OWNEDLIST  the files of the five device packages (`apk info -L`, each
#            package's lines under a "... contains:" header).
# apk writes NAME.apk-new instead of replacing a configuration file that was
# changed on the device. For a file the port ships and edits itself, the new
# version then never takes effect. A .apk-new for a file of another package
# (Alpine's own configuration) is reported as a note, not a failure.
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/lib.sh"
canary_init apk-new
[ $# -eq 2 ] || canary_usage "assert-apk-new.sh NEWLIST OWNEDLIST"
canary_need_file "$1"
canary_need_file "$2"

owned=$(awk '
	FILENAME == ARGV[1] { if ($0 ~ / contains:$/ || $0 == "") next; sub(/^\/+/, "", $0); own[$0] = 1; next }
	{ p = $0; sub(/^\/+/, "", p); sub(/\.apk-new$/, "", p)
	  if (p in own) print "O " p; else print "T " p }
' "$2" "$1")
mine=$(printf '%s\n' "$owned" | sed -n 's/^O //p')
theirs=$(printf '%s\n' "$owned" | grep -c '^T ')
if [ -n "$mine" ]; then
	canary_bad "$(printf '%s\n' "$mine" | grep -c .) file(s) of the port have an .apk-new:"
	printf '%s\n' "$mine" | sed -n '1,20s/^/      /p'
fi
[ "$theirs" -eq 0 ] || canary_note "$theirs .apk-new file(s) belong to other packages"
canary_done
