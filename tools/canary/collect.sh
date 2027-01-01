#!/bin/sh
# What the canary reads out of the upgraded root: run INSIDE it (run.sh copies
# this file in and runs it by chroot, under qemu), after the update. It only
# reads: `apk info`, `apk policy`, `apk audit --system`, `--help`, `ldd`, a
# `biscuit-boot-update build` into the output folder, and one import of the
# Music Assistant player. It never runs `apk update`, `upgrade` or `add`, and
# starts no service.
#
#     collect.sh OUTDIR
#
# Writes into OUTDIR (each assertion's input):
#   owned.txt          `apk info -L` of the five device packages
#   deps.txt           `apk info -R` of the same, the installed versions only
#                      (apk also prints every version a feed offers)
#   provided.txt       `apk info -e boot-deploy-mtk-dtb`
#   policy.txt         `apk policy boot-deploy`
#   pyver.txt          `python3 --version`
#   help/TOOL.txt      --help of bluealsa-aplay, bluealsactl, bluealsad
#   boot.img           `biscuit-boot-update build`
#   ldd.txt            ldd of every ELF file of the packages, then "checked N"
#   apknew.txt         the *.apk-new files
#   pyc-before.txt, pyc-after.txt   .pyc files under the two bundles around one
#                      import of sendspin.cli (python -I -B is NOT used: the
#                      point is to see whether python has to write any)
#   audit.txt          `apk audit --system`, last; its last line is
#                      "audit-exit N", the exit status (0 or 1 is a run)
#   collect.log        what went wrong, if anything; collect.done at the very end
# A step that fails leaves its file empty or short and goes in collect.log; the
# assertion on that file then fails. Nothing here decides pass or fail.
#
# For a test: COLLECT_ROOT is put in front of every file path read (default
# empty), and CANARY_PKGS replaces the package names.

OUT=${1:-}
[ -n "$OUT" ] || { echo "usage: collect.sh OUTDIR" >&2; exit 2; }
R=${COLLECT_ROOT:-}
PKGS=${CANARY_PKGS:-device-amazon-biscuit device-amazon-biscuit-voice device-amazon-biscuit-sendspin device-amazon-biscuit-pulseaudio device-amazon-biscuit-nonfree-firmware}
BUNDLES=${CANARY_BUNDLES:-/usr/lib/sendspin /usr/lib/linux-voice-assistant}
PLAYER_PY=${CANARY_PLAYER_PY:-/usr/lib/sendspin/bin/python}
mkdir -p "$OUT/help" || exit 2
LOG=$OUT/collect.log
: > "$LOG"
note() { printf '%s\n' "$*" >> "$LOG"; }
# try WHAT CMD...: run, note a failure; stdout is the caller's
try() {
	_w=$1
	shift
	"$@" 2>> "$LOG" || note "$_w: exit $?"
}

: > "$OUT/owned.txt"
: > "$OUT/deps.txt"
for p in $PKGS; do
	try "apk info -L $p" apk info -L "$p" >> "$OUT/owned.txt"
	# "NAME-VERSION depends on:" starts each version's block; an empty line may follow it.
	_iv=$(apk info -ev "$p" 2>> "$LOG" | head -n 1)
	[ -n "$_iv" ] || note "apk info -ev $p: not installed"
	try "apk info -R $p" apk info -R "$p" |
		awk -v want="$_iv depends on:" '/ depends on:$/ { on = ($0 == want) } on' >> "$OUT/deps.txt"
done
try "apk info -e" apk info -e boot-deploy-mtk-dtb > "$OUT/provided.txt"
try "apk policy" apk policy boot-deploy > "$OUT/policy.txt"
python3 --version > "$OUT/pyver.txt" 2>&1 || note "python3 --version: exit $?"

for t in bluealsa-aplay bluealsactl bluealsad; do
	# Some of them print the help to stderr, and exit non-zero.
	"$t" --help > "$OUT/help/$t.txt" 2>&1 || true
	[ -s "$OUT/help/$t.txt" ] || note "$t --help printed nothing"
done

try "biscuit-boot-update build" biscuit-boot-update build "$OUT/boot.img" > /dev/null

# Every ELF file the packages own, resolved by the loader that would load it.
# The voice service starts its program with LD_LIBRARY_PATH set to two folders
# (_LVA_TFLITE in biscuit-voice-assistant.initd), and the libraries in them need
# each other; so ldd of a file in either folder runs with the same variable.
SVC_LIBS=${CANARY_SERVICE_LIB_PATH:-/usr/lib/biscuit-tflite:/usr/lib/linux-voice-assistant/lib/python3.15/site-packages/pymicro_wakeword/lib}
: > "$OUT/ldd.txt"
n=0
while read -r path; do
	case "$path" in ''|*' contains:') continue ;; esac
	f=$R/${path#/}
	[ -f "$f" ] && [ ! -L "$f" ] || continue
	[ "$(od -An -tx1 -N4 "$f" 2>/dev/null | tr -d ' \n')" = 7f454c46 ] || continue
	n=$((n + 1))
	_lp=
	for _d in $(printf '%s' "$SVC_LIBS" | tr ':' ' '); do
		case "/${path#/}" in "$_d"/*) _lp=$SVC_LIBS ;; esac
	done
	if [ -n "$_lp" ]; then
		LD_LIBRARY_PATH=$_lp ldd "$f" >> "$OUT/ldd.txt" 2>&1 || true
	else
		ldd "$f" >> "$OUT/ldd.txt" 2>&1 || true
	fi
done < "$OUT/owned.txt"
echo "checked $n" >> "$OUT/ldd.txt"

: > "$OUT/apknew.txt"
find "$R/" -xdev -name '*.apk-new' 2>> "$LOG" | sed "s#^$R/#/#" >> "$OUT/apknew.txt"

list_pyc() {
	for b in $BUNDLES; do
		find "$R$b" -name '*.pyc' 2>/dev/null
	done | sed "s#^$R/#/#" | sort
}
list_pyc > "$OUT/pyc-before.txt"
"$R$PLAYER_PY" -I -c 'import sendspin.cli' > /dev/null 2>> "$LOG" || note "import sendspin.cli: exit $?"
list_pyc > "$OUT/pyc-after.txt"

# Last: nothing above may leave a file the audit would show (the imports
# assertion runs after this, with -B).
apk audit --system > "$OUT/audit.txt" 2>> "$LOG"
_rc=$?
[ "$_rc" -le 1 ] || note "apk audit: exit $_rc"
# The exit status is the file's last line: an empty audit that never ran must
# not read as an audit with nothing to show (assert-audit.sh needs it).
echo "audit-exit $_rc" >> "$OUT/audit.txt"
: > "$OUT/collect.done"
exit 0
