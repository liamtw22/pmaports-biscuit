# Changelog

Public releases are named `vX.Y` (`v1.0`, then `v1.0.1` for fixes and `v1.1`
for features). Each is also tagged with its build number, `rNNN`, the `pkgrel`
of the core package `device-amazon-biscuit`, which keeps counting underneath
because apk orders upgrades by it. The settings page shows the release name as
Version (About and Updates); the build number is on Updates, under "Build,
kernel and boot image". The kernel package, `linux-amazon-biscuit`, has its own
`pkgrel`, and the TWRP tool zips have their own version, printed first when
they run.

## v1.1 (build r368) - newer voice assistant, music player and kernel, automatic antenna, and updates by name

Released 2027-01-01. Please update and then restart: Settings > Updates > Update, then Restart. Read "Before updating"
first.

**Before updating.**
- If you use the music speaker, update Music Assistant to 2.10.8 or newer first. After the update the Echo appears there
  as a new player.
- Home Assistant automations that use the action button's `long_press` event must use `long_press_start` instead.
- An Echo whose only wake word is the bundled Alexa, the old default, moves to Okay Nabu once. To keep Alexa, choose it
  again in Home Assistant.
- On v1.0, press Check and then Update, not Update all, and read "Before updating" of v1.0.1 below: it holds for v1.1
  too. If your Echo already stopped starting after an update, run `amazon-biscuit-boot-repair.zip` first.
- If the Update stops with "unable to select packages", nothing was changed: an "Update all"
  on v1.0 holds Python at 3.14, and v1.1's apps need 3.15. Press Update all and restart. An Echo that was on v1.0 is
  then on v1.0.1: press Update all once more, and restart, to get v1.1.
- To go back to v1.0.x later, put the voice assistant's old settings file back first (see "going back to v1.0.x" below).

| | Version |
|---|---|
| `device-amazon-biscuit` and subpackages | 6-r368 |
| `boot-deploy` (patched, published on the feed) | 0.25.0-r11 |
| `linux-amazon-biscuit` | 7.3.10-r254 |
| `pmos-amazon-biscuit-v1.1.zip` | v1.1 |
| `amazon-biscuit-stock-restore.zip` | v3 |
| `amazon-biscuit-backup.zip`, `-restore.zip`, `-boot-repair.zip` | v3, v3, v2 (only the licence notice inside changed: it names the new `boot-deploy` and where the kernel's source is) |

- **Newest postmarketOS base.** The release is built on postmarketOS edge as of 18 December 2026 (v1.0.1 was built on
  that of 6 July), with pmbootstrap 3.13.1; the install image holds the system packages of 30 December 2026. Your Echo
  already took the newer system packages through "Update all"; what changes is the build. The patched `boot-deploy`
  moves to 0.25.0-r11: it installs the same files as 0.25.0-r10, built from upstream's newer recipe. "Update" leaves
  0.25.0-r10 in place, and the next "Update all" replaces it.
- **The apps work with Python 3.15.** Alpine moved to Python 3.15 on 26 December 2026. From then on the voice assistant
  and the music speaker of v1.0.1 could not be installed on an Echo that did not have them yet ("apk could not select
  the packages", issue #16). Both are now built for Python 3.15, with the same versions of everything in them, and the
  update brings Python 3.15 with it. The updater also takes out the Python hold that v1.0's "Update all" wrote into
  `/etc/apk/world`, before every install and update, also when no app is installed: with it the apps could not have been
  added.
- **"Update all" on v1.0 cannot mix two releases.** With an app installed, v1.0's "Update all" holds Python at 3.14 and
  so cannot take v1.1's device packages, but it would have put v1.1's kernel under v1.0's software. The kernel package
  now refuses device packages older than v1.1, and v1.0.1 stays on the feed beside v1.1. "Update all" then takes such an
  Echo to v1.0.1, and the next one to v1.1.
- **Bluetooth proxy: newest ESPHome message definitions.** The proxy's two protobuf files come from aioesphomeapi
  46.35.1 (they were from 45.3.1). Every message the proxy sends or reads keeps its number and its fields; the newer
  files only add messages and fields the proxy does not use, so Home Assistant sees no difference.
- **Music Assistant speaker.** A volume change made on the Echo, with its buttons or from Home Assistant, now moves
  the Echo's volume slider in Music Assistant too. When music stops or you skip a track, the sound now fades out in a
  few milliseconds instead of ending with a click, and music that starts after silence fades in over 10 ms. If the
  stream from Music Assistant stalls without ending, the Echo now plays silence instead of repeating the last bit of
  sound. Thanks to jonasradke, PRs #8, #10 and #13; their changes are included under their name.
- **Music Assistant speaker: newer player, newer Music Assistant needed.** The speaker now runs Sendspin player 9.1.0
  (sendspin-cli, with aiosendspin 10.2.2, Sendspin 1.0); 10.0.0 came out on 30 December 2026, too late for this release.
  It works only with **Music Assistant 2.10.8 or newer**: update Music Assistant first, or the Echo will not play. The
  Echo now has a new identity, so after the update **it appears in Music Assistant as a new player**: set its groups,
  its automations and anything else that pointed at the old entry again, and remove the old entry. It needs no pairing;
  Music Assistant approves it by itself, and the Echo's own volume, name and the Music Assistant it found are kept. The
  light ring follows the music as before.
- **Voice assistant: newest libraries.** The libraries the voice assistant runs on (the wake-word engine
  pymicro-wakeword, the network discovery library zeroconf, the encryption library cryptography, protobuf and the
  others) are now the newest releases that the assistant's own release allows, and the bundle no longer carries its
  build tools. The connection to Home Assistant uses aioesphomeapi 46.33.0, the version the assistant's release asks
  for exactly (see Known, below), and the socket the light ring uses moves with that release to websockets 17.4 (it
  was 12). The bundle also has two new libraries, pulsectl-asyncio 1.3.2 and pulsectl 24.12.0, for the assistant's
  own turning down of its player. Nothing changes in what you set up in Home Assistant.
- **Voice assistant: TensorFlow Lite 2.22.0.** Both wake-word engines now run on TensorFlow Lite 2.22.0 (it was
  2.17.0), built for the Echo by this project as before, without the parts of it they never load. On the recorded
  test wake words it gives the same scores as 2.17.0, and the recordings without a wake word still wake nothing. If a
  wake word no longer wakes your Echo, or it wakes by mistake more often than before, please report it.
- **Voice assistant: linux-voice-assistant v2.2.1.** The voice assistant now runs release v2.2.1 of
  linux-voice-assistant, its newest (v1.0.1 had a development version from before v1.1.18). The wake word choices in
  Home Assistant have new names, and right after the update the wake word setting may show "No wake word" for a moment
  while the Echo reconnects once; the word you chose is kept, and so is a wake word Home Assistant sent to the Echo
  before. A running timer now survives a restart of Home Assistant or a dropped connection and still rings at its end,
  and its light stays on the light ring while Home Assistant is away. Home Assistant 2026.12 itself still forgets its
  voice timers when it restarts or when the Echo's ESPHome entry is reloaded: the Echo's timer entity there then shows
  0, while the Echo counts on and rings on time. Nobody can cancel, pause or change such a timer any more, by voice or
  in Home Assistant; let it ring and stop it then. A timer that is ringing when Home Assistant drops stays on the light
  ring until it is stopped. A ringing timer can now be stopped also while Home Assistant is away, which v1.0.1 could not
  do: the action button, a button set to Stop, and the stop word all stop it then. A new switch on the Echo's device
  page in Home Assistant, "Timer ringing", is on while a timer rings; turning it off stops the ringing. Home Assistant
  can mute and unmute the Echo's microphones, as before; the mute button works as before. The end of a chime is no
  longer cut off: the player's silence padding is no longer turned on. jonasradke had found that cause and fixed it in
  their fork.
- **Voice assistant: an optional second check of the wake word.** Home Assistant can now check each wake word again
  before the Echo listens to the command, so that a wake word heard by mistake (from a TV, for example) is dropped. It
  is off by default. To turn it on, set "Voice pipeline" on the Echo's device page in Home Assistant from Standard to
  Second-verification; this needs Home Assistant 2026.12 or newer with its wake word verification turned on (the Voice
  support app and its Labs setting). Without that the Echo runs the standard pipeline, and the read-only "Active voice
  pipeline" sensor (under Diagnostic) shows which one runs. The check works with Okay Nabu, Hey Jarvis and Hey
  Mycroft, not with Alexa. While it is on, the Echo keeps the last 1.5 seconds of microphone audio in memory only,
  sends it to Home Assistant when it hears the wake word, and never stores or logs it; muting empties it at once. The
  music is turned down only once Home Assistant accepts the wake word; after a rejected one the light ring clears and
  the music has played on as it was. Two things you may notice while it is on: a ringing timer stops as soon as the
  wake word is heard, even when Home Assistant then rejects it (say "stop" to end a timer without the wake word); and
  when Home Assistant gives no answer within 2 seconds, the Echo shows its error light and plays its error sound. The
  third choice, Incubator, is a placeholder in linux-voice-assistant and runs the standard pipeline. With the check
  off, nothing changes.
- **Light ring: a running timer shows.** While a timer counts down, the light ring now glows a steady dim blue,
  under the assistant's own lights: a wake word or a reply shows over it, and it comes back when they end. It goes
  when the timer rings (the ringing light takes over) or is cancelled. Until now the ring went dark after the spoken
  confirmation, so a running timer could not be seen. A look you already chose for the timer light is kept.
- **Voice assistant: `VA_BIND_IFACE=any` answers on every address.** With `VA_BIND_IFACE=any` in
  `/etc/conf.d/biscuit-voice-assistant`, the voice assistant now listens on every address of the Echo (the USB
  link's too, not only Wi-Fi's). On v1.0.1 it still listened on the Wi-Fi address only, so Home Assistant had to use
  that address. The Echo still announces its Wi-Fi address on the network, and after a change of Wi-Fi network only
  that announcement moves. Without the setting nothing changes: the voice assistant answers over Wi-Fi only.
- **Voice assistant: going back to v1.0.x.** The first start of v1.1 converts the voice assistant's settings file to
  the new release's format and keeps one copy of the old file, `/opt/persist/voice-assistant-prefs.json.v1`. v1.0.x
  cannot start the voice assistant with the converted file, so before you go back, put the copy back:
  `cp -p /opt/persist/voice-assistant-prefs.json.v1 /opt/persist/voice-assistant-prefs.json`. If you made an
  encryption key (the settings page's "Encrypted connection"), press Remove key first and accept Home Assistant's offer
  to remove the key from the Echo's entry: v1.0.x cannot answer an entry that has a key, and that entry stays
  unavailable until it is deleted and the Echo added again.
- **Music Assistant speaker: all its libraries are the newest the player allows.** The audio library (PyAV 19.1.0) is
  built against the system's current FFmpeg 9, so the speaker no longer keeps FFmpeg 8 installed beside it; image
  decoding (Pillow 13.0.0, with the security fixes of that release), JSON and the rest moved up as well. The newer
  player also needs an encryption library, cryptography 51.0.1. Two stay behind on purpose, because the player's
  newest release (sendspin-cli 9.1.0) asks for exactly them: aiosendspin 10.2.2 (14.0.0 exists) and aiosendspin-mpris
  2.1.1 (3.1.0 exists).
- **Light sensor.** Echos built with the other light sensor part, the ams TSL2540, now set the light ring's brightness
  from the room's light like the others; until now the light sensor service found no sensor on them and stopped.
  Echos with the usual part, the 2584TSV, work as before. Thanks to jonasradke, PR #2; their change is included under
  their name.
- **Hardware report.** A new command, `biscuit-hwreport`, prints what your Echo is made of and how it starts and
  updates, as text for a problem report: software versions, chip, board and storage model codes, the drivers and
  firmware in use, the light sensor part, partition sizes, the package repositories and selected kernel log lines. Run
  it over SSH, as root for every section (a normal user gets the sections that user can read). It only reads and
  changes nothing. It leaves out serial numbers, network, device and host names, MAC and IP addresses, and repository
  user names and passwords. Of a repository line other than the project's feed and the public Alpine and postmarketOS
  mirrors it shows only the line's number and its kind (https, http, a local path or other). It does show the Wi-Fi
  regulatory domain, which is the country the Wi-Fi is set for. Read the whole report before you share it.
- **The right time without Home Assistant.** The Echo now asks two more time servers, `2.pool.ntp.org` and
  `time.cloudflare.com`, besides `pool.ntp.org`. Some networks cannot look up a name that has no IPv6 address (a
  Windows mobile hotspot is one), and `pool.ntp.org` is such a name. On such a network an Echo with no Home Assistant
  connected to it had no time at all: its clock stayed in 2010, and nothing that checks a certificate could work, the
  check for updates among them. The two new names have both kinds of address. The Echo also tells its time service
  the moment Wi-Fi has an address, so the clock is set a few seconds later. Until now, when the network came late (a
  router that starts slower than the Echo after a power cut), that could take up to seven and a half minutes.
- **Wi-Fi after a power cut.** When your router is back but still starting, it can accept the Echo's Wi-Fi password and
  not yet give it an address. The Echo now keeps asking for up to five minutes then, instead of opening its setup
  hotspot after about a minute. If the router's Wi-Fi is back within about four and a half minutes of the power coming
  back, and it hands out addresses within those five minutes, the Echo is back on your network about 15 seconds after it
  does. No setup hotspot opens. If the router's Wi-Fi takes longer to come back, the Echo opens its setup hotspot, as
  before. Two cases now take four to six minutes longer than before. With a router that accepts the password but never
  gives an address, the setup hotspot opens that much later. And if the Echo cannot use your network while its hotspot
  is up, a router that gives addresses only more than five minutes after its Wi-Fi is back has the Echo back that much
  later. While the Echo waits for an address, the boot sound waits too, and so does a restart or a reset asked for over
  USB. The setup hotspot of an Echo that has been set up can open after a failed start, and the Echo can then get back
  onto one of its saved networks while the hotspot is up. If no phone has joined the hotspot, it now closes by itself
  about 15 seconds later, with the setup success light and no sound, instead of staying up for 10 minutes. That only
  works if the router is on 2.4 GHz channel 6, the hotspot's own channel: the Wi-Fi driver joins no network on another
  channel while the hotspot is up. With any other router, 5 GHz included, the Echo is back only when the hotspot's 10
  minutes are over, as before. A changed router password, or a network that is no longer there, still opens the setup
  hotspot about five minutes after the Echo is switched on, as before. The Wi-Fi start log no longer records the Echo's
  address or the router's hardware address. Lines that earlier versions wrote stay in `/var/log/wifi-start.log` (and
  `wifi-start.log.1`) until the files are deleted.
- **Wi-Fi channels 12 and 13.** The Echo's Wi-Fi driver was always set to the United States, whatever region you chose
  in setup, so a 2.4 GHz network on channel 12 or 13 was never found. The driver now follows your region, from the
  first restart after the update. During a first setup, the Echo takes the country that the Wi-Fi networks around it
  name, so a network on those channels is usually already in the list you choose from. The driver's limits on transmit
  power follow the region too. Nothing changes with the region United States, or with none chosen. Canada and Mexico
  keep the driver's United States channel list, so channels 12 and 13 are still not found with the region Mexico. (The
  driver's own list for Canada ends at channel 11 as well, and lacks 5 GHz channels 120 to 128, which the Echo can use
  today.)
- **Wi-Fi 6 phones and the setup hotspot.** When a phone with Wi-Fi 6 joined the setup hotspot, the Echo's Wi-Fi
  driver could crash, and Wi-Fi was then gone until the Echo was restarted. The driver now skips the part of the
  phone's request that it does not know. Found and fixed by the TECHO5 Dot project (HuskerMinion).
- **Found on the network all day.** A router renews the key for messages to all devices from time to time, often once
  an hour. After that the Echo's Wi-Fi chip could drop those messages, for minutes or until the Echo connected again.
  The Echo stayed online, but a phone, a computer or a music app could stop finding it. The Echo now clears the old key
  before it takes the new one, and sets the new one again 10 and 20 seconds later. After each connect it also tells the
  chip again which group messages it wants. Found, measured and fixed by the TECHO5 Dot project (HuskerMinion); adapted
  to this driver.
- **Wi-Fi change.** After a change of Wi-Fi network the Bluetooth proxy and the music speaker follow the Echo's new
  address without a restart, as in v1.0.1. The voice assistant follows it by itself and is no longer restarted, so a
  running timer is not lost. Music from Music Assistant stops for a moment, because its speaker restarts.
- **Music ducking.** Turning music and other audio down to 40 percent while the assistant is listening (after the wake
  word or a button press) now also works for a stream whose volume was never set, such as the Music Assistant
  speaker's; until now that one stayed loud. The music now stays down until a spoken reply has ended, and fades back
  up over about 1.5 seconds, starting 1.2 seconds after it. This is on by default. "Turn other audio down" on the
  settings page turns it off (`enabled` in `duck.json`), and the level is set there as well; a level of 0 turns the
  music down to silence, it does not turn ducking off. Thanks to jonasradke; their changes are included under their
  name.
- **A newer kernel.** The kernel is now Linux 7.3.10 (v1.0.1 has 7.0.0-rc6), with the same changes for the Echo's
  hardware carried over, and with its workarounds for faults in other Arm processors switched on. The Echo's own
  processor does not need those. The new kernel is used after the restart that finishes the update. The update keeps
  the previous kernel's modules next to the new ones, so the Echo that has not yet restarted keeps working on its old
  kernel, and **Put back** (the settings page's way to return to the previous boot image) finds the modules its kernel
  needs. The kept modules are removed by the next update that changes the kernel's release.
- **Put back puts the previous start-up files back too.** Put back on the settings page used to write only the
  previous boot image and leave the newer start-up files in `/boot`. It now also puts back the start-up files that
  image was built from, when the Echo kept them at the update (it does from v1.0.1 on), so the Echo starts as it did
  before the update. The newer start-up files are kept, and **Install** puts them back and installs the newer image
  again; if they could not be kept, the page says so and offers no Install, and the newer kernel comes back with the
  next update that brings one. If no start-up files were kept for the previous image, Put back writes only the image,
  as before. Before it writes anything, Put back also says when the previous kernel's modules are
  not on the Echo (Wi-Fi would not start after the restart); when the previous and the installed kernel are the same
  release in another build, the Echo cannot tell whether the modules fit, and the page says so, also after a Put back
  that put the start-up files back. This is always on; there is no switch.
- **Voice assistant: an unknown event is now ignored.** If Home Assistant sends the voice assistant a timer event type
  or a media player command that this version does not know (none does today; this is for a later Home Assistant), the
  assistant now drops it. Until now it ended the connection to Home Assistant, which then had to connect again.
- **Speaker: no click when a sound ends.** The speaker's compressor no longer resets while the low end of the sound is
  still ringing out, which put a click at the end of every stream. This is always on; there is no switch. Thanks to
  jonasradke; their change is included under their name.
- **Volume keys keep up.** A change of volume is now heard much sooner (the volume has its own 20 ms ramp), and the
  level is saved one second after the last press instead of on every press. This is always on; there is no switch. A
  power cut within that second loses the presses not saved yet. Thanks to jonasradke; their change is included under
  their name.
- **Headphone jack after a restart.** An Echo that starts with the 3.5 mm plug already in now plays through it; before,
  it stayed silent until the plug was pulled and put back. This is always on; there is no switch. Thanks to
  jonasradke; their change is included under their name.
- **Speaker Level.** A new Home Assistant control, "Level" (0 to -30 dB), lowers one Echo against the others in a
  group, so every speaker can sit on the same volume number. The default is 0 dB (off); set it back to 0 to turn it
  off. It is kept across an update and erased by "Reset settings"; a damaged store counts as 0 dB. The sound service
  now starts after the settings store is mounted, and its start-up step that re-reads the sound settings gives up
  after 20 s, so it cannot hold the rest of the start-up back. Based on jonasradke's change.
- **Music Assistant speaker: mono stream, a typed server address, compiled files.** The Echo's music stream is now
  mono by default (`flac:48000:16:1`, one channel instead of two); the word `stereo` or `player` in
  `/opt/persist/sendspin/audio-format` chooses another stream, and a `SENDSPIN_AUDIO_FORMAT` set by hand in
  `/etc/conf.d/biscuit-sendspin` still wins. A Music Assistant address can be typed in
  `/opt/persist/sendspin/server-url.manual` (one line, `ws://HOST:PORT/PATH`); without that file the speaker finds the
  server by itself, as before. Server addresses are now checked strictly, so `ws://host:80abc/x` is refused.
  `biscuit-sendspin-server --list` lists the servers it finds (it takes 6 seconds). The package now compiles the music
  player's Python files when it is built, with the installed path recorded in them, and the player writes none while it
  runs. Both new choices are off when their file is absent, and "Reset settings" now erases them too.
- **Wi-Fi antenna.** Two pins of the Echo drive a switch in front of its Wi-Fi radio, and until now nothing set them.
  The Echo now selects Antenna A at every start, after each load of the Wi-Fi driver, and from there chooses by the
  signal (next entry). This is the default on every Echo, updated ones included, and the update installs the
  `libgpiod` tools it needs. To turn it off, write `off` in `/opt/persist/antenna`, or run
  `/usr/libexec/biscuit-antenna set off` as root; `a` or `b` stays on that antenna. "Reset Wi-Fi and Bluetooth" and
  "Erase everything" put it back to Automatic. If two starts in a row end within five minutes, the next start leaves
  the switch alone, for that whole start; a start that stays up five minutes clears the count. The hardware report
  shows the switch's setting and state. The 5 GHz preference that goes with the antenna is off in this release.
- **Wi-Fi antenna: Automatic.** With the setting `auto` (Automatic on the settings page, the default) the Echo chooses
  between its two antennas by the signal. It begins with Antenna A at every start. When the signal stays weak (-70 dBm
  or less for five minutes), or falls by 10 dB to -64 dBm or less, it tries the other antenna for about half a minute
  and changes only if that one is at least 6 dB stronger; a change that does not hold for five minutes is undone. It
  does this only while nothing plays and there is no call, voice request, timer, update or Wi-Fi change, and it waits
  an hour after the first comparison and longer after each further one (at most twelve hours). If the link or the
  router is lost during a comparison or in the five minutes after a change, it goes back within seconds; if the link
  is lost later on Antenna B, it goes back to Antenna A after five minutes. After three losses it stays on Antenna A
  until the setting is chosen again. Tried on one Echo: near its router at 2.4 GHz (a comparison, a change to
  Antenna B and the way back), and at a weak signal of -71 dBm at 5 GHz (a comparison that rightly kept Antenna A,
  and three minutes on Antenna B with a reconnect). A change it makes by itself for a clearly better signal has only
  been tested with made-up signals on a computer.
- **Updates page: progress.** While an update runs, the Updates page shows how far it has got: the package, the step
  and apk's own percentage ("Downloading ... (step 41 of 165): 25%"), or the step alone where apk gives none, and a
  moving bar while the package lists are checked or the start-up files are rebuilt. This is always on (display only).
  Thanks to jonasradke; their changes are included under their name.
- **Updates page: times and counts.** "Put back 2 hours ago" and the other times now read right in the plural ("1
  minute ago", "2 minutes ago", "1 hour ago", "2 days ago"; before, a time between one and a half and two hours said
  "2 hour ago"). The Version row also names the build, and the result of **Update all** now says what apk did in two
  numbers: "Updated 157 system packages and installed 7 new ones they need". The list above it shows the 157 that have
  a newer version; the 7 are packages the update brought in with them.
- **Update all tries a failed download again.** When some downloads of Update all do not arrive and nothing has been
  installed yet, the Echo tries again by itself, at most three times in all, after 1 minute and then 4 minutes, and
  the page says so while it waits. If they still do not arrive, the update stops with nothing installed, and the next
  Update all continues from what was already downloaded. Update, which installs a new release of the Echo's own
  software, does not try again by itself: press it again.
- **An update that fails after installing still asks for a restart.** When Update or Update all stops with "did not
  complete" after packages were already installed (for example, a package's script failed), the page now adds "This
  Echo's software changed all the same. Restart to finish." and shows the "Restart to finish" row, so the services
  stop running the old code. While restarting is not safe it says "Do not restart" instead. An update that installed
  nothing, such as one that ran out of space before any package went in, ends as before; only on a disk too full even
  for apk's own records can it ask for a restart it does not need, which is harmless. This is always on, with no
  switch. The update to v1.1 still runs the update job of the release installed before it, so this helps updates from
  v1.1 on: if the update to v1.1 itself ends "did not complete" after it installed packages, restart the Echo.
- **Update all no longer leaves SSH or `/dev/null` wrong until the restart.** After an update of the OpenSSH
  packages the Echo now reloads the SSH server, so a new SSH connection works before the restart (a session that is
  open stays open). If an update left `/dev/null` with another mode than 666, which stops every service that is not
  root from using it, the mode is put back at once. Both are written in the update log.
- **Settings sign-in.** The sign-in form is one password managers recognise, and it sends nothing unless the page's
  script runs: with scripts off the page says "This page needs JavaScript." This is always on. Thanks to jonasradke;
  their change is included under their name.
- **Set-up while an update waits.** When an installed update waits for a restart, the "Restart to finish" rows and the
  set-up page now mention that set-up can restart the Echo into the new version. It does so only right after an update
  from v1.0: that version's Wi-Fi driver cannot change networks without a restart. On an Echo that ran v1.0.1 or
  later, set-up joins the network without one, and the update waits until you press Restart, as the set-up page says. The
  set-up page's note is not shown while a package job runs, a start-up-files warning stands, or a boot partition may
  be damaged. Text only.
- **Put back: what the dialog and the page say.** The Put back dialog says that it writes the previous image to both
  boot slots, and puts the previous start-up files back if the Echo kept them (its Wi-Fi warning is the one described in "Put back puts the previous start-up files back too"). After
  a Put back that put the start-up files back, the Updates page keeps a row saying the installed kernel's modules stay,
  so Wi-Fi may not start, until the boot tool says they are in place (it is not shown while the boot image could not be
  checked). Its last sentence points to Install the boot image again when the boot image has been checked since the
  restart and the newer start-up files were kept; otherwise (not checked yet, or the newer start-up files could not be
  kept) it says the newer kernel comes back with the next update that brings one. When they could not be kept, the
  "previous boot image is in use" row says the same. Text only; it follows the boot tool's status.
- **Bluetooth speaker: one volume with the phone.** The phone's volume slider now moves the Echo's volume, and the
  Echo's buttons, Home Assistant and Music Assistant move the phone's slider. A phone's own mute button sets the Echo
  to volume 0, and the earlier level comes back on unmute (the microphones are not touched). A phone still cannot
  drive the Echo louder than the Echo's loudest setting. A new service, `biscuit-btvolume`, does this. It is on and
  off with the Bluetooth speaker app. `bluealsa-aplay` now runs with `--volume=none`. Thanks to jonasradke, PR #7;
  their changes are included under their name.
- **Device name.** Renaming the Echo on the settings page now changes the name it shows over Bluetooth at once, with no
  restart. A Bluetooth name you chose yourself is left as it is.
- **Pairing a phone again no longer drops it.** When you removed a phone on the Bluetooth page and paired it again while
  the same pairing window was open, the Echo went on treating it as the old pairing: it was never marked as trusted, and
  the Echo removed it, and so disconnected it, shortly after the window closed. It now counts as a new pairing. On
  v1.0.1, pair the phone once more in a new pairing window.
- **A phone that forgot the Echo can pair again.** When you made your phone forget the Echo but did not also remove the
  phone on the Echo's Bluetooth page, pairing again failed and the phone said "incorrect PIN or passkey". The Echo now
  accepts it while Pairing mode is on, and refuses it at any other time. On v1.0.1, remove the phone on the Bluetooth
  page (the trash icon) first.
- **Bluetooth comes back by itself after a crash.** When the Bluetooth service (`bluetoothd`) crashed, the Echo had no
  Bluetooth until it was restarted, and an open pairing window never closed. The service is now started again within
  seconds, up to ten times in ten minutes; put `supervisor=""` in `/etc/conf.d/bluetooth` to turn that off.
- **Bluetooth logs no longer hold names or titles.** The pairing log and the Bluetooth service's log kept what
  `bluetoothctl` printed: your phone's name and the title, artist and album of what it was playing. They now hold only
  the facts the Echo needs to be debugged (paired, connected, trusted, playing or paused, errors, the phone's address),
  and a log from before the update is cleaned when the Bluetooth service starts after it (at the restart that finishes
  the update).
- **Calls: your voice is louder for the other person when you are 1 to 2 metres from the Echo.** The Echo's automatic
  volume for what it sends to the phone now catches up faster (9 dB per second instead of 3) on a quiet speaker, so a
  person at 1 to 2 m is sent 4 to 5 dB louder over a call of about ten seconds, and one at 0.5 m or 4 m hardly
  changes. Nothing is sent louder than before at the top (the limiter is as it was), and the Echo's own echo
  suppression stays above 40 dB on the recorded test call. Measured on recorded calls. With "Stock-derived tuning" the
  speed comes from Fire OS's own file, as before.
- **Home Assistant Bluetooth proxy.** When the proxy is on, Home Assistant now discovers it by itself, named after the
  Echo, with the Echo's Bluetooth address as its identity; its device page has a Visit link to the Echo's settings page
  and shows the release the Echo runs. The proxy now tells Home Assistant whether it is scanning, and waits at most 70 s
  between scans (an older setting's longer gap, such as the 110 s Light used before v1.1, now loads as 70 s), so that
  the pause between scans stays inside Home Assistant's 90 s scanner watchdog. It is still off by default; switch it on
  or off in the settings page's Home Assistant section. While it is off the Echo no longer advertises it, and the update
  removes the fixed advertisement earlier releases installed. Thanks to jonasradke; their changes are included under
  their name.
- **Bluetooth proxy: Light scans every 80 seconds.** The settings page's Light setting for the proxy now scans 10 s
  every 80 s (it was every 120 s), so its 70 s pause stays inside Home Assistant's 90 s scanner watchdog. A saved Light
  setting is read as the new one. Thanks to jonasradke; their change is included under their name.
- **Settings page: music stream and server address.** The Home Assistant page's Music Assistant group now has a
  "Stream" choice (Mono, recommended; Stereo; the player's own choice) and a "Server address" row: it shows the address
  the speaker connected to, and offers Find servers (a search of the network that takes a few seconds), Type an address
  (`ws://HOST:PORT/PATH`, checked the way the speaker checks it at start, and the page says why it refuses one) and
  Clear. Saving either restarts the music speaker if it is running, so music stops for a few seconds. "Connected" now
  also counts a connection to the port of the address in use, when that is not 8927. "Reset settings" erases the stream
  choice and both addresses; forgetting the server on the Apps page keeps a typed address.
- **Settings page: Wi-Fi antenna.** The Wi-Fi page has an "Antenna" group: Automatic (recommended), Antenna A, Antenna
  B, or Not selected (as in version 1.0). B and Not selected are tried first: the page may stop answering, and the
  Echo goes back by itself after 90 seconds unless you press Keep. While a trial runs the page shows the time left
  with Keep and Undo. With Automatic it shows the antenna in use and what the last comparison found. The choice cannot
  be changed while a Wi-Fi network change runs or waits.
- **Settings page: hardware report.** About device has a "Hardware report" row beside "Report a problem": it runs
  `biscuit-hwreport` and shows the text in a box with Select all and Copy (on browsers that will not copy from the
  page, select the text and copy it yourself). Read it before you post it, and do not post the voice or set-up logs.
- **Updates by name, with what is new.** The Updates page names an update by its release before it is installed
  ("Update available: v1.2") and shows that release's notes in a "What's new" section. When a new build of the release
  you already run comes, both are shown with their build numbers, for example "v1.1 (r352)" and "v1.1 (r353)". After
  an update the message says "Updated to v1.2". This works from v1.1 on: the update to v1.1 itself is offered and
  finished by the release installed before it, so it is still named by its build number. The notes appear only once
  they are published beside the package feed; until then the page links to the release's page. Thanks to jonasradke;
  their changes are included under their name.
- **The settings pages say when an update waits.** On every page but the home page and Updates, which list it in rows
  of their own, a line under the header says, most pressing first, "Do not restart yet", "A boot partition may be
  damaged: do not restart", "Install the new boot image", "Restart to finish updating", "Update available: v1.2" or
  "Kernel update available", and opens the Updates page. It is only ever sent to a signed-in browser. Thanks to
  jonasradke; their changes are included under their name.
- **A simpler Updates page.** Version, the update and its buttons, system updates and the automatic check are one
  list. The build, the kernel and the boot image, with Put back, are under "Build, kernel and boot image", which opens
  by itself when something there needs you. About shows one Version row, which opens Updates. Thanks to jonasradke;
  their changes are included under their name.
- **Voice assistant: a run that hangs no longer leaves the Echo deaf.** If Home Assistant starts a voice run and then
  never finishes it (for example an intent that waits for an answer that never comes), the Echo used to ignore the
  wake word until Home Assistant reconnected or the voice assistant restarted. Now a run with no progress for 2
  minutes is ended: Home Assistant is told to stop it, music comes back to its volume, the light ring goes idle and the
  wake word works again. A reply that is still playing and a ringing timer are never cut off. On by default; to change
  the time or turn it off, set `VA_RUN_STALL_S` (seconds, 0 = off) in `/etc/conf.d/biscuit-voice-assistant`. Thanks
  to jonasradke, PR #14; their changes are included under their name.
- **Voice assistant: "No wake word" stays off.** Choosing "No wake word" in Home Assistant now lasts across restarts
  and updates; before, the Echo turned its default wake word back on at the next start. If a wake word that Home
  Assistant sends cannot be downloaded, the wake words that were listening keep listening (before, the Echo stopped
  listening for any). This is always on; there is no switch. Thanks to jonasradke; their change is included under
  their name.
- **Voice assistant: Okay Nabu is the default wake word.** A new or reset Echo listens for "Okay Nabu" instead of
  "Alexa". An Echo updated from an earlier version that still has the old default, the bundled Alexa, as its only wake
  word moves to Okay Nabu once, at the first start after the update, at Okay Nabu's own sensitivity; a wake word you
  chose yourself, two wake words, a downloaded Alexa, and "No wake word" are left as they are. To keep Alexa, choose it
  again in Home Assistant; or set `WAKE_MODEL=alexa` in `/etc/conf.d/biscuit-voice-assistant` before updating (then
  nothing moves, and a reset Echo also starts with Alexa).
- **Home Assistant: a held action button is two events.** The button's event entity now fires `long_press_start` when
  a hold passes 0.7 s (with the long-press sound, as before) and `long_press_end` when the button comes up or 30 s
  after the start, whichever comes first. A long press's end lost when the button's connection to the voice assistant
  drops is sent when it comes back. The old `long_press` event is gone: **automations that used `long_press` must use
  `long_press_start`.** The single, double and triple presses and the button's actions on the Echo are unchanged.
- **Home Assistant: "Visit" on the voice assistant's device page.** The device page now links to the Echo's settings
  page, on the port chosen there (8080 by default; after a port change, once Home Assistant reconnects to the Echo).
  Thanks to jonasradke; their change is included under their name.
- **Voice assistant: optional encrypted connection to Home Assistant.** The settings page's Home Assistant page has an
  "Encrypted connection" group, off by default. "Create key" makes an encryption key for the voice assistant's
  connection to Home Assistant and shows it once (it cannot be shown again; Remove key and Create key make a new one);
  the voice assistant restarts with it. Until "Require encryption" is on, the key only encrypts the connections that
  use it: an entry set up without it keeps working in plain text, Home Assistant does not ask it for the key, and
  anything on the network can still connect without it; adding the Echo to Home Assistant again asks for the key. With
  "Require encryption" on, connections without the key are refused: Home Assistant stops connecting with an entry that
  lacks it and asks for the key, and the Echo is unreachable from that entry until the key is entered. The key is only
  ever made on the settings page; Home Assistant cannot set or change it. "Remove key" turns it off and the assistant
  restarts in plain text; Home Assistant then offers to remove the key from its entry. After Remove key and Create
  key, Home Assistant asks for the new key only when Require encryption is on; with it off, it offers to stop using a
  key. The settings page is plain HTTP, so someone who can watch your home network's traffic could read the key while
  it is shown. "Reset Wi-Fi and Bluetooth" and "Erase everything" remove the key.
- **Home Assistant sees the Echo's updates.** The voice assistant's device in Home Assistant now has an update entity,
  "Software", and Home Assistant lists the Echo's software under its Updates. It shows the installed release and, when
  a newer one is offered, its version, a link to the release page and its release notes (once they are published
  beside the package feed; shortened when they are long, with a link to the rest). Installing stays on the Echo's
  settings page: Home Assistant's Install button starts nothing and only answers "Install this from the Echo's settings
  page (Settings, Updates)." Asking Home Assistant to check for updates starts a check on the Echo, but not within five
  minutes of the last check and not while any package job runs. The device page now names the Echo's firmware by its
  release, as the settings page shows it (for example v1.1), instead of its build number. Thanks to jonasradke; their
  changes are included under their name.
- **Going back to Fire OS can be cut and run again.** Version 3 of the stock-restore zip,
  `amazon-biscuit-stock-restore.zip`, puts back persist, boot and misc and clears the space postmarketOS used before it
  writes the stock partition table, so a run that is cut starts over (except a cut in the moment between the table's two
  copies: see "If something goes wrong" in `installer/INSTALL.md`). On the stock layout it says what it finds and
  changes nothing: it says nothing is left only when the Echo is exactly as a finished restore leaves it, and after a
  cut stock-restore from before version 3 it says how to finish. Before its first write it checks that each of the
  backup's raw images is the size of what it goes over, and says that postmarketOS's settings are erased. It reads what
  it restores back from the eMMC itself, and finds a backup pushed one level too deep. After a cut install, or one whose
  image did not read back, the install says to run stock-restore and then the install again. This is always on; there is
  no switch. A whole run was tried on an Echo; runs that are cut were tried on a computer only.
- **Cleaner install image.** The install image no longer holds the build computer's own package key, and its
  `/etc/fstab` belongs to root (it belonged to the build computer's account). Before a release the raw image, its
  kernels and its start-up files are searched for the build computer's names, account, folders, domains and addresses.
  The scripts for this are `tools/ci/image-clean.sh` and `tools/ci/image-check.sh`; `tools/ci/build.sh` builds a whole
  release unattended with pmbootstrap 3.13.1 pinned by commit, and `tools/ci/feed.sh` prepares the package feed up to
  the signature, which stays with the owner. A GitHub workflow builds the packages, unsigned and not for release; it
  holds no secret, and it has not run yet. Based on jonasradke's changes.
- **Speaker amplifier: when it switches off.** `idle_release_s` in `/etc/biscuit/mbcl.conf` sets how many seconds of
  silence the sound processor waits before it lets the codec and the speaker amplifier go (default 10 s, as before). 0
  keeps them on; hiss and warmth with that have not been checked. Writing `hold` to `/run/biscuit-dsp/control` keeps
  them on until `release` is written there. A codec that fails is reopened at most once every two seconds, counted
  from its last successful open, so one stray write error is recovered at once. After two seconds of silence with the
  amplifier on, the sound processor no longer runs its filters on the silence: the sound is the same, and silence with
  the codec held takes much less CPU. The shortcut and the reopen rule are always on; there is no switch (only
  build-time values). At the default 10 s release the idle CPU does not change. Based on jonasradke's change, PR #6.
- **A nightly check for updates that break.** A job on GitHub is ready that tries every night to update copies of v1.0
  and of the newest release with Alpine's newest packages, and checks the start-up files, the boot image and the apps,
  so that a package that would stop an Echo from starting is found early. It has not run on GitHub yet. How it works:
  `tools/canary/README.md`.
- **Known: an Echo updated by hand over SSH from v1.0 has no saved set to go back to.** An Echo on v1.0 whose packages
  were updated by hand over SSH with only some of them (for example `apk add -u postmarketos-mkinitfs`), not through
  the settings page, changed `/boot` without v1.0 saving the previous start-up files. When it then updates to v1.1 the
  update works, but the previous boot image has no saved start-up files to go with it: the repair zip's "previous"
  mode refuses ("The saved start-up files do not belong to the previous image"), and Put back would write the previous
  image without them. The repair zip's default mode does not help such an Echo either: it only repairs one whose boot
  partition still holds v1.0's start-up program. If it does not start after the update, post
  `/tmp/biscuit-boot-repair.txt` on issue #1, or install again (see `installer/INSTALL.md`; this erases the settings).
  An Echo updated through the settings page, and one on v1.0.1, is not affected.
- **Known: some Wi-Fi changes have not met the real situation yet.** Tested on a computer, but not yet on an Echo where
  it happens: networks on channels 12 and 13, a Wi-Fi 6 phone on the setup hotspot, the router's new key for messages to
  all devices, a router that gives its address minutes late, and the setup hotspot that closes early.
- **Known: channel 144 with the region United Kingdom.** The Wi-Fi driver's own list for the United Kingdom, which the
  Echo now follows, ends its middle 5 GHz range at channel 140. A 5 GHz network on channel 144 was found until now and
  is not any more. No other region in set-up's list loses a channel it is allowed to use. This was read in the driver
  and worked out on a computer, not tried on an Echo.
- **Known:** The change to call volume was measured on a computer with an older speexdsp (1.2~rc1.2) than the Echo's
  1.2.1. It has not been checked on a real call.
- **Known:** What Home Assistant asks after Remove key or Create key ("Encrypted connection") has not been tried with
  a real Home Assistant.
- **Known:** The settings page's "N package(s) could not be downloaded" still reads "(s)" in the failure message.
- **Known:** Bluetooth: `bluetoothd` and `bluealsa` write to the system log; nothing was found in the Echo's own files that
  puts a phone's name or a title there, but the system log of a running Echo was not read.
- **Known:** The voice assistant's connection library, aioesphomeapi, stays at 46.33.0 (46.35.1 is out), because
  linux-voice-assistant v2.2.1 asks for exactly that version. It moves when the assistant's release does.
- **Known:** The voice bundle carries the wake-word engines' TensorFlow Lite libraries a second time, beside the copy
  the package installs in `/usr/lib/biscuit-tflite`: about 10 MB more on the Echo than it needs, 3 MB of the download.
  A later release links them instead.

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
