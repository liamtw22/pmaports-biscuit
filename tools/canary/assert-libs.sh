#!/bin/sh
# Assertion 5: no unresolved shared library in the five device packages.
#
#     assert-libs.sh LDDTEXT
#
# LDDTEXT is what collect.sh wrote: the output of `ldd` (stdout and stderr)
# for every ELF file the five packages own (device-amazon-biscuit and its
# -voice, -sendspin, -pulseaudio and -nonfree-firmware), and as its last line
# "checked N" with the number of files. musl's ldd says "Error loading shared
# library NAME" for a library it cannot find; other loaders say "not found". A
# library that went away in the new edge (a soname bumped, a package split)
# shows up here before an Echo finds it.
#
# Two kinds of line are not a missing library and are counted as a note:
#  - "Error relocating FILE: Py...: symbol not found" for a Python extension
#    module (FILE under site-packages or lib-dynload) and a symbol of Python's
#    C API (Py*, _Py*): the interpreter that imports the module supplies it, and
#    no extension module lists it as needed (assertion 4 imports them).
#  - a library of the voice service's two LD_LIBRARY_PATH folders: collect.sh
#    runs ldd with that variable for the files of those folders, as the service
#    does (see biscuit-voice-assistant.initd), so those resolve in the text; a
#    library that is not in either folder is still reported.
# Everything else, a library or any other symbol, fails.
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/lib.sh"
canary_init shared-libraries
[ $# -eq 1 ] || canary_usage "assert-libs.sh LDDTEXT"
canary_need_file "$1"

checked=$(sed -n 's/^checked \([0-9][0-9]*\)$/\1/p' "$1" | tail -n 1)
if [ -z "$checked" ] || [ "$checked" -eq 0 ]; then
	canary_bad "no file was checked (the list of ELF files was empty or ldd did not run)"
fi
bad=$(grep -E 'Error loading shared library|not found|Error relocating|symbol not found|cannot open shared object' "$1")
pyapi=$(printf '%s
' "$bad" | grep -E '^Error relocating [^ ]*/(site-packages|lib-dynload)/[^ ]*: _?Py[A-Za-z0-9_]*: symbol not found' | grep -c .)
if [ "$pyapi" -gt 0 ]; then
	bad=$(printf '%s
' "$bad" | grep -v -E '^Error relocating [^ ]*/(site-packages|lib-dynload)/[^ ]*: _?Py[A-Za-z0-9_]*: symbol not found')
	canary_note "$pyapi Python C-API relocation line(s) of extension modules are the interpreter's, not counted"
fi
if [ -n "$bad" ]; then
	canary_bad "$(printf '%s\n' "$bad" | grep -c .) unresolved line(s); the first ones follow"
	printf '%s\n' "$bad" | sed -n '1,20s/^[[:space:]]*/      /p'
fi
canary_note "${checked:-0} file(s) checked"
canary_done
