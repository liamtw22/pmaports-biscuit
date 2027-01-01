#!/bin/sh
# Helpers of the canary (tools/canary): sourced by run.sh, collect.sh and every
# assert-*.sh. Plain POSIX sh (dash, busybox ash). Prints nothing by itself.
#
# An assertion calls canary_init NAME, then canary_bad MSG for each problem it
# finds, then canary_done: the last line is "PASS NAME" (exit 0) or
# "FAIL NAME (N problem(s))" (exit 1). Bad usage or a missing input file is exit
# 2 with a message on stderr. Messages name package files, libraries and
# modules of a public image, never a value taken from a device.

CANARY_NAME=${CANARY_NAME:-canary}
CANARY_BAD=0

canary_init() {
	CANARY_NAME=$1
	CANARY_BAD=0
}

canary_bad() {
	CANARY_BAD=$((CANARY_BAD + 1))
	printf '  - %s\n' "$*"
}

canary_note() {
	printf '  . %s\n' "$*"
}

canary_usage() {
	printf 'usage: %s\n' "$1" >&2
	exit 2
}

canary_need_file() {
	[ -f "$1" ] || { printf '%s: no such file: %s\n' "$CANARY_NAME" "$1" >&2; exit 2; }
}

canary_need_dir() {
	[ -d "$1" ] || { printf '%s: no such folder: %s\n' "$CANARY_NAME" "$1" >&2; exit 2; }
}

canary_done() {
	if [ "$CANARY_BAD" -eq 0 ]; then
		printf 'PASS %s\n' "$CANARY_NAME"
		exit 0
	fi
	printf 'FAIL %s (%s problem(s))\n' "$CANARY_NAME" "$CANARY_BAD"
	exit 1
}

# canary_head_hex FILE OFFSET COUNT: the bytes as lower-case hex, no spaces.
canary_head_hex() {
	od -An -tx1 -j "$2" -N "$3" "$1" | tr -d ' \n'
}

# canary_whole_gzip FILE: gzip magic and a whole stream. Prints the reason.
canary_whole_gzip() {
	[ -s "$1" ] || { echo "is empty"; return 1; }
	[ "$(canary_head_hex "$1" 0 2)" = 1f8b ] || { echo "is not gzip"; return 1; }
	gzip -t "$1" 2>/dev/null || { echo "is cut short or damaged"; return 1; }
	return 0
}

# canary_network_failure LOG: succeeds, and prints the first such line (cut to
# 160 characters), when LOG shows a fetch that failed for want of a network: a
# repository that could not be reached or resolved. apk says "unable to fetch",
# "temporary error" or "DNS lookup error"; curl and busybox wget the rest. The
# phrases are whole ones, not the bare word "network", which package names hold,
# nor a bare "timed out", which a route's own time limit prints.
canary_network_failure() {
	_nl=$(grep -i -E 'unable to fetch|temporary error|could not resolve|dns lookup error|network is unreachable|network error|no route to host|connection (refused|reset|timed out)|operation timed out|name or service not known|failed to connect|could not connect' "$1" 2> /dev/null | sed -n 1p)
	[ -n "$_nl" ] || return 1
	printf '%s\n' "$_nl" | cut -c1-160
}

# canary_lines FILE: the lines that are neither empty nor comments (#).
canary_lines() {
	sed -e 's/^[[:space:]]*//' -e '/^#/d' -e '/^$/d' "$1"
}

# canary_vercmp A B: prints < = or > for two apk package versions, A against B.
# It is the compare assertion 3 uses when CANARY_VERCMP is not set, so the check
# needs no apk on the machine that runs it (the CI runner is an Ubuntu host).
# The order is apk's: dotted numbers, an optional letter, suffixes (_alpha <
# _beta < _pre < _rc < none < _cvs < _svn < _git < _hg < _p, each with a
# number), then the package release (-rN). Leading zeros in a number are not
# read as a fraction (apk's one special case); no version of boot-deploy has them.
canary_vercmp() {
	awk -v a="$1" -v b="$2" '
	function rank(s) {
		if (s == "alpha") return -4
		if (s == "beta") return -3
		if (s == "pre") return -2
		if (s == "rc") return -1
		if (s == "cvs") return 1
		if (s == "svn") return 2
		if (s == "git") return 3
		if (s == "hg") return 4
		if (s == "p") return 5
		return 0
	}
	function parse(v, p,    rev, main, suf, base, k, n, parts, m, s, i) {
		rev = 0
		if (match(v, /-r[0-9]+$/)) { rev = substr(v, RSTART + 2) + 0; v = substr(v, 1, RSTART - 1) }
		p["rev"] = rev
		suf = ""
		k = index(v, "_")
		if (k > 0) { suf = substr(v, k + 1); v = substr(v, 1, k - 1) }
		p["letter"] = ""
		if (match(v, /[a-z]$/)) { p["letter"] = substr(v, RSTART); v = substr(v, 1, RSTART - 1) }
		p["nn"] = split(v, parts, ".")
		for (i = 1; i <= p["nn"]; i++) p["n" i] = parts[i] + 0
		p["ns"] = 0
		if (suf != "") {
			n = split(suf, parts, "_")
			for (i = 1; i <= n; i++) {
				s = parts[i]
				m = s
				sub(/[0-9]+$/, "", m)
				p["ns"]++
				p["sr" p["ns"]] = rank(m)
				sub(/^[a-z]+/, "", s)
				p["sv" p["ns"]] = s + 0
			}
		}
	}
	function cmp(x, y) { return (x > y) - (x < y) }
	BEGIN {
		parse(a, A); parse(b, B)
		n = (A["nn"] > B["nn"]) ? A["nn"] : B["nn"]
		for (i = 1; i <= n; i++) {
			if (i > A["nn"]) { print "<"; exit }
			if (i > B["nn"]) { print ">"; exit }
			c = cmp(A["n" i], B["n" i])
			if (c) { print (c > 0) ? ">" : "<"; exit }
		}
		c = cmp(A["letter"], B["letter"])
		if (c) { print (c > 0) ? ">" : "<"; exit }
		n = (A["ns"] > B["ns"]) ? A["ns"] : B["ns"]
		for (i = 1; i <= n; i++) {
			ra = (i <= A["ns"]) ? A["sr" i] : 0; rb = (i <= B["ns"]) ? B["sr" i] : 0
			c = cmp(ra, rb)
			if (c) { print (c > 0) ? ">" : "<"; exit }
			va = (i <= A["ns"]) ? A["sv" i] : 0; vb = (i <= B["ns"]) ? B["sv" i] : 0
			c = cmp(va, vb)
			if (c) { print (c > 0) ? ">" : "<"; exit }
		}
		c = cmp(A["rev"], B["rev"])
		print (c > 0) ? ">" : (c < 0) ? "<" : "="
	}'
}
