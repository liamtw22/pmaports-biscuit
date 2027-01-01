#!/bin/sh
# Host test of this project's changes to the MT6625L Wi-Fi driver.
#
#     sh tools/tests/test-wlan-driver.sh
#
# Needs a Linux host (or WSL) with gcc, patch and tar; installs nothing;
# refuses to run as root. Temporary files go under TMPDIR.
#
# It unpacks the driver tarball of the kernel package and applies the .diff
# files the way prepare() does (the APKBUILD's order, no fuzz). Then it cuts
# the driver's own functions out of the source and runs them against
# stand-ins for the kernel and the chip (wlan/harness.c):
#   group key  what is sent to the chip when the router renews the group key,
#              10 and 20 s later, and when the link, the keys or the driver
#              go away in between; the multicast filter after an association
#   hotspot    the elements of a phone that joins, with element 255
# The same runs on the driver without the two changes must show both faults.
# The chip is a model made from other people's measurements: only an Echo
# shows that the change helps there.
# Prints PASS or FAIL per check; exits 1 if any check failed.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
PKG=${KERNEL_PKG_DIR:-$HERE/../../device/testing/linux-amazon-biscuit}
[ "$(id -u)" = 0 ] && { echo "refusing to run as root" >&2; exit 2; }
for c in gcc patch tar awk; do command -v $c >/dev/null || { echo "no $c" >&2; exit 2; }; done
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
trap 'exit 130' INT TERM
FAILED=0
say() { if [ "$1" = 0 ]; then echo "PASS: $2"; else echo "FAIL: $2"; FAILED=1; fi; }

TAR=$(sed -n '/^source="/,/^"/p' "$PKG/APKBUILD" | sed -n 's/^[[:space:]]*\(mt6625l-wlan-.*\.tar\.gz\)$/\1/p')
# the .diff files prepare() applies, in its order
DIFFS=$(sed -n '/^prepare() {/,/^}/p' "$PKG/APKBUILD" | grep -v '^[[:space:]]*#' | grep -o 'mt6625l-[a-z0-9-]*\.diff')
SRC=$(sed -n '/^source="/,/^"/p' "$PKG/APKBUILD" | sed -n 's/^[[:space:]]*\(mt6625l-.*\.diff\)$/\1/p')
[ -n "$TAR" ] && [ -n "$DIFFS" ] || { echo "no driver tarball or no .diff in $PKG/APKBUILD" >&2; exit 2; }
[ "$DIFFS" = "$SRC" ]; say $? "every driver .diff in source= is applied by prepare(), in the same order"

mkdir "$T/new" "$T/old"
tar -xzf "$PKG/$TAR" -C "$T/new" && tar -xzf "$PKG/$TAR" -C "$T/old" || exit 2
for d in $DIFFS; do
	(cd "$T/new" && patch -p1 -F0 -N -s --no-backup-if-mismatch -i "$PKG/$d"); say $? "$d applies with no fuzz"
	case $d in *group-key*|*hotspot*) continue ;; esac
	(cd "$T/old" && patch -p1 -F0 -N -s --no-backup-if-mismatch -i "$PKG/$d") >/dev/null
done

# cut DIR: write DIR/keys.inc and DIR/assoc.inc
cut_out() {
	awk '/^#define GTK_REINSTALL_DELAY_MS/ { on = 1 }
	     /^int$/ { hold = $0; next }
	     /^mtk_cfg80211_add_key\(struct wiphy/ { on = 1; if (hold != "") print hold }
	     /^int mtk_cfg80211_del_key\(struct wiphy/ { on = 1 }
	     { hold = "" }
	     on { print }
	     on && /^}/ && fn { on = 0; fn = 0 }
	     /^mtk_cfg80211_add_key\(|^int mtk_cfg80211_del_key\(/ { fn = 1 }' \
		"$1/mt6625l/os/linux/gl_cfg80211.c" > "$1/keys.inc"
	# the real loop over the elements; its known elements need the whole driver, so only the default branch is kept
	{
		echo '	static VERIFY_IE_ENTRY_T rxAssocReqIETable[] = {'
		sed -n '/^VERIFY_IE_ENTRY_T rxAssocReqIETable\[\] = {/,/^};/p' "$1/mt6625l/mgmt/assoc.c" | sed 1d
		echo '	IE_FOR_EACH(pucIE, u2IELength, u2Offset) {'
		echo '		seen++;'
		echo '		switch (IE_ID(pucIE)) {'
		awk '/^WLAN_STATUS assocProcessRxAssocReqFrame\(/ { f = 1 }
		     f && /^\t\tdefault:/ { on = 1 }
		     on { print }
		     on && /end of IE_FOR_EACH/ { exit }' "$1/mt6625l/mgmt/assoc.c" | sed 's/return WLAN_STATUS_SUCCESS;/return -1;/'
	} > "$1/assoc.inc"
	grep -q 'pfnVarifyIE(prAdapter' "$1/assoc.inc" && grep -q '^int mtk_cfg80211_del_key' "$1/keys.inc" &&
		grep -q '^mtk_cfg80211_add_key(' "$1/keys.inc"
}
for v in new old; do
	cut_out "$T/$v"; say $? "$v driver: the functions are found"
	f=; [ $v = new ] && f=-DFIXED
	gcc -std=gnu11 -g -O1 -fsanitize=undefined -fno-sanitize=null,pointer-overflow -Wall -Wno-unused -Wno-misleading-indentation $f \
		-I "$T/$v" -o "$T/$v/run" "$HERE/wlan/harness.c" 2> "$T/$v/cc.txt"
	r=$?; say $r "$v driver: compiles in the harness"
	[ $r = 0 ] || { head -20 "$T/$v/cc.txt"; continue; }
	echo "--- $v driver"
	"$T/$v/run"; say $? "$v driver: all of the above as expected"
done

# at unload: after the flag that stops new key operations, before the driver's thread is told to stop
awk '/^static VOID wlanRemove\(/ { f = 1 }
     f && /g_u4HaltFlag = 1;/ { a = NR }
     f && /mtk_cfg80211_gtk_reinstall_stop\(\);/ { b = NR }
     f && /set_bit\(GLUE_FLAG_HALT_BIT/ { c = NR }
     f && /^}/ { exit }
     END { exit !(a && b && c && a < b && b < c) }' "$T/new/mt6625l/os/linux/gl_init.c"
say $? "unload stops the installs at the right place"
[ "$(grep -c 'mtk_cfg80211_gtk_reinstall_invalidate();' "$T/new/mt6625l/os/linux/gl_kal.c")" = 2 ]
say $? "a connection and a disconnection both drop a pending install"
exit $FAILED
