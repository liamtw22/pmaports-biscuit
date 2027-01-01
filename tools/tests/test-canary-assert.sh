#!/bin/sh
# Host test of the canary's assertions (tools/canary, v1.1): every assert-*.sh
# against a fixture tree, one case that passes and one that fails each (and
# more where the check has more than one way to fail). Not packaged.
#
#     dash tools/tests/test-canary-assert.sh dash
#     busybox sh tools/tests/test-canary-assert.sh "busybox sh"
#
# The argument is the shell the canary's scripts are run by (default sh). With
# "busybox sh" the helper tools the scripts call (od, tr, grep, sed, awk, dd,
# gzip, sort, ...) are busybox's own applets too: a folder of links to them is
# put first in PATH. Needs a Linux host (or WSL) with python3; installs
# nothing; makes no network connection; refuses to run as root; never runs
# sudo. Runs in a temporary folder, $TMPDIR or /tmp; prefer /dev/shm in WSL.
#
# What is checked (the chroot, qemu, the real apk and the network belong to
# run.sh and are VM-only; here every input is a fixture):
#   1 startup       both files gzip and whole, the second holds init_2nd.sh
#   2 boot-image    the image the real `biscuit-boot-update build` writes
#                   passes; each broken header or command line fails
#   3 boot-deploy   provided, and nothing on offer above the installed version,
#                   unless only the port's own feed offers it (CANARY_OURS_FEEDS)
#   4 imports       each module and library of the list loads (a python stand-in)
#   5 libs          unresolved-library lines in a ldd text, and the file count
#   6 bluealsa-options  options and commands parsed from fixture scripts against
#                   fixture help texts
#   7 apk-new       an .apk-new of a port-owned file fails, another package's not
#   8 python-minor  python3 --version against python3~X.Y in the depends
#  10 no-pyc        a .pyc added by the import that no package owns
#  11 notes         the filter's leftovers; today's CHANGELOG section fails
#  12 audit         lines beyond the known-noise list (X wpa_cli.sh), exit status
# Prints PASS or FAIL per check; exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
CANARY=${CANARY_DIR:-$HERE/../canary}
BOOTUPD=$HERE/../../device/testing/device-amazon-biscuit/biscuit-boot-update
[ -f "$CANARY/lib.sh" ] || { echo "no $CANARY/lib.sh" >&2; exit 2; }
[ "$(id -u)" = 0 ] && { echo "refusing to run as root" >&2; exit 2; }
command -v python3 >/dev/null 2>&1 || { echo "python3 is needed" >&2; exit 2; }
SH=${1:-sh}

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
trap 'exit 130' INT TERM

case "$SH" in
busybox*)
	# The applets the canary scripts use, taken from busybox itself.
	mkdir "$T/bb"
	for a in awk basename cat cut dd dirname env find grep gzip head mktemp od rm sed sort tail tr uniq wc timeout; do
		busybox --list | grep -qx "$a" && ln -s "$(command -v busybox)" "$T/bb/$a"
	done
	PATH=$T/bb:$PATH ;;
esac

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
		# what the last assertion printed, to see why
		[ ! -f "$T/out" ] || sed 's/^/      | /' "$T/out"
		[ ! -s "$T/err" ] || sed 's/^/      ! /' "$T/err"
	fi
}

# run_a NAME ARGS...: runs assert-NAME.sh; RC is its exit status, $T/out its output.
run_a() {
	_n=$1
	shift
	# shellcheck disable=SC2086
	$SH "$CANARY/assert-$_n.sh" "$@" > "$T/out" 2> "$T/err"
	RC=$?
}
last_is() { [ "$(tail -n 1 "$T/out")" = "$1" ]; }
last_starts() { case "$(tail -n 1 "$T/out")" in "$1"*) true ;; *) false ;; esac; }
has_text() { grep -q -F -e "$1" "$T/out"; }
# passes DESC NAME ARGS...: exit 0 and the last line PASS NAME-in-output.
passes() {
	_d=$1
	shift
	run_a "$@"
	check "$_d" sh -c "[ $RC = 0 ] && tail -n 1 '$T/out' | grep -q '^PASS '"
}
# fails DESC TEXT NAME ARGS...: exit 1, the last line FAIL, TEXT in the output.
fails() {
	_d=$1
	_t=$2
	shift 2
	run_a "$@"
	check "$_d" sh -c "[ $RC = 1 ] && tail -n 1 '$T/out' | grep -q '^FAIL ' && grep -q -F -e '$_t' '$T/out'"
}
# errors DESC NAME ARGS...: exit 2 (bad usage or a missing input), nothing on stdout.
errors() {
	_d=$1
	shift
	run_a "$@"
	check "$_d" sh -c "[ $RC = 2 ] && [ ! -s '$T/out' ] && [ -s '$T/err' ]"
}

# --- the fixture maker ---------------------------------------------------------
cat > "$T/mk.py" <<'PY'
import gzip, importlib.machinery, importlib.util, io, os, struct, sys

def load_tool(path):
    loader = importlib.machinery.SourceFileLoader("bootupd", path)
    spec = importlib.util.spec_from_loader("bootupd", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod

def newc(names):
    """A newc archive with these file names (empty files), via the tool's own writer."""
    m = load_tool(sys.argv[2])
    c = m.Newc()
    for n in names:
        c.entry(n, 0o100755, b"#!/bin/sh\n")
    c.entry("TRAILER!!!", 0)
    return c.buf.getvalue()

def write(path, data):
    with open(path, "wb") as f:
        f.write(data)

def boot_img(cmd, ramdisk, kernel_magic=0x58881688, tag=b"KERNEL", page=2048):
    kernel = struct.pack("<II", kernel_magic, 64) + tag + b"\0" * 2 + b"K" * 112
    pad = lambda b: b + b"\0" * ((-len(b)) % 2048)
    head = bytearray(2048)
    head[0:8] = b"ANDROID!"
    struct.pack_into("<I", head, 8, len(kernel))
    struct.pack_into("<I", head, 16, len(ramdisk))
    struct.pack_into("<I", head, 36, page)
    head[64:64 + len(cmd)] = cmd
    return bytes(head) + pad(kernel) + pad(ramdisk)

what = sys.argv[1]
if what == "gz":                  # gz OUT NAME... : gzipped newc archive
    write(sys.argv[3], gzip.compress(newc(sys.argv[4:])))
elif what == "cut":               # cut IN OUT : the first half of a file
    d = open(sys.argv[3], "rb").read()
    write(sys.argv[4], d[:len(d) // 2])
elif what == "source":            # source OUT BOOTOPT : a boot.img as mkinitfs leaves it
    ram = gzip.compress(newc(["init"]))
    cmd = b"console=tty0 quiet bootopt=" + sys.argv[4].encode() + b" rootwait"
    write(sys.argv[3], boot_img(cmd, ram))
elif what == "built":             # built OUT SRC : what `biscuit-boot-update build` writes
    m = load_tool(sys.argv[2])
    store = os.path.join(os.path.dirname(sys.argv[3]), "fw")
    for src, _dest in m.FIRMWARE:
        p = os.path.join(store, src)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        write(p, b"firmware " + src.encode())
    image, n = m.build(sys.argv[4], firmware_store=store)
    assert n == 3, n
    write(sys.argv[3], image)
elif what == "patch":             # patch IN OUT OFFSET HEX : overwrite bytes
    d = bytearray(open(sys.argv[3], "rb").read())
    off = int(sys.argv[5])
    b = bytes.fromhex(sys.argv[6])
    d[off:off + len(b)] = b
    write(sys.argv[4], bytes(d))
PY
mk() { python3 -I -B "$T/mk.py" "$1" "$BOOTUPD" "$2" "$3" "$4" "$5"; }
mkgz() { _o=$1; shift; python3 -I -B "$T/mk.py" gz "$BOOTUPD" "$_o" "$@"; }

# === 1 startup ===============================================================
B=$T/boot
mkdir -p "$B"
mkgz "$B/initramfs" init
mkgz "$B/initramfs-extra" init_2nd.sh etc/fstab
passes "startup: two whole gzip files, init_2nd.sh in the second" startup "$B"

B2=$T/boot2
mkdir -p "$B2"
mkgz "$B2/initramfs" init
mkgz "$B2/initramfs-extra" ./init_2nd.sh
passes "startup: init_2nd.sh named with ./ in front passes" startup "$B2"

B3=$T/boot3
mkdir -p "$B3"
mkgz "$B3/initramfs" init
mkgz "$B3/initramfs-extra" etc/init_2nd.sh.d/x usr/bin/not_init_2nd.sh
fails "startup: a second file without init_2nd.sh fails" "no init_2nd.sh" startup "$B3"

B4=$T/boot4
mkdir -p "$B4"
mkgz "$B4/initramfs" init
printf 'not gzip at all\n' > "$B4/initramfs-extra"
fails "startup: a second file that is not gzip fails" "initramfs-extra is not gzip" startup "$B4"

B5=$T/boot5
mkdir -p "$B5"
mkgz "$B5/initramfs-whole" init
python3 -I -B "$T/mk.py" cut "$BOOTUPD" "$B5/initramfs-whole" "$B5/initramfs"
mkgz "$B5/initramfs-extra" init_2nd.sh
fails "startup: a first file cut short fails" "initramfs is cut short" startup "$B5"

B6=$T/boot6
mkdir -p "$B6"
mkgz "$B6/initramfs" init
fails "startup: a missing second file fails" "initramfs-extra is missing" startup "$B6"

B7=$T/boot7
mkdir -p "$B7"
: > "$B7/initramfs"
: > "$B7/initramfs-extra"
fails "startup: two empty files fail, twice" "(2 problem(s))" startup "$B7"
errors "startup: no argument is a usage error" startup
errors "startup: a folder that is not there is an error" startup "$T/nothing"

# === 2 boot-image ============================================================
mk source "$T/src.img" "64S3,32N2,32N2"
mk built "$T/good.img" "$T/src.img"
passes "boot-image: what the real biscuit-boot-update build writes passes" boot-image "$T/good.img"
fails "boot-image: the source image, still 32-bit, fails" "bootopt" boot-image "$T/src.img"

mk source "$T/src2.img" "64S3,32N2,64N2"
passes "boot-image: bootopt already 64-bit in the source passes" boot-image "$T/src2.img"

# 41 4e 44 52 4f 49 44 21 is ANDROID!; break its first byte.
mk patch "$T/good.img" "$T/nomagic.img" 0 "00"
fails "boot-image: no ANDROID! header fails" "no ANDROID! header" boot-image "$T/nomagic.img"
mk patch "$T/good.img" "$T/nomtk.img" 2048 "00000000"
fails "boot-image: no 88 16 88 58 at the kernel fails" "88 16 88 58" boot-image "$T/nomtk.img"
mk patch "$T/good.img" "$T/nokernel.img" 2056 "4b45524e4500"
fails "boot-image: no KERNEL word fails" "KERNEL" boot-image "$T/nokernel.img"
mk patch "$T/good.img" "$T/page.img" 36 "00100000"
fails "boot-image: a 4096 page size fails" "page size" boot-image "$T/page.img"
head -c 3000 "$T/good.img" > "$T/short.img"
fails "boot-image: an image under 4096 bytes fails" "too short" boot-image "$T/short.img"
: > "$T/empty.img"
fails "boot-image: an empty image fails" "too short" boot-image "$T/empty.img"
errors "boot-image: a missing image is an error" boot-image "$T/nothing.img"
errors "boot-image: no argument is a usage error" boot-image

# === 3 boot-deploy ===========================================================
cat > "$T/vercmp" <<'EOF'
#!/bin/sh
# a stand-in for `apk version -t A B`: compares the dotted numbers, then -rN
a=$1; b=$2
key() { echo "$1" | sed -e 's/-r/./' | awk -F. '{ printf "%05d%05d%05d%05d\n", $1, $2, $3, $4 }'; }
ka=$(key "$a"); kb=$(key "$b")
if [ "$ka" = "$kb" ]; then echo =; elif [ "$ka" \> "$kb" ]; then echo '>'; else echo '<'; fi
EOF
chmod +x "$T/vercmp"
echo boot-deploy > "$T/prov"
: > "$T/prov-none"
cat > "$T/pol-ok" <<'EOF'
boot-deploy policy:
  0.24.0-r1:
    https://mirror.example/alpine/edge/main
  0.25.0-r10:
    lib/apk/db/installed
    https://feed.example/edge
  0.25.0-r0:
    https://mirror.example/alpine/edge/main
EOF
cat > "$T/pol-out" <<'EOF'
boot-deploy policy:
  0.25.0-r10:
    lib/apk/db/installed
  0.26.0-r0:
    https://mirror.example/alpine/edge/main
EOF
cat > "$T/pol-same" <<'EOF'
boot-deploy policy:
  0.25.0-r10:
    lib/apk/db/installed
    https://feed.example/edge
EOF
cat > "$T/pol-none" <<'EOF'
boot-deploy policy:
  0.25.0-r10:
    https://feed.example/edge
EOF
: > "$T/pol-empty"
CANARY_VERCMP=$T/vercmp
export CANARY_VERCMP
passes "boot-deploy: provided, older and equal versions on offer pass" boot-deploy "$T/prov" "$T/pol-ok"
passes "boot-deploy: only the installed version passes" boot-deploy "$T/prov" "$T/pol-same"
fails "boot-deploy: a newer version on offer fails" "0.26.0-r0 on offer is above the installed 0.25.0-r10" boot-deploy "$T/prov" "$T/pol-out"
fails "boot-deploy: nothing provides boot-deploy-mtk-dtb fails" "no installed package provides" boot-deploy "$T/prov-none" "$T/pol-ok"
fails "boot-deploy: no installed version in the policy fails" "0 installed versions" boot-deploy "$T/prov" "$T/pol-none"
fails "boot-deploy: an empty policy fails" "names no version" boot-deploy "$T/prov" "$T/pol-empty"
# 3c: a newer version from the port's own feed only ($CANARY_OURS_FEEDS) is the port's newer build that "Update" leaves to
# "Update all" (PK-B-R1 of the v1.1 packages round): a note. From that feed and a mirror, or with the variable unset, it fails.
cat > "$T/pol-ours" <<'EOF'
boot-deploy policy:
  0.25.0-r2:
    https://mirror.example/postmarketos/main
  0.25.0-r10:
    lib/apk/db/installed
  0.25.0-r11:
    /mnt/biscuit-apk/edge
EOF
cat > "$T/pol-ours-and-mirror" <<'EOF'
boot-deploy policy:
  0.25.0-r10:
    lib/apk/db/installed
  0.25.0-r11:
    https://feed.example/edge/
    https://mirror.example/postmarketos/main
EOF
cat > "$T/pol-ours-url" <<'EOF'
boot-deploy policy:
  0.25.0-r10:
    lib/apk/db/installed
    https://feed.example/edge/
  0.25.0-r11:
    https://feed.example/edge/
EOF
CANARY_OURS_FEEDS="/mnt/biscuit-apk/edge https://feed.example/edge"
export CANARY_OURS_FEEDS
passes "boot-deploy: a newer version from the port's own feed only passes" boot-deploy "$T/prov" "$T/pol-ours"
check "boot-deploy: ... and says so in a note" grep -q "0.25.0-r11, on the port's own feed only, is above the installed 0.25.0-r10" "$T/out"
passes "boot-deploy: the feed named with and without a trailing / is the same" boot-deploy "$T/prov" "$T/pol-ours-url"
fails "boot-deploy: a newer version from the port's feed and a mirror fails" "0.25.0-r11 on offer is above the installed 0.25.0-r10" boot-deploy "$T/prov" "$T/pol-ours-and-mirror"
fails "boot-deploy: the port's feed named does not let a mirror's newer version pass" "0.26.0-r0 on offer is above the installed 0.25.0-r10" boot-deploy "$T/prov" "$T/pol-out"
CANARY_OURS_FEEDS="https://other.example/edge"
fails "boot-deploy: a newer version from a feed that is not the port's fails" "0.25.0-r11 on offer is above the installed 0.25.0-r10" boot-deploy "$T/prov" "$T/pol-ours"
unset CANARY_OURS_FEEDS
fails "boot-deploy: with CANARY_OURS_FEEDS unset, a newer version from the feed fails as before" "0.25.0-r11 on offer is above the installed 0.25.0-r10" boot-deploy "$T/prov" "$T/pol-ours"
CANARY_VERCMP=$T/nothing-here
fails "boot-deploy: a comparison that cannot run fails" "could not compare" boot-deploy "$T/prov" "$T/pol-ok"
unset CANARY_VERCMP
errors "boot-deploy: one argument is a usage error" boot-deploy "$T/prov"

# --- 3b: the compare when CANARY_VERCMP is not set (the CI job sets nothing) ----
# The canary's own compare (lib.sh, canary_vercmp) runs, and no apk is needed; a
# sudo/apk on the PATH must not matter either, so the PATH holds a stand-in apk
# that fails if called.
mkdir -p "$T/noapk"
printf '#!/bin/sh\necho "apk was called" >&2\nexit 9\n' > "$T/noapk/apk"
chmod +x "$T/noapk/apk"
vc() { sh -c ". '$CANARY/lib.sh'; canary_vercmp \"\$1\" \"\$2\"" vc "$1" "$2"; }
vc_is() { [ "$(vc "$2" "$3")" = "$1" ]; }
check "vercmp: 0.25.0-r10 is above 0.25.0-r1 (the release counts as a number)" vc_is '>' 0.25.0-r10 0.25.0-r1
check "vercmp: 0.25.0-r1 is below 0.25.0-r10" vc_is '<' 0.25.0-r1 0.25.0-r10
check "vercmp: equal versions are =" vc_is '=' 0.25.0-r10 0.25.0-r10
check "vercmp: 0.26.0-r0 is above 0.25.0-r10" vc_is '>' 0.26.0-r0 0.25.0-r10
check "vercmp: 1.10 is above 1.9 (numbers, not text)" vc_is '>' 1.10 1.9
check "vercmp: 1.2 is below 1.2.1" vc_is '<' 1.2 1.2.1
check "vercmp: a letter makes it newer (1.2a above 1.2)" vc_is '>' 1.2a 1.2
check "vercmp: _rc is below the release, _p above it" sh -c ". '$CANARY/lib.sh'; [ \"\$(canary_vercmp 1.0_rc1 1.0)\" = '<' ] && [ \"\$(canary_vercmp 1.0_p1 1.0)\" = '>' ] && [ \"\$(canary_vercmp 1.0_alpha2 1.0_beta1)\" = '<' ] && [ \"\$(canary_vercmp 1.0_rc2 1.0_rc10)\" = '<' ]"
check "vercmp: a missing -r is -r0" vc_is '=' 0.25.0 0.25.0-r0
unset CANARY_VERCMP
_P=$PATH
PATH=$T/noapk:$PATH
passes "boot-deploy: with CANARY_VERCMP unset, older and equal versions on offer pass" boot-deploy "$T/prov" "$T/pol-ok"
passes "boot-deploy: with CANARY_VERCMP unset, only the installed version passes" boot-deploy "$T/prov" "$T/pol-same"
fails "boot-deploy: with CANARY_VERCMP unset, a newer version on offer (a downgrade) still fails" "0.26.0-r0 on offer is above the installed 0.25.0-r10" boot-deploy "$T/prov" "$T/pol-out"
cat > "$T/pol-rel" <<'EOF'
boot-deploy policy:
  0.25.0-r11:
    https://mirror.example/alpine/edge/main
  0.25.0-r10:
    lib/apk/db/installed
EOF
fails "boot-deploy: with CANARY_VERCMP unset, a higher pkgrel on offer fails" "0.25.0-r11 on offer is above the installed 0.25.0-r10" boot-deploy "$T/prov" "$T/pol-rel"
check "boot-deploy: with CANARY_VERCMP unset, apk was not called" sh -c "! grep -q 'apk was called' '$T/err'"
PATH=$_P

# === 4 imports ==============================================================
# A python stand-in: `PY -I -B -c CODE ARG` exits 1 for the module "badmod", for the
# library "libgone.so", and for "needsenv" unless LD_LIBRARY_PATH is set.
cat > "$T/py" <<'EOF'
#!/bin/sh
[ "$1" = -I ] && [ "$2" = -B ] && [ "$3" = -c ] || exit 3
case "$5" in
badmod|libgone.so) exit 1 ;;
needsenv) [ -n "${LD_LIBRARY_PATH:-}" ] || exit 1 ;;
esac
echo "$5" >> "$T_PYLOG"
exit 0
EOF
chmod +x "$T/py"
T_PYLOG=$T/pylog
export T_PYLOG
cat > "$T/runner" <<'EOF'
#!/bin/sh
echo run >> "$T_RUNLOG"
exec "$@"
EOF
chmod +x "$T/runner"
T_RUNLOG=$T/runlog
export T_RUNLOG
cat > "$T/list-ok" <<EOF
# a comment, and an empty line follows

import $T/py av numpy aiohttp
ctypes $T/py libmpv.so.2
env LD_LIBRARY_PATH=/x:/y
import $T/py needsenv
env
import $T/py numpy
EOF
: > "$T/pylog"
passes "imports: every module and library loads" imports "$T/list-ok"
check "imports: each item was tried by its own process" sh -c "[ \$(wc -l < '$T/pylog') = 6 ] && grep -qx libmpv.so.2 '$T/pylog'"
rm -f "$T/runlog"
CANARY_RUN=$T/runner
export CANARY_RUN
passes "imports: the commands go through CANARY_RUN" imports "$T/list-ok"
unset CANARY_RUN
check "imports: CANARY_RUN was used for every item" sh -c "[ \$(wc -l < '$T/runlog') = 6 ]"
printf 'import %s/py av badmod numpy\n' "$T" > "$T/list-bad1"
fails "imports: a module that does not import fails" "import badmod failed" imports "$T/list-bad1"
printf 'ctypes %s/py libmpv.so.2 libgone.so\n' "$T" > "$T/list-bad2"
fails "imports: a library that does not load fails" "ctypes libgone.so failed" imports "$T/list-bad2"
printf 'import %s/py needsenv\n' "$T" > "$T/list-bad3"
fails "imports: without the env line a module that needs it fails" "import needsenv failed" imports "$T/list-bad3"
printf 'env LD_LIBRARY_PATH=/x\nimport %s/py needsenv\nenv\nimport %s/py needsenv\n' "$T" "$T" > "$T/list-bad4"
fails "imports: a bare env line clears the variables" "(1 problem(s))" imports "$T/list-bad4"
printf 'import %s/nopython av\n' "$T" > "$T/list-bad5"
fails "imports: a python that is not there fails" "import av failed" imports "$T/list-bad5"
printf 'frobnicate x y\n' > "$T/list-bad6"
fails "imports: an unknown instruction fails" "the list has a line that starts with" imports "$T/list-bad6"
printf '# nothing\n' > "$T/list-empty"
fails "imports: a list that names nothing fails" "names nothing" imports "$T/list-empty"
errors "imports: a list that is not there is an error" imports "$T/nothing"
shipped_list_ok() {
	_l=$CANARY/imports.list
	_x=$(grep -v -E '^(#|$|import /usr/lib/[a-z-]+/bin/python |ctypes /usr/lib/[a-z-]+/bin/python |env( [A-Z_]+=[^ ]+)?$)' "$_l")
	[ -z "$_x" ] || return 1
	grep -q '^ctypes .*libmpv.so.2' "$_l" || return 1
	for m in pulsectl_asyncio noise cryptography; do
		grep -q "^import /usr/lib/linux-voice-assistant/bin/python .* $m" "$_l" || return 1
	done
}
check "imports: the shipped list has only valid lines, libmpv and the v2.0.0 voice imports" shipped_list_ok

# === 5 libs ==================================================================
printf '\tlibc.musl-aarch64.so.1 => /lib/ld-musl-aarch64.so.1 (0x1)\n\tlibsbc.so.1 => /usr/lib/libsbc.so.1 (0x2)\nchecked 2\n' > "$T/ldd-ok"
passes "libs: every library resolves" libs "$T/ldd-ok"
printf '\tlibsbc.so.1 => /usr/lib/libsbc.so.1 (0x2)\nError loading shared library libspeexdsp.so.1: No such file or directory (needed by /usr/bin/biscuit-dsp)\nchecked 2\n' > "$T/ldd-bad"
fails "libs: a library musl cannot find fails" "1 unresolved line(s)" libs "$T/ldd-bad"
printf '\tlibfoo.so.3 => not found\nchecked 1\n' > "$T/ldd-bad2"
fails "libs: a 'not found' line fails" "1 unresolved line(s)" libs "$T/ldd-bad2"
printf 'Error relocating /usr/bin/x: foo: symbol not found\nchecked 1\n' > "$T/ldd-bad3"
fails "libs: a symbol that is gone fails" "unresolved" libs "$T/ldd-bad3"
printf 'checked 0\n' > "$T/ldd-none"
fails "libs: no file checked fails" "no file was checked" libs "$T/ldd-none"
printf '\tlibsbc.so.1 => /usr/lib/libsbc.so.1 (0x2)\n' > "$T/ldd-nocount"
fails "libs: a text without the count line fails" "no file was checked" libs "$T/ldd-nocount"
errors "libs: a missing text is an error" libs "$T/nothing"
# musl's ldd on a Python extension module lists the C API as unresolved: the interpreter supplies it
cat > "$T/ldd-py" <<'EOF'
	libc.musl-aarch64.so.1 => /lib/ld-musl-aarch64.so.1 (0x1)
Error relocating /usr/lib/sendspin/lib/python3.15/site-packages/numpy/core/_x.cpython-315-aarch64-linux-musl.so: PyExc_ValueError: symbol not found
Error relocating /usr/lib/linux-voice-assistant/lib/python3.15/lib-dynload/_ssl.cpython-315-aarch64-linux-musl.so: _Py_Dealloc: symbol not found
checked 3
EOF
passes "libs: Python C-API relocations of extension modules are not a missing library" libs "$T/ldd-py"
check "libs: ... and are counted in a note" sh -c "grep -q '2 Python C-API relocation' '$T/out'"
cp "$T/ldd-py" "$T/ldd-py-bad"
printf 'Error loading shared library libgone.so.1: No such file or directory (needed by /usr/lib/linux-voice-assistant/lib/python3.15/site-packages/x/_y.cpython-315-aarch64-linux-musl.so)\n' >> "$T/ldd-py-bad"
fails "libs: ... but a library missing for an extension module still fails" "1 unresolved line(s)" libs "$T/ldd-py-bad"
cp "$T/ldd-py" "$T/ldd-py-sym"
printf 'Error relocating /usr/lib/sendspin/lib/python3.15/site-packages/x/_y.so: sodium_init: symbol not found\n' >> "$T/ldd-py-sym"
fails "libs: ... and an extension module's symbol that is not Python's still fails" "1 unresolved line(s)" libs "$T/ldd-py-sym"
cp "$T/ldd-py" "$T/ldd-py-bin"
printf 'Error relocating /usr/bin/biscuit-tool: PyFoo: symbol not found\n' >> "$T/ldd-py-bin"
fails "libs: ... and a Py symbol missing from a file outside site-packages and lib-dynload still fails" "1 unresolved line(s)" libs "$T/ldd-py-bin"

# === 6 bluealsa-options ======================================================
R=$T/root6
mkdir -p "$R/usr/bin" "$R/etc/init.d" "$R/usr/lib" "$R/help"
cat > "$R/usr/bin/btaudio.sh" <<'EOF'
#!/bin/sh
# bluealsad --not-an-option is only a comment
start-stop-daemon --start --background \
	--exec /usr/bin/bluealsa-aplay -- --pcm=default --volume=none
bluealsactl list-pcms 2>/dev/null | sort --unique
timeout 1 bluealsactl codec "$p" > /dev/null
EOF
cat > "$R/usr/lib/netcfg.py" <<'EOF'
def pcms():
    rc, out, _ = _run(["bluealsactl", "list-pcms"], timeout=8)
    _run(["bluealsactl", "monitor"])
    # bluealsactl bogus-comment
EOF
cat > "$R/etc/init.d/bluealsa-x" <<'EOF'
command=/usr/bin/bluealsad
command_args="--profile=a2dp-source --profile=a2dp-sink"
EOF
printf '\177ELF bluealsactl --binary-option\0\0' > "$R/usr/bin/native"
printf 'usr/bin/btaudio.sh\nusr/lib/netcfg.py\n/etc/init.d/bluealsa-x\nusr/bin/native\nusr/bin/gone\n' > "$R/list"
cat > "$R/help/bluealsa-aplay.txt" <<'EOF'
Usage: bluealsa-aplay [OPTION]... [BT-ADDR]...
  -h, --help          print this help and exit
  -D, --pcm=NAME      select PCM device to use
      --volume=TYPE   select volume control: none, software, auto
EOF
cat > "$R/help/bluealsactl.txt" <<'EOF'
Usage: bluealsactl [OPTION]... COMMAND [ARGS]...
Commands:
  list-pcms     list all PCMs
  codec         get or set the codec
  monitor       monitor
EOF
cat > "$R/help/bluealsad.txt" <<'EOF'
Usage: bluealsad [OPTION]...
  -p, --profile=NAME  enable profile
EOF
passes "bluealsa-options: every option and command is in the help" bluealsa-options "$R/help" "$R" "$R/list"
check "bluealsa-options: it found the options and the commands, and skipped comments, pipes and binaries" \
	sh -c "grep -q '5 distinct' '$T/out' || grep -q 'distinct use' '$T/out'"
R2=$T/root6b
cp -r "$R" "$R2"
sed -i '/--volume=TYPE/d' "$R2/help/bluealsa-aplay.txt"
fails "bluealsa-options: an option the help dropped fails" "bluealsa-aplay option --volume is not in its help" bluealsa-options "$R2/help" "$R2" "$R2/list"
cp -r "$R" "$T/root6c"
sed -i 's/^      --volume=TYPE/      --volume-x=TYPE/' "$T/root6c/help/bluealsa-aplay.txt"
fails "bluealsa-options: a longer option name in the help does not count" "--volume is not in its help" bluealsa-options "$T/root6c/help" "$T/root6c" "$T/root6c/list"
cp -r "$R" "$T/root6d"
sed -i '/monitor/d' "$T/root6d/help/bluealsactl.txt"
fails "bluealsa-options: a command the help dropped fails" "bluealsactl command monitor is not in its help" bluealsa-options "$T/root6d/help" "$T/root6d" "$T/root6d/list"
cp -r "$R" "$T/root6e"
rm "$T/root6e/help/bluealsad.txt"
fails "bluealsa-options: a tool in use with no help text fails" "bluealsad.txt is missing" bluealsa-options "$T/root6e/help" "$T/root6e" "$T/root6e/list"
cp -r "$R" "$T/root6f"
printf 'usr/bin/btaudio.sh\n' > "$T/root6f/list"
rm "$T/root6f/help/bluealsad.txt"
passes "bluealsa-options: a tool no script uses needs no help text" bluealsa-options "$T/root6f/help" "$T/root6f" "$T/root6f/list"
mkdir "$T/root6g"
printf 'echo hello
' > "$T/root6g/a.sh"
echo a.sh > "$T/root6g/list"
fails "bluealsa-options: no use found at all fails (the parser or the list is wrong)" "no use of any bluealsa tool" bluealsa-options "$R/help" "$T/root6g" "$T/root6g/list"
errors "bluealsa-options: two arguments are a usage error" bluealsa-options "$R/help" "$R"
# a tool's name used as a value or in a message is not a call (biscuit-btvolume.py lines 74-77 and 393)
mkdir -p "$T/root6h/usr/bin" "$T/root6h/help"
cat > "$T/root6h/usr/bin/vol.py" <<'EOF'
def bluealsactl():
    return (shutil.which("bluealsactl")
            or ("/usr/local/bin/bluealsactl"
                if os.access("/usr/local/bin/bluealsactl", os.X_OK) else None))
def go():
    log("bluealsactl not found; waiting for it")
    p = subprocess.Popen([ctl, "monitor"])  # bluealsactl monitor
    """One line of `bluealsactl monitor`."""
    _run(["bluealsactl", "volume", "x"] if a else ["bluealsactl", "list-pcms"])
EOF
printf 'usr/bin/vol.py\n' > "$T/root6h/list"
cat > "$T/root6h/help/bluealsactl.txt" <<'EOF'
Usage: bluealsactl [OPTION]... COMMAND [ARGS]...
  list-pcms   monitor   volume
EOF
passes "bluealsa-options: a keyword after the tool's name (else, not, if) is not a command" bluealsa-options "$T/root6h/help" "$T/root6h" "$T/root6h/list"
check "bluealsa-options: ... and the real commands are still read (monitor, volume, list-pcms)" sh -c "grep -q '3 distinct use' '$T/out'"
sed -i '/monitor/d' "$T/root6h/help/bluealsactl.txt"
printf '  list-pcms   volume\n' > "$T/root6h/help/bluealsactl.txt"
fails "bluealsa-options: ... and a real command missing from the help still fails" "bluealsactl command monitor is not in its help" bluealsa-options "$T/root6h/help" "$T/root6h" "$T/root6h/list"
printf '  monitor   volume\n' > "$T/root6h/help/bluealsactl.txt"
fails "bluealsa-options: ... and a real command (list-pcms) missing from the help fails" "bluealsactl command list-pcms is not in its help" bluealsa-options "$T/root6h/help" "$T/root6h" "$T/root6h/list"
# the port's own file
BTV=$HERE/../../device/testing/device-amazon-biscuit/biscuit-btvolume.py
if [ -f "$BTV" ]; then
	check "bluealsa-options: biscuit-btvolume.py yields only monitor as a command" sh -c "[ \"\$(awk -v tool=bluealsactl -f '$CANARY/bluealsa-uses.awk' '$BTV' | sort -u)\" = 'bluealsactl command monitor' ]"
fi

# === 7 apk-new ===============================================================
printf 'device-amazon-biscuit-6-r351 contains:\netc/biscuit/portal.conf\nusr/bin/biscuit-boot-update\ndevice-amazon-biscuit-voice-6-r351 contains:\nusr/lib/x.py\n' > "$T/owned"
: > "$T/new-none"
passes "apk-new: no .apk-new file passes" apk-new "$T/new-none" "$T/owned"
printf '/etc/ssh/sshd_config.apk-new\n' > "$T/new-other"
passes "apk-new: an .apk-new of another package is a note, not a failure" apk-new "$T/new-other" "$T/owned"
check "apk-new: ... and it is counted" has_text "1 .apk-new file(s) belong to other packages"
printf '/etc/ssh/sshd_config.apk-new\n/etc/biscuit/portal.conf.apk-new\netc/biscuit/portal.conf.apk-new\n' > "$T/new-mine"
fails "apk-new: an .apk-new of a file the port owns fails" "etc/biscuit/portal.conf" apk-new "$T/new-mine" "$T/owned"
check "apk-new: a path with or without the leading slash counts the same" has_text "2 file(s) of the port"
: > "$T/owned-empty"
passes "apk-new: with no owned list entries nothing is the port's" apk-new "$T/new-mine" "$T/owned-empty"
errors "apk-new: a missing list is an error" apk-new "$T/nothing" "$T/owned"

# === 8 python-minor ==========================================================
echo 'Python 3.14.10' > "$T/pyv"
printf 'device-amazon-biscuit-voice-6-r351 depends on:\npython3~3.14\nso:libc.musl-aarch64.so.1\ndevice-amazon-biscuit-sendspin-6-r351 depends on:\npython3~3.14\nso:libmpv.so.2\n' > "$T/deps"
passes "python-minor: the minor equals the one the apps depend on" python-minor "$T/pyv" "$T/deps"
echo 'Python 3.15.0' > "$T/pyv2"
fails "python-minor: a newer python3 fails" "python3 is 3.15, the apps depend on python3~3.14" python-minor "$T/pyv2" "$T/deps"
printf 'python3~3.14\npython3~3.13\n' > "$T/deps2"
fails "python-minor: two minors named fail" "2 different python3~ minors" python-minor "$T/pyv" "$T/deps2"
printf 'so:libc.musl-aarch64.so.1\n' > "$T/deps3"
fails "python-minor: no python3~ dependency fails" "no package depends on python3~X.Y" python-minor "$T/pyv" "$T/deps3"
echo 'sh: python3: not found' > "$T/pyv3"
fails "python-minor: no python version fails" "gave no version" python-minor "$T/pyv3" "$T/deps"
echo 'Python 3.14.0rc2' > "$T/pyv4"
passes "python-minor: a pre-release suffix is ignored" python-minor "$T/pyv4" "$T/deps"
errors "python-minor: one argument is a usage error" python-minor "$T/pyv"

# === 10 no-pyc ===============================================================
printf '/usr/lib/sendspin/lib/python3.15/site-packages/a/__pycache__/x.cpython-315.pyc\n' > "$T/pyc-before"
cat "$T/pyc-before" > "$T/pyc-after"
printf 'device-amazon-biscuit-sendspin-6-r351 contains:\nusr/lib/sendspin/lib/python3.15/site-packages/a/__pycache__/x.cpython-315.pyc\n' > "$T/pyc-owned"
passes "no-pyc: nothing new passes" no-pyc "$T/pyc-before" "$T/pyc-after" "$T/pyc-owned"
printf '/usr/lib/sendspin/lib/python3.15/site-packages/a/__pycache__/x.cpython-315.pyc\n/usr/lib/sendspin/lib/python3.15/site-packages/b/__pycache__/y.cpython-315.pyc\n' > "$T/pyc-after2"
fails "no-pyc: a .pyc written by the import fails" "1 .pyc file(s) written by the import" no-pyc "$T/pyc-before" "$T/pyc-after2" "$T/pyc-owned"
check "no-pyc: ... and it is named" has_text "site-packages/b/__pycache__/y.cpython-315.pyc"
: > "$T/pyc-empty"
fails "no-pyc: an empty list after the import fails" "hold no .pyc at all" no-pyc "$T/pyc-empty" "$T/pyc-empty" "$T/pyc-owned"
printf 'usr/lib/sendspin/lib/python3.15/site-packages/b/__pycache__/y.cpython-315.pyc\n' >> "$T/pyc-owned"
passes "no-pyc: a new .pyc that a package owns passes" no-pyc "$T/pyc-before" "$T/pyc-after2" "$T/pyc-owned"
# the before-list: a .pyc that was there before the import and is owned by no package is not the import's doing
printf 'usr/lib/sendspin/lib/python3.15/site-packages/c/__pycache__/z.cpython-315.pyc\n' > "$T/pyc-owned-c"
printf '/usr/lib/sendspin/lib/python3.15/site-packages/c/__pycache__/z.cpython-315.pyc\n' > "$T/pyc-before-c"
cp "$T/pyc-before-c" "$T/pyc-after-c"
printf 'device-amazon-biscuit-sendspin-6-r351 contains:\nusr/bin/x\n' > "$T/pyc-owned-none"
passes "no-pyc: a .pyc present before and after, owned by no package, passes" no-pyc "$T/pyc-before-c" "$T/pyc-after-c" "$T/pyc-owned-none"
printf '/usr/lib/sendspin/lib/python3.15/site-packages/c/__pycache__/z.cpython-315.pyc\n/usr/lib/sendspin/lib/python3.15/site-packages/d/__pycache__/w.cpython-315.pyc\n' > "$T/pyc-after-cd"
fails "no-pyc: ... and with one more written by the import, only that one fails" "1 .pyc file(s) written by the import" no-pyc "$T/pyc-before-c" "$T/pyc-after-cd" "$T/pyc-owned-none"
check "no-pyc: ... and it is the new one that is named, not the old one" sh -c "grep -q 'd/__pycache__/w.cpython-315.pyc' '$T/out' && ! grep -q 'c/__pycache__/z.cpython-315.pyc' '$T/out'"
errors "no-pyc: two arguments are a usage error" no-pyc "$T/pyc-before" "$T/pyc-after"

# === 11 notes ================================================================
cat > "$T/notes-ok.md" <<'EOF'
## v1.1 - Music Assistant follows the Echo's volume

Released 2026-12-20.

- **Music Assistant speaker.** A volume change made on the Echo now moves the slider.
- **Voice assistant.** Newer release.

### Known issues

- One thing.
EOF
mkdir "$T/feed" "$T/feed/notes"
cp "$T/notes-ok.md" "$T/feed/notes/v1.1.md"
passes "notes: a filtered notes file passes" notes "$T/feed/notes/v1.1.md"
passes "notes: ... and with the release name that matches its file name" notes "$T/feed/notes/v1.1.md" v1.1
fails "notes: ... a different release name fails" "not named v1.2.md" notes "$T/feed/notes/v1.1.md" v1.2
fails "notes: a notes file that is not there fails" "does not exist" notes "$T/feed/notes/v9.md"
: > "$T/notes-empty.md"
fails "notes: an empty file fails" "is empty" notes "$T/notes-empty.md"
printf '## v1.1\n\n<!-- release checklist -->\n\n- a bullet\n' > "$T/notes-comment.md"
fails "notes: an HTML comment left in fails" "HTML comment" notes "$T/notes-comment.md"
printf '## v1.1\n\n| | Version |\n|---|---|\n| core | 6-r350 |\n\n- a bullet\n' > "$T/notes-table.md"
fails "notes: the version table left in fails" "table row" notes "$T/notes-table.md"
printf '## v1.1 (draft) - x\n\n- a bullet\n' > "$T/notes-draft.md"
fails "notes: a draft heading fails" "(draft)" notes "$T/notes-draft.md"
printf '## v1.1 - x\n\nReleased 2026-MM-DD.\n\n- a bullet\n' > "$T/notes-date.md"
fails "notes: a placeholder date fails" "placeholder date" notes "$T/notes-date.md"
printf '## v1.1 - x\n\n- a bullet\n\n### Installing\n\n- unzip\n' > "$T/notes-sub.md"
fails "notes: a subsection the filter drops fails" "subsection the filter drops" notes "$T/notes-sub.md"
check "notes: ... and it is named" has_text "left in the notes: Installing"
# the allow-list is ci's: tools/ci/feed.sh keeps "Known issues" and drops every other ### part
for h in Updating Packages 'What the port does' 'Changes from r293' 'Known issues, more' 'known issues'; do
	printf '## v1.1 - x\n\n- a bullet\n\n### %s\n\n- text\n' "$h" > "$T/notes-h.md"
	fails "notes: a '### $h' part is not in the allow-list and fails" "subsection the filter drops" notes "$T/notes-h.md"
done
printf '## v1.1 - x\n\n- a bullet\n\n### Known issues  \n\n- text\n' > "$T/notes-ki.md"
passes "notes: '### Known issues' (trailing blanks cut) is the kept part and passes" notes "$T/notes-ki.md"
printf '## v1.1 - x\n\n- a bullet\n\n### Known issues\n\n- text\n\n### Installing\n\n- unzip\n\n### Packages\n\n- x\n' > "$T/notes-two.md"
fails "notes: the kept part beside two dropped ones still fails" "left in the notes: Installing;Packages" notes "$T/notes-two.md"
CANARY_NOTES_KEEP='Known issues|Installing'
export CANARY_NOTES_KEEP
passes "notes: the allow-list can be replaced (Installing now kept)" notes "$T/notes-sub.md"
unset CANARY_NOTES_KEEP
CANARY_NOTES_KEEP='Installing'
export CANARY_NOTES_KEEP
fails "notes: ... and with only Installing kept, Known issues fails" "left in the notes: Known issues" notes "$T/feed/notes/v1.1.md"
unset CANARY_NOTES_KEEP
check "notes: a #### or ##### line is not a ### part" sh -c "printf '## v1.1 - x\n\n- a bullet\n\n#### Deep\n\n- text\n' > '$T/notes-4.md' && $SH '$CANARY/assert-notes.sh' '$T/notes-4.md' > /dev/null"
printf '## v1.1 - x\n\nno bullets, only text\n' > "$T/notes-nobullet.md"
fails "notes: no bullet fails" "no bullet" notes "$T/notes-nobullet.md"
# The real CHANGELOG's v1.1 section, as it stands (a draft with a comment, a
# table and a placeholder date), is what the filter refuses: fed to the check
# unfiltered, it fails on all four.
awk '/^## v1\.1 /{p=1; print; next} /^## /{p=0} p' "$HERE/../../CHANGELOG.md" > "$T/notes-real.md"
check "notes: the CHANGELOG's v1.1 section was found" test -s "$T/notes-real.md"
if grep -q '(draft)' "$T/notes-real.md"; then
	fails "notes: today's CHANGELOG section unfiltered fails (draft, comment, table, date)" "(4 problem(s))" notes "$T/notes-real.md"
fi

# === 12 audit ================================================================
printf 'X etc/wpa_supplicant/wpa_cli.sh\naudit-exit 1\n' > "$T/audit-noise"
passes "audit: only the known noise passes" audit "$T/audit-noise"
printf 'audit-exit 0\n' > "$T/audit-none"
passes "audit: an audit that ran and found nothing passes" audit "$T/audit-none"
check "audit: ... and says the noise entry did not appear" has_text "1 known-noise entr(ies) did not appear"
: > "$T/audit-empty"
fails "audit: an empty file (the audit never ran) fails" "no exit status line" audit "$T/audit-empty"
printf 'X etc/wpa_supplicant/wpa_cli.sh\n' > "$T/audit-nostatus"
fails "audit: lines with no exit status line fail" "no exit status line" audit "$T/audit-nostatus"
printf 'audit-exit 2\n' > "$T/audit-rc2"
fails "audit: an exit status above 1 fails" "apk audit did not run (exit status 2)" audit "$T/audit-rc2"
printf 'audit-exit 127\n' > "$T/audit-rc127"
fails "audit: exit status 127 (no apk) fails" "exit status 127" audit "$T/audit-rc127"
printf 'audit-exit 0\nX etc/wpa_supplicant/wpa_cli.sh\n' > "$T/audit-notlast"
fails "audit: the status line must be the last line" "no exit status line" audit "$T/audit-notlast"
printf 'audit-exit x\n' > "$T/audit-rcx"
fails "audit: a status that is not a number fails" "no exit status line" audit "$T/audit-rcx"
printf 'X etc/wpa_supplicant/wpa_cli.sh\nU etc/biscuit/portal.conf\nA usr/lib/sendspin/x.pyc\naudit-exit 1\n' > "$T/audit-extra"
fails "audit: lines beyond the noise fail" "2 audit line(s) beyond the known noise (3 in all)" audit "$T/audit-extra"
check "audit: ... and they are named" has_text "U etc/biscuit/portal.conf"
printf 'D etc/wpa_supplicant/wpa_cli.sh\naudit-exit 1\n' > "$T/audit-letter"
fails "audit: the same path with another status letter is not noise" "1 audit line(s) beyond the known noise" audit "$T/audit-letter"
check "audit: ... and the line is named" has_text "D etc/wpa_supplicant/wpa_cli.sh"
printf 'A etc/wpa_supplicant/wpa_cli.sh\naudit-exit 1\n' > "$T/audit-letter-a"
fails "audit: an added wpa_cli.sh (A) is not noise either" "1 audit line(s) beyond" audit "$T/audit-letter-a"
printf 'U etc/wpa_supplicant/wpa_cli.sh\naudit-exit 1\n' > "$T/audit-letter-u"
fails "audit: a changed wpa_cli.sh (U) is not noise either" "1 audit line(s) beyond" audit "$T/audit-letter-u"
printf 'x etc/wpa_supplicant/wpa_cli.sh\naudit-exit 1\n' > "$T/audit-letter-lc"
fails "audit: a lower-case letter is not the same letter" "1 audit line(s) beyond" audit "$T/audit-letter-lc"
printf 'X /etc/wpa_supplicant/wpa_cli.sh\naudit-exit 1\n' > "$T/audit-slash"
passes "audit: a leading slash on the path does not matter" audit "$T/audit-slash"
printf 'etc/wpa_supplicant/wpa_cli.sh\naudit-exit 1\n' > "$T/audit-bare"
fails "audit: a line with no letter is not the noise line" "1 audit line(s) beyond" audit "$T/audit-bare"
printf 'D etc/wpa_supplicant/wpa_cli.sh\n' > "$T/noise-d"
passes "audit: a noise line with the other letter makes that line noise" audit "$T/audit-letter" "$T/noise-d"
fails "audit: ... and then the X line is not" "1 audit line(s) beyond" audit "$T/audit-noise" "$T/noise-d"
printf 'etc/wpa_supplicant/wpa_cli.sh\n' > "$T/noise-bare"
errors "audit: a noise line with no letter is a usage error" audit "$T/audit-noise" "$T/noise-bare"
check "audit: ... that says which file" grep -q 'noise-bare' "$T/err"
printf 'X etc/wpa_supplicant/wpa_cli.sh.bak\naudit-exit 1\n' > "$T/audit-near"
fails "audit: a path that only starts like the noise fails" "1 audit line(s)" audit "$T/audit-near"
printf '# nothing is noise\n' > "$T/noise-empty"
fails "audit: with an empty noise list the wpa_cli.sh line fails" "1 audit line(s)" audit "$T/audit-noise" "$T/noise-empty"
check "audit: the shipped noise list holds the X line for wpa_cli.sh and nothing else" sh -c "[ \"\$(grep -v -e '^#' -e '^\$' '$CANARY/known-noise.txt')\" = 'X etc/wpa_supplicant/wpa_cli.sh' ]"
errors "audit: a missing audit text is an error" audit "$T/nothing"

# === 13 collect.sh, run.sh and the pieces together =============================
# collect.sh in a made-up root, with stand-ins for apk, python3, the bluealsa
# tools, biscuit-boot-update and ldd first in PATH; then its output goes through
# the assertions as run.sh would send it.
FR=$T/fakeroot
BIN=$T/fakebin
mkdir -p "$FR/usr/bin" "$FR/usr/lib/sendspin/bin" "$FR/usr/lib/sendspin/lib/py" "$FR/etc" "$BIN"
printf '\177ELF\002\001\001 binary' > "$FR/usr/bin/elfy"
mkdir -p "$FR/usr/lib/biscuit-tflite"
printf '\177ELF\002\001\001 needy' > "$FR/usr/lib/biscuit-tflite/needy-a.so"
printf '#!/bin/sh\necho hi\n' > "$FR/usr/bin/script.sh"
printf 'old\n' > "$FR/usr/lib/sendspin/lib/py/old.pyc"
printf 'x\n' > "$FR/etc/x.conf.apk-new"
cat > "$FR/usr/lib/sendspin/bin/python" <<'EOF'
#!/bin/sh
# the player's python: importing sendspin.cli writes one .pyc nobody owns
case "$*" in *sendspin.cli*) echo new > "$COLLECT_ROOT/usr/lib/sendspin/lib/py/new.pyc" ;; esac
exit 0
EOF
chmod +x "$FR/usr/lib/sendspin/bin/python"
cat > "$BIN/apk" <<'EOF'
#!/bin/sh
case "$1 $2" in
"info -L") printf '%s-6-r1 contains:\nusr/bin/elfy\nusr/lib/biscuit-tflite/needy-a.so\nusr/bin/script.sh\nusr/lib/sendspin/lib/py/old.pyc\netc/x.conf\n' "$3" ;;
# the version a feed offers beside the installed one is printed too, before or after it
"info -R") printf '%s-6-r0 depends on:\npython3~3.13\n\n%s-6-r1 depends on:\npython3~3.14\nso:libc.musl-aarch64.so.1\n\n%s-6-r2 depends on:\npython3~3.15\n\n' "$3" "$3" "$3" ;;
"info -ev") printf '%s-6-r1\n' "$3" ;;
"info -e") echo boot-deploy ;;
"policy boot-deploy") printf 'boot-deploy policy:\n  0.25.0-r10:\n    lib/apk/db/installed\n  0.25.0-r0:\n    https://mirror.example/edge/main\n' ;;
"audit --system") [ "${T_AUDIT_RC:-1}" -le 1 ] && echo 'X etc/wpa_supplicant/wpa_cli.sh'; exit "${T_AUDIT_RC:-1}" ;;
*) echo "FORBIDDEN apk $*" >> "$T_APKLOG"; exit 9 ;;
esac
EOF
printf '#!/bin/sh\necho "Python 3.14.10"\n' > "$BIN/python3"
for t in bluealsa-aplay bluealsactl bluealsad; do
	printf '#!/bin/sh\necho "Usage: %s --help --pcm --volume --profile list-pcms codec monitor volume" >&2\nexit 1\n' "$t" > "$BIN/$t"
done
cat > "$BIN/biscuit-boot-update" <<EOF
#!/bin/sh
[ "\$1" = build ] && cp "$T/good.img" "\$2"
EOF
cat > "$BIN/ldd" <<'EOF'
#!/bin/sh
# a stand-in for musl's ldd: a file named needy-* cannot find libbase.so unless
# LD_LIBRARY_PATH names the folder that holds it
printf '\tlibc.musl-aarch64.so.1 => /lib/ld-musl-aarch64.so.1 (0x1)\n'
case "$1" in
*/needy-*)
	case ":${LD_LIBRARY_PATH:-}:" in
	*:/usr/lib/biscuit-tflite:*) printf '\tlibbase.so => /usr/lib/biscuit-tflite/libbase.so (0x2)\n' ;;
	*) printf 'Error loading shared library libbase.so: No such file or directory (needed by %s)\n' "$1" ;;
	esac ;;
esac
EOF
chmod +x "$BIN"/*
T_APKLOG=$T/apklog
export T_APKLOG
: > "$T_APKLOG"
COLLECT_ROOT=$FR
export COLLECT_ROOT
run_collect() {
	PATH=$BIN:$PATH CANARY_PKGS="pkg-a pkg-b" CANARY_BUNDLES=/usr/lib/sendspin CANARY_PLAYER_PY=/usr/lib/sendspin/bin/python \
		$SH "$CANARY/collect.sh" "$T/col" > "$T/collect.out" 2>&1
}
run_collect
check "collect: exits 0 and writes collect.done" sh -c "[ -f '$T/col/collect.done' ]"
check "collect: owned.txt lists both packages' files" sh -c "[ \$(grep -c 'contains:' '$T/col/owned.txt') = 2 ] && grep -q usr/bin/elfy '$T/col/owned.txt'"
check "collect: ldd ran for the two ELF files only, and the count line says 4 (two packages list each twice)" sh -c "tail -n 1 '$T/col/ldd.txt' | grep -qx 'checked 4' && [ \$(grep -c libc.musl '$T/col/ldd.txt') = 4 ]"
check "collect: the python version, depends, provides and policy are written" sh -c "grep -q 'Python 3.14' '$T/col/pyver.txt' && grep -q 'python3~3.14' '$T/col/deps.txt' && grep -qx boot-deploy '$T/col/provided.txt' && grep -q 0.25.0-r10 '$T/col/policy.txt'"
check "collect: deps.txt holds the installed versions only, not the others a feed offers" sh -c "[ \$(grep -c 'depends on:' '$T/col/deps.txt') = 2 ] && [ \$(grep -c -- '-6-r1 depends on:' '$T/col/deps.txt') = 2 ] && ! grep -qE 'python3~3\.1[35]' '$T/col/deps.txt'"
check "collect: the three help texts are written (stderr and a non-zero exit are fine)" sh -c "for t in bluealsa-aplay bluealsactl bluealsad; do [ -s '$T/col/help/'\$t.txt ] || exit 1; done"
check "collect: a file of the voice service's folders is read with the service's LD_LIBRARY_PATH (its library resolves)" sh -c "grep -q 'libbase.so => /usr/lib/biscuit-tflite/libbase.so' '$T/col/ldd.txt' && ! grep -q 'Error loading' '$T/col/ldd.txt'"
PATH=$BIN:$PATH CANARY_PKGS="pkg-a" CANARY_SERVICE_LIB_PATH=/nowhere CANARY_BUNDLES=/usr/lib/sendspin CANARY_PLAYER_PY=/usr/lib/sendspin/bin/python 	$SH "$CANARY/collect.sh" "$T/col2" > "$T/collect2.out" 2>&1
check "collect: without that path the same library is reported missing, and assertion 5 fails on it" sh -c "grep -q 'Error loading shared library libbase.so' '$T/col2/ldd.txt'"
fails "collect: ... assertion 5 on that text fails for the library" "1 unresolved line(s)" libs "$T/col2/ldd.txt"
check "collect: boot.img was built by the tool" sh -c "cmp -s '$T/col/boot.img' '$T/good.img'"
check "collect: the .pyc list grew by the one the import wrote" sh -c "[ \$(wc -l < '$T/col/pyc-before.txt') = 1 ] && [ \$(wc -l < '$T/col/pyc-after.txt') = 2 ] && grep -q new.pyc '$T/col/pyc-after.txt'"
check "collect: the .apk-new file is listed with its path in the root" sh -c "grep -qx '/etc/x.conf.apk-new' '$T/col/apknew.txt'"
check "collect: apk audit output is kept (exit 1 is normal)" sh -c "grep -q wpa_cli.sh '$T/col/audit.txt' && [ ! -s '$T/col/collect.log' ]"
check "collect: the audit's exit status is its last line" sh -c "[ \"\$(tail -n 1 '$T/col/audit.txt')\" = 'audit-exit 1' ]"
check "collect: it called apk only to read (info, policy, audit)" sh -c "[ ! -s '$T_APKLOG' ]"
# the output goes through the assertions
CANARY_VERCMP=$T/vercmp
export CANARY_VERCMP
passes "pipeline: the boot image collect.sh got passes" boot-image "$T/col/boot.img"
passes "pipeline: provided and policy pass" boot-deploy "$T/col/provided.txt" "$T/col/policy.txt"
passes "pipeline: the ldd text passes" libs "$T/col/ldd.txt"
passes "pipeline: python and depends pass" python-minor "$T/col/pyver.txt" "$T/col/deps.txt"
passes "pipeline: the audit passes with the known noise" audit "$T/col/audit.txt"
fails "pipeline: the .pyc the import wrote is found" "new.pyc" no-pyc "$T/col/pyc-before.txt" "$T/col/pyc-after.txt" "$T/col/owned.txt"
fails "pipeline: an .apk-new of a file the package owns is found" "etc/x.conf" apk-new "$T/col/apknew.txt" "$T/col/owned.txt"
unset CANARY_VERCMP
printf 'x contains:\netc/x.conf\n' > "$T/owned-x"
passes "pipeline: ... and one for another package's file only is a note" apk-new "$T/col/apknew.txt" "$T/owned"
# an audit that could not run: nothing on stdout, exit 3; the status is still written
T_AUDIT_RC=3
export T_AUDIT_RC
run_collect
unset T_AUDIT_RC
check "collect: a failed apk audit leaves only its exit status, and is noted in collect.log" sh -c "[ \"\$(cat '$T/col/audit.txt')\" = 'audit-exit 3' ] && grep -q 'apk audit: exit 3' '$T/col/collect.log'"
fails "pipeline: ... and the audit assertion fails on it" "apk audit did not run (exit status 3)" audit "$T/col/audit.txt"
run_collect
unset COLLECT_ROOT
check "collect: no argument is a usage error" sh -c "$SH '$CANARY/collect.sh' 2>/dev/null; [ \$? = 2 ]"
mv "$BIN/ldd" "$BIN/ldd.off"
run_collect
check "collect: with no ldd it still ends" sh -c "[ -f '$T/col/collect.done' ]"
mv "$BIN/ldd.off" "$BIN/ldd"

# run.sh: it refuses, and says why. (The chroot, the mounts and qemu are VM-only.)
RUN=$CANARY/run.sh
: > "$T/x.zip"
: > "$T/x.pub"
runs() {   # runs ARGS...: RC and $T/out
	$SH "$RUN" "$@" > "$T/out" 2> "$T/err"
	RC=$?
}
refuses() {   # refuses DESC TEXT ARGS...
	_d=$1
	_t=$2
	shift 2
	runs "$@"
	check "run.sh: $_d" sh -c "[ $RC = 2 ] && [ ! -s '$T/out' ] && grep -q -F -e '$_t' '$T/err'"
}
runs --help
check "run.sh: --help prints the usage and exits 0" sh -c "[ $RC = 0 ] && grep -q -e '--route' '$T/out'"
refuses "no input is refused" "give --zip or --root-tar"
refuses "an unknown option is refused" "unknown option --frob" --frob
refuses "a missing zip is refused" "no such file" --zip "$T/nothing.zip"
refuses "a zip and a tar together are refused" "not both" --zip "$T/x.zip" --root-tar "$T/x.zip"
refuses "a bad route is refused" "bad --route" --zip "$T/x.zip" --route frob
refuses "route add without packages is refused" "--route add needs --add-pkgs" --zip "$T/x.zip" --route add
refuses "a feed without its key is refused" "--feed needs DIR/aarch64/APKINDEX.tar.gz" --zip "$T/x.zip" --feed "$T"
refuses "a release name with a slash is refused" "--release holds a character" --zip "$T/x.zip" --release ../x
refuses "an option with no value is refused" "--out needs a value" --zip "$T/x.zip" --out
refuses "a work folder of / is refused" "refusing --work" --zip "$T/x.zip" --work /
refuses "not being root is refused, with the reason" "must run as root" --zip "$T/x.zip"
check "run.sh: ... and nothing was made by the refusals" sh -c "[ ! -e '$T/canary-out' ] && [ ! -e '$PWD/canary-out' ]"

# a failed route: a fetch that could not happen is named as network (run.sh itself is VM-only)
netfail() {   # netfail TEXT: the text as a route.log; succeeds when canary_network_failure finds it
	printf '%s\n' "$1" > "$T/route.log"
	$SH -c ". '$CANARY/lib.sh'; canary_network_failure '$T/route.log'" > "$T/out" 2> "$T/err"
}
check "network: apk's 'unable to fetch' is a network failure" netfail "ERROR: unable to fetch https://mirror.example/edge/main/aarch64/APKINDEX.tar.gz: temporary error"
check "network: ... and the line is printed" has_text "unable to fetch https://mirror.example"
check "network: 'WARNING: ...: temporary error (try again later)'" netfail "WARNING: updating and opening https://mirror.example/x: temporary error (try again later)"
check "network: 'Could not resolve host'" netfail "curl: (6) Could not resolve host: mirror.example"
check "network: 'DNS lookup error'" netfail "fetch https://mirror.example/x: DNS lookup error"
check "network: 'Connection timed out'" netfail "wget: Connection timed out"
check "network: 'Network is unreachable'" netfail "connect: Network is unreachable"
check "network: curl's 'Operation timed out'" netfail "curl: (28) Operation timed out after 30001 milliseconds with 0 bytes received"
netfail_long() {
	printf 'unable to fetch %0300d\n' 0 > "$T/route.log"
	$SH -c ". '$CANARY/lib.sh'; canary_network_failure '$T/route.log'" | awk '{ n = 1; if (length($0) > 160) bad = 1 } END { exit !(n && !bad) }'
}
check "network: a line is cut to 160 characters" netfail_long
nonet() { ! netfail "$1"; }
check "network: an upgrade that lists network packages is not a network failure" nonet "Upgrading libssl3 (3.5.0-r0 -> 3.5.1-r0)
Upgrading network-manager (1.2-r0 -> 1.3-r0)
Upgrading networkmanager-wifi (1.2-r0 -> 1.3-r0)"
check "network: a failed package selection is not a network failure" nonet "ERROR: unable to select packages:
  nosuchpkg (no such package):
    required by: world[nosuchpkg]"
check "network: an empty log is not a network failure" nonet ""
check "network: a route that ran out of time is not a network failure" nonet "first boot: timed out after 600 s waiting for the login prompt"
nolog() { ! $SH -c ". '$CANARY/lib.sh'; canary_network_failure '$T/no-such-log'" > /dev/null 2>&1; }
check "network: a missing log is not one either" nolog
check "run.sh: a route that failed on the network ends with NETWORK in the summary and exit 2, before any assertion" sh -c "awk '/canary_network_failure/ { f = 1 } f && /NETWORK route-completes/ { n = 1 } f && n && /exit 2/ { ok = 1; exit } END { exit !ok }' '$RUN' && awk '/^elif net=/ { a = NR } /^assertion startup-files/ { b = NR } END { exit !(a > 0 && a < b) }' '$RUN'"

# run.sh's mnt(): a failed mount stops the run (the function is read out of run.sh and run with a mount stand-in function)
sed -n '/^mnt() {/,/^}/p' "$RUN" > "$T/mnt.fn"
check "mnt: the function was found in run.sh" test -s "$T/mnt.fn"
mnt_try() {   # mnt_try MOUNT-ARGS...: RC, $T/out, $T/err, and what was recorded in $T/mounts
	: > "$T/mounts"
	# mount is a shell function here (a busybox sh would run its own applet before a stand-in in PATH)
	MOUNTS=$T/mounts $SH -c '. "$1"; shift; die() { echo "run.sh: $*" >&2; exit 2; }
		mount() { case " $* " in *" badfs "*) echo "mount: wrong fs type" >&2; return 32 ;; esac; return 0; }
		mnt "$@"; echo reached-after-mnt' mnt "$T/mnt.fn" "$@" > "$T/out" 2> "$T/err"
	RC=$?
}
mnt_try -t tmpfs fine "$T/target-a"
check "mnt: a mount that works is recorded and the run goes on" sh -c "[ $RC = 0 ] && grep -qx '$T/target-a' '$T/mounts' && grep -q reached-after-mnt '$T/out'"
mnt_try -t badfs bad "$T/target-b"
check "mnt: a mount that fails stops the run with exit 2" sh -c "[ $RC = 2 ] && ! grep -q reached-after-mnt '$T/out'"
check "mnt: ... names the target" grep -q "mount failed: $T/target-b" "$T/err"
check "mnt: ... and records nothing" sh -c "[ ! -s '$T/mounts' ]"
check "run.sh: the bind remount of the feed is checked too" sh -c "grep -q 'remount,bind,ro .* || die' '$RUN'"
for c in timeout setsid mknod readlink mktemp; do
	check "run.sh: the command check lists $c" sh -c "grep -E '^for c in ' '$RUN' | grep -q -w $c"
done

# What the scripts must not do (read from the files).
all_scripts() { ls "$CANARY"/*.sh "$CANARY"/*.awk 2>/dev/null; }
no_match() {   # no_match ERE: no line of any canary script, comments and the usage text excluded, matches
	! all_scripts | xargs grep -n -E -e "$1" | grep -v -E '^[^:]*:[0-9]+:[[:space:]]*#' | grep -q .
}
check "scripts: no apk --simulate" no_match 'apk .*(--simulate|-s )'
check "scripts: no network tool (curl, wget, nc, ssh, scp, git, gh)" no_match '(^|[[:space:];&|(`])(curl|wget|nc|ssh|scp|git|gh)[[:space:]]'
check "scripts: no sudo is run" no_match '(^|[[:space:];&|(`])sudo[[:space:]]+[a-z/-]'
check "scripts: nothing reads a key, a token or a password" no_match '(password|passwd|api[_-]?key|private[_ -]key|secret|token)[=:]'
check "scripts: collect.sh runs no apk update, upgrade, add or del" sh -c "! grep -v -E '^[[:space:]]*#' '$CANARY/collect.sh' | grep -q -E 'apk (update|upgrade|add|del|fix|cache)'"
check "scripts: run.sh really runs apk update and apk upgrade" sh -c "grep -q 'run_in apk update && run_in apk upgrade' '$RUN'"
check "scripts: every assertion and helper reads under $SH -n" sh -c "for f in '$CANARY'/*.sh; do $SH -n \$f || exit 1; done"
check "scripts: no CR and no NUL in any canary file" sh -c "for f in '$CANARY'/*; do [ \$(tr -d '\\015\\000' < \$f | wc -c) = \$(wc -c < \$f) ] || exit 1; done"
check "scripts: the twelve checks of the section have a script (nine files plus run.sh's route and imports)" sh -c "[ \$(ls '$CANARY'/assert-*.sh | wc -l) = 11 ]"

# === 14 pick-asset.py and the workflow =========================================
PICK=$CANARY/pick-asset.py
python3 -I -B - "$T/releases.json" <<'EOF'
import json, sys
def rel(tag, names, draft=False, pre=False):
    return {"tag_name": tag, "draft": draft, "prerelease": pre,
            "assets": [{"name": n, "browser_download_url": "https://github.com/o/r/releases/download/%s/%s" % (tag, n)} for n in names]}
data = [
    rel("r400", ["pmos-amazon-biscuit-v1.2.zip"], draft=True),
    rel("r380", ["pmos-amazon-biscuit-v1.1-rc1.zip", "pmos-amazon-biscuit-v1.1.zip"], pre=True),
    rel("r352", ["pmos-amazon-biscuit-v1.0.1.zip", "amazon-biscuit-backup.zip", "pmos-amazon-biscuit-v1.0.1.zip.sig"]),
    rel("r295", ["pmos-amazon-biscuit-v1.0.zip", "amazon-biscuit-restore.zip"]),
    {"tag_name": "notes", "assets": None},
]
json.dump(data, open(sys.argv[1], "w"))
json.dump([{"tag_name": "x", "assets": [{"name": "pmos-amazon-biscuit-v1.0.zip", "browser_download_url": "https://example.com/a.zip"}]}], open(sys.argv[1] + ".bad", "w"))
EOF
pick() { python3 -I -B "$PICK" "$@" > "$T/out" 2> "$T/err"; RC=$?; }
pick "$T/releases.json" v1.0
check "pick-asset: v1.0 is the first release's zip" sh -c "[ $RC = 0 ] && [ \"\$(cat '$T/out')\" = 'https://github.com/o/r/releases/download/r295/pmos-amazon-biscuit-v1.0.zip' ]"
pick "$T/releases.json" newest
check "pick-asset: newest skips a draft and a pre-release and picks 1.0.1" sh -c "[ $RC = 0 ] && grep -q 'r352/pmos-amazon-biscuit-v1.0.1.zip\$' '$T/out'"
pick "$T/releases.json" v1.1
check "pick-asset: v1.1 is not found while only a pre-release has it" sh -c "[ $RC = 1 ] && [ ! -s '$T/out' ] && grep -q 'no install zip for v1.1' '$T/err'"
pick "$T/releases.json" 1.0
check "pick-asset: a base that is not vX.Y or newest is refused" sh -c "[ $RC = 1 ] && grep -q 'BASE must be' '$T/err'"
pick "$T/releases.json.bad" v1.0
check "pick-asset: an address that is not a github.com release download is refused" sh -c "[ $RC = 1 ] && [ ! -s '$T/out' ] && grep -q 'not a release download' '$T/err'"
pick "$T/nothing.json" newest
check "pick-asset: a missing file is refused" sh -c "[ $RC = 1 ] && [ ! -s '$T/out' ]"
echo '{"a": 1}' > "$T/notlist.json"
pick "$T/notlist.json" newest
check "pick-asset: JSON that is not a list is refused" sh -c "[ $RC = 1 ] && grep -q 'not a list' '$T/err'"
python3 -I -B - "$T/releases2.json" <<'EOF'
import json, sys
a = lambda n, t: {"name": n, "browser_download_url": "https://github.com/o/r/releases/download/%s/%s" % (t, n)}
json.dump([{"assets": [a("pmos-amazon-biscuit-v1.1.zip", "r360"), a("pmos-amazon-biscuit-v1.0.1.zip", "r352"), a("pmos-amazon-biscuit-v1.10.zip", "r500")]}], open(sys.argv[1], "w"))
EOF
pick "$T/releases2.json" newest
check "pick-asset: versions compare as numbers (1.10 is above 1.1)" sh -c "[ $RC = 0 ] && grep -q 'v1.10.zip\$' '$T/out'"
check "pick-asset: python -I -B ast.parse" python3 -I -B -c "import ast,sys; ast.parse(open(sys.argv[1]).read())" "$PICK"

WF=$HERE/../../.github/workflows/canary.yml
wf_has() { grep -v -E '^[[:space:]]*#' "$WF" | grep -q -E -e "$1"; }
wf_lacks() { ! grep -v -E '^[[:space:]]*#' "$WF" | grep -q -E -e "$1"; }
check "workflow: it is there" test -f "$WF"
check "workflow: a schedule and a manual start" sh -c "grep -q '^  schedule:' '$WF' && grep -q '^  workflow_dispatch:' '$WF'"
check "workflow: permissions are contents: read and nothing else" sh -c "[ \$(grep -c -E '^[[:space:]]*(contents|id-token|pages|packages|actions|checks|issues|pull-requests|statuses|deployments|security-events|attestations|discussions|repository-projects):' '$WF') = 1 ] && grep -q '^  contents: read\$' '$WF'"
check "workflow: no secret, no token, no signing key, no login" wf_lacks 'secrets\.|GITHUB_TOKEN|github\.token|signing|\.rsa|APK_|password'
check "workflow: no other action (no 'uses:'), so nothing to pin" wf_lacks '^[[:space:]-]*uses:'
check "workflow: no gh, no push, no tag, no release, no upload, no POST" wf_lacks '(^|[[:space:]])gh[[:space:]]|git push|git tag|upload|gh release|-X[[:space:]]+(POST|PUT|PATCH|DELETE)|--data|[[:space:]]-d[[:space:]]'
check "workflow: no triggers beyond schedule and workflow_dispatch" wf_lacks '^  (push|pull_request|pull_request_target|workflow_run|release|issues|issue_comment):'
check "workflow: a concurrency group" wf_has '^concurrency:'
check "workflow: the matrix has both bases and the four routes" sh -c "grep -q 'base: \[v1.0, newest\]' '$WF' && grep -q 'route: \[apk-upgrade, sysupdate, update, add\]' '$WF'"
check "workflow: it runs tools/canary/run.sh and pick-asset.py from the clone" sh -c "grep -q 'src/tools/canary/run.sh' '$WF' && grep -q 'src/tools/canary/pick-asset.py' '$WF'"
check "workflow: the release list is read in a job with no matrix, once" python3 -I -B -c "
import re, sys
jobs, cur, calls = {}, None, []
for line in open(sys.argv[1]).read().splitlines():
    if line.lstrip().startswith('#'):
        continue
    m = re.match(r'^  ([a-z][a-z0-9_-]*):\s*\$', line)
    if m and not line.startswith('   '):
        cur = m.group(1)
        jobs[cur] = {'strategy': False, 'needs': None, 'list': 0, 'pick': 0}
        continue
    if cur is None:
        continue
    if re.match(r'^    strategy:', line):
        jobs[cur]['strategy'] = True
    m = re.match(r'^    needs:\s*(\S+)', line)
    if m:
        jobs[cur]['needs'] = m.group(1)
    jobs[cur]['list'] += len(re.findall(r'/releases\?', line))
    jobs[cur]['pick'] += len(re.findall(r'pick-asset\.py', line))
lists = [j for j, v in jobs.items() if v['list']]
assert len(lists) == 1 and sum(v['list'] for v in jobs.values()) == 1, jobs
assert not jobs[lists[0]]['strategy'], 'the list is read inside the matrix job'
matrix = [j for j, v in jobs.items() if v['strategy']]
assert len(matrix) == 1 and jobs[matrix[0]]['needs'] == lists[0], jobs
assert jobs[matrix[0]]['pick'] == 0, 'the matrix job picks from the list itself'
" "$WF"
wf_text() { grep -F -q -e "$1" "$WF"; }
check "workflow: the list job hands the first address on as an output" wf_text 'first: ${{ steps.pick.outputs.first }}'
check "workflow: ... and the newest" wf_text 'newest: ${{ steps.pick.outputs.newest }}'
check "workflow: the matrix job takes the newest address from the list job" wf_text 'needs.releases.outputs.newest'
check "workflow: ... and the first one" wf_text 'needs.releases.outputs.first'
check "workflow: ... and downloads from that address, not from the API" wf_text 'curl -fsSL --retry 3 -o base.zip "$BASE_URL"'
check "workflow: no address, account or host name is written in it" wf_lacks 'github\.io|@|[[:alnum:]-]+\.(com|org|net)/'
check "workflow: it reads as YAML (a minimal structural check)" python3 -I -B -c "
import sys
t = open(sys.argv[1]).read()
assert '\t' not in t
for key in ('name:', 'on:', 'permissions:', 'jobs:'):
    assert any(l.startswith(key) for l in t.splitlines()), key
" "$WF"

# =============================================================================
echo "$NCHECK checks"
[ "$FAILED" = 0 ]
