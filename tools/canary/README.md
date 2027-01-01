# The canary: a nightly update against Alpine edge

Alpine and postmarketOS move every day, and an Echo updates from them. The
canary does what an Echo would do, on a copy of a release, and says what
broke, the night it breaks and not on an Echo:

1. unpack a release's install zip (`payload/pmos.img.xz`, checked against its
   `payload/SHA256SUMS`) into a work tree;
2. point apk at Alpine edge and the feed, with the Echo's device-tree string
   under `/sys/firmware` so the hooks that look for the Echo run;
3. run the real `apk update` and `apk upgrade` (never `--simulate`) in an
   aarch64 chroot under qemu, or one of the update routes of the settings page
   (`sysupdate`, `update`, `add`: R1, R2, R6 of the replay);
4. read the result out of the root (`collect.sh`) and check it.

The result is an exit status (0 all passed, 1 an assertion failed, 2 refused or
could not run) and `summary.txt`. A route that fails because a repository could
not be reached (apk's "unable to fetch", "temporary error", a failed name
lookup) is exit 2 with a `NETWORK route-completes: ...` line and no assertion
run, not a failed assertion. Nothing is sent anywhere, and nothing is
signed or published.

## The assertions

Each is `assert-NAME.sh`, takes folders and text files, and can be run alone;
`tools/tests/test-canary-assert.sh` runs each against fixtures.

| # | Script | Fails when |
|---|---|---|
| 1 | `assert-startup.sh` | `/boot/initramfs` or `initramfs-extra` is not gzip or is cut short, or the second holds no `init_2nd.sh` |
| 2 | `assert-boot-image.sh` | the image `biscuit-boot-update build` writes lacks `88 16 88 58` and `KERNEL` at 2048, or `bootopt=64S3,32N2,64N2` |
| 3 | `assert-boot-deploy.sh` | nothing provides `boot-deploy-mtk-dtb`, or a `boot-deploy` on offer is above the installed one (compared by the canary's own `canary_vercmp` in `lib.sh`, apk's order; no `apk` is needed on the runner; `CANARY_VERCMP=CMD` replaces it). A newer version that comes only from the port's own feed (`CANARY_OURS_FEEDS`, which `run.sh` sets to the bound test feed and biscuit-persist's `FEED_URL`) is a note: "Update" leaves `boot-deploy` to "Update all" by design |
| 4 | `assert-imports.sh` | an app's import or `libmpv.so.2` fails under qemu (`imports.list`: the voice imports of v2.0.0 included) |
| 5 | `assert-libs.sh` | a file of the five device packages has an unresolved shared library (the voice service's two `LD_LIBRARY_PATH` folders are read with that variable set, as the service runs; a Python extension module's `Py*` C-API symbols are the interpreter's and not counted) |
| 6 | `assert-bluealsa-options.sh` | an option or command the scripts pass to `bluealsa-aplay`, `bluealsactl` or `bluealsad` is not in that tool's help (a tool name used as a value or in a message, followed by `if`, `else`, `not` and the like, is not a command) |
| 7 | `assert-apk-new.sh` | an `.apk-new` exists for a file the port owns |
| 8 | `assert-python-minor.sh` | `python3`'s minor differs from the `python3~X.Y` of the packages |
| 9 | `run.sh --route ...` | the update on route R1, R2 or R6 (or a plain upgrade) does not complete; 1 to 8 then hold after it (the matrix of the workflow: the first release and the newest) |
| 10 | `assert-no-pyc.sh` | importing the player writes a `.pyc` no package owns |
| 11 | `assert-notes.sh` | `notes/<release>.md` is missing or still holds what the notes filter removes: a comment, the version table, `(draft)`, a placeholder date, or any `###` part but `Known issues`, the allow-list `tools/ci/feed.sh` gives the filter (needs `--feed` and `--release`) |
| 12 | `assert-audit.sh` | `apk audit --system` shows a line beyond `known-noise.txt` (today the one line `X etc/wpa_supplicant/wpa_cli.sh`, letter and path compared whole: the persist bind mount hides Alpine's copy; no code change) |

## Running it

On a build host with `qemu-user-static` and `binfmt-support`, as root:

    sh tools/canary/run.sh --zip pmos-amazon-biscuit-vX.Y.zip --route apk-upgrade

Against a candidate's feed, with the packages of its build and a local mirror of
edge (the first real run, at candidate 1): `--feed DIR --feed-key KEY.pub
--release vX.Y --repos FILE`. `--help` lists every option. It refuses clearly
when it is not root, qemu is not registered with the F flag, or an input is
missing.

## The nightly run

`.github/workflows/canary.yml` runs it every night and on request for the
first release and the newest release (`pick-asset.py` reads the public release
list and names the install zip), on each of the four routes. It holds no
secret, asks for `contents: read` only, uses no other action, uploads nothing
and sends nothing; a red run is GitHub's own notice to the maintainers.

What is printed is counts, and the names of files, libraries and modules of a
public image; nothing taken from a device.
