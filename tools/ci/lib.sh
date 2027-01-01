# Shared by the scripts in tools/ci/ (sourced, never run). POSIX sh: dash,
# BusyBox ash and bash all run it.
#
# The pins. BUILDING.md and base-pmaports/README.md name the same values;
# tools/tests/test-ci-build.sh checks that they agree.

# pmbootstrap: its newest release (23 December 2026), taken by its tag and then
# checked against this commit, so a moved tag stops the build. 3.13.1 is the
# first that reads the package indexes Alpine makes since 23 December 2026 with
# apk-tools 3.0.15 (a long provides or depends list over several lines); older
# ones stop with "Key provides specified twice in block".
PMB_URL=https://gitlab.nura.eco/nura/pmbootstrap.git
PMB_TAG=3.13.1
PMB_COMMIT=1766d7e3661764f159cc9d9dc01f9ea8747582e0

# The pmaports tree the port is an overlay on (base-pmaports/README.md). The
# address is upstream's own name since its move to nura.eco: pmbootstrap 3.13
# finds the upstream remote only under that name (BUILDING.md section 1).
PMAPORTS_URL=https://gitlab.nura.eco/nura/pmaports.git
PMAPORTS_BASE=95f84ce1a9147de12046240998acdb7f96623a36

# postmarketOS's documented default account; the owner replaces it during
# setup (SECURITY.md).
IMAGE_PASSWORD=147147

# The name of the one non-root account a build host builds as. Any other
# account is refused unless ALLOW_ANY_BUILD_USER=1 (tools/ci/env.example).
CI_BUILD_USER_DEFAULT=biscuitci

PROG=${PROG:-${0##*/}}

log() { printf '\n==> %s\n' "$*"; }
warn() { printf '%s: %s\n' "$PROG" "$*" >&2; }
die() { printf '%s: %s\n' "$PROG" "$*" >&2; exit 1; }

# run CMD ARGS...: run it, or with BUILD_DRY_RUN=1 only print it ("+ CMD
# ARGS"). Every command of a build that changes something goes through here.
run() {
	if [ "${BUILD_DRY_RUN:-0}" = 1 ]; then
		printf '+'
		for _a in "$@"; do printf ' %s' "$_a"; done
		printf '\n'
		return 0
	fi
	"$@"
}

# is_uint VALUE: a decimal number with at least one digit and nothing else.
is_uint() {
	case $1 in
	'' | *[!0-9]*) return 1 ;;
	esac
	return 0
}

# apkbuild_var FILE NAME: the value of a plain NAME=value or NAME="value" line,
# read with sed. An APKBUILD is never sourced or evaluated here: its top-level
# code is abuild's to run, and an error in a sourced file ends a POSIX shell.
apkbuild_var() {
	sed -n "s/^$2=[\"']\{0,1\}\([^\"' ]*\).*/\1/p" "$1" | head -n 1
}

# version_of DIR: pkgver-rpkgrel of DIR/APKBUILD.
version_of() {
	_v=$(apkbuild_var "$1/APKBUILD" pkgver)
	_r=$(sed -n 's/^pkgrel=\([0-9][0-9]*\).*/\1/p' "$1/APKBUILD" | head -n 1)
	[ -n "$_v" ] && [ -n "$_r" ] || die "no pkgver/pkgrel in $1/APKBUILD"
	echo "$_v-r$_r"
}

# raw_count FILE VALUE [word]: in how many places FILE, read as bytes, holds
# VALUE; with "word", only where it stands as a whole word. NUL bytes count as
# line ends, so a long run of zeros (an image's free blocks) is no single
# line a grep could give up on; a place is a line of that text. Prints the
# count (0 when there is none); never prints VALUE. Fails closed: when FILE
# is missing, a folder or cannot be read, or tr or grep fails (grep exits
# above 1), it prints no count, says so on stderr and returns 2. A caller
# that skips missing files checks for them first.
raw_count() {
	if [ ! -r "$1" ] || [ -d "$1" ]; then
		echo "raw_count: a file to count in is missing or cannot be read" >&2
		return 2
	fi
	_rw=
	if [ "${3:-}" = word ]; then _rw=-w; fi
	# Without pipefail, tr's and grep's exit statuses come out on fd 3,
	# beside grep's count.
	_ro=$({ { tr '\000' '\n' < "$1" || echo "tr-failed $?" >&3; } |
		{ LC_ALL=C grep -a -F $_rw -c -e "$2" && _rg=0 || _rg=$?; echo "grep-exit $_rg" >&3; }; } 3>&1)
	_rn=
	_rok=0
	_rbad=0
	_rifs=$IFS
	IFS='
'
	for _rl in $_ro; do
		case $_rl in
		'grep-exit 0' | 'grep-exit 1') _rok=1 ;;
		grep-exit* | tr-failed* | *[!0-9]*) _rbad=1 ;;
		*) if [ -z "$_rn" ]; then _rn=$_rl; else _rbad=1; fi ;;
		esac
	done
	IFS=$_rifs
	if [ "$_rbad" = 1 ] || [ "$_rok" != 1 ] || [ -z "$_rn" ]; then
		echo "raw_count: a read or grep error: no count" >&2
		return 2
	fi
	echo "$_rn"
}

# changelog_section CHANGELOG RELEASE MODE [KEEP]: the section of CHANGELOG
# whose "## " heading has RELEASE as its first word, without the heading and
# without HTML comments. MODE "notes" also drops the version table and every
# "### " part whose name is not in KEEP ("|"-separated); MODE "release" keeps
# both. Runs of blank lines become one, and the ends are trimmed.
# Exit 3: no such section; 4: the heading says "(draft)"; 5: a date is still
# a placeholder (YYYY-MM-DD with MM-DD left as letters). POSIX awk: BusyBox awk,
# mawk and gawk all run it.
changelog_section() {
	awk -v rel="$2" -v mode="$3" -v keep="${4:-}" '
	function first_word(s,   a) { sub(/^##[ \t]+/, "", s); split(s, a, /[ \t]+/); return a[1] }
	function allowed(name,   k, i, nk) {
		nk = split(keep, k, "|")
		for (i = 1; i <= nk; i++) if (name == k[i]) return 1
		return 0
	}
	/^## / {
		if (insec) { insec = 0; stop = 1 }
		if (!stop && !found && first_word($0) == rel) {
			found = 1; insec = 1
			if ($0 ~ /\(draft\)/) draft = 1
		}
		next
	}
	!insec { next }
	incomment { if (index($0, "-->")) incomment = 0; next }
	/^[ \t]*<!--/ { if (!index($0, "-->")) incomment = 1; next }
	/[0-9][0-9][0-9][0-9]-MM-DD/ { placeholder = 1 }
	/^### / {
		name = $0; sub(/^###[ \t]+/, "", name); sub(/[ \t]+$/, "", name)
		skip = (mode == "notes" && !allowed(name))
	}
	skip { next }
	mode == "notes" && /^\|/ { next }
	{ line[++n] = $0 }
	END {
		if (!found) exit 3
		if (draft) exit 4
		if (placeholder) exit 5
		first = 1; while (first <= n && line[first] ~ /^[ \t]*$/) first++
		last = n; while (last >= first && line[last] ~ /^[ \t]*$/) last--
		blank = 0
		for (i = first; i <= last; i++) {
			if (line[i] ~ /^[ \t]*$/) { if (blank) continue; blank = 1; print ""; continue }
			blank = 0
			print line[i]
		}
	}' "$1"
}

# changelog_refusal CODE RELEASE: the sentence for an exit code of
# changelog_section.
changelog_refusal() {
	case $1 in
	3) echo "CHANGELOG.md has no \"## $2 ...\" section" ;;
	4) echo "the CHANGELOG.md section of $2 is still a draft (its heading says \"(draft)\")" ;;
	5) echo "the CHANGELOG.md section of $2 still has a placeholder date (YYYY-MM-DD)" ;;
	*) echo "reading the CHANGELOG.md section of $2 failed (exit $1)" ;;
	esac
}

# proof_values SENTINEL BUILD_ROOT: what an image must not hold of the host
# that built it, one "KIND<tab>VALUE" line each: the build folder (BUILD_ROOT
# as given and, if it differs, with its links resolved), the home path, the
# account name, the short and the full host name, every search domain of
# /etc/resolv.conf, every address of the host but loopback, and the build's
# sentinel name. Run as the build account (under sudo, HOME and the account
# are root's). The values stay on this host: tools/ci/image-check.sh prints
# counts only.
proof_values() {
	_tab=$(printf '\t')
	{
		if [ -n "${2:-}" ]; then
			printf 'root\t%s\n' "$2"
			printf 'root\t%s\n' "$(cd "$2" 2>/dev/null && pwd -P)"
		fi
		printf 'home\t%s\n' "$HOME"
		printf 'user\t%s\n' "$(id -un)"
		printf 'host\t%s\n' "$(hostname 2>/dev/null | cut -d. -f1)"
		printf 'fqdn\t%s\n' "$(hostname -f 2>/dev/null || true)"
		[ -r /etc/resolv.conf ] && sed -n -e 's/^[[:space:]]*search[[:space:]]\{1,\}//p' \
			-e 's/^[[:space:]]*domain[[:space:]]\{1,\}//p' /etc/resolv.conf |
			tr ' \t' '\n\n' | sed -e '/^$/d' -e "s/^/domain$_tab/"
		{
			hostname -I 2>/dev/null || true
			ip -o addr show 2>/dev/null | awk '{ sub(/\/.*/, "", $4); print $4 }' || true
		} | tr ' ' '\n' | sed -e '/^$/d' -e '/^127\./d' -e '/^::1$/d' -e "s/^/addr$_tab/"
		printf 'sentinel\t%s\n' "$1"
	} | awk -F '\t' 'NF == 2 && $2 != "" && !seen[$0]++'
}
