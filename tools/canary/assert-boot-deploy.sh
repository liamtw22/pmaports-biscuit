#!/bin/sh
# Assertion 3: boot-deploy-mtk-dtb is provided, and no boot-deploy on offer
# outranks the installed one.
#
#     assert-boot-deploy.sh PROVIDED POLICY
#
# PROVIDED  what `apk info -e boot-deploy-mtk-dtb` printed in the upgraded root:
#           one line naming the installed package that provides it, none when
#           nothing does. The patched boot-deploy (base-pmaports/0002) puts the
#           MediaTek header on the kernel; an unpatched one gives a device that
#           loops at boot, and device-amazon-biscuit depends on the name so apk
#           keeps ours.
# POLICY    `apk policy boot-deploy`: a version line ("  0.25.0-r10:") for each
#           version on offer, and under it the places it comes from; the
#           installed one lists lib/apk/db/installed. A version above the
#           installed one means an upstream build now outranks ours (its
#           pkgrel was chosen to stay on top) - unless the port's own feed is
#           the only place it comes from (below).
#
# $CANARY_OURS_FEEDS: the port's own feed as the root's repositories name it,
# one or more, separated by spaces (run.sh sets the bound test feed and
# biscuit-persist's FEED_URL; a trailing / does not matter). A version above the
# installed one that comes from there and from nowhere else is the port's own
# newer build, not an upstream one: the settings page's "Update" upgrades only
# device-amazon-biscuit* and linux-amazon-biscuit (biscuit-pkgjob.sh, OURS_RE)
# and leaves boot-deploy to "Update all", which installs it. That is a note, not
# a failure. The same version from that feed and anywhere else, or with no
# place named, still fails; unset, every newer version fails, as before.
#
# Versions are compared by canary_vercmp (lib.sh), apk's order, so the check
# needs no apk on the machine that runs it (the CI job's runner has none).
# $CANARY_VERCMP, when set, is a command that replaces it: `CMD A B` prints
# < = or >. A command that cannot run is a failure, not a pass.
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/lib.sh"
canary_init boot-deploy
[ $# -eq 2 ] || canary_usage "assert-boot-deploy.sh PROVIDED POLICY"
canary_need_file "$1"
canary_need_file "$2"

if ! grep -q '[^[:space:]]' "$1"; then
	canary_bad "no installed package provides boot-deploy-mtk-dtb"
fi

# The versions on offer and the installed one, from the policy text.
vers=$(sed -n 's/^[[:space:]][[:space:]]*\([0-9][^[:space:]]*\):[[:space:]]*$/\1/p' "$2")
inst=$(awk '
	/^[ \t]+[0-9][^ \t]*:[ \t]*$/ { v = $1; sub(/:$/, "", v); next }
	/lib\/apk\/db\/installed/ && v != "" { print v }
' "$2")
if [ -z "$vers" ]; then
	canary_bad "the policy text names no version of boot-deploy"
	canary_done
fi
# ours_only VERSION: every place POLICY names for VERSION is one of $CANARY_OURS_FEEDS.
ours_only() {
	awk -v ver="$1" -v ours="${CANARY_OURS_FEEDS:-}" '
		BEGIN { k = split(ours, o, " "); for (i = 1; i <= k; i++) { x = o[i]; sub(/\/+$/, "", x); mine[x] = 1 } }
		/^[ \t]+[0-9][^ \t]*:[ \t]*$/ { v = $1; sub(/:$/, "", v); next }
		v == ver && NF > 0 {
			s = $0; sub(/^[ \t]+/, "", s); sub(/[ \t]+$/, "", s); sub(/\/+$/, "", s)
			n++; if (!(s in mine)) bad = 1
		}
		END { exit (n > 0 && !bad) ? 0 : 1 }
	' "$POLICY"
}
POLICY=$2
n=$(printf '%s\n' "$inst" | grep -c .)
if [ "$n" -ne 1 ]; then
	canary_bad "the policy text shows $n installed versions of boot-deploy, not 1"
	canary_done
fi
for v in $vers; do
	[ "$v" != "$inst" ] || continue
	if [ -n "${CANARY_VERCMP:-}" ]; then
		# shellcheck disable=SC2086
		r=$($CANARY_VERCMP "$v" "$inst" 2>/dev/null)
	else
		r=$(canary_vercmp "$v" "$inst" 2>/dev/null)
	fi
	case "$r" in
	'>')
		if ours_only "$v"; then
			canary_note "boot-deploy $v, on the port's own feed only, is above the installed $inst: \"Update all\" installs it"
		else
			canary_bad "boot-deploy $v on offer is above the installed $inst"
		fi ;;
	'<'|'=') ;;
	*) canary_bad "could not compare boot-deploy $v with the installed $inst" ;;
	esac
done
canary_done
