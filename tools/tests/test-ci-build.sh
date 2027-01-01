#!/bin/sh
# Host test of the release build script, tools/ci/build.sh, with its shared
# functions (tools/ci/lib.sh) and tools/ci/compare-apks.py. Nothing is built:
# the script runs in its dry-run mode (BUILD_DRY_RUN=1), which prints every
# command that would change something and runs none of them.
#
#     dash tools/tests/test-ci-build.sh dash
#     busybox sh tools/tests/test-ci-build.sh "busybox sh"
#
# The argument is the shell build.sh is run by. Needs a Linux host (or WSL)
# with python3 for the compare-apks cases; installs nothing; refuses to run as
# root; never runs sudo (a stub is first in PATH, and the test checks that).
# Temporary files go under TMPDIR.
#
# What is checked
#   files      every script reads in the shell; no CR byte in tools/ci; the LF
#              rules of .gitattributes
#   dry run    "packages" and "full": every pmbootstrap call names the
#              build's configuration (-c) and pmaports tree (-p); no zap, gh,
#              docker or --record; the three builds in order, each --force
#              --arch aarch64; the seven packages collected by exact version;
#              the image made after a sentinel and a guarded removal of only
#              the rootfs chroot and the image folder; image-check.sh given
#              TMPDIR=BUILD_ROOT/tmp, made first, and no other command given a
#              TMPDIR; the feed's public key
#              (and no other) put into the work folder's config_apk_keys, as
#              root, before the install; image-clean.sh given
#              the build account's own ids; image-check.sh given the values
#              file, which proof_values made with the sentinel and BUILD_ROOT;
#              the zips without --record; nothing written under HOME or
#              BUILD_ROOT; the account's name in no output
#   refusals   no BUILD_ROOT, a relative one, one inside the repository; full
#              without REPAIR_EXTRA; another account without
#              ALLOW_ANY_BUILD_USER; the account's own pmbootstrap
#              configuration (its aports, its work folder, "~" in it, the work
#              folder reached through a link, XDG_CONFIG_HOME); that file is not
#              changed; BUILD_ROOT or OUT equal to, inside or holding the
#              account's work folder (the default one, a configured one, through
#              a link) or its pmaports tree, with no "rm" printed; OUT relative,
#              /, with white space or inside the repository; a "." or ".." part;
#              a folder beside the work folder whose name begins the same is
#              accepted
#   pins       lib.sh's pmaports base, pmbootstrap tag and commit are the ones
#              base-pmaports/README.md and BUILDING.md name; BUILDING.md's
#              by-hand removal of the rootfs chroot has a mount check before
#              it and --one-file-system, and no sudo rm -rf lacks it
#   lib        version_of on both APKBUILDs and on made-up ones, without running
#              their code; run; is_uint; proof_values on stand-in commands, with
#              BUILD_ROOT given through a link (both paths counted) (under
#              /bin/sh, as on a build host: BusyBox's own id and hostname would win
#              over the stand-ins)
#   compare    compare-apks.py on made-up packages: equal apart from build time
#              and signature; a content, mode, version, banner or package
#              difference; an allowed difference; a second version of a package
#              in one folder (both kept, by file name); a file in one package
#              only, either way
# Prints PASS or FAIL per check; exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
CI=$REPO/tools/ci
for f in "$CI/build.sh" "$CI/lib.sh" "$CI/compare-apks.py"; do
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
hasnt_re() { ! grep -q -E -e "$2" "$1"; }
empty_dir() { [ -z "$(ls -A "$1" 2>/dev/null)" ]; }
no_cr() { [ "$(tr -d -c '\r' < "$1" | wc -c)" -eq 0 ]; }
# line_of FILE TEXT: number of the first line holding TEXT.
line_of() { grep -n -F -e "$2" "$1" | head -n 1 | cut -d: -f1; }
before() { [ -n "$1" ] && [ -n "$2" ] && [ "$1" -lt "$2" ]; }

ME=$(id -un)
MYUID=$(id -u)
MYGID=$(id -g)

# Stand-ins first in PATH. Nothing here should run them in dry-run mode; each
# records that it ran.
STUB=$T/stub
mkdir -p "$STUB"
for c in sudo git pmbootstrap gh docker zerofree losetup; do
	printf '#!/bin/sh\necho "%s $*" >> "%s/ran"\nexit 1\n' "$c" "$T" > "$STUB/$c"
	chmod +x "$STUB/$c"
done
PATH=$STUB:$PATH
export PATH
check "the sudo first in PATH is the test's stand-in" [ "$(command -v sudo)" = "$STUB/sudo" ]

# --- files --------------------------------------------------------------------
for f in "$CI/build.sh" "$CI/lib.sh"; do
	check "${f#"$REPO"/} reads in $SH" $SH -n "$f"
done
for f in "$CI"/*; do
	check "no CR in ${f#"$REPO"/}" no_cr "$f"
done
check "the test itself has no CR" no_cr "$0"
for pat in 'tools/**/*.sh text eol=lf' 'tools/**/*.py text eol=lf' 'tools/ci/** text eol=lf'; do
	check ".gitattributes: $pat" has "$REPO/.gitattributes" "$pat"
done

# --- dry runs -----------------------------------------------------------------
H=$T/home
mkdir -p "$H"
ROOT=$T/root
CFG=$ROOT/config/pmbootstrap_v3.cfg
APORTS=$ROOT/pmaports
WORK=$ROOT/work
: > "$T/extra"

# build MODE OUTFILE [VAR=VALUE...]: run build.sh in dry-run mode, the variables
# set for it alone; the exit status is kept in RC.
build() {
	_mode=$1 _out=$2
	shift 2
	env -i PATH="$PATH" HOME="$H" BUILD_ROOT="$ROOT" ALLOW_ANY_BUILD_USER=1 BUILD_DRY_RUN=1 \
		"$@" $SH "$CI/build.sh" "$_mode" > "$_out" 2>&1
	RC=$?
}
rc_is() { [ "$RC" = "$1" ]; }

build packages "$T/pk.out"
check "dry run packages: exits 0" rc_is 0
build full "$T/full.out" REPAIR_EXTRA="$T/extra"
check "dry run full: exits 0" rc_is 0

every_pmb_call_names_tree() {
	[ "$(grep -c -F 'pmbootstrap.py' "$1")" -gt 0 ] &&
		! grep -F 'pmbootstrap.py' "$1" | grep -q -v -F -e "pmbootstrap.py -c $CFG -p $APORTS "
}
for m in pk full; do
	o=$T/$m.out
	check "dry run $m: every pmbootstrap call has -c CONFIG -p PMAPORTS" every_pmb_call_names_tree "$o"
	check "dry run $m: no zap" hasnt_re "$o" '(^|[[:space:]])zap([[:space:]]|$)'
	check "dry run $m: no gh" hasnt_re "$o" '(^|[[:space:]/])gh([[:space:]]|$)'
	check "dry run $m: no docker" hasnt "$o" docker
	check "dry run $m: no command with --record" sh -c "! grep '^+ ' '$o' | grep -q -e --record"
	check "dry run $m: the account's name is in no line" hasnt "$o" "$ME"
	check "dry run $m: pmbootstrap by its tag, from upstream" has "$o" \
		"+ git clone -q --depth 1 --branch 3.13.1 https://gitlab.nura.eco/nura/pmbootstrap.git $ROOT/pmbootstrap"
	check "dry run $m: pmaports at the base commit" has "$o" \
		"+ git -C $APORTS checkout -q -b biscuit-base 95f84ce1a9147de12046240998acdb7f96623a36"
	check "dry run $m: the base patches by glob, in order" has "$o" \
		"+ git -C $APORTS apply --index $REPO/base-pmaports/0001-"
	check "dry run $m: the boot_size line patched" has "$o" "+ sed -i s/if int(config.boot_size) >= int(default):/if int(config.boot_size) >= 64:/ $ROOT/pmbootstrap/pmb/install/_install.py"
	check "dry run $m: channels.cfg read before pmbootstrap" has "$o" "+ git -C $APORTS cat-file -p origin/main:channels.cfg"
	check "dry run $m: no temp/bluez-alsa" hasnt "$o" bluez-alsa
	check "dry run $m: the configuration under BUILD_ROOT" has "$o" "+ write_cfg $CFG"
	for k in device ui service_manager boot_size extra_packages timezone aports work; do
		check "dry run $m: pmbootstrap's effective $k is checked" has "$o" "pmbootstrap.py -c $CFG -p $APORTS config $k"
	done
	lb=$(line_of "$o" "build --force boot-deploy --arch aarch64")
	lk=$(line_of "$o" "build --force linux-amazon-biscuit --arch aarch64")
	ld=$(line_of "$o" "build --force device-amazon-biscuit --arch aarch64")
	check "dry run $m: boot-deploy, then the kernel, then the device packages" sh -c "[ -n '$lb' ] && [ '$lb' -lt '$lk' ] && [ '$lk' -lt '$ld' ]"
done
DV=$(sed -n 's/^pkgver=\([0-9]*\).*/\1/p' "$REPO/device/testing/device-amazon-biscuit/APKBUILD")-r$(sed -n 's/^pkgrel=\([0-9]*\).*/\1/p' "$REPO/device/testing/device-amazon-biscuit/APKBUILD")
KV=$(sed -n 's/^pkgver=\([0-9.]*\).*/\1/p' "$REPO/device/testing/linux-amazon-biscuit/APKBUILD")-r$(sed -n 's/^pkgrel=\([0-9]*\).*/\1/p' "$REPO/device/testing/linux-amazon-biscuit/APKBUILD")
for p in device-amazon-biscuit device-amazon-biscuit-voice device-amazon-biscuit-sendspin \
	device-amazon-biscuit-pulseaudio device-amazon-biscuit-nonfree-firmware; do
	check "dry run: collects $p at the tree's version" has "$T/pk.out" "+ cp $WORK/packages/edge/aarch64/$p-$DV.apk $ROOT/out/apk/"
done
check "dry run: collects the kernel at the tree's version" has "$T/pk.out" "+ cp $WORK/packages/edge/aarch64/linux-amazon-biscuit-$KV.apk $ROOT/out/apk/"
check "dry run: collects boot-deploy" has "$T/pk.out" "+ cp $WORK/packages/edge/aarch64/boot-deploy-"
check "dry run packages: no image step" hasnt "$T/pk.out" "install --password"

o=$T/full.out
l_sent=$(line_of "$o" "+ sudo touch $WORK/chroot_rootfs_amazon-biscuit/biscuit-ci-sentinel-")
l_rm1=$(line_of "$o" "+ sudo rm -rf --one-file-system $WORK/chroot_rootfs_amazon-biscuit")
l_rm2=$(line_of "$o" "+ sudo rm -rf --one-file-system $WORK/chroot_native/home/pmos/rootfs")
l_inst=$(line_of "$o" "pmbootstrap.py -c $CFG -p $APORTS -y install --password 147147")
l_key=$(line_of "$o" "+ sudo install -m 644 -o 0 -g 0 $REPO/device/testing/device-amazon-biscuit/biscuit-apk.rsa.pub $WORK/config_apk_keys/biscuit-apk.rsa.pub")
l_clean=$(line_of "$o" "+ sudo env BUILD_UID=$MYUID BUILD_GID=$MYGID sh $CI/image-clean.sh $ROOT/out/image/pmos.img")
l_check=$(line_of "$o" "+ sudo env TMPDIR=$ROOT/tmp PROOF_VALUES=$ROOT/logs/proof-values sh $CI/image-check.sh $ROOT/out/image/pmos.img $ROOT/out/image/boot.img")
l_mktmp=$(line_of "$o" "+ mkdir -p $ROOT $ROOT/config $ROOT/logs $ROOT/tmp $ROOT/out")
l_zips=$(line_of "$o" "installer/zip/build_zips.py --image $ROOT/out/image/pmos.img --boot $ROOT/out/image/boot.img --repair-extra $T/extra --out $ROOT/out/zips")
check "full: a sentinel goes into the old rootfs chroot first" before "$l_sent" "$l_rm1"
check "full: the rootfs chroot is removed before the install" before "$l_rm1" "$l_inst"
check "full: the image folder is removed before the install" before "$l_rm2" "$l_inst"
check "full: the feed's public key goes into config_apk_keys, after the removals" before "$l_rm2" "$l_key"
check "full: ... and before the install" before "$l_key" "$l_inst"
check "full: no other key file is copied" sh -c "[ \"\$(grep '^+ ' '$o' | grep -c -e '\.rsa' -e '\.pub' -e config_apk_keys)\" = 1 ]"
check "packages: no key is copied" sh -c "! grep '^+ ' '$T/pk.out' | grep -q -e '\.rsa' -e '\.pub' -e config_apk_keys"
check "full: exactly two removals, both under the work folder" [ "$(grep -c -F '+ sudo rm ' "$o")" = 2 ]
check "full: image-clean.sh gets the build account's own ids, after the install" before "$l_inst" "$l_clean"
check "full: image-check.sh gets the values file and TMPDIR=BUILD_ROOT/tmp, after the clean-up" before "$l_clean" "$l_check"
check "full: BUILD_ROOT/tmp is made first" before "$l_mktmp" "$l_sent"
check "full: no command but image-check.sh's names TMPDIR" sh -c "[ \"\$(grep '^+ ' '$o' | grep -c TMPDIR=)\" = 1 ]"
check "full: the zips last, without --record" before "$l_check" "$l_zips"
check "full: the export folder is under BUILD_ROOT" has "$o" "pmbootstrap.py -c $CFG -p $APORTS -y export $ROOT/export"
check "full: proof_values gets the sentinel and BUILD_ROOT" [ "$(sed -n 's/^+ proof_values biscuit-ci-sentinel-[0-9]*-[0-9]* //p' "$o")" = "$ROOT" ]
check "dry runs ran none of the stand-ins" [ ! -e "$T/ran" ]
check "dry runs wrote nothing under HOME" empty_dir "$H"
check "dry runs made no BUILD_ROOT" [ ! -e "$ROOT" ]

# --- refusals -----------------------------------------------------------------
refused() { [ "$RC" != 0 ] && grep -q -F -e "$2" "$1"; }
env -i PATH="$PATH" HOME="$H" ALLOW_ANY_BUILD_USER=1 BUILD_DRY_RUN=1 $SH "$CI/build.sh" packages > "$T/r.out" 2>&1
RC=$?
check "refused: no BUILD_ROOT" refused "$T/r.out" "set BUILD_ROOT"
build packages "$T/r.out" BUILD_ROOT=relative/path
check "refused: a relative BUILD_ROOT" refused "$T/r.out" "absolute path"
build packages "$T/r.out" BUILD_ROOT="$REPO/out-ci"
check "refused: BUILD_ROOT inside the repository" refused "$T/r.out" "inside this repository"
build packages "$T/r.out" BUILD_ROOT="$T/with space"
check "refused: BUILD_ROOT with white space" refused "$T/r.out" "white space"
build full "$T/r.out"
check "refused: full without REPAIR_EXTRA" refused "$T/r.out" "REPAIR_EXTRA"
build packages "$T/r.out" ALLOW_ANY_BUILD_USER=0 CI_BUILD_USER=not-this-account
check "refused: another account than the build account" refused "$T/r.out" "is not the build account"
check "the refusal does not print the account's name" hasnt "$T/r.out" "$ME"
build packages "$T/r.out" ALLOW_ANY_BUILD_USER=0 CI_BUILD_USER="$ME"
check "accepted: the build account itself" rc_is 0
build bogus "$T/r.out"
check "refused: an unknown mode" refused "$T/r.out" "usage"

mkdir -p "$H/.config"
printf '[pmbootstrap]\naports = %s\ndevice = amazon-biscuit\n' "$APORTS" > "$H/.config/pmbootstrap_v3.cfg"
cp "$H/.config/pmbootstrap_v3.cfg" "$T/cfg.before"
build packages "$T/r.out"
check "refused: the account's own configuration uses this pmaports" refused "$T/r.out" "own pmbootstrap configuration uses"
check "the account's own configuration is not changed" cmp -s "$H/.config/pmbootstrap_v3.cfg" "$T/cfg.before"
printf '[pmbootstrap]\naports = %s/other\nwork = ~/ci/work\n' "$T" > "$H/.config/pmbootstrap_v3.cfg"
build packages "$T/r.out" BUILD_ROOT="$H/ci"
check "refused: the account's own work folder, written with ~" refused "$T/r.out" "own pmbootstrap work folder"
rm -f "$H/.config/pmbootstrap_v3.cfg"
mkdir -p "$H/.local/var/pmbootstrap" "$T/linked"
ln -s "$H/.local/var/pmbootstrap" "$T/linked/work"
build packages "$T/r.out" BUILD_ROOT="$T/linked"
check "refused: pmbootstrap's default work folder, reached through a link" refused "$T/r.out" "own pmbootstrap work folder"
mkdir -p "$T/xdg"
printf '[pmbootstrap]\naports = %s\n' "$APORTS" > "$T/xdg/pmbootstrap_v3.cfg"
build packages "$T/r.out" XDG_CONFIG_HOME="$T/xdg"
check "refused: the configuration XDG_CONFIG_HOME points at" refused "$T/r.out" "own pmbootstrap configuration uses"
rm -rf "$H/.local" "$H/.config"

# Nested folders: BUILD_ROOT or OUT equal to, inside or holding the account's
# own work folder or pmaports tree. Each refusal comes before any command.
norm() { ! grep -q -F '+ rm ' "$1" && ! grep -q -F '+ mkdir ' "$1"; }
DW=$H/.local/var/pmbootstrap
build packages "$T/r.out" BUILD_ROOT="$DW"
check "refused: BUILD_ROOT the default work folder (no configuration)" refused "$T/r.out" "BUILD_ROOT is, is inside or holds the account's own pmbootstrap work folder"
check "that refusal comes before any command" norm "$T/r.out"
build packages "$T/r.out" BUILD_ROOT="$DW/ci"
check "refused: BUILD_ROOT inside the default work folder" refused "$T/r.out" "BUILD_ROOT is, is inside or holds the account's own pmbootstrap work folder"
build packages "$T/r.out" BUILD_ROOT="$H/.local"
check "refused: BUILD_ROOT holding the default work folder" refused "$T/r.out" "BUILD_ROOT is, is inside or holds the account's own pmbootstrap work folder"
build packages "$T/r.out" BUILD_ROOT="$DW-ci"
check "accepted: a folder beside the work folder whose name begins the same" rc_is 0
mkdir -p "$DW/sub" "$T/ln"
ln -s "$DW/sub" "$T/ln/into-work"
build packages "$T/r.out" BUILD_ROOT="$T/ln/into-work/ci"
check "refused: BUILD_ROOT inside the work folder through a link" refused "$T/r.out" "BUILD_ROOT is, is inside or holds the account's own pmbootstrap work folder"
rm -rf "$H/.local" "$T/ln"
mkdir -p "$H/.config"
printf '[pmbootstrap]\naports = %s/own/pmaports\nwork = %s/own/work\n' "$T" "$T" > "$H/.config/pmbootstrap_v3.cfg"
build packages "$T/r.out" BUILD_ROOT="$T/own/work"
check "refused: BUILD_ROOT the configured work folder" refused "$T/r.out" "BUILD_ROOT is, is inside or holds the account's own pmbootstrap work folder"
build packages "$T/r.out" BUILD_ROOT="$T/own/work/ci"
check "refused: BUILD_ROOT inside the configured work folder" refused "$T/r.out" "BUILD_ROOT is, is inside or holds the account's own pmbootstrap work folder"
build packages "$T/r.out" BUILD_ROOT="$T/own"
check "refused: BUILD_ROOT holding the configured work folder" refused "$T/r.out" "BUILD_ROOT is, is inside or holds the account's own pmbootstrap work folder"
build packages "$T/r.out" BUILD_ROOT="$T/own/pmaports"
check "refused: BUILD_ROOT the configured pmaports tree" refused "$T/r.out" "BUILD_ROOT is, is inside or holds the pmaports tree the account's own pmbootstrap configuration uses"
build packages "$T/r.out" BUILD_ROOT="$T/own/pmaports/ci"
check "refused: BUILD_ROOT inside the configured pmaports tree" refused "$T/r.out" "BUILD_ROOT is, is inside or holds the pmaports tree the account's own pmbootstrap configuration uses"
build packages "$T/r.out" OUT="$T/own/work"
check "refused: OUT the account's work folder" refused "$T/r.out" "OUT is, is inside or holds the account's own pmbootstrap work folder: choose another OUT"
check "that refusal prints no rm of it" norm "$T/r.out"
build packages "$T/r.out" OUT="$T/own/work/out"
check "refused: OUT inside the account's work folder" refused "$T/r.out" "OUT is, is inside or holds the account's own pmbootstrap work folder"
build packages "$T/r.out" OUT="$T/own"
check "refused: OUT holding the account's work folder" refused "$T/r.out" "OUT is, is inside or holds the account's own pmbootstrap work folder"
build packages "$T/r.out" OUT="$T/own/pmaports/out"
check "refused: OUT inside the account's pmaports tree" refused "$T/r.out" "OUT is, is inside or holds the pmaports tree the account's own pmbootstrap configuration uses"
build packages "$T/r.out" OUT="$T/out-elsewhere"
check "accepted: OUT apart from both" rc_is 0
rm -rf "$H/.config"
build packages "$T/r.out" BUILD_ROOT="$T/a/../root"
check "refused: BUILD_ROOT with a .. part" refused "$T/r.out" "BUILD_ROOT may not have a . or .. part"
build packages "$T/r.out" BUILD_ROOT="$T/./root"
check "refused: BUILD_ROOT with a . part" refused "$T/r.out" "BUILD_ROOT may not have a . or .. part"
build packages "$T/r.out" OUT=relative/out
check "refused: a relative OUT" refused "$T/r.out" "OUT must be an absolute path"
build packages "$T/r.out" OUT=/
check "refused: OUT /" refused "$T/r.out" "OUT may not be /"
build packages "$T/r.out" OUT="$T/with space"
check "refused: OUT with white space" refused "$T/r.out" "OUT may not contain white space"
build packages "$T/r.out" OUT="$REPO/out-ci"
check "refused: OUT inside the repository" refused "$T/r.out" "OUT may not be inside this repository"
build packages "$T/r.out" OUT="$T/b/../out"
check "refused: OUT with a .. part" refused "$T/r.out" "OUT may not have a . or .. part"
check "the nested-folder cases ran none of the stand-ins" [ ! -e "$T/ran" ]

# --- pins ---------------------------------------------------------------------
pin() { sed -n "s/^$1=//p" "$CI/lib.sh"; }
BASE=$(pin PMAPORTS_BASE)
PTAG=$(pin PMB_TAG)
PCOMMIT=$(pin PMB_COMMIT)
check "pin: the pmaports base is 40 hex digits" sh -c "echo '$BASE' | grep -q -x -E '[0-9a-f]{40}'"
check "pin: the pmbootstrap commit is 40 hex digits" sh -c "echo '$PCOMMIT' | grep -q -x -E '[0-9a-f]{40}'"
check "pin: base-pmaports/README.md names the pmaports base" has "$REPO/base-pmaports/README.md" "$BASE"
check "pin: BUILDING.md names the pmaports base" has "$REPO/BUILDING.md" "$BASE"
check "pin: BUILDING.md names the pmbootstrap commit" has "$REPO/BUILDING.md" "$PCOMMIT"
check "pin: BUILDING.md names pmbootstrap $PTAG" has "$REPO/BUILDING.md" "pmbootstrap $PTAG"
# BUILDING.md section 5 by hand, as build.sh does it: a mount check, then a
# removal that stays on one file system.
l_bgrep=$(line_of "$REPO/BUILDING.md" "grep chroot_rootfs_amazon-biscuit /proc/mounts")
l_brm=$(line_of "$REPO/BUILDING.md" "sudo rm -rf --one-file-system ~/.local/var/pmbootstrap/chroot_rootfs_amazon-biscuit")
check "BUILDING.md: the by-hand removal has --one-file-system, after a mount check" before "$l_bgrep" "$l_brm"
check "BUILDING.md: no sudo rm -rf without --one-file-system" sh -c "! grep -E '^sudo rm -rf ' '$REPO/BUILDING.md' | grep -q -v -e --one-file-system"

# --- lib ----------------------------------------------------------------------
cat > "$T/lib-run.sh" <<EOF
. "$CI/lib.sh"
case \$1 in
dv) version_of "$REPO/device/testing/device-amazon-biscuit" ;;
kv) version_of "$REPO/device/testing/linux-amazon-biscuit" ;;
fx) version_of "\$2" ;;
run) run touch "\$2" ;;
uint) is_uint "\$2" ;;
proof) proof_values "\$2" "\$3" ;;
esac
EOF
lib() { $SH "$T/lib-run.sh" "$@"; }
check "version_of: the device package is $DV" [ "$(lib dv)" = "$DV" ]
check "version_of: the kernel package is $KV" [ "$(lib kv)" = "$KV" ]
check "version_of: the device version has the 6-rN shape" sh -c "echo '$DV' | grep -q -x -E '6-r[0-9]+'"
check "version_of: the kernel version has the 7.3.N-rN shape" sh -c "echo '$KV' | grep -q -x -E '7\.3\.[0-9]+-r[0-9]+'"
mkdir -p "$T/fx1" "$T/fx2" "$T/fx3"
printf 'pkgname=x\npkgver="1.2.3"\npkgrel=4 # four\n' > "$T/fx1/APKBUILD"
printf "pkgver='5'\npkgrel=0\npkgver=9\n" > "$T/fx2/APKBUILD"
printf 'pkgver=$(touch %s/evaluated)\npkgrel=$(touch %s/evaluated)\n' "$T" "$T" > "$T/fx3/APKBUILD"
check "version_of: quotes and a comment" [ "$(lib fx "$T/fx1")" = 1.2.3-r4 ]
check "version_of: the first pkgver line" [ "$(lib fx "$T/fx2")" = 5-r0 ]
check "version_of: no pkgrel number is refused" sh -c "! $SH '$T/lib-run.sh' fx '$T/fx3' >/dev/null 2>&1"
check "version_of: an APKBUILD's code is never run" [ ! -e "$T/evaluated" ]
check "run: runs the command" sh -c "$SH '$T/lib-run.sh' run '$T/ran-it' && [ -e '$T/ran-it' ]"
check "run: dry run prints it and runs nothing" sh -c "[ \"\$(BUILD_DRY_RUN=1 $SH '$T/lib-run.sh' run '$T/not-it')\" = '+ touch $T/not-it' ] && [ ! -e '$T/not-it' ]"
check "is_uint: 1001" lib uint 1001
for v in "" -1 1a " 1" 0x10; do
	check "is_uint: refuses '$v'" sh -c "! $SH '$T/lib-run.sh' uint '$v'"
done
mkdir -p "$T/pstub"
printf '#!/bin/sh\n[ "$1" = -un ] && echo acct-one && exit 0\nexec /usr/bin/id "$@"\n' > "$T/pstub/id"
printf '#!/bin/sh\ncase $1 in -f) echo host-one.example.test ;; -I) echo "192.0.2.7 127.0.0.1 2001:db8::7 " ;; *) echo host-one.example.test ;; esac\n' > "$T/pstub/hostname"
printf '#!/bin/sh\necho "2: eth0    inet 192.0.2.8/24 brd 192.0.2.255 scope global eth0"\necho "1: lo    inet6 ::1/128 scope host"\n' > "$T/pstub/ip"
chmod +x "$T/pstub/id" "$T/pstub/hostname" "$T/pstub/ip"
# Under /bin/sh, not the shell under test: BusyBox's own id and hostname win over
# stand-ins in PATH, and proof_values runs where build.sh does, under the build
# host's sh.
# BUILD_ROOT given through a link: both the path as given and the resolved one.
mkdir -p "$T/realroot"
ln -s "$T/realroot" "$T/linkroot"
REALROOT=$(cd "$T/realroot" && pwd -P)
PATH="$T/pstub:$PATH" HOME=/home/acct-one /bin/sh "$T/lib-run.sh" proof sentinel-x "$T/linkroot" > "$T/proof.out"
pv() { grep -q -x -F "$(printf '%s\t%s' "$1" "$2")" "$T/proof.out"; }
check "proof_values: the build folder as given" pv root "$T/linkroot"
check "proof_values: the build folder, its link resolved" pv root "$REALROOT"
check "proof_values: the home path" pv home /home/acct-one
check "proof_values: the account" pv user acct-one
check "proof_values: the short host name" pv host host-one
check "proof_values: the full host name" pv fqdn host-one.example.test
check "proof_values: both addresses" sh -c "grep -q -x -F \"\$(printf 'addr\t192.0.2.7')\" '$T/proof.out' && grep -q -x -F \"\$(printf 'addr\t192.0.2.8')\" '$T/proof.out' && grep -q -x -F \"\$(printf 'addr\t2001:db8::7')\" '$T/proof.out'"
check "proof_values: no IPv4 loopback address" sh -c "! grep -q -F 127.0.0.1 '$T/proof.out'"
check "proof_values: no IPv6 loopback address" sh -c "! grep -q -x -F \"\$(printf 'addr	::1')\" '$T/proof.out'"
check "proof_values: the sentinel" pv sentinel sentinel-x
check "proof_values: every line is KIND<tab>VALUE, none twice" sh -c "awk -F '\t' 'NF != 2 || \$2 == \"\" || seen[\$0]++ { bad = 1 } END { exit bad }' '$T/proof.out'"

# --- compare-apks.py ----------------------------------------------------------
if command -v python3 >/dev/null 2>&1; then
	python3 -I - "$T/apks" <<'EOF'
import gzip, io, os, sys, tarfile
base = sys.argv[1]

def member(t, name, data, mode=0o644, mtime=0):
    i = tarfile.TarInfo(name)
    i.size, i.mode, i.mtime = len(data), mode, mtime
    t.addfile(i, io.BytesIO(data))

def apk(path, name, ver, files, builddate, sig, mtime):
    out = b""
    for part in ("sig", "ctl", "data"):
        b = io.BytesIO()
        with tarfile.open(fileobj=b, mode="w", format=tarfile.GNU_FORMAT) as t:
            if part == "sig":
                member(t, ".SIGN.RSA.key-%s.rsa.pub" % sig, sig.encode() * 64)
            elif part == "ctl":
                member(t, ".PKGINFO", ("pkgname = %s\npkgver = %s\nbuilddate = %d\ndatahash = %s\nsize = 10\narch = aarch64\n"
                                       % (name, ver, builddate, sig * 8)).encode())
                member(t, ".post-upgrade", b"#!/bin/sh\nexit 0\n", 0o755)
            else:
                for p, (data, mode) in files.items():
                    member(t, p, data, mode, mtime)
        out += gzip.compress(b.getvalue(), mtime=builddate)
    with open(path, "wb") as f:
        f.write(out)

def vmlinuz(banner):
    return b"\x00" * 64 + gzip.compress(b"\x00junk " + banner + b"\x00more", mtime=0)

def tree(variant):
    files = {"usr/bin/tool": (b"tool v1\n", 0o755), "etc/conf": (b"a=1\n", 0o644)}
    kern = {"boot/vmlinuz": (vmlinuz(b"Linux version 7.3.7 (pmos@postmarketos) (gcc) #251"), 0o644)}
    if variant == "content":
        files["etc/conf"] = (b"a=2\n", 0o644)
    if variant == "mode":
        files["usr/bin/tool"] = (b"tool v1\n", 0o700)
    if variant == "banner":
        kern = {"boot/vmlinuz": (vmlinuz(b"Linux version 7.3.7 (someone@elsewhere) (gcc) #251"), 0o644)}
    if variant == "addfile":
        files["usr/bin/only-here"] = (b"only here", 0o755)
    if variant == "dropfile":
        del files["etc/conf"]
    return files, kern

for d, variant, date, sig, mtime in (("a", "", 1000, "a", 5), ("same", "", 2000, "b", 9),
                                      ("content", "content", 2000, "b", 9), ("mode", "mode", 2000, "b", 9),
                                      ("banner", "banner", 2000, "b", 9), ("version", "version", 2000, "b", 9),
                                      ("extra", "extra", 2000, "b", 9), ("dup", "dup", 2000, "b", 9),
                                      ("addfile", "addfile", 2000, "b", 9), ("dropfile", "dropfile", 2000, "b", 9)):
    os.makedirs(os.path.join(base, d))
    files, kern = tree(variant)
    ver = "6-r2" if variant == "version" else "6-r1"
    apk(os.path.join(base, d, "dev-%s.apk" % ver), "dev", ver, files, date, sig, mtime)
    apk(os.path.join(base, d, "kern-7.3.7-r250.apk"), "kern", "7.3.7-r250", kern, date, sig, mtime)
    if variant == "extra":
        apk(os.path.join(base, d, "more-1-r0.apk"), "more", "1-r0", {"x": (b"x", 0o644)}, date, sig, mtime)
    if variant == "dup":
        # The same package's older version beside the equal one, different:
        # file name order puts it first.
        apk(os.path.join(base, d, "dev-6-r0.apk"), "dev", "6-r0", tree("content")[0], date, sig, mtime)
EOF
	cmpa() {
		_b=$1
		shift
		python3 -I "$CI/compare-apks.py" "$T/apks/a" "$T/apks/$_b" "$@" > "$T/cmp.out" 2>&1
		RC=$?
	}
	cmpa same
	check "compare-apks: build time, file times and signature apart: same" rc_is 0
	cmpa content
	check "compare-apks: a file's content differs: exit 1" rc_is 1
	check "compare-apks: names the package file and the path" has "$T/cmp.out" "dev-6-r1.apk: etc/conf: content differs"
	cmpa content --allow-differ 'dev:etc/*'
	check "compare-apks: an allowed content difference: exit 0" rc_is 0
	check "compare-apks: an allowed difference is still listed" has "$T/cmp.out" "allowed: dev-6-r1.apk: etc/conf: content differs"
	cmpa mode --allow-differ 'dev:*'
	check "compare-apks: a mode difference, never allowed: exit 1" rc_is 1
	cmpa banner
	check "compare-apks: another kernel banner: exit 1" rc_is 1
	check "compare-apks: says the banner differs" has "$T/cmp.out" "kern-7.3.7-r250.apk: kernel banner differs"
	cmpa version
	check "compare-apks: another version: exit 1" rc_is 1
	cmpa extra
	check "compare-apks: a package in one folder only: exit 1" rc_is 1
	cmpa dup
	check "compare-apks: a second, different version of a package in one folder: exit 1" rc_is 1
	check "compare-apks: names that file as in one folder only" has "$T/cmp.out" "dev-6-r0.apk: only in $T/apks/dup"
	check "compare-apks: the equal version is compared too, with no difference" sh -c "grep -q -F 'DIFFERENT (2 package files in both, 1 differences' '$T/cmp.out' && ! grep -q -F 'dev-6-r1.apk:' '$T/cmp.out'"
	cmpa addfile
	check "compare-apks: a file in B's package only: exit 1" rc_is 1
	check "compare-apks: names that file and the folder" has "$T/cmp.out" "dev-6-r1.apk: usr/bin/only-here only in $T/apks/addfile"
	cmpa dropfile
	check "compare-apks: a file in A's package only: exit 1" rc_is 1
	check "compare-apks: names that file and the folder" has "$T/cmp.out" "dev-6-r1.apk: etc/conf only in $T/apks/a"
	python3 -I "$CI/compare-apks.py" "$T/apks/a" "$T/apks/none" > "$T/cmp.out" 2>&1
	RC=$?
	check "compare-apks: no such folder: exit 2" rc_is 2
else
	echo "SKIP: no python3 on this host: the compare-apks cases did not run"
fi

echo "$NCHECK checks, $( [ $FAILED = 0 ] && echo 'all passed' || echo 'SOME FAILED')"
exit $FAILED
