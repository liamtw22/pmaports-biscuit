#!/bin/sh
# Assertion 12: `apk audit --system` shows nothing beyond the known noise.
#
#     assert-audit.sh AUDIT [NOISE]
#
# AUDIT  the output of `apk audit --system` in the upgraded root: a letter, a
#        space and a path a line (A added, U changed, D deleted, X an error),
#        then collect.sh's last line "audit-exit N" (N is apk's exit status).
#        Without that line, or with N above 1, the audit did not run and the
#        check fails: an empty file is never a pass.
# NOISE  lines that are known and harmless, one a line, written as the audit
#        writes them: "<status letter> <path>" (default known-noise.txt beside
#        this file). Letter and path are both compared whole: the same path
#        with another letter (a file that is now changed or added) is not noise.
#        A line is listed only with the reason in that file; a line that is not
#        "<letter> <path>" is a usage error. Entries the audit no longer shows
#        are noted, so the list can shrink.
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/lib.sh"
canary_init apk-audit
[ $# -ge 1 ] && [ $# -le 2 ] || canary_usage "assert-audit.sh AUDIT [NOISE]"
NOISE=${2:-$HERE/known-noise.txt}
canary_need_file "$1"
canary_need_file "$NOISE"

tmp=$(mktemp)
body=$(mktemp)
trap 'rm -f "$tmp" "$body"' EXIT
last=$(grep '[^[:space:]]' "$1" | tail -n 1)
case $last in
audit-exit\ [0-9]*)
	rc=${last#audit-exit }
	case $rc in
	*[!0-9]*) canary_bad "the last line of the audit is not an exit status: $last"; canary_done ;;
	esac
	[ "$rc" -le 1 ] || { canary_bad "apk audit did not run (exit status $rc)"; canary_done; } ;;
*)
	canary_bad "the audit has no exit status line (apk audit did not run, or the file is cut short)"
	canary_done ;;
esac
grep -v '^audit-exit [0-9][0-9]*$' "$1" > "$body"
canary_lines "$NOISE" > "$tmp"
if grep -v -E '^[A-Za-z] +[^ ]+$' "$tmp" | grep -q .; then
	printf '%s: %s: a line is not "<status letter> <path>"\n' "$CANARY_NAME" "$NOISE" >&2
	exit 2
fi
# Both files are read by one awk run: first the noise list, then the audit.
# (FILENAME, not NR == FNR: the noise list may be empty.) The key of a line is
# its letter, one space and its path without leading slashes.
extra=$(awk '
	function key(s,   l, p) {
		l = s; sub(/[ \t].*$/, "", l)
		p = s; sub(/^[^ \t]+[ \t]+/, "", p); sub(/^\/+/, "", p)
		return l " " p
	}
	FILENAME == ARGV[1] { known[key($0)] = 1; next }
	NF == 0 { next }
	{ if (!(key($0) in known)) print $0 }
' "$tmp" "$body")
total=$(grep -c '[^[:space:]]' "$body")
if [ -n "$extra" ]; then
	canary_bad "$(printf '%s
' "$extra" | grep -c .) audit line(s) beyond the known noise ($total in all); the first ones follow"
	printf '%s
' "$extra" | sed -n '1,30s/^/      /p'
fi
gone=$(awk '
	function key(s,   l, p) {
		l = s; sub(/[ \t].*$/, "", l)
		p = s; sub(/^[^ \t]+[ \t]+/, "", p); sub(/^\/+/, "", p)
		return l " " p
	}
	FILENAME == ARGV[1] { known[key($0)] = 1; next }
	NF == 0 { next }
	{ seen[key($0)] = 1 }
	END { n = 0; for (k in known) if (!(k in seen)) n++; print n }
' "$tmp" "$body")
[ "$gone" -eq 0 ] || canary_note "$gone known-noise entr(ies) did not appear this time"
canary_done
