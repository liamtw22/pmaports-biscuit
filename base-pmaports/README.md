# base-pmaports: the pmaports tree this port builds on

This repository is an overlay: it holds only `device/testing/device-amazon-biscuit`
and `device/testing/linux-amazon-biscuit`. The rest of the tree it is built on is
upstream pmaports (now maintained by Nura, formerly postmarketOS) at one fixed
commit, plus the two patches in this directory.

| | |
|---|---|
| upstream | `https://gitlab.nura.eco/nura/pmaports.git` (see "Upstream's address" below) |
| base commit | `95f84ce1a9147de12046240998acdb7f96623a36` (2026-12-18 08:22 +0000, "cross/systemd-boot-x86: upgrade to 263"; upstream's `main` on the day the base was moved) |
| patches | `0001` and `0002` below, made with `git format-patch --no-signature` |
| earlier bases | `f1b733bddf36acf19630e92bb168a84a57ebf1fb` (2026-11-22) with the same two patches (`0002` at `pkgrel=10`): the v1.1 candidates up to 6-r355 were built on it. `1ab5c4ed75a362067e27a0238fd80612e3454717` (2026-07-06) with three patches: the releases up to v1.0.1 were built on it |

The base was moved on 22 November 2026 for v1.1, and again on 18 December 2026,
because v1.1 takes the newest version of everything. The 6 July base's third patch
(`postmarketos-zram`) is gone, see "The zram patch is dropped".

## The patches

| Patch | What it does | Does it end up in the image? |
|---|---|---|
| `0001-device-archived-remove-amazon-biscuit-...` | Deletes upstream's `device/archived/device-amazon-biscuit` and `device/archived/linux-amazon-biscuit` (the old Fire OS 3.18 vendor-kernel port). pmbootstrap refuses two aports with the same package name, so they must go before this overlay is copied in. | No: it only removes files. |
| `0002-main-boot-deploy-wrap-the-dtb-appended-kernel-in-the...` | `boot-deploy` 0.25.0-r11: puts the MediaTek header on the kernel that actually goes into `boot.img` when `deviceinfo_append_dtb=true`. Without it the MT8163 bootloader treats the kernel as 32-bit and the device bootloops about 11 s after power-on. It also provides `boot-deploy-mtk-dtb`, which `device-amazon-biscuit` depends on, so apk keeps this build over an unpatched upstream `boot-deploy`. On the current base upstream's `boot-deploy` is 0.25.0-r2 (0.25.0 is still upstream's newest release), so the patch only changes `pkgrel`, adds one `source=` line, `provides=` with its comment and one line of `sha512sums`. The package installs the same files as 0.25.0-r10, the build on the 22 November base; see "How the base was made" for why its release number still moves. | **Yes.** It is the `boot-deploy` in the image, and it rebuilds `/boot/boot.img` on every kernel or initramfs update. boot-deploy is GPL-2.0-or-later; this patch is its corresponding source. |

Nothing else differs from upstream. The build machine's tree used to have its
`maintainer=` line in `cross/gcc-x86_64/APKBUILD` rewritten by pmbootstrap to the
local user; that change has no effect on any package and is deliberately left out.

### The zram patch is dropped

The series of the 6 July base had a third patch, `postmarketos-zram` 3-r1, which
let `zramstart` accept a zram driver built into the kernel. Upstream has since
published `postmarketos-zram` 4-r0 (pmaports 161bea9, 24 July), which outranks it, and
4-r0 was measured to work with the built-in driver: on a unit running the test kernel
with `CONFIG_ZRAM=y`, `/dev/zram0` is the swap device (about 703 MB, priority 300) and its
service started (survey of 22 November 2026, section 7). So the patch has nothing left to do and
is not carried over. If a future `postmarketos-zram` stops working with a built-in
driver, the old patch is in this repository's history (v1.0.1 and earlier).

## How the base was made

On 18 December 2026 the base was moved to upstream's head of that day, `95f84ce1a`
(read through upstream's API; its commit time is 08:22 UTC; 26 days and, by the API's
commit list, 260 commits after `f1b733bdd`). Between the two bases no commit touches `device/archived/device-amazon-biscuit`,
`device/archived/linux-amazon-biscuit`, `main/devicepkg-dev`, `main/postmarketos-zram`,
`main/generate-kernel-cmdline`, `main/mtk-mkimage`, `main/mkbootimg` or `pmaports.cfg`,
so `0001` is unchanged. `main/boot-deploy` changed twice, without a new upstream release
(boot-deploy's newest tag is still 0.25.0, of 15 September): `c8038f7` (1 December, r1:
the `url=` and the source address moved to `gitlab.nura.eco/nura/boot-deploy`, and
`checkdepends` from `postmarketos-release` to `alpine-release`, which ended a dependency
loop) and `f057d93` (18 December, r2: `source=` moved after `checkdepends`, `install -t`
in `package()`). The source tarball's sum and `os-customization` are unchanged.
`0002` is redone on r2: `pkgrel=11`, the patch's line in `source=`,
`provides="boot-deploy-mtk-dtb=1"` with its comment, and the sum of
`fix-append-dtb-mtk-header.patch` (unchanged, it begins `00652360c4eb`). r2's
`APKBUILD` was rebuilt here from upstream's API byte for byte (its git blob id,
`4816fce3e`, equals upstream's) before the change was made on it.

The release number moves from 10 to 11 although the installed files are the same:
a build from r2's recipe is a different package from the published 0.25.0-r10 (its
`url` and recipe differ), and apk cannot tell two builds of one version apart.
Every Echo that updates to a build with r11 reinstalls `boot-deploy` with the same
files, in the same update that already runs mkinitfs and boot-deploy for the new
kernel.

On 22 November 2026 the base was moved to upstream's head of that day: a blobless
clone of upstream, `git checkout -b biscuit-base f1b733bdd`, `0001` applied with `git am`
as it was, and `0002` redone by hand, because its `APKBUILD` hunks name the old
`pkgver` (upstream has had `boot-deploy` 0.25.0 since 7 October). The whole change is
`pkgrel=10`, the `source=` line, `provides="boot-deploy-mtk-dtb=1"` and the sum of
`fix-append-dtb-mtk-header.patch` (unchanged, it begins `00652360c4eb`). Both were
committed (`0002` keeps its author and message, with a paragraph about the move) and
written with `git format-patch --no-signature f1b733bdd..HEAD`. Checks: `git am` of both
files on a clean checkout of `f1b733bdd` applies, with only a whitespace warning for the
deleted files, and `diff -r` of `main/boot-deploy` there against the old base plus the
old `0002` finds no difference.

### How the old base (1ab5c4ed7) was found

The build machine's pmaports was a private snapshot without upstream history, so
the fork point was found by content: every upstream commit from late June to
mid-July 2026 was compared with the build tree, ignoring the two biscuit
directories. `1ab5c4ed7` differs in the fewest files, and all of those
differences are the three patches plus the maintainer line above. Applying
the old `0001`-`0003` to `1ab5c4ed7` reproduces the build tree's non-biscuit files
exactly.

Why an old base still gives a current system: pmbootstrap installs a binary
package from the Nura/postmarketOS and Alpine repositories whenever it is newer
than the local aport, so almost everything in an image is current edge, whatever
this base says. The only local packages that win are the ones whose version is
higher than the binary repository's: this port's two packages, and `boot-deploy`
0.25.0-r11 from `0002` (upstream is at 0.25.0-r2 as of 2026-12-18).

**Check this before every release.** apk takes the highest version from any
repository, so the patched `boot-deploy` is published on the biscuit feed with
every release, in the same index as the device packages. On an Echo that already
runs a release which depends on `boot-deploy-mtk-dtb`, apk keeps the patched
build whatever upstream publishes. On an Echo that does not yet depend on it,
version order is the only protection:

- When upstream publishes a `boot-deploy` that ranks at or above the patched
  build, rebase `0002` onto it, bump its `pkgrel` above upstream's and republish
  within days.
- Before each release, check that the first four bytes of the kernel in
  `boot.img` are `88 16 88 58` and that both initramfs files in `/boot` are gzip.

## Applying them

```sh
git clone https://gitlab.nura.eco/nura/pmaports.git ~/pmaports-build
cd ~/pmaports-build
git checkout -b biscuit-base 95f84ce1a9147de12046240998acdb7f96623a36
git am /path/to/pmaports-biscuit/base-pmaports/*.patch
```

`git am` needs a committer identity (`git config user.name` / `user.email`).
`git apply` works too if you do not want commits.

The series is made against `95f84ce1a`. `0002` names the `pkgrel=2` line and the
`checkdepends=` and `source=` lines of that day's `boot-deploy` `APKBUILD`, so on a later upstream `main` it
conflicts as soon as upstream changes that file (a new `boot-deploy` version or `pkgrel`).
To build on a newer base, apply `0001`, then redo the `boot-deploy` change on the version
there (the embedded `fix-append-dtb-mtk-header.patch` in `0002` is the part that matters;
check with `patch --dry-run` that it still applies to the new `boot-deploy` source) and
give the package a `pkgrel` above upstream's.

### Upstream's address

Upstream renamed its host and its group. The project is now
`https://gitlab.nura.eco/nura/pmaports.git` (its API names it `nura/pmaports`, read on
18 December 2026). The old `https://gitlab.postmarketos.org/postmarketOS/pmaports.git`
answers with a permanent redirect (HTTP 308) to `https://gitlab.nura.eco/postmarketOS/pmaports.git`,
which GitLab still serves for the renamed project; git follows both and prints
`warning: redirecting to ...`.

This tree uses the new name, because pmbootstrap 3.13 needs it: it looks for the remote
whose address contains `https://gitlab.nura.eco/nura/pmaports.git` (or the `git@` form),
and its fallback list of old addresses is written in lower case
(`.../postmarketos/pmaports.git`) and compared without ignoring case, so an `origin` with
the old `postmarketOS` spelling is not found. `../BUILDING.md` section 1 says how to set it.
Up to the 22 November base this tree used the old name with pmbootstrap 3.12.1.

Upstream's own `boot-deploy` `APKBUILD` names `https://gitlab.nura.eco/nura/boot-deploy`
for its source since r1; the tarball's sum is the one r0 had.

### pmbootstrap

Upstream's `pmaports.cfg` at this base says `pmbootstrap_min_version=3.11.0`, as at the
22 November base (the 6 July base said 3.9.0). The release build uses 3.13.1, upstream's
newest release (23 December 2026), pinned by commit in `../tools/ci/lib.sh`. The build VM's
installed pmbootstrap, 3.10.1, refuses this tree. `../BUILDING.md` says what to check after
an upgrade. 3.13 also names upstream's binary mirror `http://mirror.nura.eco/postmarketos/`
(3.12.1: `mirror.postmarketos.org`, which now redirects there), so an image built with it
lists the new mirror in `/etc/apk/repositories`.

## Licence

These patches are pmaports material and are under pmaports' own licence: the
GPL version 3 of pmaports' `LICENSE` (the text is in `../LICENSES/GPL-3.0.txt`).
The software they touch keeps its own licence and authors. `0001` only deletes
upstream files (the archived device package is MIT, the archived kernel
package GPL-2.0-only), and the deleted content in it stays its authors'.
`0002` changes `boot-deploy`, which is GPL-2.0-or-later, and is the
corresponding source of the patched `boot-deploy` in the image. The old `0003`
(`postmarketos-zram`, GPL-3.0-or-later) is no longer in the series. See `../NOTICE`.

The rest of the build (overlay, kernel, image, zips) is in `../BUILDING.md`.
