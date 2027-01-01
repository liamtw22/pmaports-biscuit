# Building

This page builds everything a release contains, from source:

1. the pmaports tree the port sits on (`base-pmaports/`),
2. the kernel package `linux-amazon-biscuit`,
3. the device packages `device-amazon-biscuit` and its subpackages,
4. the disk image and boot image,
5. the four TWRP zips.

Everything below runs on a Linux x86_64 machine. The releases are built on an
Ubuntu 26.04 VM with 4 cores and pmbootstrap 3.10.1; other distributions that
pmbootstrap supports should work. Leave at least 20 GB free for pmbootstrap's
work directory. The kernel is cross-compiled; the device package's C programs are
compiled in an aarch64 chroot under qemu.

In the commands, `~/pmaports-biscuit` is a clone of this repository and
`~/pmaports-build` is the pmaports tree you build from (on the project's build
VM, releases use `~/pmaports-repro`; see section 7).

## 1. The pmaports tree

**This repository is an overlay, not a buildable pmaports tree.** It contains
only `device/testing/device-amazon-biscuit` and
`device/testing/linux-amazon-biscuit`. A build needs upstream pmaports under it:
`pmaports.cfg`, `main/`, `cross/` and everything else. Pointing pmbootstrap at a
clone of this repository alone fails at once with
`ERROR: Invalid pmaports repository, could not find the config`.

The base is upstream pmaports at commit `95f84ce1a` (18 December 2026) plus two
patches, which are in [`base-pmaports/`](base-pmaports/README.md). One of them,
the `boot-deploy` fix, is required: without it the image does not boot. (Up to
v1.0.1 the base was `1ab5c4ed7` of 6 July 2026 with three patches, and the v1.1
candidates up to 6-r355 were built on `f1b733bdd` of 22 November 2026; the README
there says what changed.)

```sh
git clone https://gitlab.nura.eco/nura/pmaports.git ~/pmaports-build
cd ~/pmaports-build
git checkout -b biscuit-base 95f84ce1a9147de12046240998acdb7f96623a36
git am ~/pmaports-biscuit/base-pmaports/*.patch

# pmbootstrap reads channels.cfg from origin/main, not from the working tree.
git fetch --depth 1 origin main

# Overlay this repository's two packages.
cp -a ~/pmaports-biscuit/device/testing/device-amazon-biscuit ~/pmaports-build/device/testing/
cp -a ~/pmaports-biscuit/device/testing/linux-amazon-biscuit  ~/pmaports-build/device/testing/
```

`pmaports.cfg` at that base says `version=7`, `channel=edge` and
`pmbootstrap_min_version=3.11.0`, but **pmbootstrap 3.13.1 or newer is needed**
since 23 December 2026: Alpine's package indexes, now made with apk-tools 3.0.15,
split a long `provides` or `depends` list over several lines, and older releases
stop with `Key provides specified twice in block`. The
release build uses pmbootstrap 3.13.1, commit
`1766d7e3661764f159cc9d9dc01f9ea8747582e0`, its newest release (23 December 2026;
the v1.1 kernel candidates were built with 3.12.1, the last one with 3.13.1's
fix for this added). 3.13 knows upstream only
by its new address, see the first point below. The build VM's installed
pmbootstrap, 3.10.1, refuses this tree; with any newer one, repeat the check of `boot_size` in section 2 (an upgrade undoes that
change) and read the `pmbootstrap_v3.cfg` it writes against the one in
section 2. The same file no longer puts `audio` and `video` into
`install_user_groups`; the device package's `biscuit-setup.sh` adds them itself. The packages
pmbootstrap installs from the binary repositories are current edge, whatever
the base is: see `base-pmaports/README.md` for why, and for the one check that
has to be repeated whenever upstream moves.

### Three requirements that are not obvious

Each of these was found by hitting it, and each produces an error that does not
name the real cause.

- **`origin` must be the real upstream URL, by its new name.** pmbootstrap matches the
  remote against the gitlab URL, so a clone made from a local path is rejected with
  `could not find remote name for any URL`. pmbootstrap 3.13 knows upstream as
  `https://gitlab.nura.eco/nura/pmaports.git` only. Its fallback for the old
  `https://gitlab.postmarketos.org/postmarketOS/pmaports.git` compares without
  ignoring case against `postmarketos`, so a clone made from the old name (it still
  redirects, and git follows it) is rejected the same way. Fix with
  `git remote set-url origin https://gitlab.nura.eco/nura/pmaports.git`
  (see `base-pmaports/README.md`, "Upstream's address").
- **`origin/main` must exist as a fetched ref.** Without it pmbootstrap fails
  with `Failed to read channels.cfg from 'origin/main' branch`. The
  `git fetch --depth 1 origin main` above is enough. In a blobless clone, read
  the file once yourself (`git cat-file -p origin/main:channels.cfg`) before
  pmbootstrap does: otherwise git downloads it while pmbootstrap reads it, and
  git's `warning: redirecting to ...` line ends up in what pmbootstrap parses.
- **Always pass `-p ~/pmaports-build`.** Without it pmbootstrap silently uses
  whichever tree it was last configured with, builds something else entirely,
  and exits 0. Check that every `.apk` it produces carries the `pkgrel` you
  expect.

### The build script

[`tools/ci/build.sh`](tools/ci/build.sh) does sections 1 to 6 unattended:
`build.sh packages` builds the patched `boot-deploy`, the kernel and the device
packages, and `build.sh full` also makes, cleans and checks the image and
builds the zips (without `--record`). Everything it writes is under one folder,
`BUILD_ROOT`: its own pmbootstrap 3.13.1 clone (taken by tag and checked against
the commit above), its own pmaports tree at the base with the two patches, its
own pmbootstrap configuration (`XDG_CONFIG_HOME` inside `BUILD_ROOT`) and work
folder, and the logs. It never touches the account's own pmbootstrap
configuration, and refuses to run when that configuration's pmaports or work
folder is the one it would use. Every pmbootstrap call names the configuration
and the tree (`-c`, `-p`), and the build stops if a package does not carry the
version this repository says. The settings are in
[`tools/ci/env.example`](tools/ci/env.example); `BUILD_DRY_RUN=1` prints the
commands without running them. It builds as one non-root account with a
fixed name (`biscuitci`, or `CI_BUILD_USER`); any other account needs
`ALLOW_ANY_BUILD_USER=1`. `tools/ci/compare-apks.py` compares its packages with
another build's: the same packages and versions, files, modes and contents,
apart from build time and signature, and the same kernel banner.

On GitHub, [`.github/workflows/build.yml`](.github/workflows/build.yml) runs
`build.sh packages` and `tools/ci/feed.sh --no-notes` on every push that
changes more than documents, and uploads the result as the artifact "packages,
unsigned, not for release". It holds no secret and may only read the
repository; nothing it makes is signed with the feed's key or published.

## 2. pmbootstrap settings

```sh
pmbootstrap -p ~/pmaports-build init
```

Choose vendor `amazon`, device `biscuit`, user interface `none`, service
manager `openrc`, and no extra packages. The resulting `pmbootstrap_v3.cfg`
should contain:

```ini
device = amazon-biscuit
ui = none
service_manager = openrc
extra_packages = none
boot_size = 128
timezone = Etc/UTC
```

- **`service_manager = openrc`, not `systemd = never`.** pmbootstrap 3.10.1
  wrote `systemd = never`. 3.12.1 and 3.13.1 have no such setting and ignore the line
  without a message; with `ui = none` it then picks systemd and the
  `systemd-edge` channel, and an existing work folder made for `edge` stops
  every build. Check with `pmbootstrap config service_manager` and
  `pmbootstrap status` (channel `edge`, "openrc selected").
- **`extra_packages = none` matters.** The image ships the core package only.
  The voice assistant and music player are installed by the owner during setup
  or later, from the package feed.
- **`boot_size = 128` needs a one-line pmbootstrap change.** pmbootstrap 3.10.1,
  3.11.1, 3.12.1 and 3.13.1 all refuse any `boot_size` below their 512 MiB default
  (`sanity_check_boot_size()` in `pmb/install/_install.py`, which returns early
  only `if int(config.boot_size) >= int(default)`). The releases are built with
  that comparison changed to `>= 64`; `tools/ci/build.sh` changes it in its own
  clone and stops if the line has moved. Without the change, use the default: the
  image still works, but `/boot` takes 384 MiB more of the Echo's 4 GB and the
  root filesystem gets that much less. A pmbootstrap upgrade or reinstall
  silently undoes the change, so check the image geometry
  (`parted pmos.img unit MiB print`) rather than trusting the setting.

## 3. The kernel: `linux-amazon-biscuit`

```sh
pmbootstrap -p ~/pmaports-build build --force linux-amazon-biscuit
```

What goes into it, all in `device/testing/linux-amazon-biscuit/`:

- **The base source:** Linux 7.3.10 (kernel.org's stable release) with the
  MT8163 support of `bengris32/linux-mtk` (branch `mt8163/7.0`, up to commit
  `20951722df6ae1f6fecbfcea0a7d585118a06f3f`, written for 7.0-rc6) moved onto
  it: 120 commits, tagged `biscuit-base-7.3.10` in
  [`liamtw22/linux-mtk`](https://github.com/liamtw22/linux-mtk). The build
  downloads the tag's tree as one archive attached to the release of the same
  name there, and checks its sha512. Up to v1.0.1 the base was that commit of
  `bengris32/linux-mtk` itself.
- **100 patches**, applied in `source=` order by abuild with `patch -p1`. The
  directory also holds patch files that are not in `source=`; those are not
  applied.
- **The MT6625L Wi-Fi driver**, `mt6625l-wlan-20261114.tar.gz`: MediaTek's
  driver from Amazon's GPL kernel source for MT8163 devices (Linux 3.18),
  ported to this kernel. `prepare()` copies it to
  `drivers/net/wireless/mediatek/mt6625l` and hooks it into that directory's
  `Kconfig` and `Makefile`.
- **One change to that driver** (since r247),
  `mt6625l-report-local-disconnect.diff`: `prepare()` applies it to the copied
  driver with `patch -p1 -F0 -N` and stops if it does not apply exactly. It is
  a `.diff`, not a `.patch`, so abuild's own patch step leaves it alone.
- **Two more changes to that driver** (from v1.1), applied the same way after
  the first: `mt6625l-hotspot-wifi6-phone.diff` (a Wi-Fi 6 phone that joined the
  set-up hotspot could stop the driver) and `mt6625l-group-key-renewal.diff`
  (broadcasts could be lost after the router renewed its group key). Both come from
  [TECHO5 Dot](https://github.com/HuskerMinion/techo5-dot).
  `tools/tests/test-wlan-driver.sh` runs the changed code on a computer.
- **The configuration**, `config-amazon-biscuit.aarch64`: the whole
  configuration as one file (up to v1.0.1 it was `make defconfig` and a list of
  edits). `build()` runs `make olddefconfig` on it and stops if that changes
  anything but what the compiler decides. The comments in `build()` say how to
  change it and why some options are on; a running device shows its own at
  `/proc/config.gz`.
- **No firmware.** `CONFIG_EXTRA_FIRMWARE` is empty. The Wi-Fi, Bluetooth and
  microphone-FPGA firmware is each owner's own, imported from their Echo (see
  "Owner-imported files" below).

The same source as a git tree, with each patch as a commit and the device tree
readable as one file (`arch/arm64/boot/dts/mediatek/mt8163-amazon-biscuit.dts`,
927 lines), is branch `biscuit-7.3.10` of
[`liamtw22/linux-mtk`](https://github.com/liamtw22/linux-mtk/tree/biscuit-7.3.10),
on top of the tag `biscuit-base-7.3.10`. Its last two commits are the MT6625L
driver: first MediaTek's driver exactly as Amazon's GPL source release has it,
then this port's changes to it. The tarball is the driver as it is after both;
the three `.diff` files above are in this repository only, not in that branch.
The kernels of the earlier releases are branches `biscuit-r247` (v1.0.1) and
`biscuit-r243` (v1.0), on the tag `upstream-20951722`. The release also
carries the whole source as `linux-amazon-biscuit-r254-source.tar.gz`.

A cold build takes about 50 minutes on the 4-core build VM; with a warm
ccache, about 4.
`uname -v` on the device reports one more than the package's `pkgrel` (kernel
r254 prints `#255`), because pmaports sets `KBUILD_BUILD_VERSION` that way.

## 4. The device packages: `device-amazon-biscuit`

Build `boot-deploy` first: the device package depends on the name it provides
(`boot-deploy-mtk-dtb`, which only the patched `boot-deploy` of
`base-pmaports/0002` provides).

```sh
pmbootstrap -p ~/pmaports-build build --force boot-deploy --arch aarch64
pmbootstrap -p ~/pmaports-build build --force device-amazon-biscuit --arch aarch64
```

This produces five packages from one APKBUILD:

| Package | What it is |
|---|---|
| `device-amazon-biscuit` | Core: the hardware, Wi-Fi setup, Bluetooth, audio, light ring, buttons, time sync and the settings page |
| `device-amazon-biscuit-voice` | The voice assistant (linux-voice-assistant with microWakeWord) |
| `device-amazon-biscuit-sendspin` | The Music Assistant player (Sendspin) |
| `device-amazon-biscuit-pulseaudio` | Drop-ins for PulseAudio, installed only if PulseAudio is |
| `device-amazon-biscuit-nonfree-firmware` | Only a list telling mkinitfs where the owner's imported firmware is; it contains no firmware |

The subpackages depend on the exact core version (`device-amazon-biscuit=6-rN`),
so they are always built, published and installed together.

### Checksums

Never hand-edit the `sha512sums=` block. After changing a source file, run
`pmbootstrap -p ~/pmaports-build checksum device-amazon-biscuit` and check that
the APKBUILD actually changed. abuild expects the sums in `source=` order.

### The bundled binaries and how to rebuild them

Three archives in `source=` are prebuilt, because building them takes an hour
or more under qemu. They are in the repository, and `PROVENANCE.md` lists what
is inside each one.

- **`biscuit-sendspin-venv.tar.gz`**: rebuilt by `build-sendspin-venv.sh`, with
  versions pinned in `sendspin-venv-requirements.txt`. Run it in an aarch64
  chroot (`pmbootstrap -p ~/pmaports-build chroot -b aarch64 -- sh /path/to/build-sendspin-venv.sh`);
  it takes about an hour, most of it compiling PyAV (19.1.0, which needs
  Cython 3 and setuptools, fetched into pip's own build
  environment, and Alpine's `ffmpeg-dev`, which is FFmpeg 9: a chroot that still
  has `ffmpeg8-dev` from the earlier recipe must lose it first, and the recipe
  stops if PyAV did not end up on libavcodec 63). Every pin in
  `sendspin-venv-requirements.txt` is the newest release the player allows;
  its header says which two are held by a bound. The recipe builds the venv
  at `/usr/lib/sendspin` inside that chroot, the place the package installs it
  to, because the venv's scripts record the path they were made in; it replaces
  a `/usr/lib/sendspin` that is already there, so use a build chroot and remove
  the directory afterwards. PyAV is built from source
  against Alpine's FFmpeg on purpose: the PyPI wheel bundles its own FFmpeg with
  GPL-licensed libx264 and libx265. The recipe installs sendspin-cli 9.1.0
  (commit `b4ea1942aac0`) on aiosendspin 10.2.2; the five `sendspin-*.diff`
  files are applied to it by `package()`, not by the recipe, and
  `tools/tests/sendspin/test_sendspin_patches.py` checks them against
  upstream's sources before a build. After the build, run
  `tools/tests/sendspin/loopback_chroot.py` with the bundle's Python in the
  same chroot: it needs no sound device.
- **`biscuit-voice-venv.tar.gz`**: linux-voice-assistant v2.2.1 (commit
  `a9363ad`), unmodified, and its dependencies. The exact distributions and
  versions inside the tarball are the voice table in `PROVENANCE.md`, which is
  generated from the tarball itself. `biscuit-voice.requirements.lock` is the
  tarball's list of distributions, written by the recipe from the finished venv
  (`pip` and the assistant at its commit included); it names exactly the
  distributions the tarball holds. The bundle holds
  pristine upstream: every file of `linux_voice_assistant/` that this port
  changes is a whole-file copy in `lva-src/` (each with its own change notice),
  which `package()` lays over upstream's (after deleting upstream's
  `peripheral_api/` package, which `lva-src/peripheral_api.py` replaces), so
  the modified source is all in this repository and a move to a newer upstream
  is a three-way merge of those copies. The bundle is rebuilt from nothing by
  `build-voice-venv.sh`, in the
  throwaway aarch64 Alpine chroot of the build VM
  (`pmbootstrap -p ~/pmaports-build chroot -b aarch64 -- sh /path/to/build-voice-venv.sh`;
  it needs the network, and takes long because webrtc-noise-gain is compiled
  under emulation). Its inputs are `voice-venv-requirements.txt` (exact pins:
  the newest releases that linux-voice-assistant v2.2.1's own requirements
  allow; `aioesphomeapi`, `netifaces2`, `pulsectl-asyncio`, `pymicro-wakeword` and
  `websockets` are held at upstream's pins), `tflite-aarch64-musl.tar.gz`
  (unchanged), `voice-licenses/` (the licence texts no distribution carries)
  and `lva-src/` (only to check the port's code
  against the new libraries). The venv is built at its final path; numpy and
  ifaddr come from Alpine (`py3-numpy`, `py3-ifaddr` in the subpackage's
  `depends=`); pymicro-features, pymicro-wakeword, pyopen-wakeword and
  webrtc-noise-gain are built from their PyPI sources; setuptools, wheel,
  packaging and pybind11 are not shipped, and the script fails if one is.
  It ends with its own checks (`voice-venv-checks.py`: every module and every
  library the port uses imports with a stand-in for the sound library, the
  port's `--help` defines every option the init script passes, the wake-word
  engine runs on silence, every compiled library is aarch64, every script names
  the bundle's own interpreter) and writes `biscuit-voice-venv.tar.gz`,
  `biscuit-voice.requirements.lock` (now exactly the tarball's contents) and
  `biscuit-voice.lock.sha256`. Copy the three over the ones here and run
  `pmbootstrap checksum`. `tools/tests/lva/test_voice_recipe.py` checks the
  recipe's inputs on any machine, without building.
- **`tflite-aarch64-musl.tar.gz`**: TensorFlow Lite 2.22.0's C library, built
  for aarch64 musl, because pymicro-wakeword only bundles an x86-64 glibc build.
  `build-tflite.sh` (next to the APKBUILD) does all of it. Run it as root in the
  aarch64 pmbootstrap build root (qemu is fine), with network:

  ```sh
  apk add cmake g++ make git python3 linux-headers tar binutils ca-certificates wget
  TF_SHA256=9e46fa040ad7f960555679515b189ba2b342fd4c96517c952eee490b0eb52a91 \
      LICENSES_README=tflite-licenses-README.txt JOBS=4 \
      sh build-tflite.sh
  ```

  The script fetches TensorFlow v2.22.0 (commit
  b3c3b32d1f3d78ea64e375cf9cd344119e5a4120), checks the archive's sha256, and
  builds `tensorflow/lite/c` with CMake: XNNPACK off, ruy on, shared libraries,
  RUNPATH `$ORIGIN`. `-DTENSORFLOW_SOURCE_DIR` must be given, or the CMake
  build fetches a different TensorFlow. `LICENSES_README` (`tflite-licenses-README.txt` beside
  the script) is the text that becomes `THIRD_PARTY_LICENSES/README.txt` in the archive. The script writes
  the archive, its `.sha256` and `BUILD-COMMITS.txt` (the commit each
  dependency resolved to) to `$OUT`.

  flatbuffers does not build on musl as downloaded: it enables
  `FLATBUFFERS_LOCALE_INDEPENDENT` because musl reports `_XOPEN_VERSION >= 700`,
  but musl has no `strtoll_l`. The script sets that macro to 0 in every copy of
  `flatbuffers/base.h` and stops if the line is not there exactly once per copy
  (Alpine patches its own flatbuffers the same way).

  The archive holds only the libraries that `libtensorflowlite_c.so` loads
  (49: the closure of its NEEDED entries), the licence texts, and the README.
  Abseil libraries and gemmlowp's `libeight_bit_int_gemm.so` that nothing loads
  are left out. pthreadpool and FXdiv are not built, because XNNPACK is off.
  The script's own checks run before it packs: every library is aarch64, no
  RUNPATH names the build folder, the C API functions the wake engines call are
  exported, and no XNNPACK code is in `libtensorflow-lite.so`. Copy the
  archive over the one here, update `PROVENANCE.md` with
  `python3 tools/provenance.py > PROVENANCE.md`, and run `pmbootstrap checksum`.

## 5. The disk image and boot image

Build every published image from a fresh root file system and a committed
tree, never by upgrading an older image in place. Use a work folder whose local
package repository holds only this release's packages: `pmbootstrap install`
takes the newest version it finds there. `tools/ci/build.sh full` does all of
this section, in a work folder of its own under `BUILD_ROOT` (use a new
`BUILD_ROOT` for a release); by hand, with pmbootstrap's default work folder:

```sh
pmbootstrap -p ~/pmaports-build shutdown
grep chroot_rootfs_amazon-biscuit /proc/mounts    # must print nothing
sudo rm -rf --one-file-system ~/.local/var/pmbootstrap/chroot_rootfs_amazon-biscuit
sudo install -m 644 -o 0 -g 0 device/testing/device-amazon-biscuit/biscuit-apk.rsa.pub \
    ~/.local/var/pmbootstrap/config_apk_keys/biscuit-apk.rsa.pub
pmbootstrap -y -p ~/pmaports-build install --password 147147
pmbootstrap -p ~/pmaports-build export
mkdir -p ~/payload
cp -L /tmp/postmarketOS-export/amazon-biscuit.img ~/payload/pmos.img
cp -L /tmp/postmarketOS-export/boot.img ~/payload/boot.img
```

- **Only the root file system's chroot is removed, not everything.**
  `pmbootstrap install` builds the image from that chroot, so without it the
  install starts from nothing. `pmbootstrap zap` would do that too, but it
  also removes the other chroots and pmbootstrap's qemu registration, which
  other work on the same build host may be using. Remove it only when the
  `grep` prints nothing: a line there is something `shutdown` left mounted
  inside the chroot (the packages folder, for one), and `rm -rf` would go
  into it; `--one-file-system` keeps `rm` out of any mount the `grep` missed.
  The build script does both checks, also removes the folder the image is
  written to, and proves the root file system
  was new: it puts a sentinel file into the old chroot before removing it,
  and stops if the new chroot or the image holds it.
- **The image trusts the feed's key from the start.** `pmbootstrap install`
  copies every key in its work folder's `config_apk_keys` into the image's
  `/etc/apk/keys`: pmbootstrap's own 19, the build host's `pmos@local-*` key
  (the clean-up below removes it) and the feed's public key, put there as
  above from this repository (run the `install` line from its top folder).
  That is 20 keys after the clean-up, the set the v1.0 and v1.0.1 images had;
  the build script does the same.
- The image ships postmarketOS's documented default account, `user` / `147147`.
  The owner replaces it during setup. See [SECURITY.md](SECURITY.md).
- `pmbootstrap export` puts links to `boot.img` and the disk image,
  `amazon-biscuit.img`, in `/tmp/postmarketOS-export/` (the build script gives
  it a folder of its own); `cp -L` copies the files they point to. The disk
  image has two partitions, `pmOS_boot` and `pmOS_root`.

**Check the boot image before using it.** The kernel inside `boot.img` must
start with the MediaTek header, or the Echo bootloops. The first four bytes of
the kernel (at the page size, 2048) must be `88 16 88 58`, followed by the name
`KERNEL`:

```sh
dd if=boot.img bs=2048 skip=1 count=1 2>/dev/null | head -c 16 | od -A d -t x1
```

The kernel command line must contain `bootopt=64S3,32N2,64N2`; amonet v2 boots
the kernel in the mode that field names, and anything but `64` for the last
field fails to boot. The zip builder checks both before it builds anything: it
refuses a boot image whose page size is not 2048 or whose kernel does not start
with `88 16 88 58` followed by `KERNEL`, and one without that `bootopt`. It
also checks that `boot.img` names the image's own `pmOS_boot` and `pmOS_root`
filesystems.

**Clean the image before publishing it.** `pmbootstrap install` leaves build
traces in the root filesystem: `/var/log/apk.log` (full paths of the build
machine's home directory), `/var/cache/apk/` (package indexes),
`/etc/machine-id` (the same ID on every install; with the file gone, the
`dbus` service makes a new one on first boot), `/etc/resolv.conf` (the build
machine's DNS search domains; the Echo writes its own on joining Wi-Fi) and
the build machine's own package key, `/etc/apk/keys/pmos@local-*.rsa.pub`
(the Echo trusts the feed's key, not this one). Remove them in the image
itself, not in pmbootstrap's chroot, which is no longer connected to the image
once `install` has finished. Then zero the free blocks: emptying or deleting a
file leaves its old contents on disk, and the installer copies the image byte
for byte, so a `strings` of the v1.0 image first published still showed
`apk.log`'s build paths. [`tools/ci/image-clean.sh`](tools/ci/image-clean.sh)
does all of it, as root:

```sh
sudo env BUILD_UID=$(id -u) BUILD_GID=$(id -g) sh tools/ci/image-clean.sh ~/payload/pmos.img
```

It mounts the root partition at `/mnt/install` and the boot partition at
`/mnt/install/boot`, in a mount namespace of its own, and at no other path:
ext4 writes the path of a mount into its superblock and, through its journal,
into a block that `zerofree` leaves alone, and those two paths are the ones
pmbootstrap's own install already wrote there (the first attempt at the
v1.0.1 image carried the clean-up's own mount path that way). `/mnt/install`
itself is made on a small tmpfs the script mounts on `/mnt` inside that
namespace (after the loop device holds the image), so the build host's own
`/mnt` gets no new folder. It also
stops if a `speaker.fir` is anywhere in the image (the owner imports that
file) or, before it changes anything, if a folder it writes or deletes
through (`/etc`, `/etc/apk`, `/etc/apk/keys`, `/var`, `/var/log`,
`/var/cache`) is a link or missing, checks that `/usr/share/biscuit/release` is the two lines `release=`
and `build=`, prints the repositories, the host name, the accounts and the
installed device and kernel package versions, and finally runs `zerofree` on
the root partition and then the boot partition.

From v1.1 it also gives `/etc/fstab` to root (0:0), its mode staying 644.
pmbootstrap writes that file from the build host's side, so it belongs to the
build account (1001:1002 in the v1.0 and v1.0.1 images, numbers no account of
the image has). The script runs as root, where `id` says 0, so it never asks
`id`: `BUILD_UID` and `BUILD_GID` name the build account, as above (from a root
shell started with `sudo`, `SUDO_UID` and `SUDO_GID` hold the same numbers), and
it refuses to start if either is unset, not a number, or 0. It lists every file
of the root partition owned by either number and stops, printing the list,
unless that list is `/etc/fstab` alone.

**Then check it.** [`tools/ci/image-check.sh`](tools/ci/image-check.sh) reads
the cleaned image, mounted read-only in a mount namespace of its own, and the
boot image; `tools/ci/build.sh full` runs it after the clean-up:

```sh
sudo env PROOF_VALUES=~/proof-values sh tools/ci/image-check.sh ~/payload/pmos.img ~/payload/boot.img
```

It checks the partitions (p1 247808 sectors from sector 2048, as in v1.0.1,
then p2), the two file systems' labels and the path each was last
mounted on, the boot image as above and that it names both file systems'
UUIDs, its ramdisk against p1's `/initramfs`, p1's `/boot.img` against the boot
image, the release file, the keys (20, none `pmos@local-*`, and the feed's
key in `/etc/apk/keys` and in `/usr/share/biscuit` byte-equal to the
repository's), that every file's owner and group have a name in the image,
`/etc/fstab` 0:0, and that the clean-up left no trace. It also proves that
nothing of the build host is in the image: `PROOF_VALUES` names a file, readable
only by the build account, with one `KIND<tab>VALUE` line for each of the build
folder (`BUILD_ROOT`, as given and with its links resolved), the home folder,
the account name, the short and full host name, each search domain and each
address of the build host (`proof_values` in `tools/ci/lib.sh` writes it),
and every value must be counted 0 times in the raw image, in every kernel of it
and in both start-up files, the last two gunzipped (a gzip file hides text from a
raw search). It prints counts, never the values, and withholds any line of its
output that holds one. Every `Linux version` banner in those kernels must name
`pmos@postmarketos`, the user and host the kernel package sets. It mounts the
same way as the clean-up (a tmpfs on `/mnt` in its own namespace), and keeps
its temporary files in `TMPDIR`, which may not be under `/mnt`: `build.sh`
passes `BUILD_ROOT/tmp`, so nothing of the check is left outside `BUILD_ROOT`.

## 6. The TWRP zips

The installer's source is in [`installer/`](installer/): the zip scripts,
`zip/build_zips.py`, `zip/biscuit-tool.c`, the tools and the installation
guide. It moved into this repository at r294 and is the only source of the
zips. From the repository root, it builds the five zips that go on a release:

```sh
python3 installer/zip/build_zips.py --image ~/payload/pmos.img \
    --boot ~/payload/boot.img --repair-extra ~/payload/v10-initramfs-extra \
    --out out-v1.0.1 --record
```

`--record` is needed once per release, to register its name (see below).
`--repair-extra` is the public v1.0 image's own `/boot/initramfs-extra`, which
`amazon-biscuit-boot-repair.zip` carries; any other file is refused, by its
sha256 (`V10_EXTRA_SHA256` in `build_zips.py`). An image that carries a release
name is refused without it, because every release carries that zip. Without
it, a development build and `--tools-only` skip the boot repair zip and say so.
That zip alone also carries `installer/zip/boot-repair/rfs/` (Alpine's unmodified
armv7 `debugfs`, musl's loader and the libraries `debugfs` needs, with which its
mode "previous" reads the root filesystem TWRP cannot mount) and
`NOTICE.rootfs-reader` beside it; their source goes on the release as the root
filesystem reader source bundle that notice describes.

To build only the tool zips, without an image:

```sh
python3 installer/zip/build_zips.py --tools-only --out out-tools
```

- A full build reads the build number, the release name and the owner-import
  manifest from the image with `debugfs` (e2fsprogs). On a machine without it,
  pass `--build rNNN`, `--release vX.Y` and `--manifest` explicitly.
  `--tools-only` reads the manifest from this repository,
  `device/testing/device-amazon-biscuit/biscuit-profile-assets.json`, unless
  `--manifest` is given.
- It checks the boot image first, as described in section 5, and builds
  nothing from one the Echo could not boot.
- `pmos-amazon-biscuit-vX.Y.zip` takes its `vX.Y` from
  `/usr/share/biscuit/release` inside the image, which the core package writes
  from the APKBUILD's `_release`, beside its build (`6-r295`). An image without
  that file (every build before v1.0) gives `pmos-amazon-biscuit-rNNN.zip`.
- A release name belongs to one build, recorded in
  `installer/zip/releases.json`. A name already recorded for another build is
  refused, so each public build needs a new `_release`: `v1.0.1` for fixes,
  `v1.1` for features. `pkgrel` keeps counting underneath, because apk orders
  upgrades by it. Record a name only for the build that is published: if a
  release is rebuilt before it goes out, remove its unpublished entry first.
- The tool zips carry no version in their file names; a release carries
  them beside its install zip. Their versions are inside them (`zip.prop`,
  printed first in TWRP) and locked in `installer/zip/tool-versions.json`: a
  tool zip whose contents changed under an unchanged version is refused, and a
  new version is recorded only with `--record`.
- The zips are reproducible: the same inputs give the same bytes, as long as
  Python uses the usual zlib, as on Linux. Record new versions there: Python for
  Windows comes with zlib-ng, which packs the same files into other bytes, and
  the next build on Linux would refuse the record.
- The install zip must stay under 200 MiB, because TWRP holds it in a tmpfs of
  half the Echo's RAM.
- `OUT/SHA256SUMS` lists the zips.

The scripts' test harness runs on a Linux host with `/usr/bin/busybox`:

```sh
sh installer/tests/shtest.sh
```

The install and stock-restore zips also run against a stand-in eMMC, cut at
each of their writes in turn; stock-restore 2, which wrote the table first, is
cut the same way, to check what version 3 says after it. This needs WSL or
Linux, with busybox at `/usr/bin/busybox`, gcc, zlib's headers, python3 and
fallocate, a normal account (not root), and temporary files on a file system
that can punch holes, such as `/dev/shm`:

```sh
BISCUIT_TEST_TMP=/dev/shm dash installer/tests/disk-fixture.sh
BISCUIT_TEST_TMP=/dev/shm busybox sh installer/tests/disk-fixture.sh
```

Build the zips themselves in WSL or on Linux: Windows Python's zlib (zlib-ng)
deflates differently, so the backup zip's bytes change and `build_zips.py`
refuses it.

Each zip carries a static armv7 BusyBox and `biscuit-tool` for TWRP, both
committed in `installer/zip/bin/`. `biscuit-tool` is rebuilt from
`installer/zip/biscuit-tool.c` by
[`installer/tools/build-biscuit-tool.sh`](installer/tools/build-biscuit-tool.sh),
which names the exact Alpine packages it was built with. BusyBox is Alpine's
`busybox-static` package, unmodified; [`installer/NOTICE`](installer/NOTICE)
names the package and the aports commit it was built from, and the release
carries its complete source.

## 7. Publishing (maintainers)

Releases are published in this order, because the optional apps pin the exact
core version and an install from an older feed would downgrade the core:

1. The package feed (`https://liamtw22.github.io/biscuit-apk/edge`): all five
   device packages, the kernel and the patched `boot-deploy`, in an index
   signed with the feed's key. The index is made with
   `apk index --rewrite-arch aarch64` and holds the latest version of each
   package and, since v1.1, the whole of v1.0.1 (6-r342) beside it. v1.0's
   "Update all" holds Python at 3.14, so an Echo with v1.0 and an app cannot
   go to v1.1 in one step: it goes to v1.0.1, and from there on. Without
   v1.0.1 on the feed it would keep v1.0's device packages and take the newer
   system packages all the same, and might not start again. The kernel package
   must go on refusing the older device packages (`depends=` in its APKBUILD),
   or apk puts it under them. The feed must pass `tools/check-feed.py` before
   `publish-feed.sh` runs (`python -I tools/check-feed.py DIR --older 6-r342`,
   with the directory that holds the packages and the index); `tools/ci/feed.sh`
   makes a feed of the new packages only. The script is `tools/publish-feed.sh` in the
   `liamtw22/biscuit-apk` repository. Releases are built from `~/pmaports-repro`
   on the build VM.
2. The GitHub release `vX.Y` of this repository, tagged `vX.Y` and also
   `rNNN` (its build) on the same commit, because the settings page links a
   build's source by its `rNNN` tag. The release carries the zips, `SHA256SUMS`,
   and the source bundles: `linux-amazon-biscuit-r254-source.tar.gz` for the
   kernel, BusyBox's `busybox-1.38.0.tar.bz2`,
   `aports-main-busybox-768a1e87.tar.gz` and
   `busybox-static-1.38.0-r7.armv7.apk`, the names `installer/NOTICE` gives,
   and `amazon-biscuit-boot-repair-reader-source.tar.gz` for the filesystem
   reader in the boot repair zip.

[`tools/ci/feed.sh`](tools/ci/feed.sh) makes step 1's folder from the
packages `tools/ci/build.sh` collected, up to the signature:

```sh
BUILD_ROOT=/path/used/by/build.sh sh tools/ci/feed.sh /path/used/by/build.sh/out/apk ~/feed-vX.Y
```

It refuses unless the packages are there (the five device packages and the
kernel at the versions this tree names, and one patched `boot-deploy`), copies
them into the new folder, makes the index with
`apk index --rewrite-arch aarch64` in the native chroot of the pmbootstrap
under the same `BUILD_ROOT`, and runs `tools/check-feed.py --unsigned` on the
result. It writes the release's notes to `notes/<release>.md` in the folder:
the CHANGELOG.md section of the device package's `_release`, without the
release checklist, the version table and every `###` part but "Known issues".
It refuses while that section's heading says "(draft)" or its date is still a
placeholder, before it writes anything. Then it stops, and prints the
commands that sign the index with the feed's key, check the signed feed with
`tools/check-feed.py` and publish it. It never reads a key and never signs.

[`tools/ci/kernel-source.sh`](tools/ci/kernel-source.sh) makes step 2's
kernel source bundle, `linux-amazon-biscuit-r<pkgrel>-source.tar.gz`, from the
kernel package folder, the base tarball its APKBUILD downloads and the built
kernel package:

```sh
sh tools/ci/kernel-source.sh BASE_TARBALL linux-amazon-biscuit-<pkgver>-r<pkgrel>.apk OUT_DIR
```

The bundle holds the base tarball (checked against the APKBUILD's sha512),
the APKBUILD and every local file its `source=` names (each checked against
its sha512), the configuration read out of the built kernel, a README written
from the package's values and `SHA256SUMS`. It is packed with GNU tar sorted
by name, owner 0, the APKBUILD's `_epoch` as every time, and gzip without a
name or time, so the same inputs give the same file. The APKBUILD is read with
sed, never run. `sh tools/ci/kernel-source.sh --list` checks the package
folder alone.

[`tools/ci/release-notes.sh`](tools/ci/release-notes.sh) writes step 2's
release notes: `sh tools/ci/release-notes.sh vX.Y rNNN COMMIT` prints the
CHANGELOG.md section of `vX.Y` (found by the heading's first word, without the
heading and the release checklist) and how to install that release, with the
repository and the feed read from the device package. It refuses a section
whose heading still says "(draft)" or whose date is still a placeholder.

## 8. A build host in WSL

`tools/ci/build.sh` needs only a Linux x86_64 host, so a WSL2 distribution on
Windows can be one. This route has not been run yet; the script's first real
run is on the build VM. What such a host needs:

- **A distribution used for building only**, with one non-root account named
  `biscuitci` and, in `/etc/wsl.conf`, a fixed `hostname` under `[network]`:
  otherwise the distribution takes the Windows computer's name as its host
  name. The image check (section 5) counts the host's names, the account's
  name and home path, its search domains and addresses in the image, and
  fails if any is there.
- **`BUILD_ROOT` on the distribution's own disk**, not under `/mnt/`: the
  chroots need a Linux file system (owners, modes, device nodes), and paths
  under `/mnt/c` would also end up in pmbootstrap's logs.
- **The host programs**: `git`, `python3`, `openssl`, `kpartx`, `losetup` and
  `mount` (util-linux), `e2fsprogs`, `zerofree`, `parted` and `sudo`.
- **sudo without a prompt during the build**: pmbootstrap calls sudo
  throughout, and a cold kernel build takes about 50 minutes; give the build
  account `NOPASSWD` (or a long `timestamp_timeout`) in a sudoers file of that
  distribution only.
- WSL2 distributions share one kernel, so the qemu registration pmbootstrap
  makes for the aarch64 chroot applies to all of them while it is in place.
  Check `/proc/sys/fs/binfmt_misc/` after the build.

## Owner-imported files

Nothing Amazon ships is in this repository or in any package built from it:
no firmware, no audio tuning, no sounds, no light animations. Each owner's
backup zip collects them from their own Echo, the install zip stores them on
the Echo's persist partition, and `biscuit-persist` and `biscuit-import-assets`
put them in place at boot. They are:

- the two Bluetooth ROM patches and the microphone FPGA bitstream, which
  built-in drivers ask for before the root filesystem is mounted, so they must
  be in the initramfs: the boot image written at install time has them
  appended, and later initramfs builds pick them up from `/lib/firmware`;
- the Wi-Fi firmware, imported as `WIFI_RAM_CODE` (Fire OS calls it
  `WIFI_RAM_CODE_8163`). It is not in the initramfs: `biscuit-persist` copies
  it from the store into `/lib/firmware` on the root filesystem early in every
  boot, and the Wi-Fi driver, a loadable module, reads it from there when
  Wi-Fi starts;
- the Fire OS microphone-processing configuration used by the optional "stock"
  microphone profiles;
- the speaker correction curve (`EQ_50.cfg`); without it the speaker plays flat;
- the sounds (earcons) and the light-ring animations.

The firmware is required. A device without it has no sound card (the
microphone FPGA carries the audio path, and its driver fails without the
bitstream), no Bluetooth and no Wi-Fi, so it cannot even open its setup
hotspot. The install zip therefore refuses a backup that lacks any of the
firmware files.

The rest is optional. Without the microphone configuration the device runs the
port's own microphone chain, which is the default; without the speaker curve
the speaker plays flat; without the sounds and animations it uses a setup chime
of its own and generated ring effects.
