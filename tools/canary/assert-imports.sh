#!/bin/sh
# Assertion 4: what the apps import, and libmpv.so.2, load.
#
#     assert-imports.sh [LIST]
#
# LIST (default imports.list beside this file) has one instruction a line:
#     import PYTHON MODULE...    each module is imported by PYTHON -I -B (no
#                                bytecode is written), one
#                                process per module
#     ctypes PYTHON LIBRARY...   ctypes.CDLL(LIBRARY) loads
#     env NAME=VALUE...          variables for the lines after it (env alone
#                                clears them), for what the start scripts set
# The commands run as `$CANARY_RUN env ... PYTHON ...`: CANARY_RUN is the
# chroot prefix of the driver (empty on a host, where PYTHON is a real path),
# and under qemu a heavy import is slow, so the timeout is $CANARY_IMPORT_TIMEOUT
# seconds (default 120) when `timeout` exists.
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/lib.sh"
canary_init imports
[ $# -le 1 ] || canary_usage "assert-imports.sh [LIST]"
LIST=${1:-$HERE/imports.list}
canary_need_file "$LIST"

TMO=
command -v timeout >/dev/null 2>&1 && TMO="timeout ${CANARY_IMPORT_TIMEOUT:-120}"
ENVS=
n=0
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
canary_lines "$LIST" > "$tmp"
while read -r verb py rest; do
	case "$verb" in
	env) ENVS="$py $rest"; continue ;;
	import|ctypes) ;;
	*) canary_bad "the list has a line that starts with '$verb'"; continue ;;
	esac
	[ -n "$py" ] && [ -n "$rest" ] || { canary_bad "the list has a short $verb line"; continue; }
	for item in $rest; do
		n=$((n + 1))
		if [ "$verb" = import ]; then
			# shellcheck disable=SC2086
			$CANARY_RUN env $ENVS $TMO "$py" -I -B -c 'import importlib, sys; importlib.import_module(sys.argv[1])' "$item" >/dev/null 2>&1
		else
			# shellcheck disable=SC2086
			$CANARY_RUN env $ENVS $TMO "$py" -I -B -c 'import ctypes, sys; ctypes.CDLL(sys.argv[1])' "$item" >/dev/null 2>&1
		fi || canary_bad "$verb $item failed under $py"
	done
done < "$tmp"
[ "$n" -gt 0 ] || canary_bad "the list names nothing to import"
canary_note "$n import(s) tried"
canary_done
