#!/bin/sh
# Write a GitHub release's notes: the release's own section of CHANGELOG.md,
# then how to install it and what it was built from.
#
#     sh tools/ci/release-notes.sh RELEASE BUILD COMMIT > notes.md
#
# e.g. `sh tools/ci/release-notes.sh v1.1 r353 <the release commit>`. The
# section is the one whose "## " heading has RELEASE as its first word (so
# "## v1.1 (build r353) - ..." for v1.1, never "## v1.10 ..."), without the
# heading, which GitHub shows as the release's title, and without HTML
# comments (the release checklist); the version table and every "###" part
# stay. It refuses, before printing anything, a release with no section, a
# section whose heading still says "(draft)", and one whose date is still a
# placeholder (YYYY-MM-DD): notes are only written for a finished section.
#
# The repository and the package feed are read from the device package, never
# typed here: the APKBUILD's url= and biscuit-persist.initd's FEED_URL=.
# CHANGELOG=FILE reads another file (the tests).
set -eu

REPO=$(cd "$(dirname "$0")/../.." && pwd)
PROG=release-notes.sh
. "$REPO/tools/ci/lib.sh"

[ $# -eq 3 ] || die "usage: sh $0 RELEASE BUILD COMMIT"
RELEASE=$1
BUILD=$2
COMMIT=$3
case $RELEASE in
v[0-9]*) ;;
*) die "RELEASE must be a release name such as v1.1" ;;
esac
case $RELEASE$BUILD in
*[!A-Za-z0-9._-]*) die "RELEASE and BUILD must be plain names" ;;
esac
case $BUILD in
r[0-9]*) ;;
*) die "BUILD must be a build name such as r353" ;;
esac
case $COMMIT in
*[!0-9a-f]*) die "COMMIT must be a commit id (lower-case hex)" ;;
esac
[ "${#COMMIT}" -ge 7 ] && [ "${#COMMIT}" -le 40 ] || die "COMMIT must be a commit id (7 to 40 hex digits)"

D=$REPO/device/testing/device-amazon-biscuit
URL=$(sed -n 's/^url="\(https:\/\/[^"$ ]*\)"$/\1/p' "$D/APKBUILD" | head -n 1)
FEED=$(sed -n 's/^FEED_URL=\(https:\/\/[^"$ ]*\)$/\1/p' "$D/biscuit-persist.initd" | head -n 1)
[ -n "$URL" ] || die "no url= in the device package's APKBUILD"
[ -n "$FEED" ] || die "no FEED_URL= in biscuit-persist.initd"
CL=${CHANGELOG:-$REPO/CHANGELOG.md}
[ -f "$CL" ] || die "no $CL"

rc=0
changes=$(changelog_section "$CL" "$RELEASE" release) || rc=$?
[ "$rc" -eq 0 ] || die "$(changelog_refusal "$rc" "$RELEASE")"
[ -n "$(printf '%s' "$changes" | tr -d '[:space:]')" ] || die "the CHANGELOG.md section of $RELEASE is empty"

printf '%s\n' "$changes"
cat << EOF

### Installing

A new Echo is installed with the zips below, as described in
[INSTALL.md]($URL/blob/$RELEASE/installer/INSTALL.md). An installed Echo
updates itself from the package feed, $FEED, on its settings page under
Updates.

Build $BUILD, built from \`$COMMIT\`. Every change is in
[CHANGELOG.md]($URL/blob/$RELEASE/CHANGELOG.md).
EOF
