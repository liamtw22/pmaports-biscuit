#!/bin/sh
# Host test of the feed script, tools/ci/feed.sh, and of the CHANGELOG filter
# it writes the release notes with (changelog_section in tools/ci/lib.sh).
#
#     dash tools/tests/test-ci-feed.sh dash
#     busybox sh tools/tests/test-ci-feed.sh "busybox sh"
#
# The argument is the shell feed.sh is run by; under BusyBox the filter runs
# in BusyBox's own awk. Needs a Linux host (or WSL) with python3; installs
# nothing; reads no key; refuses to run as root. A stand-in `apk` first in PATH
# makes the index (a real APKINDEX.tar.gz, unsigned, from the package file
# names) and records how it was called; stand-ins for sudo, abuild-sign and
# openssl record any call, and none may happen. Temporary files go under
# TMPDIR.
#
# What is checked
#   files      feed.sh reads in the shell; no CR byte; executable in git
#   refusals   no arguments; FEED_DIR not empty; each package this tree builds
#              missing, or at another version; no boot-deploy, or two; an apk
#              without an `index` command (also one built without help text
#              that fails `--version`; one built without help text that
#              answers `--version` is accepted); APK_INDEX other than chroot or host;
#              the chroot mode without BUILD_ROOT; an index check-feed.py
#              refuses (no signing instructions then); in every refusal before
#              the index, FEED_DIR is not created
#   the feed   with APK_INDEX=host: every package copied, the index made with
#              --rewrite-arch aarch64 over all of them, check-feed.py passes
#              ("ok, unsigned"), notes/<release>.md written, the signing,
#              checking and publishing commands printed; no sudo, abuild-sign or
#              openssl called; --no-notes writes no notes and reads no CHANGELOG;
#              with TMPDIR naming no folder, the same feed and notes (feed.sh
#              makes no temporary file, and holds no mktemp)
#   chroot     BUILD_DRY_RUN=1 APK_INDEX=chroot: the index command runs in
#              BUILD_ROOT's pmbootstrap native chroot, every pmbootstrap call
#              with -c and -p, the staging folder under work/chroot_native
#              removed before and after; nothing run
#   notes      the filter on fixtures: the section by its heading's first word,
#              HTML comments, the version table and "###" parts other than
#              "Known issues" dropped, ends trimmed, blank runs collapsed;
#              refused: "(draft)", a YYYY-MM-DD placeholder, no such section;
#              the release taken from the APKBUILD's _release by default; the
#              real CHANGELOG.md's v1.1 section refused while it is a draft
#   cap        notes one byte over the Echo's cap (NOTES_MAX= in biscuit-pkgjob.sh,
#              read from the tree) are refused with both sizes named and nothing
#              written; notes of exactly the cap are written; a tree whose
#              biscuit-pkgjob.sh has no readable NOTES_MAX= line is refused
#   static     feed.sh never runs abuild-sign or openssl and never names a
#              private key: abuild-sign appears only in the printed instructions
# Prints PASS or FAIL per check; exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
CI=$REPO/tools/ci
for f in "$CI/feed.sh" "$CI/lib.sh" "$REPO/tools/check-feed.py"; do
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
refused() { [ "$RC" != 0 ] && grep -q -F -e "$2" "$1"; }

. "$CI/lib.sh"
D=$REPO/device/testing/device-amazon-biscuit
K=$REPO/device/testing/linux-amazon-biscuit
DEV_V=$(version_of "$D")
K_V=$(version_of "$K")
REL0=$(apkbuild_var "$D/APKBUILD" _release)

# --- stand-ins ------------------------------------------------------------------
STUB=$T/stub
mkdir -p "$STUB"
for c in sudo abuild-sign openssl; do
	printf '#!/bin/sh\necho "%s $*" >> "%s/forbidden"\nexit 1\n' "$c" "$T" > "$STUB/$c"
	chmod +x "$STUB/$c"
done
# The apk stand-in: "index --help" (fails with STUB_APK_NO_INDEX=1), and
# "index ... -o OUT FILES": a real, unsigned APKINDEX.tar.gz of FILES, as
# check-feed.py reads it (STUB_APK_DROP=NAME leaves NAME out of it).
cat > "$T/mkindex.py" << 'EOF'
import gzip, importlib.util, io, os, sys, tarfile

cf_path, out, files = sys.argv[1], sys.argv[2], sys.argv[3:]
spec = importlib.util.spec_from_file_location("cf", cf_path)
cf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cf)
text = ""
drop = os.environ.get("STUB_APK_DROP", "")
for f in files:
    name, ver, rel = os.path.basename(f)[:-4].rsplit("-", 2)
    ver = ver + "-" + rel
    if name == drop:
        continue
    e = {"P": name, "V": ver, "A": "aarch64", "S": str(os.path.getsize(f))}
    if name == cf.CORE:
        e["D"] = " ".join(cf.CORE_NEEDS)
    elif name.startswith(cf.CORE + "-"):
        e["D"] = "%s=%s" % (cf.CORE, ver)
    elif name == "boot-deploy":
        e["p"] = "%s=%s" % (cf.MARKER, ver)
    text += "".join("%s:%s\n" % kv for kv in e.items()) + "\n"
b = io.BytesIO()
with tarfile.open(fileobj=b, mode="w", format=tarfile.USTAR_FORMAT) as t:
    for n, data in (("DESCRIPTION", b"test"), ("APKINDEX", text.encode())):
        ti = tarfile.TarInfo(n)
        ti.size = len(data)
        t.addfile(ti, io.BytesIO(data))
open(out, "wb").write(gzip.compress(b.getvalue(), mtime=0))
EOF
cat > "$STUB/apk" << EOF
#!/bin/sh
echo "apk \$*" >> "$T/apk.log"
if [ "\${STUB_APK_NO_HELP:-0}" != 0 ] && [ "\$2" = --help ]; then
	echo "ERROR: This apk-tools has been built without help" >&2
	exit 1
fi
[ "\$1" = --version ] && { [ "\${STUB_APK_NO_HELP:-0}" = broken ] && exit 1; echo "apk-tools 3.0.0, compiled for x86_64."; exit 0; }
[ "\$1" = index ] || exit 1
[ "\${STUB_APK_NO_INDEX:-0}" = 1 ] && { echo "apk: unknown applet" >&2; exit 1; }
[ "\$2" = --help ] && exit 0
out=
while [ \$# -gt 0 ]; do
	case \$1 in
	-o) out=\$2; shift 2 ;;
	*.apk) break ;;
	*) shift ;;
	esac
done
exec python3 -I "$T/mkindex.py" "$REPO/tools/check-feed.py" "\$out" "\$@"
EOF
chmod +x "$STUB/apk"
PATH=$STUB:$PATH
export PATH
check "the sudo first in PATH is the test's stand-in" [ "$(command -v sudo)" = "$STUB/sudo" ]
check "the apk first in PATH is the test's stand-in" [ "$(command -v apk)" = "$STUB/apk" ]

# --- files ------------------------------------------------------------------------
check "feed.sh reads in $SH" $SH -n "$CI/feed.sh"
check "feed.sh has no CR" sh -c "[ \"\$(tr -d -c '\r' < '$CI/feed.sh' | wc -c)\" -eq 0 ]"
if command -v git > /dev/null && git -C "$REPO" rev-parse --git-dir > /dev/null 2>&1; then
	check "feed.sh is executable in git" sh -c "git -C '$REPO' --no-optional-locks ls-files -s tools/ci/feed.sh | grep -q '^100755 '"
fi

# apkdir DIR: the packages build.sh collects, made up (contents do not matter).
apkdir() {
	mkdir -p "$1"
	for _p in "device-amazon-biscuit-$DEV_V" "device-amazon-biscuit-voice-$DEV_V" \
		"device-amazon-biscuit-sendspin-$DEV_V" "device-amazon-biscuit-pulseaudio-$DEV_V" \
		"device-amazon-biscuit-nonfree-firmware-$DEV_V" "linux-amazon-biscuit-$K_V" boot-deploy-0.25.0-r10; do
		head -c 100 /dev/zero > "$1/$_p.apk"
	done
}
# A CHANGELOG with a section for the tree's own release.
cat > "$T/CL.md" << EOF
# Changelog

Intro text.

## $REL0 (build r999) - a made-up release

<!--
Release checklist: this comment never reaches the notes.
-->

Released 2026-12-24.

| part | version |
|---|---|
| device | $DEV_V |

- A change.

### Known issues

- An issue.

### Packages

- dropped

## v0.9 - older

- older text
EOF
# feed OUT [VAR=VALUE...] -- ARGS: run feed.sh with the host's (stand-in) apk.
feed() {
	_o=$1
	shift
	_e=
	while [ "$1" != -- ]; do
		_e="$_e $1"
		shift
	done
	shift
	# shellcheck disable=SC2086
	env APK_INDEX=host CHANGELOG="$T/CL.md" $_e $SH "$CI/feed.sh" "$@" > "$_o" 2>&1
	RC=$?
}

# --- the feed ---------------------------------------------------------------------
apkdir "$T/a1"
rm -f "$T/apk.log" "$T/forbidden"
feed "$T/f1.out" -- "$T/a1" "$T/feed1"
check "feed: exits 0" rc_is 0
check "feed: every package copied" sh -c "[ \"\$(ls '$T/feed1'/*.apk | wc -l)\" -eq 7 ]"
check "feed: the index was made" [ -s "$T/feed1/APKINDEX.tar.gz" ]
check "feed: with --rewrite-arch aarch64 over all seven packages" sh -c "grep -q -- '--rewrite-arch aarch64 -o APKINDEX.tar.gz' '$T/apk.log' && [ \"\$(grep -- '-o APKINDEX' '$T/apk.log' | tr ' ' '\n' | grep -c '\.apk\$')\" -eq 7 ]"
check "feed: check-feed.py passed it unsigned" has "$T/f1.out" "check-feed: ok, unsigned (7 packages)"
check "feed: the notes are notes/$REL0.md" [ -s "$T/feed1/notes/$REL0.md" ]
check "feed: the notes hold the change and the known issue" sh -c "grep -q -x -F -- '- A change.' '$T/feed1/notes/$REL0.md' && grep -q -x -F '### Known issues' '$T/feed1/notes/$REL0.md'"
check "feed: prints the signing command" has "$T/f1.out" "abuild-sign -k <the feed's private key> -p biscuit-apk.rsa.pub $T/feed1/APKINDEX.tar.gz"
check "feed: prints the signed check" has "$T/f1.out" "python3 -I tools/check-feed.py $T/feed1"
check "feed: says it is not signed and not published" has "$T/f1.out" "NOT signed and NOT published"
check "feed: no sudo, abuild-sign or openssl was called" [ ! -e "$T/forbidden" ]

apkdir "$T/a2"
feed "$T/f2.out" CHANGELOG=/no-such-file -- --no-notes "$T/a2" "$T/feed2"
check "--no-notes: exits 0 without a CHANGELOG" rc_is 0
check "--no-notes: no notes folder" [ ! -e "$T/feed2/notes" ]
check "--no-notes: no notes in the instructions" hasnt "$T/f2.out" "notes/"

# No temporary file: with TMPDIR naming no folder, the same feed and notes.
apkdir "$T/a3"
feed "$T/f3.out" TMPDIR="$T/no-such-tmp" -- "$T/a3" "$T/feed3"
check "feed: needs no temporary folder (TMPDIR names none): exits 0" rc_is 0
check "feed: ... and writes the same notes" cmp -s "$T/feed1/notes/$REL0.md" "$T/feed3/notes/$REL0.md"
check "static: feed.sh makes no temporary file (no mktemp)" sh -c "! grep -q mktemp '$CI/feed.sh'"

# --- refusals ---------------------------------------------------------------------
feed "$T/r.out" --
check "refused: no arguments" refused "$T/r.out" "usage"
mkdir -p "$T/full"
: > "$T/full/x"
feed "$T/r.out" -- "$T/a1" "$T/full"
check "refused: FEED_DIR not empty" refused "$T/r.out" "FEED_DIR must be a new or empty folder"
for a in "device-amazon-biscuit-$DEV_V" "device-amazon-biscuit-nonfree-firmware-$DEV_V" "linux-amazon-biscuit-$K_V"; do
	rm -rf "$T/am"
	apkdir "$T/am"
	rm "$T/am/$a.apk"
	feed "$T/r.out" -- "$T/am" "$T/fm"
	check "refused: $a.apk missing" refused "$T/r.out" "APK_DIR lacks the packages this tree builds: $a.apk"
	check "refused ($a.apk): FEED_DIR not created" [ ! -e "$T/fm" ]
done
rm -rf "$T/am"
apkdir "$T/am"
mv "$T/am/device-amazon-biscuit-voice-$DEV_V.apk" "$T/am/device-amazon-biscuit-voice-6-r1.apk"
feed "$T/r.out" -- "$T/am" "$T/fm"
check "refused: a device package at another version" refused "$T/r.out" "device-amazon-biscuit-voice-$DEV_V.apk"
rm -rf "$T/am"
apkdir "$T/am"
rm "$T/am/boot-deploy-0.25.0-r10.apk"
feed "$T/r.out" -- "$T/am" "$T/fm"
check "refused: no boot-deploy" refused "$T/r.out" "must hold one boot-deploy"
apkdir "$T/am"
: > "$T/am/boot-deploy-0.25.0-r0.apk"
feed "$T/r.out" -- "$T/am" "$T/fm"
check "refused: two boot-deploy" refused "$T/r.out" "not 2"
check "refused (packages): FEED_DIR not created" [ ! -e "$T/fm" ]

feed "$T/r.out" STUB_APK_NO_INDEX=1 -- "$T/a1" "$T/fn"
check "refused: an apk without an index command" refused "$T/r.out" "has no \"index\" command"
# An apk-tools 3 built without help text (pmbootstrap's apk.static) is accepted.
feed "$T/r.out" STUB_APK_NO_HELP=1 -- "$T/a1" "$T/fh"
check "apk without help text but with --version: feed made" rc_is 0
check "apk without help text: the index is made and checked" has "$T/r.out" "ok, unsigned"
check "apk without help text: APKINDEX.tar.gz written" [ -f "$T/fh/APKINDEX.tar.gz" ]
feed "$T/r.out" STUB_APK_NO_HELP=broken -- "$T/a1" "$T/fhb"
check "refused: apk without help text that fails --version" refused "$T/r.out" "has no \"index\" command"
check "refused (unusable apk): FEED_DIR has no index" [ ! -e "$T/fhb/APKINDEX.tar.gz" ]
feed "$T/r.out" STUB_APK_DROP=linux-amazon-biscuit -- "$T/a1" "$T/fd"
check "refused: an index check-feed.py refuses" refused "$T/r.out" "check-feed.py refused the feed"
check "check-feed.py said why" has "$T/r.out" "check-feed: no linux-amazon-biscuit"
check "refused index: no signing instructions" hasnt "$T/r.out" "abuild-sign"
check "refused index: no notes written" [ ! -e "$T/fd/notes" ]
feed "$T/r.out" APK_INDEX=other -- "$T/a1" "$T/fo"
check "refused: APK_INDEX other than chroot or host" refused "$T/r.out" "APK_INDEX must be chroot or host"
feed "$T/r.out" APK_INDEX=chroot -- "$T/a1" "$T/fc"
check "refused: the chroot mode without BUILD_ROOT" refused "$T/r.out" "needs the BUILD_ROOT"
feed "$T/r.out" APK_INDEX=chroot BUILD_ROOT="$T/no-build" -- "$T/a1" "$T/fc2"
check "refused: the chroot mode without a pmbootstrap under BUILD_ROOT" refused "$T/r.out" "run tools/ci/build.sh packages first"
check "refused (index mode): FEED_DIR not created" sh -c "[ ! -e '$T/fo' ] && [ ! -e '$T/fc' ] && [ ! -e '$T/fc2' ]"

# --- chroot, dry run ---------------------------------------------------------------
BR=$T/br
rm -f "$T/forbidden" "$T/apk.log"
feed "$T/c.out" APK_INDEX=chroot BUILD_ROOT="$BR" BUILD_DRY_RUN=1 -- "$T/a1" "$T/fdry"
P="+ python3 $BR/pmbootstrap/pmbootstrap.py -c $BR/config/pmbootstrap_v3.cfg -p $BR/pmaports -y chroot --"
ST=$BR/work/chroot_native/home/pmos/biscuit-feed
check "chroot: exits 0" rc_is 0
check "chroot: asks the chroot's apk for index first" has "$T/c.out" "$P apk index --help"
check "chroot: the index in the chroot, --rewrite-arch aarch64" has "$T/c.out" "$P sh -c cd /home/pmos/biscuit-feed && apk index -q --allow-untrusted --rewrite-arch aarch64 -o APKINDEX.tar.gz ./*.apk"
check "chroot: every pmbootstrap call with -c and -p" sh -c "! grep -F 'pmbootstrap.py' '$T/c.out' | grep -v -q -F -- '-c $BR/config/pmbootstrap_v3.cfg -p $BR/pmaports '"
check "chroot: the staging folder removed before and after" sh -c "[ \"\$(grep -c -x -F '+ sudo rm -rf --one-file-system $ST' '$T/c.out')\" -eq 2 ]"
check "chroot: the index copied out and given back" sh -c "grep -q -F '+ sudo cp $ST/APKINDEX.tar.gz $T/fdry/APKINDEX.tar.gz' '$T/c.out' && grep -q -F '+ sudo chown' '$T/c.out'"
check "chroot: check-feed.py --unsigned after it" has "$T/c.out" "+ python3 -I $REPO/tools/check-feed.py $T/fdry --unsigned"
check "chroot dry run: nothing was run" sh -c "[ ! -e '$T/forbidden' ] && [ ! -e '$T/apk.log' ] && [ ! -e '$T/fdry' ] && [ ! -e '$BR' ]"

# --- notes ------------------------------------------------------------------------
# notes FILE RELEASE: the filter alone, as feed.sh calls it, in the shell under
# test (so in BusyBox's awk under busybox sh).
cat > "$T/notes.sh" << EOF
set -eu
. "$CI/lib.sh"
rc=0
changelog_section "\$1" "\$2" notes "Known issues" || rc=\$?
exit \$rc
EOF
notes() {
	$SH "$T/notes.sh" "$1" "$2" > "$T/n.out" 2> "$T/n.err"
	RC=$?
}
notes "$T/CL.md" "$REL0"
check "notes: exits 0" rc_is 0
check "notes: no heading line" hasnt "$T/n.out" "## $REL0"
check "notes: no HTML comment" sh -c "! grep -q -e 'checklist' -e '<!--' -e '-->' '$T/n.out'"
check "notes: no version table" sh -c "! grep -q '^|' '$T/n.out'"
check "notes: the Known issues part kept" sh -c "grep -q -x -F '### Known issues' '$T/n.out' && grep -q -x -F -- '- An issue.' '$T/n.out'"
check "notes: other ### parts dropped" sh -c "! grep -q -e '### Packages' -e 'dropped' '$T/n.out'"
check "notes: the next section not taken" hasnt "$T/n.out" "older text"
check "notes: starts with the release date line" [ "$(head -n 1 "$T/n.out")" = "Released 2026-12-24." ]
check "notes: ends with the last kept line" [ "$(tail -n 1 "$T/n.out")" = "- An issue." ]
check "notes: no two blank lines in a row" sh -c "! awk 'prev == \"\" && \$0 == \"\" && NR > 1 { bad = 1 } { prev = \$0 } END { exit !bad }' '$T/n.out'"
notes "$T/CL.md" v0.9
check "notes: the section by its heading's first word" sh -c "[ '$RC' = 0 ] && grep -q -x -F -- '- older text' '$T/n.out'"
notes "$T/CL.md" v7.7
check "notes: no such section is exit 3" rc_is 3
sed "s/^## $REL0 (build r999)/## $REL0 (draft)/" "$T/CL.md" > "$T/CLd.md"
notes "$T/CLd.md" "$REL0"
check "notes: a draft heading is exit 4" rc_is 4
sed 's/^Released 2026-12-24\./Released 2026-MM-DD./' "$T/CL.md" > "$T/CLp.md"
notes "$T/CLp.md" "$REL0"
check "notes: a placeholder date is exit 5" rc_is 5
notes "$REPO/CHANGELOG.md" v1.1
if grep -q '^## v1\.1 (draft)' "$REPO/CHANGELOG.md"; then
	check "notes: the real CHANGELOG.md's v1.1 is refused while a draft" rc_is 4
else
	echo "NOT RUN: the real CHANGELOG.md's v1.1 heading is no longer a draft"
fi
feed "$T/r.out" CHANGELOG="$T/CLd.md" -- "$T/a1" "$T/fdraft"
check "feed: a draft section refused, before anything is written" sh -c "grep -q -F 'is still a draft' '$T/r.out' && [ ! -e '$T/fdraft' ]"
feed "$T/r.out" CHANGELOG="$REPO/CHANGELOG.md" RELEASE=v1.1 -- "$T/a1" "$T/freal"
if grep -q '^## v1\.1 (draft)' "$REPO/CHANGELOG.md"; then
	check "feed: the real CHANGELOG.md, v1.1, refused today (draft)" refused "$T/r.out" "the CHANGELOG.md section of v1.1 is still a draft"
fi
feed "$T/r.out" RELEASE=../x -- "$T/a1" "$T/fbad"
check "feed: a release name that is not a plain file name is refused" refused "$T/r.out" "is not a plain file name"

# --- the Echo's notes cap -------------------------------------------------------------
# capcl BYTES FILE: a CHANGELOG whose notes (as feed.sh writes them, the last
# newline included) are exactly BYTES bytes long.
capcl() {
	{
		printf '## %s - cap\n\nReleased 2026-12-24.\n\n- ' "$REL0"
		head -c $(($1 - 24 - 1)) /dev/zero | tr '\000' a
		printf '\n'
	} > "$2"
}
CAP=$(sed -n 's/^NOTES_MAX=\([0-9][0-9]*\)$/\1/p' "$D/biscuit-pkgjob.sh")
check "cap: NOTES_MAX= is read from biscuit-pkgjob.sh" sh -c "[ -n '$CAP' ]"
capcl $((CAP + 1)) "$T/CLover.md"
feed "$T/r.out" CHANGELOG="$T/CLover.md" -- "$T/a1" "$T/fover"
check "cap: notes one byte over are refused" rc_is 1
check "cap: ... naming both sizes" sh -c "grep -q -F 'are $((CAP + 1)) bytes, over the Echo' '$T/r.out' && grep -q -F 'cap of $CAP bytes' '$T/r.out'"
check "cap: ... before anything is written" [ ! -e "$T/fover" ]
capcl "$CAP" "$T/CLat.md"
feed "$T/r.out" CHANGELOG="$T/CLat.md" -- "$T/a1" "$T/fat"
check "cap: notes of exactly the cap are written" rc_is 0
check "cap: ... all of them" sh -c "[ \"\$(wc -c < '$T/fat/notes/$REL0.md' | tr -d ' ')\" = '$CAP' ]"
# A tree whose package job has no NOTES_MAX= line (the files feed.sh reads, copied).
RP=$T/rp
mkdir -p "$RP/tools/ci" "$RP/device/testing/device-amazon-biscuit" "$RP/device/testing/linux-amazon-biscuit"
cp "$CI/feed.sh" "$CI/lib.sh" "$RP/tools/ci/"
cp "$REPO/tools/check-feed.py" "$RP/tools/"
cp "$D/APKBUILD" "$RP/device/testing/device-amazon-biscuit/"
cp "$K/APKBUILD" "$RP/device/testing/linux-amazon-biscuit/"
printf '#!/bin/sh\nNOTES_MAX=lots\n' > "$RP/device/testing/device-amazon-biscuit/biscuit-pkgjob.sh"
env APK_INDEX=host CHANGELOG="$T/CL.md" $SH "$RP/tools/ci/feed.sh" "$T/a1" "$T/fnocap" > "$T/r.out" 2>&1
RC=$?
check "cap: no readable NOTES_MAX= line is refused" refused "$T/r.out" "cannot read NOTES_MAX="
check "cap: ... before anything is written" [ ! -e "$T/fnocap" ]
rm -f "$RP/device/testing/device-amazon-biscuit/biscuit-pkgjob.sh"
env APK_INDEX=host CHANGELOG="$T/CL.md" $SH "$RP/tools/ci/feed.sh" "$T/a1" "$T/fnocap2" > "$T/r.out" 2>&1
RC=$?
check "cap: a missing biscuit-pkgjob.sh is refused" refused "$T/r.out" "cannot read NOTES_MAX="
env APK_INDEX=host CHANGELOG="$T/CL.md" $SH "$RP/tools/ci/feed.sh" --no-notes "$T/a1" "$T/fnocap3" > "$T/r.out" 2>&1
RC=$?
check "cap: --no-notes does not need it" rc_is 0

# --- static -----------------------------------------------------------------------
# abuild-sign only inside instructions(), the printed text; no private key named.
check "static: abuild-sign only in the printed instructions" sh -c "
	s=\$(grep -n '^instructions() {\$' '$CI/feed.sh' | cut -d: -f1)
	e=\$(awk -v s=\"\$s\" 'NR > s && /^}\$/ { print NR; exit }' '$CI/feed.sh')
	[ -n \"\$s\" ] && [ -n \"\$e\" ] &&
	! grep -n -e abuild-sign -e openssl '$CI/feed.sh' | grep -v '^[0-9]*:#' |
		awk -F: -v s=\"\$s\" -v e=\"\$e\" '\$1 < s || \$1 > e { bad = 1 } END { exit !bad }'"
check "static: no signing key variable or private key file" sh -c "! grep -n -e 'SIGNING_KEY' -e 'PRIVATE KEY' -e '\.rsa\"' -e '\.rsa\$' '$CI/feed.sh'"

echo "$NCHECK checks, $( [ $FAILED = 0 ] && echo 'all passed' || echo 'SOME FAILED')"
exit $FAILED
