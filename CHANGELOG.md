# Changelog

Public releases are named `vX.Y` (`v1.0`, then `v1.0.1` for fixes and `v1.1`
for features). Each is also tagged with its build number, `rNNN`, the `pkgrel`
of the core package `device-amazon-biscuit`, which keeps counting underneath
because apk orders upgrades by it. The settings page shows the release name as
Device software, with the build beside it. The kernel package,
`linux-amazon-biscuit`, has its own `pkgrel`, and the TWRP tool zips have
their own version, printed first when they run.

## v1.0.1 (build r342) - updates no longer stop the Echo from starting, security fixes, Wi-Fi and Home Assistant 2026.12

Released 2026-12-22. Please update and then restart: Settings > Updates > Update, then Restart. On v1.0, read
"Before updating" first.

| | Version |
|---|---|
| `device-amazon-biscuit` and subpackages | 6-r342 |
| `boot-deploy` (patched, published on the feed) | 0.25.0-r10 |
| `linux-amazon-biscuit` | 7.0.0_rc6-r247 |
| `pmos-amazon-biscuit-v1.0.1.zip` | v1.0.1 |
| `amazon-biscuit-boot-repair.zip` | v1 (new) |
| `amazon-biscuit-backup.zip`, `-restore.zip`, `-stock-restore.zip` | v2 each (only the licence notice inside changed: it names the new `boot-deploy`) |

The kernel is the same as r243 (7.0.0-rc6, the same source and configuration) with one change to the Wi-Fi driver.

Builds r296 to r341 were not published. r296 to r319 do not exist: the community fork used r296-r311, and apk cannot
tell two builds of one version apart. r320, r330, r340 and r341 were test builds of this release; an Echo that has one of
them updates to r342 as usual.

**Before updating.**
- Do not run Home Assistant 2026.12.0 or 2026.12.1 with an Echo on v1.0: voice commands then arrive as silence. Use
  2026.12.2 or later, or update the Echo first (see "Home Assistant 2026.12" below).
- On v1.0, press Check and then Update on the Updates page, and restart when the page says so. Do not use Update all, or
  `apk upgrade` over SSH, for this update: on v1.0 they can still leave the Echo unable to start (#1). After that
  restart, Update all is safe again.
- If `/etc/apk/world` has a line such as `boot-deploy=0.24.0-r1`, remove that line first, then press Update. Otherwise
  Update cannot install v1.0.1, and Update all would still change the start-up files without writing them to the boot
  partitions.
- An Echo that already stopped starting after an update needs `amazon-biscuit-boot-repair.zip` first (see
  `installer/INSTALL.md`), then Check and Update.

**Fixed: a system update could leave the Echo unable to start (#1).**
- The start-up files stay gzip (`deviceinfo_initfs_compression`); postmarketOS's mkinitfs 2.12 had switched to zstd, which
  this Echo's first start-up stage cannot read.
- The patched `boot-deploy` (MediaTek header on the dtb-appended kernel) is published on the feed as 0.25.0-r10 and required
  by the device package through `boot-deploy-mtk-dtb`, so a newer upstream version can no longer replace it.
- A boot-deploy hook refuses start-up files this Echo cannot start from; `/boot` then keeps the previous, working set.
- After every package change, from the settings page or over SSH, the matching boot image is written to both boot
  partitions. If that is not possible, the previous start-up files are put back, or restarting is refused with the reason.
- "Restart to finish" appears only when restarting is safe; the package count of "Update all" is right.
- New `amazon-biscuit-boot-repair.zip` for Echos that stopped starting; it keeps all settings. Reinstalling is not needed.
  Its default mode puts back v1.0's `/boot/initramfs-extra`. Its mode "previous" puts back the boot image the Echo last
  started from and its start-up files (or only the files, when the boot partitions still hold their image); TWRP cannot
  mount the root filesystem, so it reads them with its own copy of Alpine's `debugfs`, read-only, and writes nothing unless
  they match the Echo's records and those records describe what the boot partitions hold now.

**Fixed: updates that broke features.**
- Bluetooth works with bluez-alsa 5 (`bluealsactl`, `bluealsa-aplay --volume=software`; the phone's volume can no longer go
  past this Echo's volume limit).
- The voice assistant and the music speaker declare the Python version and libraries they were built against, so a system
  update keeps FFmpeg 8 beside FFmpeg 9 for the speaker. The Python hold that system updates on v1.0 wrote into
  `/etc/apk/world` (a line such as `python3~3.14`) is taken out by the next Update all on v1.0.1, or by the Update
  button on a postmarketOS package's own page, when every installed app declares its Python, as v1.0.1's apps do. With
  no app installed the hold stays. The Update of the device software leaves it.
- The device package declares the libraries its own programs link (speexdsp was missing).

**Home Assistant 2026.12.**
- The voice assistant now sends its audio settings (no noise suppression, no automatic gain, volume 1.0) with every
  voice request: after the wake word, after the action button and in a continued conversation. Home Assistant 2026.12
  applies these settings to the command audio. Earlier releases sent none, which Home Assistant 2026.12.0 and
  2026.12.1 read as volume 0, so speech-to-text hears only silence. Home Assistant 2026.12.2 reads it as normal volume.
  Nothing changes on older Home Assistant: 2024.10 to 2026.11 ignore the settings, and 2023.10 to 2024.9 use these same
  values when a device sends none.
- A voice event of a type the Echo does not know, from a newer Home Assistant, is now ignored. Before, it ended Home
  Assistant's connection to the voice assistant.

**Security fixes.** This release fixes security problems found in a review of v1.0. Details will be published once
most Echos have updated. What you may notice:
- Setup now ends with a confirmation at the Echo: press Start, then the microphone button twice. This is also needed when
  you set up a new Echo. Two presses leave the microphone as it was.
- New passwords need at least 10 characters. Your current password keeps working.
- After many wrong passwords, password sign-in pauses for 10 minutes (SSH, and new sign-ins on the settings page). SSH
  keys and browsers that are already signed in are not affected, and neither is the settings page over the USB
  connection. Restarting the Echo ends the pause at once. An address that fails to sign in over SSH is also refused
  for a short while, longer if it keeps failing; the USB connection is not.
- New Bluetooth devices can pair only while pairing is open (hold the action button, or use the settings page or Home
  Assistant). Devices that are already paired keep working. Please look at the paired list on the settings page and
  remove any device you do not know.
- While Home Assistant is connected as this Echo's voice assistant, other tools that connect to the Echo can read its
  state but not control it. If your Home Assistant moves to another address, it can take up to about five minutes after
  it reconnects before it controls the Echo again.
- The voice assistant log no longer records what was said. For a problem report, add `VA_EXTRA_ARGS=--debug` to
  `/etc/conf.d/biscuit-voice-assistant` and restart; remove it afterwards.
- The voice assistant (port 6053) and the Bluetooth proxy (port 6054) answer only connections that arrive over Wi-Fi.
  If your Home Assistant's connection arrives another way, add `VA_BIND_IFACE=any` to
  `/etc/conf.d/biscuit-voice-assistant` and restart. The voice assistant still listens on the Echo's Wi-Fi address
  only, so Home Assistant has to use that address.
- The voice assistant, setup, pairing and Wi-Fi start logs under `/var/log` are now readable by your account (the
  wheel group) and root only.
- After a power cut, the Echo now reconnects by itself when your router is back, even if that takes longer than the setup
  window. A mistyped Wi-Fi password in setup no longer loses the network it had.

**Changing Wi-Fi network.**
- The Wi-Fi driver now reports a disconnect that the Echo itself asked for. Until now the kernel kept treating the old
  network as connected, so the Echo could not join another network until it had restarted. Once the Echo has restarted
  into the new kernel, it joins another network without a restart, from setup and from the settings page. The Wi-Fi
  page says which applies: "On this Echo, joining another network needs no restart."
- In setup, choosing another Wi-Fi network while the Echo is still connected to its own now works. With the fixed driver
  running, the Echo joins it without a restart. If the driver that runs does not have the fix (for example before the
  first restart after the update, while the settings page shows "Restart to finish"), setup restarts the Echo by itself:
  it then tries the new network, and if that does not connect it restarts once more and goes back to the network it had.
  If an update or another package job is running, setup waits up to 10 minutes for it. It does not restart if one is
  still running after that, or while restarting is not safe (the settings page then says "Do not restart"); setup then
  says so, the new network is not saved, and the Echo stays on the network it has. The router's WPS button cannot be
  used for a change that needs this restart; type the password instead.
- On the settings page, a change of network (joining a network, Connect on a saved one, or Forget of the one the Echo
  is on) now keeps the other saved networks. The Echo saves a change only once it has an address on the network it
  moved to. If that network does not work, the Echo goes back to the network it had and nothing is saved. If even that
  fails, the page says that a restart is needed, and a restart puts the Echo back on the networks that were saved
  before. Before, a change from the page disabled every other saved network and saved that at once, which could leave
  the Echo without Wi-Fi.
- If the Wi-Fi driver that runs does not have the fix, the Wi-Fi page says "On this Echo, joining another network needs
  a restart. You are asked first.", and a change from the settings page goes through a restart. The page asks first;
  Cancel changes nothing. The Echo then restarts and tries the new network once, on its own. If it gets an address
  there, it keeps the new network with the other saved networks below it. If not, it restarts once more and is back on
  the network it had, with the networks as they were. (The fix is in the Wi-Fi driver on the Echo's storage, so it
  stays after a Put back of the boot image.)
- The page refuses a change, and says why, while an update runs, while "Restart to finish" is waiting, or while setup
  is open. It shows how a change went, also after a restart, until you press OK.
- The button of the network the Echo is on is now called Forget, which is what it always did. Forgetting the network
  the Echo is on is refused when no other network is saved.
- A Wi-Fi password with a backslash or a double quote is now stored as typed on the settings page. Before, the page
  added a backslash before each of them, and the network then refused the password.

**The Wi-Fi address.**
- The Echo now keeps its Wi-Fi address and renews it, and asks for a new one as soon as it is on another network,
  whether setup, the settings page or the Echo itself made the change. Before, it kept the old network's address until
  it restarted. Setup no longer reports success on the old network's address when the new network gives none.
- When a change of network gives the Echo another address, the voice assistant, the Bluetooth proxy and the music
  speaker restart by themselves, if they are running, and use the new address. They look at the address only when they
  start, so after a change without a restart Home Assistant could not reach the voice assistant.
- Setup lets go of the old address before it joins, so after a change that did not work the router may give the Echo
  a different address.
- If your router stops giving out addresses for longer than the rest of the Echo's lease, the Echo now gives its
  address up, as DHCP requires; earlier releases kept it.

**What the update writes.** The update writes the new boot image, with the new kernel, to both boot partitions. The
Wi-Fi driver's fix takes effect after the restart. The SSH rules, the pause after many wrong passwords included, apply
as soon as the update is installed; the settings page's own pause applies once the new settings page runs. If you
edited files under `/etc` by hand, look for `.apk-new` files after the update.

**Not covered.**
- Until the Echo has restarted after the update, the kernel that runs is still the one of the release you updated
  from. So is the settings page, until that restart or until the page is started again (as at the end of a setup
  session). Change the Wi-Fi network only after that restart.
- After the update from v1.0 and before the restart that the settings page asks for with "Restart to finish", saving in
  setup while the Echo is still connected to its own network restarts the Echo by itself into v1.0.1, which then tries
  the network chosen there once; if it connects, it replaces the networks saved before. Every save in setup includes a
  network, also one made only to reset the account's password. Setup opens, for example, from the action button set to
  "Enter setup mode". "Changing Wi-Fi network" above says what happens if it does not connect, and when setup does not
  restart.
- Restart soon after an update. Until then, commands you run over SSH can fail with "can't create /dev/null: Permission
  denied" (seen after the update from v1.0), and the Echo can refuse new SSH sign-ins (seen during Update all). The
  settings page keeps working, and the restart ends both.
- The boot repair zip's mode "previous" has been tested on copies of an Echo's files, but has not yet written to a real
  Echo. An earlier build of its default mode has repaired one.
- The settings page's Kernel row shows 7.0.0-rc6 for the old kernel and for the new one. The Wi-Fi page's sentence
  above says whether the Wi-Fi driver that runs has the fix.
- Without the driver's fix, a change from the settings page that does not work costs two restarts. If the Echo
  cannot make the second one (for example, an update is still running after 10 minutes), it records that a restart is
  needed and can stay without Wi-Fi until you unplug it and plug it back in.
- When a change from the settings page goes through a restart, a wrong password is reported as "it did not connect
  in time": the Echo cannot tell it from a network that is out of range.
- Two networks with the same name count as one: after the Echo moves between them, it keeps the first one's address
  until the next renewal of the lease fails.
- Home Assistant 2026.12 forgets voice timers when the ESPHome integration reloads (as Home Assistant always has when
  it restarts) and tells the Echo nothing: the ring can go on showing a timer that is gone. Restarting the Echo clears
  it.
- Home Assistant 2026.12's Labs option "Next-generation voice" has not been tested with this Echo. Keep it off for now:
  with Okay Nabu, Hey Jarvis or Hey Mycroft, each command may take about 15 seconds.

Thanks to jonasradke for the diagnosis of the zstd/initramfs and boot-deploy faults in #1, PRs #5 and #9, the bluez-alsa 5
renames in PR #4, and the app dependency scheme; their changes are included under their name.

## v1.0 (build r295) - the first public release

Released 2026-09-30.

| | Version |
|---|---|
| `device-amazon-biscuit` and subpackages | 6-r295 |
| `linux-amazon-biscuit` | 7.0.0_rc6-r243 (unchanged since r277) |
| `pmos-amazon-biscuit-v1.0.zip` | v1.0 |
| `amazon-biscuit-backup.zip`, `-restore.zip`, `-stock-restore.zip` | v1 each |

This is the first release with published source, zips and release notes.
Builds r1 to r294 were development builds; r294 was the release candidate and
was never published. Some builds, r232 to r293, were served for a while from an
earlier public package feed at the same address; that feed has been withdrawn
and deleted, and the feed now starts again at v1.0. The development history is
not published: the history of the published repository starts with a single
commit at v1.0.

The tool zips are at v1 because no tool zip was released before v1.0. Tool
zips built by earlier development builds also carried the name `-v1`, with
different contents; only the ones attached to a release are supported. From
v1.0 the tool zips have no version in their file names: use the ones attached
to the same release as the install zip. Each prints its version first.

### What the port does

postmarketOS (Nura) on the Echo Dot 2nd generation (RS03QR, MT8163), with a
7.0-rc6 mainline-based kernel:

- **Setup without an app.** On first boot the Echo opens a Wi-Fi hotspot and a
  setup page: your own account, device name, region, a sound check to prove you
  are talking to the Echo in front of you, the Wi-Fi network, and optional apps.
- **Voice assistant** (optional app): linux-voice-assistant with on-device
  microWakeWord, connected to Home Assistant Assist over the ESPHome API. All
  seven microphones feed a beamforming, echo-cancelling front end ("pmOS
  8-beam" by default; other profiles selectable, including ones that use your
  own Echo's Fire OS microphone configuration). Timers on the ring, ducking of
  all playback while you speak, a light sensor and the device settings as
  Home Assistant entities.
- **Music Assistant speaker** (optional app): a Sendspin player that connects
  to Music Assistant itself and drives the ring from the audio.
- **Bluetooth:** speaker (A2DP), casting to another Bluetooth speaker,
  hands-free calls through a paired phone with echo cancellation and
  suppression, and a Home Assistant Bluetooth proxy (off by default). Pairing
  opens for a limited
  window, from the action button, Home Assistant or the settings page.
- **Sound:** one device volume for every source, speaker correction, a
  multiband limiter, a volume ceiling at the stock level, and the headphone
  jack with plug detection.
- **Light ring:** activity patterns with a priority order, talker direction,
  volume, timers, fifteen generated ambient effects, and your own Echo's stock
  animations, all selectable by name.
- **Settings page** on port 8080: Wi-Fi, Bluetooth, sound, microphones, ring,
  apps, processes, updates (including the kernel and boot partitions), USB,
  date and time, storage and imported files, resets, search.
- **USB:** charging only by default; network, microphone and speaker functions
  switch on independently.
- **Updates** from a signed package feed; kernel updates are written to both
  boot partitions from the settings page.
- **Time:** chrony, with Home Assistant's clock as a reference when no NTP
  server answers; the kernel no longer believes the RTC's impossible dates.
- **Crash capture:** kernel logs survive a crash and reset.
- **Installer:** four TWRP zips: back up everything unique to the Echo, install,
  restore this Echo's files, and go back to the stock layout.

See the [README](README.md) for the feature table and
[docs/HARDWARE.md](docs/HARDWARE.md) for the hardware.

### Changes from r293

r293 was the last build on the earlier package feed. v1.0 changes, first those
made after the release candidate:

- **Apps chosen at setup are installed even when they cannot be at first.**
  Setup keeps the choice on the persist partition, and the settings page tries
  again: from 10 minutes after a boot, then after 5, 10, 20 and 40 minutes and
  hourly, waiting for the clock and for any other package job. The Home, Apps
  and Home Assistant pages say what is waiting and why; "Don't install" cancels
  it. Before, a failed setup-time install was shown only until the next update
  check, and forgotten at a restart. Setup's last page now says an install needs
  the internet and is retried.
- **Package failures say what failed.** The package feed being down, the clock
  not set yet, no internet, the package database in use, a package the feed
  does not offer and a full disk each have their own message; only a network
  with no internet is blamed on the network. An install's outcome is kept apart
  from update checks, which used to overwrite it.
- **Installing an app never changes the device software.** An install that
  would upgrade or downgrade the core package or the kernel is refused, and the
  Updates page offers the update instead. An app the feed lacks no longer holds
  back the other, and the Updates page says why a check failed instead of
  "System packages are up to date".
- **Setup forgets the Wi-Fi password once it has used it.** It stayed in `/run`
  until the next restart, and is now created readable by root only. After a
  WPS join, `wpa_supplicant.conf` is kept root-only. A setup retried after a
  failed join keeps the apps ticked, and a finished setup no longer shows as
  "crashed" in `rc-status`.
- **Erasing everything** also forgets apps chosen at setup that are not
  installed yet.
- **Release names:** releases are named `vX.Y`, the install zip is
  `pmos-amazon-biscuit-v1.0.zip`, and the tool zips lose the version from their
  file names.

And those made in the release candidate, r294:

- **The speaker correction curve is now imported, not shipped.** r293 and
  earlier shipped `speaker.fir`, which was Amazon's own `EQ_50.cfg`. It is no
  longer in any package. The backup zip collects your Echo's copy and the
  install stores it with the other imported files; the settings page can
  import it too (Storage, Files from stock). Without it the speaker plays
  flat. A device upgrading from r293 or older keeps its curve: a pre-upgrade
  step moves the old file into the import store before the package removes it.
  If it cannot, the upgrade still succeeds, the speaker plays flat, and
  `/var/lib/biscuit/speaker-curve-not-kept` says why; import `EQ_50.cfg` on the
  settings page then.
- **SSH is refused from the setup network,** for every account, and
  keyboard-interactive login is off, so the settings page's password switch
  covers every password login. An upgrade applies the SSH rules at once; no
  reboot is needed.
- **The settings page is stopped for every setup session,** and while the
  setup network is up it refuses connections from it. The ESPHome APIs are
  not covered; SECURITY.md says what stays reachable.
- **The default account is fenced until setup replaces it.** While `user`
  still has its published password, it is refused for password SSH and on the
  settings page except over a USB network connection. Changing its password on
  the settings page lifts both at once. Setup also refuses the names of the
  device's own service accounts.
- **Time sync asks only the host connected to the device's ESPHome API**
  (normally Home Assistant), instead of two fixed addresses on every device,
  and accepts only dates from 2026 to 2036.
- **Turning the package feed off now lasts.** `off` in
  `/opt/persist/update-feed` keeps the feed out of `/etc/apk/repositories`
  across reboots and updates (a reinstall with the install zip turns it back
  on); a line commented out by hand is recorded the
  same way. `on`, re-enabling the line by hand, or a settings reset turn it
  back on.
- **Restore keeps what the backup lacks.** The restore zip replaces only the
  imported-file profiles the backup holds and keeps the others, such as a
  speaker curve imported after the backup was made.
- **The install checks the boot image before writing anything.** The zip
  builder refuses a boot image without MediaTek's kernel header, and the
  install zip builds this Echo's boot image in memory first, so a bad one
  stops the install with nothing changed.
- **Licences:** licence texts for everything the packages bundle, change
  notices on the modified linux-voice-assistant files (including
  `models.py`), and the unused openWakeWord models (CC BY-NC-SA) removed from
  the voice app.
- **Source:** the kernel's patched tree is published as a git branch, the
  pmaports base is published as a patch series (`base-pmaports/`), and the
  installer's source is in this repository under `installer/`. BUILDING.md
  builds everything from scratch.
- **Wording:** numbers measured from Fire OS's behaviour (volume steps,
  limiter settings, the light sensor's brightness table, beamformer constants,
  ambient effect timings) are labelled as such.

### Known issues

- Bluetooth audio or a call starves 2.4 GHz Wi-Fi; use 5 GHz.
- The clock starts at 2010-01-01 after a power loss until it is synced, and
  HTTPS fails until then.
- The kernel is a 7.0-rc6 fork with an out-of-tree vendor Wi-Fi driver and some
  diagnostic patches.
- The setup hotspot is an open network and is not firewalled, and the
  settings page is HTTP only.
- A Wi-Fi network added on the settings page is saved with its password in
  plain text in `/etc/wpa_supplicant/wpa_supplicant.conf`, readable by root
  only. Setup saves only the key derived from it, except after a WPS join,
  which saves what the router sends.
- Pulling the power can lose the last seconds of logs.
- Going back to Fire OS with the stock-restore zip has not been tested end to
  end.
