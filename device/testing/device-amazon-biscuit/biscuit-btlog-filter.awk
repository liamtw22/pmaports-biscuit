# Keeps what bluetoothctl says about the Echo's own Bluetooth out of the way
# of what the other side sends. Installed as /usr/libexec/biscuit-btlog-filter.awk.
#
# Why. bluetoothctl prints every change it sees, and many of them are the other
# device's words: a phone's name ("[CHG] Device AA:.. Name: <the phone's name>",
# "[NEW] Device AA:.. <name>", the prompt "[<name>]>"), and what it is playing
# ("[CHG] Player .. Track" with its Title, Artist and Album, "[NEW] Item .. <title>").
# biscuit-btaudio.sh (which holds the pairing agent from the start to the shutdown)
# and biscuit-pair-session (one pairing window) wrote all of it to a log, which
# also kept the title of what was playing and the phone's name.
#
# How. Every line is cut down to the words this file knows, and a line that is
# not of a known shape is not written at all, so a name or a title cannot get
# through by being new. The lines that are kept are written out of the file's own
# words and the other device's address; a name, a title, a passkey and a service
# list never are: the first two words of an agent's question, a state from a list,
# yes or no. No line is kept that has anything else after its tag.
#
#   bluetoothctl 2>&1 | awk -f biscuit-btlog-filter.awk >> LOG
#   awk -v own=1 -f biscuit-btlog-filter.awk LOG          (rewrites an older log)
#
# With own=1 the lines of our own scripts, "HH:MM:SS text", are kept as they are
# (their characters made plain ASCII), which is how an older log is cleaned.
# Runs under busybox awk, mawk and gawk: no intervals in a pattern, no strftime.

function emit(s) {
	print substr(s, 1, 200)
	fflush()
}

BEGIN {
	ESC = sprintf("%c", 27)
	# One address, written out: some awks have no {n} in a pattern.
	H = "[0-9A-Fa-f][0-9A-Fa-f]"
	MAC = H ":" H ":" H ":" H ":" H ":" H
	MACLINE = "^" MAC "$"
	PATHLINE = "^/org/bluez/[A-Za-z0-9_/]*$"
	SETTINGS = "^hci[0-9]+ new_settings:( [a-z/-]+)*$"
	n = split("Powered: Pairable: Discoverable: Discovering:", t, " ")
	for (i = 1; i <= n; i++) ctrl[t[i]] = 1
	n = split("Paired: Bonded: Trusted: Blocked: Connected: ServicesResolved: LegacyPairing:", t, " ")
	for (i = 1; i <= n; i++) dev[t[i]] = 1
	n = split("idle pending active broadcasting suspending", t, " ")
	for (i = 1; i <= n; i++) tstate[t[i]] = 1
	n = split("playing stopped paused forward-seek reverse-seek error", t, " ")
	for (i = 1; i <= n; i++) pstate[t[i]] = 1
	# Things that come and go: their own name only, never what they carry.
	n = split("Player Transport Media Endpoint Item Battery MediaFolder MediaItem", t, " ")
	for (i = 1; i <= n; i++) thing[t[i]] = 1
	# Whole lines, with every address in them written <mac>.
	plain["Agent registered"] = 1
	plain["Agent unregistered"] = 1
	plain["Agent is already registered"] = 1
	plain["Default agent request successful"] = 1
	plain["Pairing successful"] = 1
	plain["Connection successful"] = 1
	plain["Discovery started"] = 1
	plain["Discovery stopped"] = 1
	plain["SetDiscoveryFilter success"] = 1
	plain["Waiting to connect to bluetoothd..."] = 1
	plain["Request confirmation"] = 1
	plain["Request authorization"] = 1
	plain["Request passkey"] = 1
	plain["Changing pairable on succeeded"] = 1
	plain["Changing pairable off succeeded"] = 1
	plain["Changing discoverable on succeeded"] = 1
	plain["Changing discoverable off succeeded"] = 1
	plain["Changing power on succeeded"] = 1
	plain["Changing power off succeeded"] = 1
	plain["Changing bondable on succeeded"] = 1
	plain["Changing bondable off succeeded"] = 1
	plain["Changing <mac> trust succeeded"] = 1
	plain["Changing <mac> untrust succeeded"] = 1
	plain["Changing <mac> block succeeded"] = 1
	plain["Changing <mac> unblock succeeded"] = 1
	plain["Attempting to pair with <mac>"] = 1
	plain["Attempting to connect to <mac>"] = 1
	plain["Device <mac> not available"] = 1
}

{
	line = $0
	# Our own lines, when an older log is cleaned: plain ASCII, kept.
	if (own && line ~ /^[0-9][0-9]:[0-9][0-9]:[0-9][0-9] /) {
		gsub(/[^ -~]/, "", line)
		emit(line)
		next
	}
	gsub(/\r/, "", line)
	# The prompt, which holds the name of a device once one is selected, and the
	# colour and cursor codes. The prompt is in one colour between two resets.
	gsub(ESC "\\[0;94m[^" ESC "]*" ESC "\\[0m", "", line)
	gsub(ESC "\\[[0-9;?]*[A-Za-z]", "", line)
	gsub(/[^ -~]/, "", line)
	# A prompt that came without its colours: "[name]> " (older bluetoothctl:
	# "[name]# ") before the line.
	for (k = 0; k < 3 && match(line, /^\[[^]]*\][>#] /); k++) line = substr(line, RLENGTH + 1)
	sub(/^ +/, "", line)
	sub(/ +$/, "", line)
	nw = split(line, w, " ")
	if (nw == 0) next

	if (w[1] == "[NEW]" || w[1] == "[CHG]" || w[1] == "[DEL]") {
		tag = w[1]
		kind = w[2]
		if (kind == "Controller" || kind == "Transport" || (kind == "Player" && tag == "[CHG]")) {
			# "[CHG] Controller <mac> Pairable: yes", and the same without the
			# address or path, which is how this file writes them (so a log it has
			# written passes through it again unchanged).
			ref = ""
			if (nw == 5) { ref = w[3]; pr = w[4]; va = w[5] } else if (nw == 4) { pr = w[3]; va = w[4] } else pr = ""
			if (kind == "Controller") {
				# The adapter's own state; its name and alias are not kept.
				if (pr in ctrl && (va == "yes" || va == "no") && (ref == "" || ref ~ MACLINE))
					emit(tag " Controller " pr " " va)
			} else if (tag != "[CHG]") {
				emit(tag " Transport")
			} else if (kind == "Transport") {
				if (pr == "State:" && (va in tstate) && (ref == "" || ref ~ PATHLINE)) emit("[CHG] Transport State: " va)
			} else {
				if (pr == "Status:" && (va in pstate) && (ref == "" || ref ~ PATHLINE)) emit("[CHG] Player Status: " va)
			}
		} else if (kind == "Device") {
			if (w[3] !~ MACLINE) next
			if (nw == 5 && (w[4] in dev) && (w[5] == "yes" || w[5] == "no"))
				emit(tag " Device " w[3] " " w[4] " " w[5])
			else if (tag != "[CHG]")
				emit(tag " Device " w[3])        # "[NEW] Device <mac> <name>": no name
		} else if (kind == "Player") {
			emit(tag " Player")
		} else if (kind in thing) {
			if (tag != "[CHG]") emit(tag " " kind)
		}
		next
	}

	if (w[1] == "[agent]") {
		# The question an agent is asked, in its first two words: no passkey, no service.
		if (nw >= 3 && w[2] ~ /^[A-Za-z]+$/ && w[3] ~ /^[A-Za-z:]+$/) emit("[agent] " w[2] " " w[3])
		next
	}

	norm = line
	gsub(MAC, "<mac>", norm)
	if (norm in plain) { emit(line); next }
	if (norm ~ /^Failed to [a-z ]+: org\.bluez\.Error\.[A-Za-z]+$/) { emit(line); next }
	if (norm ~ SETTINGS) { emit(line); next }
}
