#!/bin/sh
# Assertion 10: importing the player writes no .pyc outside the package's own
# files.
#
#     assert-no-pyc.sh BEFORE AFTER OWNED
#
# BEFORE, AFTER  the .pyc files under the bundles (find ... -name '*.pyc'),
#                one path a line, listed before and after collect.sh imported
#                the Music Assistant player once without PYTHONDONTWRITEBYTECODE.
# OWNED          the files of the five device packages (`apk info -L`).
# The bundles ship every .pyc compiled at build time (the package compiles them
# itself). A .pyc that appears after the import was missing, or stale, and
# would show as an added file in `apk audit --system` on every Echo.
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/lib.sh"
canary_init no-new-pyc
[ $# -eq 3 ] || canary_usage "assert-no-pyc.sh BEFORE AFTER OWNED"
canary_need_file "$1"
canary_need_file "$2"
canary_need_file "$3"

if [ ! -s "$2" ]; then
	canary_bad "the list after the import is empty: the bundles hold no .pyc at all, or find did not run"
fi
# Read in the order before, owned, after: a set must be filled before it is asked.
new=$(awk '
	FILENAME == ARGV[1] { sub(/^\/+/, "", $0); before[$0] = 1; next }
	FILENAME == ARGV[2] { if ($0 ~ / contains:$/) next; sub(/^\/+/, "", $0); own[$0] = 1; next }
	{ p = $0; sub(/^\/+/, "", p)
	  if (!(p in before) && !(p in own)) print p }
' "$1" "$3" "$2")
if [ -n "$new" ]; then
	canary_bad "$(printf '%s\n' "$new" | grep -c .) .pyc file(s) written by the import, owned by no package:"
	printf '%s\n' "$new" | sed -n '1,20s/^/      /p'
fi
canary_done
