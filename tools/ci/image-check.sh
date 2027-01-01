#!/bin/sh
# Check a cleaned disk image and its boot image before anything is built from
# them (BUILDING.md section 5). tools/ci/build.sh runs it after
# tools/ci/image-clean.sh as
#
#     sudo env PROOF_VALUES=FILE sh tools/ci/image-check.sh IMAGE BOOT_IMAGE
#
# FILE holds what the image must not contain of the host that built it, one
# "KIND<tab>VALUE" line each (tools/ci/lib.sh proof_values, run as the build
# account). The script prints counts, never those values.
#
# It reads the image file itself (partitions, file system labels, "last
# mounted on", the raw counts) and, in a mount namespace of its own, the two
# file systems mounted read-only from a read-only loop device: the root
# partition (p2) at /mnt/install and the boot partition (p1) at
# /mnt/install/boot, the paths the clean-up used, made on a tmpfs it mounts on
# /mnt in that namespace (the build host's own /mnt gets no new folder). Its
# temporary folder is made in TMPDIR, which may not be under /mnt (build.sh
# passes BUILD_ROOT/tmp); the values file, the boot image and the feed key
# are copied there first, and the raw counts read the image through its loop
# device. Checks:
#   geometry   a GPT with two partitions; p1 from sector 2048, EXPECT_P1_SECTORS
#              long (247808, as in v1.0.1); p2 right after it and
#              inside the image; the image a whole number of MiB
#   labels     p1 pmOS_boot last mounted on /mnt/install/boot, p2 pmOS_root
#              last mounted on /mnt/install
#   boot image ANDROID!, page size 2048, the kernel starting with MediaTek's
#              header (88 16 88 58, KERNEL), bootopt=64S3,32N2,64N2, and the
#              UUIDs of the image's two file systems; its ramdisk equal to p1's
#              /initramfs; p1's /boot.img equal to BOOT_IMAGE; p1's /initramfs
#              and /initramfs-extra gzip and whole
#   release    /usr/share/biscuit/release the two lines release= and build=
#   keys       EXPECT_KEYS (20) names in /etc/apk/keys (pmbootstrap's 19 and the
#              feed's), none pmos@local-*, each a public key, 644 and 0:0, none
#              holding a private key; /etc/apk/keys/biscuit-apk.rsa.pub there,
#              a plain file byte-equal to the repository's
#              device-amazon-biscuit/biscuit-apk.rsa.pub; the feed key in
#              /usr/share/biscuit equal to the repository's
#   owners     every file of both file systems owned by an account and a group
#              that the image's /etc/passwd and /etc/group name; /etc/fstab
#              0:0, mode 644
#   traces     no machine-id (/etc or dbus), ssh host key, authorized_keys or
#              speaker.fir; apk.log empty; the apk cache empty; resolv.conf one
#              comment line; root locked and the default account with a password
#   proof      every value of PROOF_VALUES counted 0 times in the raw image, in
#              every kernel of it, gunzipped (the boot image's kernel and p1's
#              /vmlinuz*), and in p1's two start-up files, gunzipped: the
#              account, host, domain and address values as
#              whole words, the build folder (BUILD_ROOT), the home path, the
#              full host name and the sentinel as plain text; generic names
#              (localhost, local, lan, ...) skipped; a value that cannot be
#              counted (a read or grep error) fails
#   banner     every "Linux version" banner of those kernels names the user and
#              host of the kernel's APKBUILD (KBUILD_BUILD_USER, _HOST) and at
#              least one is there
# It also prints the repositories, the host name, the accounts, the installed
# device, kernel and mkinitfs versions and what /tmp holds. Every check runs;
# the script ends with the number that failed (exit 1 if any). Every line of
# its output that holds a value of PROOF_VALUES is withheld, whichever check
# printed it.
#
#     ROOT=DIR PROOF_VALUES=FILE sh tools/ci/image-check.sh IMAGE BOOT_IMAGE
#
# reads the file checks from the tree DIR (p1 as DIR/boot) instead: no mount,
# no namespace, no root. That is what tools/tests/test-image-clean.sh runs. The
# lines that only the image mode runs carry the mark "# root only".
set -eu

REPO=$(cd "$(dirname "$0")/../.." && pwd)
PROG=image-check.sh
. "$REPO/tools/ci/lib.sh"

MNT=/mnt/install
D=$REPO/device/testing/device-amazon-biscuit
K=$REPO/device/testing/linux-amazon-biscuit
EXPECT_KEYS=${EXPECT_KEYS:-20}
EXPECT_P1_SECTORS=${EXPECT_P1_SECTORS:-247808}
TAB=$(printf '\t')
FAILS=0

ok() { echo "ok: $*"; }
bad() {
	echo "FAIL: $*"
	FAILS=$((FAILS + 1))
}

IMG=${1:-}
BOOT=${2:-}
[ -n "$IMG" ] && [ -f "$IMG" ] && [ -n "$BOOT" ] && [ -f "$BOOT" ] ||
	die "usage: sudo env PROOF_VALUES=FILE sh $0 IMAGE BOOT_IMAGE"
[ -n "${PROOF_VALUES:-}" ] && [ -f "$PROOF_VALUES" ] && [ -r "$PROOF_VALUES" ] ||
	die "PROOF_VALUES must name the file of values the image must not hold (tools/ci/lib.sh proof_values)"
is_uint "$EXPECT_KEYS" || die "EXPECT_KEYS is not a number"
is_uint "$EXPECT_P1_SECTORS" || die "EXPECT_P1_SECTORS is not a number"
command -v python3 > /dev/null || die "python3 is needed"
KUSER=$(sed -n 's/^[[:space:]]*export KBUILD_BUILD_USER="\([^"]*\)".*/\1/p' "$K/APKBUILD" | head -n 1)
KHOST=$(sed -n 's/^[[:space:]]*export KBUILD_BUILD_HOST="\([^"]*\)".*/\1/p' "$K/APKBUILD" | head -n 1)
[ -n "$KUSER" ] && [ -n "$KHOST" ] || die "no KBUILD_BUILD_USER or KBUILD_BUILD_HOST in $K/APKBUILD"

if [ -z "${ROOT:-}" ]; then
	# Its work folder (in TMPDIR; build.sh passes BUILD_ROOT/tmp) must stay
	# visible when the check covers /mnt with a tmpfs of its own.
	td=$(cd "${TMPDIR:-/tmp}" 2> /dev/null && pwd -P) || die "TMPDIR names no folder"
	case $td/ in
	/mnt/*) die "TMPDIR may not be under /mnt: the check mounts a tmpfs of its own there (build.sh passes BUILD_ROOT/tmp)" ;;
	esac
	[ "$(id -u)" = 0 ] || die "run as root: the namespace, the loop device and the mounts need it (or ROOT=DIR for a tree)"
	if [ "${IMAGE_CHECK_NS:-}" != 1 ]; then
		export IMAGE_CHECK_NS=1
		exec unshare -m sh "$0" "$@" # root only
	fi
else
	[ -d "$ROOT" ] || die "ROOT names no folder"
fi

W=$(mktemp -d)
LOOP=
SHOWN=
# show: the output of the checks, every line that holds a value of
# PROOF_VALUES (generic names aside) withheld, whatever printed it.
show() {
	[ -z "$SHOWN" ] && [ -f "$W/out" ] || return 0
	SHOWN=1
	awk -F '\t' '
	BEGIN { split("localhost localhost.localdomain localdomain local lan home internal home.arpa", a, " ")
		for (i in a) generic[a[i]] = 1 }
	FILENAME == ARGV[1] { if ($2 != "" && !($2 in generic)) v[$2] = 1; next }
	{ for (x in v) if (index($0, x)) { print "(a line withheld: it holds a value of PROOF_VALUES)"; next }
		print }' "$PROOF_VALUES" "$W/out"
}
cleanup() {
	show
	if [ -n "$LOOP" ]; then
		umount "$MNT/boot" 2> /dev/null || true # root only
		umount "$MNT" 2> /dev/null || true      # root only
		losetup -d "$LOOP" 2> /dev/null || true # root only
	fi
	rm -rf "$W"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# What the checks read from outside the image is read now, before the image
# mode covers /mnt with its own tmpfs (an input under /mnt would vanish): the
# values file (mode 600), the boot image and the repository's feed key are
# copied into W, and the image itself is read through its loop device there.
(umask 077 && cat "$PROOF_VALUES" > "$W/proof")
cp "$BOOT" "$W/boot.img"
cp "$D/biscuit-apk.rsa.pub" "$W/feed-key"
PROOF_VALUES=$W/proof
BOOT=$W/boot.img
FEEDKEY=$W/feed-key
IMGRAW=$IMG

# The checks write to $W/out; show prints it at the end, also after a die.
checks() {
# --- the image file and the boot image ------------------------------------------
# Prints ok:/FAIL: lines; writes the boot image's ramdisk to $W/ramdisk.
# (The heredoc is the program; a python3 error adds a FAIL line.)
python3 -I - "$IMG" "$BOOT" "$EXPECT_P1_SECTORS" "$W/ramdisk" > "$W/bin.out" << 'EOF' || echo "FAIL: the image file checks stopped (python3 error above)" >> "$W/bin.out"
import re, struct, sys, uuid

img, boot, p1_want, ramdisk_out = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]


def ok(m):
    print("ok: " + m)


def bad(m):
    print("FAIL: " + m)


with open(img, "rb") as f:
    f.seek(0, 2)
    size = f.tell()
    f.seek(512)
    hdr = f.read(92)
    parts = []
    if hdr[:8] != b"EFI PART":
        bad("the image has no GPT")
    else:
        ent_lba, nent, esize = struct.unpack_from("<QII", hdr, 72)
        f.seek(ent_lba * 512)
        ents = f.read(nent * esize)
        for i in range(nent):
            e = ents[i * esize:(i + 1) * esize]
            if len(e) < 48 or e[:16] == bytes(16):
                continue
            parts.append(struct.unpack_from("<QQ", e, 32))
    fs = []
    for first, last in parts:
        f.seek(first * 512 + 1024)
        sb = f.read(1024)
        if len(sb) < 0xC8 or struct.unpack_from("<H", sb, 0x38)[0] != 0xEF53:
            fs.append(None)
            continue
        fs.append((sb[0x78:0x88].split(b"\0")[0].decode(errors="replace"),
                   str(uuid.UUID(bytes=sb[0x68:0x78])),
                   sb[0x88:0xC8].split(b"\0")[0].decode(errors="replace")))

sectors = size // 512
if size % (1 << 20):
    bad("geometry: the image is not a whole number of MiB")
if len(parts) != 2:
    bad("geometry: %d partitions, not 2" % len(parts))
else:
    (f1, l1), (f2, l2) = parts
    n1, n2 = l1 - f1 + 1, l2 - f2 + 1
    if f1 != 2048 or n1 != p1_want:
        bad("geometry: p1 is %d sectors from %d, not %d from 2048" % (n1, f1, p1_want))
    elif f2 != l1 + 1 or l2 < f2 or l2 > sectors - 34:
        bad("geometry: p2 (%d sectors from %d) does not follow p1 inside the image" % (n2, f2))
    else:
        ok("geometry: image %d MiB; p1 %d sectors from 2048; p2 %d sectors from %d" % (size >> 20, n1, n2, f2))

want = (("pmOS_boot", "/mnt/install/boot"), ("pmOS_root", "/mnt/install"))
for i, (label, mounted) in enumerate(want):
    got = fs[i] if i < len(fs) else None
    if got is None:
        bad("p%d has no ext2/3/4 file system" % (i + 1))
    elif got[0] != label or got[2] != mounted:
        # Not printed: a wrong mount path may be a path of the build host.
        bad("p%d is not %s last mounted on %s" % (i + 1, label, mounted))
    else:
        ok("p%d: %s, last mounted on %s" % (i + 1, label, mounted))

with open(boot, "rb") as f:
    b = f.read()
if b[:8] != b"ANDROID!":
    bad("the boot image is not an Android boot image")
    sys.exit(0)
ksize, _addr, rsize = struct.unpack_from("<III", b, 8)
page = struct.unpack_from("<I", b, 36)[0]
if page != 2048:
    bad("the boot image's page size is %d, not 2048" % page)
    sys.exit(0)
k = b[page:page + ksize]
if k[:4] != struct.pack("<I", 0x58881688) or k[8:14] != b"KERNEL":
    bad("the boot image's kernel has no MediaTek header (88 16 88 58, KERNEL)")
else:
    ok("boot image: page size 2048, MediaTek kernel header")
cmd = (b[64:576].split(b"\0")[0] + b" " + b[608:1632].split(b"\0")[0]).decode(errors="replace")
opt = re.search(r"\bbootopt=(\S+)", cmd)
if not opt or opt.group(1) != "64S3,32N2,64N2":
    bad("the boot image's bootopt is not 64S3,32N2,64N2")
else:
    ok("boot image: bootopt=64S3,32N2,64N2")
for i, key in enumerate(("pmos_boot_uuid", "pmos_root_uuid")):
    m = re.search(r"\b%s=(\S+)" % key, cmd)
    got = fs[i] if i < len(fs) else None
    if not m or got is None or got[1] != m.group(1):
        bad("the boot image's %s is not the UUID of p%d" % (key, i + 1))
    else:
        ok("boot image: %s is p%d's" % (key, i + 1))
roff = page + (ksize + page - 1) // page * page
with open(ramdisk_out, "wb") as f:
    f.write(b[roff:roff + rsize])
EOF
cat "$W/bin.out"
n=$(grep -c '^FAIL: ' "$W/bin.out" || true)
FAILS=$((FAILS + n))

# --- the file systems ------------------------------------------------------------
if [ -n "${ROOT:-}" ]; then
	R=${ROOT%/}
else
	mount --make-rprivate / # root only
	LOOP=$(losetup --find --show --read-only --partscan "$IMG") # root only
	IMGRAW=$LOOP
	# As in image-clean.sh: /mnt/install on a tmpfs mounted on /mnt in this
	# namespace only, after the loop device; the tmpfs goes with the namespace.
	[ -d /mnt ] || die "/mnt is missing: the check mounts a tmpfs of its own there"
	mount -t tmpfs -o mode=0755,size=1m tmpfs /mnt # root only
	mkdir "$MNT"
	i=0
	while [ ! -b "${LOOP}p2" ] && [ $i -lt 10 ]; do
		sleep 1
		i=$((i + 1))
	done
	[ -b "${LOOP}p1" ] && [ -b "${LOOP}p2" ] || die "no partitions on $LOOP"
	mount -o ro "${LOOP}p2" "$MNT"      # root only
	mount -o ro "${LOOP}p1" "$MNT/boot" # root only
	R=$MNT
fi
P1=$R/boot

rel=$R/usr/share/biscuit/release
if [ -f "$rel" ] && [ ! -L "$rel" ] && [ "$(wc -l < "$rel")" -eq 2 ] &&
	sed -n 1p "$rel" | grep -q '^release=[^[:space:]]' && sed -n 2p "$rel" | grep -q '^build=[^[:space:]]'; then
	ok "release file: $(tr '\n' ' ' < "$rel")"
else
	bad "/usr/share/biscuit/release is not the two lines release= and build="
fi

# Keys.
kn=0
kl=0
kb=0
for k in "$R"/etc/apk/keys/* "$R"/etc/apk/keys/.[!.]*; do
	[ -e "$k" ] || [ -L "$k" ] || continue
	kn=$((kn + 1))
	case ${k##*/} in pmos@local-*) kl=$((kl + 1)) ;; esac
	if [ -L "$k" ] || [ ! -f "$k" ] || [ "$(stat -c '%a %u:%g' "$k")" != "644 0:0" ] ||
		! grep -q -e '-----BEGIN PUBLIC KEY-----' "$k" || grep -q -e 'PRIVATE KEY' "$k"; then
		kb=$((kb + 1))
	fi
done
[ "$kn" -eq "$EXPECT_KEYS" ] && ok "keys: $kn names in /etc/apk/keys" ||
	bad "keys: $kn names in /etc/apk/keys, not $EXPECT_KEYS"
[ "$kl" -eq 0 ] && ok "keys: no pmos@local-* (the build host's)" || bad "keys: $kl named pmos@local-*"
[ "$kb" -eq 0 ] && ok "keys: each a public key, 644, 0:0, no private key" ||
	bad "keys: $kb not a plain 644 0:0 public key, or holding a private key"
want=$(sha256sum < "$FEEDKEY" | cut -d' ' -f1)
fk=$R/usr/share/biscuit/biscuit-apk.rsa.pub
if [ -f "$fk" ] && [ ! -L "$fk" ] && [ "$(sha256sum < "$fk" | cut -d' ' -f1)" = "$want" ]; then
	ok "keys: the feed key in /usr/share/biscuit is the repository's"
else
	bad "keys: /usr/share/biscuit/biscuit-apk.rsa.pub is missing or not the repository's"
fi
# The feed's key is trusted from the start (build.sh puts it into the work
# folder's config_apk_keys, which pmbootstrap's install copies).
ek=$R/etc/apk/keys/biscuit-apk.rsa.pub
if [ -f "$ek" ] && [ ! -L "$ek" ] && cmp -s "$ek" "$FEEDKEY"; then
	ok "keys: /etc/apk/keys/biscuit-apk.rsa.pub is the repository's feed key"
else
	bad "keys: /etc/apk/keys/biscuit-apk.rsa.pub is missing, a link or not the repository's feed key"
fi

# Owners by name: the image's own accounts and groups, never the host's.
find "$R" "$P1" -xdev -exec stat -c '%u %g %n' {} + | sort -u |
	awk -v pw="$R/etc/passwd" -v gr="$R/etc/group" '
	BEGIN {
		while ((getline l < pw) > 0) { split(l, a, ":"); u[a[3]] = 1 }
		while ((getline l < gr) > 0) { split(l, a, ":"); g[a[3]] = 1 }
	}
	!($1 in u) || !($2 in g) { sub(/^[0-9]+ [0-9]+ /, ""); print }' > "$W/unnamed"
un=$(grep -c . "$W/unnamed" || true)
if [ "$un" -eq 0 ]; then
	ok "owners: every file's account and group are named in the image"
else
	bad "owners: $un files whose account or group the image does not name"
	head -n 20 "$W/unnamed" | while IFS= read -r p; do echo "  /${p#"$R"/}"; done
fi
f=$R/etc/fstab
if [ -f "$f" ] && [ ! -L "$f" ] && [ "$(stat -c '%u:%g %a' "$f")" = "0:0 644" ]; then
	ok "/etc/fstab: 0:0, mode 644"
else
	bad "/etc/fstab is not a plain file owned by 0:0 with mode 644"
fi

# Traces.
for p in etc/machine-id var/lib/dbus/machine-id; do
	if [ -e "$R/$p" ] || [ -L "$R/$p" ]; then bad "/$p is in the image"; else ok "no /$p"; fi
done
n=$(find "$R/etc/ssh" -name 'ssh_host_*' 2> /dev/null | wc -l)
[ "$n" -eq 0 ] && ok "no ssh host key" || bad "$n ssh host key files in /etc/ssh"
for name in authorized_keys speaker.fir; do
	n=$(find "$R" "$P1" -xdev -name "$name" 2> /dev/null | sort -u | wc -l)
	[ "$n" -eq 0 ] && ok "no $name" || bad "$n files named $name"
done
a=$R/var/log/apk.log
if [ -L "$a" ] || { [ -e "$a" ] && { [ ! -f "$a" ] || [ -s "$a" ]; }; }; then
	bad "/var/log/apk.log is not empty"
else
	ok "/var/log/apk.log empty"
fi
c=$R/var/cache/apk
if [ -L "$c" ] || { [ -e "$c" ] && { [ ! -d "$c" ] || [ -n "$(ls -A "$c")" ]; }; }; then
	bad "/var/cache/apk is not empty"
else
	ok "/var/cache/apk empty"
fi
rc=$R/etc/resolv.conf
if [ -f "$rc" ] && [ ! -L "$rc" ] && [ "$(wc -l < "$rc")" -eq 1 ] && head -n 1 "$rc" | grep -q '^#'; then
	ok "/etc/resolv.conf: one comment line"
else
	bad "/etc/resolv.conf is not one comment line"
fi
rs=$(awk -F: '$1 == "root" { print substr($2, 1, 1) }' "$R/etc/shadow" 2> /dev/null || true)
us=$(awk -F: '$1 == "user" { print substr($2, 1, 1) }' "$R/etc/shadow" 2> /dev/null || true)
case $rs in
'!' | '*') ok "root is locked" ;;
*) bad "root is not locked in /etc/shadow" ;;
esac
[ "$us" = '$' ] && ok "the default account has a password" || bad "the default account has no password hash"

# The boot partition.
cmp -s "$P1/boot.img" "$BOOT" && ok "p1's /boot.img is the boot image" || bad "p1's /boot.img is missing or not the boot image"
cmp -s "$P1/initramfs" "$W/ramdisk" && ok "the boot image's ramdisk is p1's /initramfs" ||
	bad "the boot image's ramdisk is not p1's /initramfs"
for i in initramfs initramfs-extra; do
	g=$P1/$i
	if [ -f "$g" ] && [ "$(head -c 2 "$g" | od -A n -t x1 | tr -d ' \n')" = 1f8b ] && gzip -dc "$g" > /dev/null 2>&1; then
		ok "p1's /$i: gzip, whole"
	else
		bad "p1's /$i is missing, not gzip or not whole"
	fi
done

# --- the kernels, gunzipped, and the banner ---------------------------------------
set -- boot.img "$BOOT"
for v in "$P1"/vmlinuz*; do
	if [ -f "$v" ]; then set -- "$@" "/boot/${v##*/}" "$v"; fi
done
[ $# -gt 2 ] || bad "no /boot/vmlinuz* in p1"
mkdir -p "$W/k"
python3 -I - "$W/k" "$KUSER" "$KHOST" "$@" > "$W/k.out" << 'EOF' || echo "FAIL: the kernel checks stopped (python3 error above)" >> "$W/k.out"
import re, struct, sys, zlib

out, kuser, khost = sys.argv[1], sys.argv[2].encode(), sys.argv[3].encode()
args = sys.argv[4:]


def gunzip(data):
    """The first whole gzip stream in data, or None."""
    i = data.find(b"\x1f\x8b\x08")
    while i >= 0:
        d = zlib.decompressobj(31)
        try:
            r = d.decompress(data[i:])
            if d.eof:
                return r
        except zlib.error:
            pass
        i = data.find(b"\x1f\x8b\x08", i + 1)
    return None


for n in range(0, len(args), 2):
    label, path = args[n], args[n + 1]
    with open(path, "rb") as f:
        data = f.read()
    if label == "boot.img":
        ksize = struct.unpack_from("<I", data, 8)[0]
        page = struct.unpack_from("<I", data, 36)[0]
        data = data[page:page + ksize]
    k = gunzip(data)
    if k is None:
        print("FAIL: kernel %s: no whole gzip stream" % label)
        continue
    with open("%s/kernel-%d" % (out, n // 2), "wb") as f:
        f.write(k)
    found = re.findall(rb"Linux version \S+ \(([^@()\s]+)@([^()\s]+)\)", k)
    other = [x for x in found if x != (kuser, khost)]
    if not found:
        print("FAIL: kernel %s: no Linux version banner" % label)
    elif other:
        print("FAIL: kernel %s: %d of %d banners name another user or host" % (label, len(other), len(found)))
    else:
        print("ok: kernel %s: %d banner(s), all %s@%s" % (label, len(found), kuser.decode(), khost.decode()))
EOF
cat "$W/k.out"
n=$(grep -c '^FAIL: ' "$W/k.out" || true)
FAILS=$((FAILS + n))
# The start-up files are gzip too: their contents are counted gunzipped.
mkdir -p "$W/s"
for i in initramfs initramfs-extra; do
	if [ -f "$P1/$i" ]; then gzip -dc "$P1/$i" > "$W/s/$i" 2> /dev/null || rm -f "$W/s/$i"; fi
done

# --- the proof: no value of the build host, counted in raw bytes ------------------
counted=0
i=0
while IFS="$TAB" read -r kind value; do
	i=$((i + 1))
	[ -n "$value" ] || continue
	case $value in
	localhost | localhost.localdomain | localdomain | local | lan | home | internal | home.arpa)
		echo "proof: value $i ($kind): skipped, a generic name"
		continue
		;;
	esac
	word=
	case $kind in
	user | host | domain | addr) word=word ;;
	fqdn) case $value in *.*) ;; *) word=word ;; esac ;;
	esac
	# raw_count fails closed (a read or grep error gives no count): any such
	# error fails the value.
	err=0
	ni=$(raw_count "$IMGRAW" "$value" $word) || { ni=0; err=1; }
	nk=0
	for kf in "$W"/k/kernel-*; do
		[ -f "$kf" ] || continue
		c=$(raw_count "$kf" "$value" $word) || { c=0; err=1; }
		nk=$((nk + c))
	done
	ns=0
	for sf in "$W"/s/*; do
		[ -f "$sf" ] || continue
		c=$(raw_count "$sf" "$value" $word) || { c=0; err=1; }
		ns=$((ns + c))
	done
	counted=$((counted + 1))
	if [ "$err" = 1 ]; then
		bad "proof: value $i ($kind): not counted (a read or grep error)"
	elif [ "$ni" -eq 0 ] && [ "$nk" -eq 0 ] && [ "$ns" -eq 0 ]; then
		ok "proof: value $i ($kind): image 0, kernels 0, start-up files 0"
	else
		bad "proof: value $i ($kind): image $ni, kernels $nk, start-up files $ns"
	fi
done < "$PROOF_VALUES"
[ "$counted" -gt 0 ] || bad "proof: PROOF_VALUES held no value to count"

# --- printed ------------------------------------------------------------------------
echo "repositories: $(tr '\n' ' ' 2> /dev/null < "$R/etc/apk/repositories" || true)"
echo "host name: $(cat "$R/etc/hostname" 2> /dev/null || true)"
echo "world: $(wc -l 2> /dev/null < "$R/etc/apk/world" || echo no) lines"
echo "accounts: $(cut -d: -f1 "$R/etc/passwd" 2> /dev/null | tr '\n' ' ')"
awk '/^P:/ { p = substr($0, 3) } /^V:/ && (p ~ /^device-amazon-biscuit/ || p == "linux-amazon-biscuit" || p == "postmarketos-mkinitfs") {
	print "installed: " p " " substr($0, 3) }' "$R/lib/apk/db/installed" 2> /dev/null || true
echo "/tmp: $(ls -A "$R/tmp" 2> /dev/null | tr '\n' ' ')"

if [ "$FAILS" -eq 0 ]; then
	echo "image check: all passed"
else
	echo "image check: $FAILS failed"
fi
}

checks > "$W/out" 2>&1
[ "$FAILS" -eq 0 ]
