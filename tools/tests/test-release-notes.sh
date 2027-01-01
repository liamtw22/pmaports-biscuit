#!/bin/sh
# Host test of tools/ci/release-notes.sh, a GitHub release's notes from
# CHANGELOG.md.
#
#     dash tools/tests/test-release-notes.sh dash
#     busybox sh tools/tests/test-release-notes.sh "busybox sh"
#
# The argument is the shell the script is run by (under BusyBox the CHANGELOG
# filter runs in BusyBox's awk). Needs a Linux host (or WSL); installs
# nothing; refuses to run as root. Temporary files go under TMPDIR. It prints
# PASS or FAIL lines only, never the repository or feed address it compares.
#
# What is checked
#   notes      on a made-up CHANGELOG: the section by its heading's first word
#              (v1.1, not v1.10 or v1.1.1), without the heading and the HTML
#              comment, with the version table and every "###" part; the next
#              section not taken; the install text with INSTALL.md and
#              CHANGELOG.md at the release's tag of the repository the device
#              package's url= names, the feed its biscuit-persist.initd names,
#              the build and the commit
#   refusals   a "(draft)" heading, a YYYY-MM-DD placeholder, no such section,
#              an empty section, each before anything is printed; bad
#              arguments; the real CHANGELOG.md's v1.1 while it is a draft
#   static     the script types no address: neither the repository's nor the
#              feed's is in it
# Exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
RN=$REPO/tools/ci/release-notes.sh
for f in "$RN" "$REPO/tools/ci/lib.sh"; do
	[ -f "$f" ] || { echo "no $f" >&2; exit 2; }
done
[ "$(id -u)" = 0 ] && { echo "refusing to run as root" >&2; exit 2; }
SH=${1:-sh}

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
trap 'exit 130' INT TERM

FAILED=0
NCHECK=0
check() {
	_d=$1
	shift
	NCHECK=$((NCHECK + 1))
	if "$@"; then
		echo "PASS: $_d"
	else
		echo "FAIL: $_d"
		FAILED=1
	fi
}
has() { grep -q -F -e "$2" "$1"; }
hasnt() { ! grep -q -F -e "$2" "$1"; }
rc_is() { [ "$RC" = "$1" ]; }
# refused OUT ERR TEXT: a non-zero exit, TEXT on stderr, nothing on stdout.
refused() { [ "$RC" != 0 ] && grep -q -F -e "$3" "$2" && [ ! -s "$1" ]; }

D=$REPO/device/testing/device-amazon-biscuit
URL=$(sed -n 's/^url="\(https:\/\/[^"$ ]*\)"$/\1/p' "$D/APKBUILD" | head -n 1)
FEED=$(sed -n 's/^FEED_URL=\(https:\/\/[^"$ ]*\)$/\1/p' "$D/biscuit-persist.initd" | head -n 1)
both_set() { [ -n "$URL" ] && [ -n "$FEED" ]; }
check "the device package names a repository and a feed" both_set

check "release-notes.sh reads in $SH" $SH -n "$RN"
check "release-notes.sh has no CR" sh -c "[ \"\$(tr -d -c '\r' < '$RN' | wc -c)\" -eq 0 ]"
check "static: the repository's address is not typed in the script" hasnt "$RN" "$URL"
check "static: the feed's address is not typed in the script" hasnt "$RN" "$FEED"

cat > "$T/CL.md" << 'EOF'
# Changelog

## v1.10 (build r400) - a later release

- ten

## v1.1.1 (build r360) - a fix release

- one one one

## v1.1 (build r353) - the release

<!--
Release checklist: never in the notes.
-->

Released 2026-12-24.

| | Version |
|---|---|
| `device-amazon-biscuit` | 6-r353 |

- A change.

### Known issues

- An issue.

### Packages

- kept in a release's notes

## v1.0 (build r295) - older

- older text
EOF
# rn OUT ERR [VAR=VALUE...] -- ARGS
rn() {
	_o=$1 _e=$2
	shift 2
	_v=
	while [ "$1" != -- ]; do
		_v="$_v $1"
		shift
	done
	shift
	# shellcheck disable=SC2086
	env CHANGELOG="$T/CL.md" $_v $SH "$RN" "$@" > "$_o" 2> "$_e"
	RC=$?
}
C=0123456789abcdef0123456789abcdef01234567

rn "$T/n.out" "$T/n.err" -- v1.1 r353 "$C"
check "notes: exits 0" rc_is 0
check "notes: the section of v1.1, not of v1.10 or v1.1.1" sh -c "grep -q -x -F -- '- A change.' '$T/n.out' && ! grep -q -e 'ten' -e 'one one one' '$T/n.out'"
check "notes: no heading line" hasnt "$T/n.out" "## v1.1 "
check "notes: no HTML comment" sh -c "! grep -q -e 'checklist' -e '<!--' '$T/n.out'"
check "notes: the version table stays" has "$T/n.out" "| \`device-amazon-biscuit\` | 6-r353 |"
check "notes: every ### part stays" sh -c "grep -q -x -F '### Known issues' '$T/n.out' && grep -q -x -F '### Packages' '$T/n.out'"
check "notes: the next section not taken" hasnt "$T/n.out" "older text"
check "notes: starts with the date line" [ "$(head -n 1 "$T/n.out")" = "Released 2026-12-24." ]
check "notes: INSTALL.md at the release's tag of the package's repository" has "$T/n.out" "[INSTALL.md]($URL/blob/v1.1/installer/INSTALL.md)"
check "notes: CHANGELOG.md at the release's tag" has "$T/n.out" "[CHANGELOG.md]($URL/blob/v1.1/CHANGELOG.md)"
check "notes: the feed of biscuit-persist.initd" has "$T/n.out" "from the package feed, $FEED, on"
check "notes: the build and the commit" has "$T/n.out" "Build r353, built from \`$C\`."
check "notes: nothing on stderr" [ ! -s "$T/n.err" ]

rn "$T/n.out" "$T/n.err" -- v1.10 r400 "${C%???????????????????????????????}"
check "notes: v1.10 with a short commit id" sh -c "[ '$RC' = 0 ] && grep -q -x -F -- '- ten' '$T/n.out'"

sed 's/^## v1\.1 (build r353)/## v1.1 (draft)/' "$T/CL.md" > "$T/CLd.md"
rn "$T/r.out" "$T/r.err" CHANGELOG="$T/CLd.md" -- v1.1 r353 "$C"
check "refused: a draft heading" refused "$T/r.out" "$T/r.err" "the CHANGELOG.md section of v1.1 is still a draft"
sed 's/^Released 2026-12-24\./Released 2026-MM-DD./' "$T/CL.md" > "$T/CLp.md"
rn "$T/r.out" "$T/r.err" CHANGELOG="$T/CLp.md" -- v1.1 r353 "$C"
check "refused: a placeholder date" refused "$T/r.out" "$T/r.err" "still has a placeholder date"
rn "$T/r.out" "$T/r.err" -- v1.2 r353 "$C"
check "refused: no such section" refused "$T/r.out" "$T/r.err" "CHANGELOG.md has no \"## v1.2 ...\" section"
printf '## v1.1 (build r353) - empty\n\n<!-- only a comment -->\n\n## v1.0 - x\n' > "$T/CLe.md"
rn "$T/r.out" "$T/r.err" CHANGELOG="$T/CLe.md" -- v1.1 r353 "$C"
check "refused: an empty section" refused "$T/r.out" "$T/r.err" "is empty"
rn "$T/r.out" "$T/r.err" CHANGELOG="$REPO/CHANGELOG.md" -- v1.1 r353 "$C"
if grep -q '^## v1\.1 (draft)' "$REPO/CHANGELOG.md"; then
	check "refused: the real CHANGELOG.md's v1.1, a draft today" refused "$T/r.out" "$T/r.err" "is still a draft"
else
	echo "NOT RUN: the real CHANGELOG.md's v1.1 heading is no longer a draft"
fi
for args in "v1.1 r353" "1.1 r353 $C" "v1.1 353 $C" "v1.1 r353 XYZ" "v1.1 r353 abc" "v1.1/x r353 $C" "v1.1 r353 ${C}0"; do
	# shellcheck disable=SC2086
	rn "$T/r.out" "$T/r.err" -- $args
	check "refused: arguments '$args'" sh -c "[ '$RC' != 0 ] && [ ! -s '$T/r.out' ]"
done

echo "$NCHECK checks, $( [ $FAILED = 0 ] && echo 'all passed' || echo 'SOME FAILED')"
exit $FAILED
