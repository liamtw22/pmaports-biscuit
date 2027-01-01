# What a script passes to one bluealsa tool. Used by assert-bluealsa-options.sh:
#
#     awk -v tool=bluealsactl -f bluealsa-uses.awk FILE
#
# Prints "TOOL option --name" for each --long option and, for bluealsactl,
# "TOOL command word" for its first plain word. Where a tool is named (bare or
# by a path), the words after it up to the first | ; & < or > are its
# arguments. A plain word that is a keyword of Python or shell (if, else, or,
# not, ...) is never a command: the tool's name there is a value or a message,
# not a call, and the rest of that occurrence is skipped. An OpenRC
# service names the tool in `command=` and its options in
# the `command_args` lines after it: those count too. Comment lines are skipped.

function note(start,    k, t, first, stop) {
	first = 1
	for (k = start; k <= n; k++) {
		t = w[k]
		if (t ~ /[|;&<>]/) { stop = 1; sub(/[|;&<>].*$/, "", t) }
		if (t ~ /^--[a-z][a-z0-9-]*$/) {
			print tool, "option", t
		} else if (tool == "bluealsactl" && first && t ~ /^[a-z][a-z0-9-]*$/) {
			if (t in kw) break
			print tool, "command", t
			first = 0
		}
		if (stop) break
	}
}

BEGIN {
	nk = split("if else elif or and not in is for while then fi do done return yield lambda import from as with try except finally raise assert pass break continue def class del global None True False", kws, " ")
	for (i = 1; i <= nk; i++) kw[kws[i]] = 1
}

/^[ \t]*(#|\/\/|\*)/ { next }
{
	# Brackets, quotes, commas and = separate words, so a Python list, a C
	# string and VAR=value all split the same way.
	n = split($0, w, /[][(){}"'`,= \t]+/)
	if (w[1] == "") { for (i = 1; i < n; i++) w[i] = w[i + 1]; n-- }
	if (w[1] == "command") {
		b = w[2]; sub(/^.*\//, "", b)
		incmd = (b == tool)
		next
	}
	if (w[1] ~ /^command_args/) {
		if (incmd) note(2)
		next
	}
	for (i = 1; i <= n; i++) {
		b = w[i]
		sub(/^.*\//, "", b)
		if (b == tool) note(i + 1)
	}
}
