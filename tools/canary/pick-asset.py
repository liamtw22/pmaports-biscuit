#!/usr/bin/env python3
"""Choose the install zip the canary starts from, out of a list of releases.

    pick-asset.py RELEASES.json BASE

RELEASES.json is what the public releases list of the repository returns (a
JSON list of releases, each with "assets"); BASE is a release name such as
v1.0, or "newest" for the highest release that has an install zip. Prints the
asset's download address on one line. Exit 1, with a message on stderr, when
there is none or the address is not a release download on github.com.

The install zip is named pmos-amazon-biscuit-vX.Y[.Z].zip (installer/zip/
build_zips.py). Drafts and pre-releases are never chosen. Reads one file and
makes no connection; the workflow downloads what this names.
"""
import json
import re
import sys

NAME = re.compile(r"^pmos-amazon-biscuit-v([0-9]+(?:\.[0-9]+)*)\.zip$")
URL = re.compile(r"^https://github\.com/[^/]+/[^/]+/releases/download/[^/]+/[^/]+$")


def candidates(releases):
    for rel in releases:
        if rel.get("draft") or rel.get("prerelease"):
            continue
        for asset in rel.get("assets") or []:
            m = NAME.match(str(asset.get("name", "")))
            if m:
                yield tuple(int(x) for x in m.group(1).split(".")), asset.get("browser_download_url", "")


def pick(releases, base):
    found = sorted(set(candidates(releases)))
    if base == "newest":
        chosen = found[-1:] if found else []
    else:
        m = re.match(r"^v([0-9]+(?:\.[0-9]+)*)$", base)
        if not m:
            raise ValueError("BASE must be vX.Y or newest")
        want = tuple(int(x) for x in m.group(1).split("."))
        chosen = [f for f in found if f[0] == want]
    if not chosen:
        raise LookupError("no install zip for %s among %d" % (base, len(found)))
    url = chosen[-1][1]
    if not URL.match(url):
        raise LookupError("the address of %s is not a release download on github.com" % base)
    return url


def main(argv):
    if len(argv) != 3:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    try:
        with open(argv[1], encoding="utf-8") as f:
            releases = json.load(f)
        if not isinstance(releases, list):
            raise ValueError("not a list of releases")
        print(pick(releases, argv[2]))
    except (OSError, ValueError, LookupError) as err:
        print("pick-asset: %s" % err, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
