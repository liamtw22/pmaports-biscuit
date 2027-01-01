#!/bin/sh
# Assertion 2: `biscuit-boot-update build` made a good boot image.
#
#     assert-boot-image.sh IMAGE
#
# IMAGE is what `biscuit-boot-update build IMAGE` wrote in the upgraded root.
# The bootloader reads boot_a as an Android image with 2048-byte pages whose
# kernel starts with the MediaTek header: the bytes 88 16 88 58 at 2048, then
# the kernel's size, then the word KERNEL; and its command line, bytes 64-575,
# asks for a 64-bit kernel: bootopt=64S3,32N2,64N2 (the tool turns the third
# field's 32 into 64). Anything else boots 32-bit and loops.
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/lib.sh"
canary_init boot-image
[ $# -eq 1 ] || canary_usage "assert-boot-image.sh IMAGE"
canary_need_file "$1"
IMG=$1

size=$(wc -c < "$IMG" | tr -d ' ')
if [ "$size" -lt 4096 ]; then
	canary_bad "the image is $size bytes, too short to hold a header and a kernel"
	canary_done
fi
[ "$size" -le 16777216 ] || canary_bad "the image is $size bytes; a slot holds 16777216"

[ "$(dd if="$IMG" bs=1 count=8 2>/dev/null)" = 'ANDROID!' ] || canary_bad "no ANDROID! header"
[ "$(canary_head_hex "$IMG" 36 4)" = 00080000 ] || canary_bad "the page size is not 2048"
[ "$(canary_head_hex "$IMG" 2048 4)" = 88168858 ] || canary_bad "the kernel does not start with 88 16 88 58"
[ "$(dd if="$IMG" bs=1 skip=2056 count=6 2>/dev/null)" = KERNEL ] || canary_bad "the kernel header does not say KERNEL"

cmd=$(dd if="$IMG" bs=1 skip=64 count=512 2>/dev/null | tr '\0' '\n' | sed -n 1p)
case " $cmd " in
*" bootopt=64S3,32N2,64N2 "*) ;;
*) canary_bad "the command line has no bootopt=64S3,32N2,64N2" ;;
esac
canary_done
