#!/usr/bin/env python3
"""Fixtures for installer/tests/disk-fixture.sh: a stand-in eMMC for the
install and stock-restore zips, and the checks the harness runs on it.

    make-fixture.py disk OUT [--layout L] [--total N]
        A sparse disk image with the geometry of fixtures/stock-layout.txt
        (L = stock, the default) or a variant the zips refuse or treat
        apart: merged-without-stubs, legacy, unknown, none (no table). The
        partition tables are made here, with a disk GUID and partition GUIDs
        drawn at random each time: no unit's own table is used. The first and
        last sector of every partition hold a line naming it, so that a write
        to the wrong place shows.
    make-fixture.py backup DISK DIR [--serial S] [--format F]
        The backup the backup zip would make of DISK: raw/ (both tables, the
        two eMMC boot areas, partitions 1-12), assets/ (stand-in firmware),
        earcon/, an empty led/, info.txt and SHA256SUMS.
    make-fixture.py payload DIR [--mib N]
        What the install zip carries: pmos.img (N MiB, default 4) and
        pmos.img.xz inside install.zip, an Android boot.img whose kernel has
        MediaTek's header, and payload SHA256SUMS as build_zips.py writes it.
    make-fixture.py store OUT
        What the stand-in mke2fs writes to persist: 16 MiB holding an ext4
        superblock's magic and the label biscuit-opt.
    make-fixture.py copy SRC DST      a copy that keeps holes
    make-fixture.py digest FILE       sha256 of the content (holes and zero
                                      blocks alike), printed
    make-fixture.py zero FILE FIRST LAST
        exit 0 if sectors FIRST..LAST are all zero
    make-fixture.py scan PATH...
        exit 1 if any file holds an address-like run (hardware or IPv4), an
        e-mail address, a serial-like token, or (BISCUIT_PRIVATE_NAMES = a
        file of names, one per line, never printed) any of those names, as
        ASCII or UTF-16. Prints counts only.
    make-fixture.py arith FILE...
        Evaluates every $(( )) of the given shell scripts over the values the
        Echo gives them (the fixture's geometry; sizes up to a boot slot) and
        exit 1 if any value, intermediate ones included, leaves the signed
        32-bit range TWRP's shell computes in.
"""
import argparse
import ast
import gzip
import hashlib
import lzma
import os
import re
import struct
import sys
import uuid
import zipfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
LAYOUT = os.path.join(HERE, "fixtures", "stock-layout.txt")
SECTOR = 512
# 0FC63DAF-8483-4772-8E79-3D69D8477DE4 (Linux data), as stored on disk.
LINUX_DATA = uuid.UUID("0fc63daf-8483-4772-8e79-3d69d8477de4").bytes_le
# amonet's protective MBR record, as biscuit-tool.c accepts it.
AMONET_PMBR = bytes([0x00, 0x00, 0x02, 0x00, 0xee, 0xff, 0xff, 0xff,
                     0x01, 0x00, 0x00, 0x00, 0xff, 0xff, 0xff, 0xff])
MERGED_FIRST = 294912
STUB = 2048
PREFIX_COUNT = 12


def read_layout(total=None):
    parts, disk_total = [], None
    with open(LAYOUT) as f:
        for line in f:
            line = line.split("#", 1)[0].split()
            if not line:
                continue
            if line[0] == "total":
                disk_total = int(line[1])
                continue
            parts.append((line[0], int(line[1]), line[2]))
    total = total or disk_total
    last = total - 34
    return total, [(n, a, last if b == "end" else int(b)) for n, a, b in parts]


def layout_of(kind, total):
    total, stock = read_layout(total)
    last = total - 34
    prefix = stock[:PREFIX_COUNT]
    if kind == "stock":
        return total, stock
    if kind == "merged-without-stubs":
        return total, prefix + [("userdata", MERGED_FIRST, last)]
    if kind == "legacy":
        # an intermediate table of the retired Python installer: a name ending in _x
        return total, stock[:-1] + [("userdata_x", stock[-1][1], last)]
    if kind == "unknown":
        # the stock names, but cache one sector short
        return total, stock[:14] + [("cache", stock[14][1], stock[14][2] - 1), stock[15]]
    if kind == "none":
        return total, None
    sys.exit("unknown layout %r" % kind)


def gpt(total, parts):
    """(head, tail): sectors 0-33 and the last 33, as a GPT writer makes them."""
    entries = bytearray(128 * 128)
    for i, (name, first, last) in enumerate(parts):
        e = LINUX_DATA + uuid.uuid4().bytes_le + struct.pack("<QQQ", first, last, 0)
        e += name.encode("utf-16-le").ljust(72, b"\0")
        entries[i * 128:(i + 1) * 128] = e
    acrc = zlib.crc32(entries) & 0xffffffff
    disk_guid = uuid.uuid4().bytes_le

    def header(my, alt, array):
        h = bytearray(struct.pack("<8sIIIIQQQQ16sQIII", b"EFI PART", 0x00010000, 92, 0, 0,
                                  my, alt, 34, total - 34, disk_guid, array, 128, 128, acrc))
        struct.pack_into("<I", h, 16, zlib.crc32(h) & 0xffffffff)
        return bytes(h).ljust(SECTOR, b"\0")

    mbr = bytearray(SECTOR)
    mbr[446:462] = AMONET_PMBR
    mbr[510:512] = b"\x55\xaa"
    head = bytes(mbr) + header(1, total - 1, 2) + bytes(entries)
    tail = bytes(entries) + header(total - 1, 1, total - 33)
    assert len(head) == 34 * SECTOR and len(tail) == 33 * SECTOR
    return head, tail


def mark(name, where):
    line = ("fixture partition %s, %s sector\n" % (name, where)).encode()
    return (line * (SECTOR // len(line) + 1))[:SECTOR]


def cmd_disk(a):
    total, parts = layout_of(a.layout, a.total)
    with open(a.out, "wb") as f:
        f.truncate(total * SECTOR)
        if parts is None:
            return
        head, tail = gpt(total, parts)
        f.seek(0)
        f.write(head)
        f.seek((total - 33) * SECTOR)
        f.write(tail)
        for name, first, last in parts:
            f.seek(first * SECTOR)
            f.write(mark(name, "first"))
            f.seek(last * SECTOR)
            f.write(mark(name, "last"))


def read_sectors(path, first, count):
    with open(path, "rb") as f:
        f.seek(first * SECTOR)
        data = f.read(count * SECTOR)
    if len(data) != count * SECTOR:
        sys.exit("%s: short read at sector %d" % (path, first))
    return data


def write_file(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def sums(folder):
    """SHA256SUMS as the backup zip writes it: './path', sorted, COPIED and
    the sums file itself left out."""
    lines = []
    for root, _, files in os.walk(folder):
        for name in files:
            rel = os.path.relpath(os.path.join(root, name), folder).replace(os.sep, "/")
            if rel in ("SHA256SUMS", "COPIED"):
                continue
            with open(os.path.join(folder, rel), "rb") as f:
                lines.append("%s  ./%s\n" % (hashlib.sha256(f.read()).hexdigest(), rel))
    with open(os.path.join(folder, "SHA256SUMS"), "w", newline="\n") as f:
        f.writelines(sorted(lines, key=lambda l: l.split("  ", 1)[1]))


def cmd_backup(a):
    size = os.path.getsize(a.disk)
    total = size // SECTOR
    _, stock = read_layout(total)
    d = a.dir
    write_file(os.path.join(d, "raw", "gpt-head.bin"), read_sectors(a.disk, 0, 34))
    write_file(os.path.join(d, "raw", "gpt-tail.bin"), read_sectors(a.disk, total - 33, 33))
    for area in ("mmcblk0boot0", "mmcblk0boot1"):
        write_file(os.path.join(d, "raw", area + ".img"), mark(area, "stand-in") * 8)
    for name, first, last in stock[:PREFIX_COUNT]:
        write_file(os.path.join(d, "raw", name + ".img"), read_sectors(a.disk, first, last - first + 1))
    for rel in ("WIFI_RAM_CODE", "mediatek/ROMv2_lm_patch_1_0_hdr.bin",
                "mediatek/ROMv2_lm_patch_1_1_hdr.bin", "i2s_to_spi_v34.bin"):
        write_file(os.path.join(d, "assets", "firmware", rel), ("stand-in firmware %s\n" % rel).encode())
    write_file(os.path.join(d, "assets", "SOURCES"), b"stand-in sources\n")
    write_file(os.path.join(d, "earcon", "wake.mp3"), b"stand-in sound\n")
    os.makedirs(os.path.join(d, "led"), exist_ok=True)
    info = ["serial=%s" % a.serial]
    if a.format != "none":
        info.append("format=%s" % a.format)
    info += ["made_by=amazon-biscuit-backup v2", "led_count=0", "date=2026-01-01T00:00:00Z",
             "twrp=fixture", "layout=v2_stock_geometry", "total_sectors=%d" % total, "firmware_complete=1"]
    write_file(os.path.join(d, "info.txt"), ("\n".join(info) + "\n").encode())
    sums(d)


def newc(name, mode, data):
    nb = name.encode() + b"\0"
    hdr = "070701" + "".join("%08x" % v for v in (0, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(nb), 0))
    out = hdr.encode() + nb
    out += b"\0" * ((4 - len(out) % 4) % 4)
    out += data + b"\0" * ((4 - len(data) % 4) % 4)
    return out


def pad(data, page=2048):
    return data + b"\0" * ((page - len(data) % page) % page)


def boot_image():
    body = b"stand-in kernel\n" * 192
    kernel = struct.pack("<II", 0x58881688, len(body)) + b"KERNEL"
    kernel = kernel.ljust(512, b"\0") + body
    cpio = newc("init", 0o100755, b"#!/bin/sh\n") + newc("TRAILER!!!", 0, b"")
    ramdisk = gzip.compress(cpio, mtime=0)
    hdr = bytearray(2048)
    struct.pack_into("<8sIIIIIIIII", hdr, 0, b"ANDROID!", len(kernel), 0x40008000, len(ramdisk),
                     0x45000000, 0, 0x40f00000, 0x4e000000, 2048, 0)
    cmdline = b"bootopt=64S3,32N2,64N2 pmos_boot_uuid=fixture pmos_root_uuid=fixture"
    hdr[64:64 + len(cmdline)] = cmdline
    return bytes(hdr) + pad(kernel) + pad(ramdisk)


def cmd_payload(a):
    os.makedirs(a.dir, exist_ok=True)
    line = b"stand-in postmarketOS image\n"
    img = (line * ((a.mib << 20) // len(line) + 1))[:a.mib << 20]
    boot = boot_image()
    write_file(os.path.join(a.dir, "pmos.img"), img)
    write_file(os.path.join(a.dir, "boot.img"), boot)
    # CRC32, as build_zips.py: what busybox's unxz reads.
    xz = lzma.compress(img, format=lzma.FORMAT_XZ, check=lzma.CHECK_CRC32)
    with zipfile.ZipFile(os.path.join(a.dir, "install.zip"), "w") as z:
        z.writestr(zipfile.ZipInfo("payload/pmos.img.xz", date_time=(2026, 1, 1, 0, 0, 0)), xz)
    write_file(os.path.join(a.dir, "SHA256SUMS"), (
        "version=vTEST\nbuild=r0\ncore=6-r0\npmos.img %s %d\nboot.img %s %d\n" % (
            hashlib.sha256(img).hexdigest(), len(img), hashlib.sha256(boot).hexdigest(), len(boot))).encode())


def cmd_store(a):
    img = bytearray(16 << 20)
    struct.pack_into("<H", img, 1024 + 0x38, 0xEF53)
    img[1024 + 0x78:1024 + 0x78 + 11] = b"biscuit-opt"
    write_file(a.out, bytes(img))


def extents(f, size):
    """(start, end) of the data in f; the whole file where holes are unknown."""
    fd, off, out = f.fileno(), 0, []
    try:
        while off < size:
            try:
                start = os.lseek(fd, off, os.SEEK_DATA)
            except OSError:
                break
            end = os.lseek(fd, start, os.SEEK_HOLE)
            out.append((start, end))
            off = end
        return out
    except (AttributeError, OSError):
        return [(0, size)]


def blocks(path, lo=0, hi=None, bs=4096):
    """(index, block) for each block in [lo, hi) holding a nonzero byte."""
    size = os.path.getsize(path)
    hi = size if hi is None else min(hi, size)
    with open(path, "rb") as f:
        for start, end in extents(f, size):
            start, end = max(start, lo), min(end, hi)
            pos = start // bs * bs
            while pos < end:
                a, b = max(pos, start), min(pos + bs, end)
                f.seek(a)
                data = f.read(b - a)
                if data.count(0) != len(data):
                    yield a, data
                pos += bs


def cmd_copy(a):
    size = os.path.getsize(a.src)
    with open(a.src, "rb") as src, open(a.dst, "wb") as dst:
        dst.truncate(size)
        for start, end in extents(src, size):
            src.seek(start)
            dst.seek(start)
            while start < end:
                b = src.read(min(1 << 20, end - start))
                dst.write(b)
                start += len(b)


def cmd_digest(a):
    # Per aligned block, whatever the extents: the same content gives the
    # same digest however its holes lie.
    h = hashlib.sha256(struct.pack("<Q", os.path.getsize(a.file)))
    whole = {}
    for pos, b in blocks(a.file):
        k = pos // 4096 * 4096
        blk = whole.setdefault(k, bytearray(4096))
        blk[pos - k:pos - k + len(b)] = b
    for k in sorted(whole):
        h.update(struct.pack("<Q", k) + bytes(whole[k]))
    print(h.hexdigest())


def cmd_zero(a):
    for pos, _ in blocks(a.file, a.first * SECTOR, (a.last + 1) * SECTOR):
        print("nonzero data at byte %d" % pos)
        sys.exit(1)


# --- the identifier scan ---------------------------------------------------------

TEXT_PATTERNS = {
    "hardware-address-like": rb"(?<![0-9A-Fa-f:-])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:-])",
    "ipv4-address-like": rb"(?<![0-9.])(?:(?:25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])\.){3}(?:25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])(?![0-9.])",
    "e-mail-like": rb"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.-]+",
    # 12-20 capitals and digits, both present: how serial numbers look
    "serial-like": rb"(?<![A-Za-z0-9])(?=[A-Z0-9]*[0-9])(?=[A-Z0-9]*[A-Z])[A-Z0-9]{12,20}(?![A-Za-z0-9])",
}


def utf16_runs(data):
    return b"\n".join(m.group(0).decode("utf-16-le").encode("ascii", "replace")
                      for m in re.finditer(rb"(?:[\x20-\x7e]\x00){4,}", data))


def cmd_scan(a):
    names = []
    if os.environ.get("BISCUIT_PRIVATE_NAMES"):
        with open(os.environ["BISCUIT_PRIVATE_NAMES"], "rb") as f:
            names = [l.strip().lower() for l in f.read().splitlines() if l.strip()]
    files = []
    for p in a.paths:
        if os.path.isdir(p):
            files += [os.path.join(r, n) for r, _, ns in os.walk(p) for n in ns]
        else:
            files.append(p)
    hits = {k: 0 for k in list(TEXT_PATTERNS) + ["private-name"]}
    for path in sorted(files):
        with open(path, "rb") as f:
            data = f.read()
        texts = (data, utf16_runs(data))
        for kind, pat in TEXT_PATTERNS.items():
            hits[kind] += sum(len(re.findall(pat, t)) for t in texts)
        low = [t.lower() for t in texts]
        hits["private-name"] += sum(t.count(n) for n in names for t in low)
    print("scan: %d file(s), %d private name(s) given; %s" % (
        len(files), len(names), ", ".join("%s %d" % kv for kv in hits.items())))
    sys.exit(1 if any(hits.values()) else 0)


# --- the 32-bit arithmetic check --------------------------------------------------

INT32 = (-(1 << 31), (1 << 31) - 1)
BOOT_SLOT = 16 << 20
# The values each name takes on an Echo: the fixture's geometry exactly, and
# up to a boot slot's 16 MiB for sizes, offsets inside it and positional
# arguments (sector numbers in the zips never pass the disk's 7.6 million).
VALUES = {
    "TOTAL": (7634944, 7634944), "LAST": (7634910, 7634910),
    "MERGED_FIRST": (MERGED_FIRST, MERGED_FIRST), "STUB": (STUB, STUB),
    "span": (0, 7634944), "mib": (0, 7634944 // 2048), "rest": (0, 2047),
    "size": (0, BOOT_SLOT), "n": (0, BOOT_SLOT), "k": (0, BOOT_SLOT), "r": (0, BOOT_SLOT),
    "i": (0, 64),
    "P1": (0, 7634944), "P2": (0, 7634944), "P3": (0, BOOT_SLOT),
    "CMD_STAT": (0, BOOT_SLOT),
}
COMMANDS = {"$BB stat -c %s $WORK/boot-owner.img": "CMD_STAT"}


def arith_exprs(text):
    """Every $(( ... )) in text outside comments, inner $( ) replaced by a name."""
    out = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        i = 0
        while True:
            i = line.find("$((", i)
            if i < 0:
                break
            j, depth, expr = i + 3, 2, ""
            while j < len(line) and depth:
                if line.startswith("$(", j) and not line.startswith("$((", j):
                    k, d = j + 2, 1
                    while k < len(line) and d:
                        d += {"(": 1, ")": -1}.get(line[k], 0)
                        k += 1
                    cmd = line[j + 2:k - 1]
                    expr += COMMANDS.get(cmd, "UNKNOWN_COMMAND")
                    j = k
                    continue
                c = line[j]
                depth += {"(": 1, ")": -1}.get(c, 0)
                if depth >= 2:
                    expr += c
                j += 1
            out.append((lineno, expr.strip()))
            i = j
    return out


def interval(node):
    if isinstance(node, ast.Expression):
        return interval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, int):
        return node.value, node.value
    if isinstance(node, ast.Name):
        if node.id not in VALUES:
            raise ValueError("no value for %s" % node.id)
        return VALUES[node.id]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        lo, hi = interval(node.operand)
        return -hi, -lo
    if isinstance(node, ast.BinOp):
        (a, b), (c, d) = interval(node.left), interval(node.right)
        if isinstance(node.op, ast.Add):
            r = a + c, b + d
        elif isinstance(node.op, ast.Sub):
            r = a - d, b - c
        elif isinstance(node.op, ast.Mult):
            p = (a * c, a * d, b * c, b * d)
            r = min(p), max(p)
        elif isinstance(node.op, (ast.FloorDiv, ast.Mod)):
            if c <= 0 or a < 0:
                raise ValueError("division by a value that may be zero or negative")
            r = (a // d, b // c) if isinstance(node.op, ast.FloorDiv) else (0, min(b, d - 1))
        else:
            raise ValueError("operator %s" % type(node.op).__name__)
        for v in r:
            if not INT32[0] <= v <= INT32[1]:
                raise OverflowError("reaches %d" % v)
        return r
    raise ValueError("syntax %s" % type(node).__name__)


def cmd_arith(a):
    count, worst, bad = 0, 0, 0
    for path in a.files:
        with open(path) as f:
            text = f.read()
        for lineno, expr in arith_exprs(text):
            count += 1
            py = re.sub(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", r"\1", expr)
            py = re.sub(r"\$([1-9])", r"P\1", py).replace("/", "//")
            try:
                lo, hi = interval(ast.parse(py, mode="eval"))
                worst = max(worst, abs(lo), abs(hi))
            except (ValueError, OverflowError, SyntaxError) as e:
                bad += 1
                print("%s:%d: $((%s)): %s" % (os.path.basename(os.path.dirname(path)) + "/" +
                                               os.path.basename(path), lineno, expr, e))
    print("arith: %d expression(s) in %d file(s), largest value %d, %d outside 32 bits or unreadable" % (
        count, len(a.files), worst, bad))
    sys.exit(1 if bad or not count else 0)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("disk")
    p.add_argument("out")
    p.add_argument("--layout", default="stock")
    p.add_argument("--total", type=int)
    p = sub.add_parser("backup")
    p.add_argument("disk")
    p.add_argument("dir")
    p.add_argument("--serial", default="TESTSERIAL")
    p.add_argument("--format", default="2")
    p = sub.add_parser("payload")
    p.add_argument("dir")
    p.add_argument("--mib", type=int, default=4)
    p = sub.add_parser("store")
    p.add_argument("out")
    p = sub.add_parser("copy")
    p.add_argument("src")
    p.add_argument("dst")
    p = sub.add_parser("digest")
    p.add_argument("file")
    p = sub.add_parser("zero")
    p.add_argument("file")
    p.add_argument("first", type=int)
    p.add_argument("last", type=int)
    p = sub.add_parser("sums")
    p.add_argument("dir")
    p = sub.add_parser("scan")
    p.add_argument("paths", nargs="+")
    p = sub.add_parser("arith")
    p.add_argument("files", nargs="+")
    a = ap.parse_args()
    if a.cmd == "sums":
        sums(a.dir)
        return
    globals()["cmd_" + a.cmd](a)


if __name__ == "__main__":
    main()
