#!/bin/sh
# Assertion 8: python3's minor version equals the one the apps depend on.
#
#     assert-python-minor.sh VERSIONTEXT DEPENDSTEXT
#
# VERSIONTEXT  the output of `python3 --version` in the upgraded root.
# DEPENDSTEXT  `apk info -R` of the five device packages. The voice and
#              Music Assistant bundles are built for one Python minor
#              (APKBUILD _venv_depends adds python3~3.15), and their compiled
#              extension modules do not load under another: if edge moves
#              python3 to the next minor the apps stop, so this must fail the
#              night before.
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/lib.sh"
canary_init python-minor
[ $# -eq 2 ] || canary_usage "assert-python-minor.sh VERSIONTEXT DEPENDSTEXT"
canary_need_file "$1"
canary_need_file "$2"

have=$(sed -n 's/^[Pp]ython \([0-9][0-9]*\.[0-9][0-9]*\)\(\.[0-9A-Za-z]*\)*$/\1/p' "$1" | sed -n 1p)
want=$(grep -o 'python3~[0-9][0-9]*\.[0-9][0-9]*' "$2" | sed 's/^python3~//' | sort -u)
nwant=$(printf '%s\n' "$want" | grep -c .)
[ -n "$have" ] || canary_bad "python3 --version gave no version"
if [ "$nwant" -eq 0 ]; then
	canary_bad "no package depends on python3~X.Y"
elif [ "$nwant" -gt 1 ]; then
	canary_bad "the packages name $nwant different python3~ minors"
elif [ -n "$have" ] && [ "$have" != "$want" ]; then
	canary_bad "python3 is $have, the apps depend on python3~$want"
fi
canary_done
