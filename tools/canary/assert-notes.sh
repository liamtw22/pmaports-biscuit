#!/bin/sh
# Assertion 11: the release's notes file exists and passes the CS18b filter.
#
#     assert-notes.sh NOTESFILE [RELEASE]
#
# NOTESFILE is notes/<release>.md in the feed folder (tools/ci/feed.sh writes
# it from CHANGELOG.md). The filter drops HTML comments and the version table,
# names the file from the first word of the heading, keeps only the allowed
# ### subsections, and refuses a draft; so the file that is left must:
#   - exist and hold text, with at least one bullet;
#   - hold no <!-- or --> and no table row (a line that starts with |);
#   - say neither "(draft)" nor a placeholder date (2026-MM-DD);
#   - hold no ### subsection but the ones the filter keeps. The allow-list is
#     the one tools/ci/feed.sh gives changelog_section (tools/ci/lib.sh) for the
#     feed's notes: "Known issues" only; every other ### part (Updating,
#     Installing, Packages, ...) is dropped. $CANARY_NOTES_KEEP, a | list,
#     replaces it.
# With RELEASE, the file is named RELEASE.md.
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/lib.sh"
canary_init release-notes
[ $# -ge 1 ] && [ $# -le 2 ] || canary_usage "assert-notes.sh NOTESFILE [RELEASE]"
F=$1
if [ ! -f "$F" ]; then
	canary_bad "the notes file does not exist"
	canary_done
fi
if [ -n "${2:-}" ] && [ "$(basename "$F")" != "$2.md" ]; then
	canary_bad "the notes file is not named $2.md"
fi
grep -q '[^[:space:]]' "$F" || canary_bad "the notes file is empty"
grep -Eq '^[[:space:]]*[-*][[:space:]]+[^[:space:]]' "$F" || canary_bad "the notes file holds no bullet"
grep -Eq '<!--|-->' "$F" && canary_bad "an HTML comment is left in the notes"
grep -Eq '^[[:space:]]*\|' "$F" && canary_bad "a table row is left in the notes"
grep -Eiq '\(draft\)' "$F" && canary_bad "the notes say (draft)"
grep -Eq '[0-9]{4}-MM-DD' "$F" && canary_bad "the notes carry a placeholder date"
# The ### headings that are left, each compared whole with the allow-list
# (trailing blanks cut, as the filter does).
keep=${CANARY_NOTES_KEEP:-Known issues}
left=$(sed -n 's/^###[[:space:]][[:space:]]*//p' "$F" | sed 's/[[:space:]]*$//' | awk -v keep="$keep" '
	BEGIN { n = split(keep, k, "|") }
	{ ok = 0; for (i = 1; i <= n; i++) if ($0 == k[i]) ok = 1; if (!ok) print }')
if [ -n "$left" ]; then
	canary_bad "a subsection the filter drops is left in the notes: $(printf '%s\n' "$left" | sed -n 1,5p | tr '\n' ';' | sed 's/;$//')"
fi
canary_done
