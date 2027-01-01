#!/bin/sh
# Host test of the compiled-files fix of the Sendspin bundle (v1.1): the bundle
# recipe packs no .pyc, and the package compiles every file itself, after its
# patches, and stops the build if a source is left without one. Not packaged.
#
#     dash tools/tests/test-sendspin-pyc.sh dash
#     busybox sh tools/tests/test-sendspin-pyc.sh "busybox sh"
#
# The argument is the shell the pieces are run by. Needs a Linux host (or WSL)
# with python3; installs nothing; refuses to run as root; never runs sudo.
#
# What is checked
#   recipe   build-sendspin-venv.sh: the __pycache__ removal sits after the
#            last check that runs the code and before the archive is made; the
#            archive is refused if it lists a .pyc or a __pycache__; the removal
#            line, run on a tree with compiled files in it, leaves none and
#            nothing else.
#   package  APKBUILD: python3 is in makedepends; the compile step is cut out
#            of package() as written ("Compiled files" ... "end of the compiled
#            files step") and run on a made-up package tree in a function, with
#            error() and warning() stubs:
#            - with a python3 stand-in (cache tag cpython-315) whose compileall
#              compiles everything, a tree with stale compiled files and names
#              with spaces passes, and no stale file is left;
#            - one source left uncompiled: the step returns 1 and says 1;
#            - the same with the allowed count raised to 1: passes;
#            - compileall exiting non-zero with every source compiled: passes
#              with a warning (the count decides, not the exit status);
#            - a cache tag that is not cpython-315: returns 1;
#            - the real python3 of this host, the tag swapped for its own:
#              compiles a small tree (checked-hash, -j1; the compiled files
#              name the installed path, not the build tree) and passes; with one
#              source that is not valid Python it returns 1, and with the
#              allowed count at 1 it passes;
#            the step sits after the last patch and the Apache-2.0 notice loop
#            and before the init script is installed; nothing in it ends in
#            "|| true".
#   initd    biscuit-sendspin.initd carries PYTHONDONTWRITEBYTECODE=1 in the env
#            list of command_args.
# Prints PASS or FAIL per check; exits 1 if any check failed.

HERE=$(cd "$(dirname "$0")" && pwd)
PKG=$HERE/../../device/testing/device-amazon-biscuit
RECIPE=$PKG/build-sendspin-venv.sh
APKBUILD=$PKG/APKBUILD
INITD=$PKG/biscuit-sendspin.initd
for f in "$RECIPE" "$APKBUILD" "$INITD"; do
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
# line_of FILE PATTERN: the number of the first line holding the fixed text.
line_of() { grep -n -F -e "$2" "$1" | head -n 1 | cut -d: -f1; }
before() { [ -n "$1" ] && [ -n "$2" ] && [ "$1" -lt "$2" ]; }

# --- the recipe ---------------------------------------------------------------
RM_LINE='find "$VENV" -name __pycache__ -prune -exec rm -rf {} +'
l_help=$(line_of "$RECIPE" '/usr/lib/sendspin/bin/sendspin daemon --help')
l_rm=$(line_of "$RECIPE" "$RM_LINE")
l_tar=$(line_of "$RECIPE" 'tar --sort=name')
l_refuse=$(line_of "$RECIPE" "grep -q -e '__pycache__' -e '\\.pyc\$'")
check "recipe: the last start of the code is before the removal" before "$l_help" "$l_rm"
check "recipe: the removal is before the archive is made" before "$l_rm" "$l_tar"
check "recipe: the archive is refused if it lists compiled files" before "$l_tar" "$l_refuse"
check "recipe: the refusal exits non-zero" \
	sh -c "sed -n '$l_refuse,+3p' '$RECIPE' | grep -q 'exit 1'"
check "recipe: the file reads in $SH" $SH -n "$RECIPE"

# The removal line, run on a tree.
mkdir -p "$T/venv/lib/python3.15/site-packages/a b/__pycache__" "$T/venv/lib/python3.15/site-packages/c/__pycache__" \
	"$T/venv/bin"
: > "$T/venv/lib/python3.15/site-packages/a b/__pycache__/x.cpython-315.pyc"
: > "$T/venv/lib/python3.15/site-packages/c/__pycache__/y.cpython-315.pyc"
: > "$T/venv/lib/python3.15/site-packages/c/y.py"
: > "$T/venv/lib/python3.15/site-packages/a b/x.py"
: > "$T/venv/bin/sendspin"
echo "$RM_LINE" > "$T/rm.sh"
VENV=$T/venv $SH "$T/rm.sh"
left_pyc() { [ -z "$(find "$T/venv" -name '*.pyc' -o -name __pycache__)" ]; }
check "recipe: the removal line leaves no .pyc and no __pycache__" left_pyc
check "recipe: the removal line leaves the sources" \
	sh -c "[ -f '$T/venv/lib/python3.15/site-packages/c/y.py' ] && [ -f '$T/venv/lib/python3.15/site-packages/a b/x.py' ] && [ -f '$T/venv/bin/sendspin' ]"

# --- the package --------------------------------------------------------------
check "package: python3 is in makedepends" \
	sh -c "grep -E '^makedepends=' '$APKBUILD' | grep -q -w python3"
check "initd: PYTHONDONTWRITEBYTECODE=1 is in the env list of command_args" \
	sh -c "grep -q -E '^command_args=\"XDG_RUNTIME_DIR=/run/pipewire PULSE_RUNTIME_PATH=/run/pipewire/pulse PYTHONDONTWRITEBYTECODE=1 /usr/lib/sendspin/bin/sendspin ' '$INITD'"

a_start=$(line_of "$APKBUILD" '# Compiled files, made here and nowhere else')
a_end=$(line_of "$APKBUILD" '# (end of the compiled files step)')
a_stop=$(line_of "$APKBUILD" 'sendspin-stop-fade.diff')
a_apache=$(line_of "$APKBUILD" '# Apache-2.0 4(b): a file we changed says so')
a_init=$(line_of "$APKBUILD" 'install -Dm755 "$srcdir"/biscuit-sendspin.initd')
check "package: the step exists" sh -c "[ -n '$a_start' ] && [ -n '$a_end' ]"
check "package: the step is after the last patch" before "$a_stop" "$a_start"
check "package: the step is after the Apache-2.0 notice loop" before "$a_apache" "$a_start"
check "package: the step is before the init script is installed" before "$a_end" "$a_init"

sed -n "${a_start},${a_end}p" "$APKBUILD" > "$T/step.sh"
check "package: the step has no '|| true'" sh -c "! grep -q -e '|| true' '$T/step.sh'"
check "package: the step compiles with checked-hash and -j1" \
	sh -c "grep -q -F -e '-m compileall -q -j1 -s \"\$pkgdir\" -p / --invalidation-mode checked-hash' '$T/step.sh'"
# A worker pool (-j0 or -jN) fails under fakeroot in the aarch64 build root.
check "package: the step starts no worker pool" sh -c "! grep -q -e 'compileall.* -j[02-9]' '$T/step.sh'"
check "package: the step removes every __pycache__ first" \
	sh -c "grep -q -F 'find \"\$pkgdir\"/usr/lib/sendspin -name __pycache__ -prune -exec rm -rf {} +' '$T/step.sh'"
check "package: the number allowed is 0" grep -q '^	_pyc_allowed=0$' "$T/step.sh"

# The step in a function, with the stubs.
make_runner() {
	# make_runner STEPFILE RUNNER
	{
		echo 'error() { echo "ERROR: $*" >> "$OUTLOG"; }'
		echo 'warning() { echo "WARNING: $*" >> "$OUTLOG"; }'
		echo 'step() {'
		cat "$1"
		echo '}'
		echo 'step'
		echo 'echo "rc=$?" >> "$OUTLOG"'
	} > "$2"
}
make_runner "$T/step.sh" "$T/runner.sh"

# A python3 stand-in: the cache tag it reports and a compileall that makes an
# empty file named like the real one for every source except those listed in
# $STUB_SKIP (one path per line), exiting $STUB_RC.
mkdir "$T/stub"
cat > "$T/stub/python3" <<'EOF'
#!/bin/sh
case "$1" in
-c) echo "${STUB_TAG:-cpython-315}" ;;
-m)
	# python3 -m compileall -q -j1 --invalidation-mode checked-hash DIR
	for last; do :; done
	find "$last" -name '*.py' | while IFS= read -r f; do
		grep -q -x -F -e "$f" "$STUB_SKIP" 2>/dev/null && continue
		d=${f%/*}
		b=${f##*/}
		mkdir -p "$d/__pycache__"
		: > "$d/__pycache__/${b%.py}.${STUB_TAG:-cpython-315}.pyc"
	done
	exit "${STUB_RC:-0}"
	;;
esac
EOF
chmod +x "$T/stub/python3"

tree() {
	# tree: a made-up package tree with stale compiled files.
	rm -rf "$T/pkg" "$T/src" "$T/out.log" "$T/skip"
	_site=$T/pkg/usr/lib/sendspin/lib/python3.15/site-packages
	mkdir -p "$_site/one" "$_site/with space/inner" "$_site/one/__pycache__" "$T/src"
	: > "$_site/one/a.py"
	: > "$_site/one/b.py"
	: > "$_site/with space/c d.py"
	: > "$_site/with space/inner/e.py"
	: > "$_site/one/__pycache__/stale.cpython-315.pyc"
	: > "$_site/one/__pycache__/a.cpython-315.pyc"
	: > "$_site/top.py"
	: > "$T/skip"
}
runstep() {
	# runstep RUNNER: run it with the stand-in first on PATH; $T/out.log gets the log.
	: > "$T/out.log"
	OUTLOG=$T/out.log pkgdir=$T/pkg srcdir=$T/src PATH="$T/stub:$PATH" \
		STUB_SKIP=$T/skip $SH "$1" > "$T/out.txt" 2>&1
}
rc_is() { grep -q "^rc=$1\$" "$T/out.log"; }
logged() { grep -q -e "$1" "$T/out.log"; }
nologged() { ! grep -q -e "$1" "$T/out.log"; }
no_stale() { [ ! -e "$T/pkg/usr/lib/sendspin/lib/python3.15/site-packages/one/__pycache__/stale.cpython-315.pyc" ]; }
count_pyc() { [ "$(find "$T/pkg" -name '*.pyc' | wc -l | tr -d ' ')" = "$1" ]; }
no_list_left() { [ ! -e "$T/src/sendspin-py.list" ]; }

tree
runstep "$T/runner.sh"
check "all compiled: the step returns 0" rc_is 0
check "all compiled: no error" nologged '^ERROR'
check "all compiled: the stale file is gone" no_stale
check "all compiled: 5 sources, 5 compiled files" count_pyc 5
check "all compiled: the list file is removed" no_list_left

tree
echo "$T/pkg/usr/lib/sendspin/lib/python3.15/site-packages/with space/c d.py" > "$T/skip"
runstep "$T/runner.sh"
check "one source (name with a space) left uncompiled: returns 1" rc_is 1
check "one source left uncompiled: the error says 1 and allowed 0" logged '^ERROR: 1 sendspin source files have no compiled file (allowed: 0)'

sed -e 's/^	_pyc_allowed=0$/	_pyc_allowed=1/' "$T/step.sh" > "$T/step1.sh"
make_runner "$T/step1.sh" "$T/runner1.sh"
runstep "$T/runner1.sh"
check "one source left, one allowed: returns 0" rc_is 0

tree
echo "$T/pkg/usr/lib/sendspin/lib/python3.15/site-packages/top.py" > "$T/skip"
echo "$T/pkg/usr/lib/sendspin/lib/python3.15/site-packages/one/b.py" >> "$T/skip"
runstep "$T/runner1.sh"
check "two sources left, one allowed: returns 1" rc_is 1
check "two sources left, one allowed: the error says 2" logged '^ERROR: 2 sendspin'

tree
STUB_RC=1; export STUB_RC
runstep "$T/runner.sh"
unset STUB_RC
check "compileall exits 1, everything compiled: returns 0" rc_is 0
check "compileall exits 1, everything compiled: one warning" logged '^WARNING'

tree
STUB_TAG=cpython-313; export STUB_TAG
runstep "$T/runner.sh"
unset STUB_TAG
check "a cache tag of another minor version: returns 1" rc_is 1
check "a cache tag of another minor version: the error names it" logged '^ERROR: the build python makes cpython-313 files'
check "a cache tag of another minor version: nothing compiled" count_pyc 0

# The real python3 of this host: its own cache tag put in for cpython-315.
if command -v python3 >/dev/null 2>&1; then
	HTAG=$(python3 -c 'import sys; print(sys.implementation.cache_tag)')
	sed -e "s/cpython-315/$HTAG/g" "$T/step.sh" > "$T/step-real.sh"
	make_runner "$T/step-real.sh" "$T/runner-real.sh"
	sed -e 's/^	_pyc_allowed=0$/	_pyc_allowed=1/' "$T/step-real.sh" > "$T/step-real1.sh"
	make_runner "$T/step-real1.sh" "$T/runner-real1.sh"
	realrun() {
		: > "$T/out.log"
		OUTLOG=$T/out.log pkgdir=$T/pkg srcdir=$T/src PYTHONDONTWRITEBYTECODE=1 $SH "$1" > "$T/out.txt" 2>&1
	}
	tree
	printf 'x = 1\n' > "$T/pkg/usr/lib/sendspin/lib/python3.15/site-packages/top.py"
	printf 'def f():\n    return 2\n' > "$T/pkg/usr/lib/sendspin/lib/python3.15/site-packages/one/a.py"
	printf 'y = 3\n' > "$T/pkg/usr/lib/sendspin/lib/python3.15/site-packages/one/b.py"
	printf 'z = 4\n' > "$T/pkg/usr/lib/sendspin/lib/python3.15/site-packages/with space/c d.py"
	printf 'w = 5\n' > "$T/pkg/usr/lib/sendspin/lib/python3.15/site-packages/with space/inner/e.py"
	realrun "$T/runner-real.sh"
	check "real python3: valid sources, the step returns 0" rc_is 0
	check "real python3: 5 compiled files" count_pyc 5
	check "real python3: the stale file is gone" no_stale
	check "real python3: the compiled files are checked-hash (flag bits 3)" \
		python3 -I -B -c '
import sys, glob
fs = glob.glob(sys.argv[1] + "/**/*.pyc", recursive=True)
ok = fs and all(int.from_bytes(open(f, "rb").read(8)[4:8], "little") & 3 == 3 for f in fs)
sys.exit(0 if ok else 1)' "$T/pkg"
	check "real python3: every compiled file names the installed path, not the build directory" \
		python3 -I -B -c '
import sys, glob, marshal
build = sys.argv[1]
fs = glob.glob(build + "/**/*.pyc", recursive=True)
ok = len(fs) == 5
for f in fs:
    code = marshal.loads(open(f, "rb").read()[16:])
    ok = ok and code.co_filename.startswith("/usr/lib/sendspin/lib/python3.15/site-packages/") and build not in code.co_filename
sys.exit(0 if ok else 1)' "$T/pkg"
	tree
	printf 'x = 1\n' > "$T/pkg/usr/lib/sendspin/lib/python3.15/site-packages/top.py"
	printf 'def f(:\n' > "$T/pkg/usr/lib/sendspin/lib/python3.15/site-packages/one/a.py"
	printf 'y = 3\n' > "$T/pkg/usr/lib/sendspin/lib/python3.15/site-packages/one/b.py"
	printf 'z = 4\n' > "$T/pkg/usr/lib/sendspin/lib/python3.15/site-packages/with space/c d.py"
	printf 'w = 5\n' > "$T/pkg/usr/lib/sendspin/lib/python3.15/site-packages/with space/inner/e.py"
	realrun "$T/runner-real.sh"
	check "real python3: one source that is not Python: returns 1" rc_is 1
	check "real python3: one source that is not Python: the error says 1" logged '^ERROR: 1 sendspin'
	realrun "$T/runner-real1.sh"
	check "real python3: the same with one allowed: returns 0" rc_is 0
else
	echo "SKIP: no python3 on this host: the real-python cases did not run"
fi

echo "$NCHECK checks, $( [ $FAILED = 0 ] && echo 'all passed' || echo 'SOME FAILED')"
exit $FAILED
