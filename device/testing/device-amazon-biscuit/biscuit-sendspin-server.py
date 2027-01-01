#!/usr/lib/sendspin/bin/python3
"""Print the WebSocket URL of the Music Assistant Sendspin server on this network.

Browses _sendspin-server._tcp over mDNS for a few seconds. If several servers
answer, the one sendspin last played from wins (its settings keep that id);
otherwise the first. Prints nothing and exits 1 if none answers in time.

    biscuit-sendspin-server [SETTINGS_DIR] [SECONDS]
    biscuit-sendspin-server --list

--list (v1.1): wait the whole 6 seconds and print every server found, one per
line, as NAME<TAB>URL, sorted by name, with control characters (tab and
newline included) and U+2028/U+2029 removed from both, so a page can split the lines safely.
Exits 1 and prints nothing if none answered. It reads and writes no file.

Why this exists (2.31): with sendspin listening, Music Assistant is the side
that connects, so after a stall the speaker comes back only if Music Assistant
retries or hears sendspin's mDNS re-announce. On 2026-09-27 it did neither for
nearly eight hours, through six watchdog restarts. Connecting out instead puts
the retry on this device: a 150 s stall recovered 25 s after the network came
back, and Music Assistant resumed the stream by itself.
"""
import json, sys, time, unicodedata
from pathlib import Path
from zeroconf import ServiceBrowser, Zeroconf

TYPE = "_sendspin-server._tcp.local."
LIST_SECONDS = 6.0
list_mode = "--list" in sys.argv[1:]
_args = [a for a in sys.argv[1:] if a != "--list"]
settings_dir = Path(_args[0] if len(_args) > 0 else "/opt/persist/sendspin")
seconds = LIST_SECONDS if list_mode else (float(_args[1]) if len(_args) > 1 else 5.0)


def _clean(text):
    """Drop every Unicode C* character (control, format, unassigned) and the
    line and paragraph separators U+2028 and U+2029 (Zl, Zp), which
    str.splitlines() also splits on, so the TAB and the line end in the --list
    output only ever come from us and one server is always one line."""
    return "".join(
        c for c in text
        if unicodedata.category(c)[0] != "C" and unicodedata.category(c) not in ("Zl", "Zp")
    )

def _read(name, key):
    try:
        value = json.loads((settings_dir / name).read_text()).get(key)
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) and value else None


# sendspin 9 (aiosendspin 10) keeps the last server it played from in its
# pairing store; before that it was a key of the settings file, which is no
# longer updated and is only what the first start after the update copies
# into the store.
# --list does not use it, so it reads no file in that mode.
preferred = None if list_mode else (
    _read("pairing-store-daemon.json", "last_playback_server_id")
    or _read("settings-daemon.json", "last_played_server_id")
)

found = {}


class Listener:
    def add_service(self, zc, type_, name):
        info = zc.get_service_info(type_, name, 2000)
        if info is None:
            return
        v4 = [a for a in info.parsed_addresses() if ":" not in a]
        if not v4 or not info.port:
            return
        path = (info.properties or {}).get(b"path") or b"/sendspin"
        found[name[: -len(TYPE) - 1]] = "ws://%s:%d%s" % (v4[0], info.port, path.decode(errors="replace"))

    def update_service(self, zc, type_, name):
        self.add_service(zc, type_, name)

    def remove_service(self, zc, type_, name):
        pass


zc = Zeroconf()
try:
    ServiceBrowser(zc, TYPE, Listener())
    end = time.monotonic() + seconds
    while time.monotonic() < end and (list_mode or not found or (preferred and preferred not in found)):
        time.sleep(0.2)
finally:
    zc.close()

if not found:
    sys.exit(1)
if list_mode:
    for _name in sorted(found):
        print("%s\t%s" % (_clean(_name), _clean(found[_name])))
    sys.exit(0)
print(found.get(preferred) or next(iter(found.values())))
