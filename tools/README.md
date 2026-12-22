# tools

Developer tools. None of these is installed on the Echo or needed to use it;
the packages and the TWRP zips are all an owner needs.

| Tool | Runs on | What it is for |
|---|---|---|
| `export_stock_assets.py` | A computer | Exports the Fire OS files the port can import (firmware, microphone configuration, speaker correction curve, sounds, ring animations) from an extracted Fire OS system tree (`--from-tree DIR`) or a rooted stock Echo over adb (`--from-adb SERIAL`), and reports which of them a tree can supply. The backup zip does this job for a normal install; this is for working with firmware dumps and for older, adb-based routes |
| `provenance.py` | A computer | Regenerates `../PROVENANCE.md` from the binary archives the device package bundles: every Python distribution with its version, declared licence and whether its licence text ships, and every native library with what it links against. Run from the repository root: `python3 tools/provenance.py > PROVENANCE.md` |
| `make_setup_chime.py` | A computer | Generates `biscuit-setup-chime.wav`, the port's own two-note chime for setup mode (played when the owner has not imported the stock sounds). Deterministic: `python3 tools/make_setup_chime.py OUT.wav` always writes the same bytes |
| `settings-capture.py` | The Echo, as root | Snapshots every read-only `/api` endpoint of the settings page as JSON, by loading `biscuit-settings.py` and calling the same functions its request handler does. Changes nothing |
| `settings-mock.py` | A computer | Serves the settings page locally against a capture from `settings-capture.py`, re-reading the page source on every request. For working on the page's layout and wording; it proves nothing about the back ends, which have to be tested on a device |
| `beamform/` | A computer, with numpy | Regenerates the shipped beamformer weight files from the microphone-array geometry in `biscuit-mic-array.json`: `biscuit-superdirective.py` computes the six-beam superdirective (MVDR) design and `export-beam-weights.py` writes the binary the device reads. Both files regenerate to within about 3e-15 of the shipped ones; the last bits can differ between numpy builds |
| `tests/test-pkgjob.sh` | A computer (Linux or WSL), with dash or busybox | Runs the device's update job, `biscuit-pkgjob.sh`, against a fake apk and a fake `biscuit-boot-update`, and checks what it tells the owner after an update (when it says "Restart to finish"), how it reads apk's output and what it takes out of the world file. Run from the repository root: `dash tools/tests/test-pkgjob.sh dash` and `busybox sh tools/tests/test-pkgjob.sh "busybox sh"`; prints PASS or FAIL per case |
| `tests/test-net-follow.sh` | A computer (Linux or WSL), with dash or busybox | Runs `biscuit-net-follow`, the DHCP hook that restarts the services which keep an old Wi-Fi address, against a fake `ip` and a fake `rc-service`: when it restarts them, when it does nothing, and changes that come during the restarts. Run from the repository root: `dash tools/tests/test-net-follow.sh dash` and `busybox sh tools/tests/test-net-follow.sh "busybox sh"`; prints PASS or FAIL per check |
| `test_boot_update.py` | A computer, with Python 3 and git | Runs the device's boot image tool, `biscuit-boot-update`, against small boot images and stand-in boot partitions in a temporary directory: what `status` says about a /boot it must not install (an initramfs-extra that is not gzip or lacks init_2nd.sh, a boot.img not built from /boot/initramfs, a kernel without the MediaTek header), what `sync` does after an update (installs, puts the saved /boot set back, or marks a restart unsafe), and that every status still loads in v1.0's settings server, which reads it during the first update. Run from anywhere in the repository: `python3 -I tools/test_boot_update.py`; prints PASS or FAIL per check |
| `check-feed.py` | A computer, with Python 3 | Read-only check of a built package feed before `publish-feed.sh` publishes it: the index carries a signature named for the feed's key (the signature itself is not verified), every file is there with its size and arch `aarch64`, one version per name, a provider of `boot-deploy-mtk-dtb`, the core's new dependencies, the subpackages at the core's exact version, no unindexed `.apk`, and the kernel. Lists every reason and exits 1 if any fails: `python3 -I tools/check-feed.py FEED_DIR` |
| `tests/lva/test_api_hardening.py` | A computer, with Python 3.13 or newer, `patch`, and a throwaway virtual environment holding aioesphomeapi 45.3.1 and the versions `biscuit-voice.requirements.lock` gives its dependencies (the file's docstring lists them) | Runs the voice assistant's ESPHome API, built the way the device package installs it, with aioesphomeapi's own client as Home Assistant over real connections on 127.0.0.x: frame and connection limits, who may command and who holds the voice role, wake word downloads, and Home Assistant's ordinary use, including the audio settings of every voice start. Run from the repository root: `python3 -I tools/tests/lva/test_api_hardening.py -v`. For a release run, set `AIOESPHOMEAPI_HA_PYTHON` to a Python that has aioesphomeapi 46.30.0 (what Home Assistant 2026.12 uses); without it the case that reads the start requests with that library skips. On Windows the two Bind cases that need Linux skip: run `python3 -I -B tools/tests/lva/test_api_hardening.py -v Bind` under WSL as well. So far the server cases have run on Windows only. Temporary files go under `BISCUIT_TEST_TMP` |

## Typical use

Working on the settings page without a device in the loop:

```sh
# on the Echo
sudo python3 settings-capture.py > capture.json
# on the computer, from the repository root
python3 tools/settings-mock.py capture.json --port 8099
```

Regenerating the beamformer weights, from the repository root:

```sh
cd tools/beamform
python3 biscuit-superdirective.py --out W.npz
python3 export-beam-weights.py --weights W.npz --out biscuit-beam-weights.bin
# the stock-profile grid
python3 biscuit-superdirective.py --fft 128 --hop 64 --out W-stock.npz
python3 export-beam-weights.py --weights W-stock.npz --out biscuit-beam-weights-stock.bin
```

After rebuilding one of the bundled virtualenv or library archives in
`device/testing/device-amazon-biscuit/`:

```sh
python3 tools/provenance.py > PROVENANCE.md
git diff PROVENANCE.md
```

## Not here

- The package feed's publishing script is `tools/publish-feed.sh` in the
  `liamtw22/biscuit-apk` repository.
- The TWRP zip builder is [`installer/zip/build_zips.py`](../installer/zip/build_zips.py),
  and the installer's own tools are in [`installer/tools/`](../installer/tools/);
  see [`../BUILDING.md`](../BUILDING.md).
