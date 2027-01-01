#!/usr/bin/env python3
"""One volume for a phone playing to the Echo over Bluetooth.

The phone's volume used to land on the codec. bluealsa-aplay ran with
--mixer-control=PCM, so every move of the phone's slider was written to the
codec's PCM Playback Volume - a control biscuit-audio holds at 127, unity,
because the volume law lives in biscuit-dsp. Two things followed:

  * the phone and the Echo each had a volume, in series, and neither knew about
    the other: the buttons did not move the phone's slider, and the phone did
    not move the Echo's level or its ring;
  * the control goes to 175, 24 dB above unity, so the phone could drive the
    Echo far past its loudest setting.

Now bluealsa-aplay runs with --volume=none and touches no mixer; the A2DP
volume is only reported, as the PCM's Volume property (0-127). This bridges
that property and biscuit-audio's device volume, both ways:

  phone -> Echo   a Volume change becomes `volume N` on biscuit-audio's control
                  FIFO, so it is the device volume, with the ring and the tick.
                  Every other connected phone is given the same level.
  Echo -> phone   a device volume change (buttons, Home Assistant, Music
                  Assistant) is set as the PCM's Volume, which bluez-alsa sends
                  to the phone as AVRCP absolute volume, so its slider follows.

When a phone connects it is given the Echo's level, rather than the Echo taking
the phone's: a phone left at full volume would otherwise start the Echo at its
loudest.

A phone's own mute button is reported as a Volume with the suffix [M] (for
example 127[M]). It sets the Echo's volume to 0 and remembers the level; the
unmute puts that level back. The word `mute` is never written to the control
FIFO: for biscuit-audio that is the microphone mute, a different thing.

No feedback. Each direction ignores the echo of what it sent itself, for
SETTLE_S, keyed on the values sent (not just the last one: a drag of thirty
values is in flight while the first ones are still coming back):

  * a level asked of biscuit-audio comes back as the 30-step level it rounds to,
    so the value expected back is computed with the same rounding, and only that
    exact value is treated as an echo (a button press one step away is not);
  * a Volume set on a phone is repeated by bluez-alsa, within BT_TOLERANCE.
"""
import collections
import os
import shutil
import signal
import subprocess
import sys
import threading
import time

AUDIO_CONTROL = "/run/biscuit-audio/control"
AUDIO_VOLUME = "/run/biscuit-audio/volume"
BT_MAX = 127            # A2DP / AVRCP absolute volume range
VOLUME_STEPS = 30       # biscuit-audio's steps (VOLUME_STEPS there)
SETTLE_S = 2.0
# A phone with 15 or 16 volume steps snaps a value set on it to its own grid and
# reports that back: up to about 4.3 away on the 0-127 scale (half of 127/15).
# Within 5 that is still our echo; a move of such a phone's own slider is at
# least one of its steps, 8.5, and is outside it.
BT_TOLERANCE = 5
POLL_S = 0.2
RESTART_S = 5.0
CALL_TIMEOUT_S = 5
MUTE_MARK = "[M]"


def log(msg):
    sys.stdout.write("biscuit-btvolume: %s\n" % msg)
    sys.stdout.flush()


def bluealsactl():
    return (shutil.which("bluealsactl")
            or ("/usr/local/bin/bluealsactl"
                if os.access("/usr/local/bin/bluealsactl", os.X_OK) else None))


def bt_to_pct(value):
    return max(0, min(100, int(round(value * 100.0 / BT_MAX))))


def pct_to_bt(pct):
    return max(0, min(BT_MAX, int(round(pct * BT_MAX / 100.0))))


def device_pct_for(pct):
    """The percentage biscuit-audio publishes after being asked for `pct`.

    The same two roundings as there: `volume N` becomes a level of 30 steps,
    and the level is published back as a percentage.
    """
    level = int(round(pct * VOLUME_STEPS / 100.0))
    return int(round(level * 100.0 / VOLUME_STEPS))


def parse_volume(tokens):
    """(value, muted) from the words after `Volume`, or (None, False).

    A word is a number, with the suffix [M] when the phone has muted ("127[M]");
    a lone "[M]" word marks the word before it. A2DP carries one volume, shown
    once per channel, so the largest number is the value and the stream is muted
    when every channel is.
    """
    numbers = []
    flags = []
    for token in tokens:
        if token.upper() == MUTE_MARK:
            if flags:
                flags[-1] = True
            continue
        muted = token.upper().endswith(MUTE_MARK)
        if muted:
            token = token[:-len(MUTE_MARK)]
        try:
            numbers.append(int(token))
        except ValueError:
            return None, False
        flags.append(muted)
    if not numbers:
        return None, False
    return max(numbers), all(flags)


def read_device_pct():
    try:
        with open(AUDIO_VOLUME) as handle:
            return max(0, min(100, int(handle.read().strip())))
    except (OSError, ValueError):
        return None


def request_device_pct(pct):
    """Ask biscuit-audio for a level. Non-blocking: it may not be running."""
    try:
        fd = os.open(AUDIO_CONTROL, os.O_WRONLY | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        os.write(fd, ("volume %d\n" % pct).encode())
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def is_a2dp_sink(path):
    # The Echo is the sink; the phone's stream is .../a2dpsnk/source.
    return "/a2dpsnk/" in path


class Recent(object):
    """The values one side sent lately, and when."""

    def __init__(self):
        self.items = collections.deque(maxlen=512)

    def add(self, value, now):
        self.items.append((value, now))

    def prune(self, now):
        while self.items and now - self.items[0][1] >= SETTLE_S:
            self.items.popleft()

    def has(self, value, now, tolerance=0):
        self.prune(now)
        return any(abs(value - sent) <= tolerance for sent, _ in self.items)

    def take(self, value, now):
        """True when `value` is one that was sent, the oldest such.

        What was sent before it is dropped as well: echoes come back in the order
        sent, so an earlier value that was never seen (the level is polled, not
        streamed) is gone, and a later button press to that level is not taken
        for its echo.
        """
        self.prune(now)
        for index, (sent, _) in enumerate(self.items):
            if sent == value:
                for _ in range(index + 1):
                    self.items.popleft()
                return True
        return False


class Bridge(object):
    def __init__(self, ctl):
        self.ctl = ctl
        self.lock = threading.Lock()
        self.pcms = set()
        self.sent_bt = {}                # path -> Recent: values set on a phone
        self.sent_pct = Recent()         # device levels expected back
        self.device_pct = read_device_pct()
        self.last_stat = None
        # A phone's mute: the phone, the level to bring back, and the value the
        # phone showed while muted.
        self.muted_by = None
        self.premute_pct = None
        self.muted_value = None

    # -- Echo -> phone ---------------------------------------------------
    def set_phone(self, path, pct):
        value = pct_to_bt(pct)
        with self.lock:
            self.sent_bt.setdefault(path, Recent()).add(value, time.monotonic())
        try:
            result = subprocess.run([self.ctl, "volume", path, str(value)],
                                    capture_output=True, text=True,
                                    timeout=CALL_TIMEOUT_S)
        except (OSError, subprocess.TimeoutExpired) as err:
            # A stalled bluealsad must cost this one update, not the thread
            # that calls this: watch_device would die with it, and the Echo's
            # level would never reach the phone again.
            log("could not set %s to %d: %s" % (path, value, err))
            return
        if result.returncode != 0:
            log("could not set %s to %d: %s" % (path, value, result.stderr.strip()))

    def push_to_phones(self, pct, skip=None):
        with self.lock:
            paths = sorted(self.pcms)
        for path in paths:
            if path != skip:
                self.set_phone(path, pct)

    def forget_mute(self):
        with self.lock:
            self.muted_by = self.premute_pct = self.muted_value = None

    def device_changed(self, pct):
        """biscuit-audio published a new level."""
        with self.lock:
            explained = self.sent_pct.take(pct, time.monotonic())
        if explained:
            return       # we asked for this; do not send it back
        # Buttons, Home Assistant or Music Assistant: the level a phone's mute
        # was going to bring back is gone.
        self.forget_mute()
        self.push_to_phones(pct)

    # -- phone -> Echo ---------------------------------------------------
    def apply_phone_level(self, path, pct):
        """Ask biscuit-audio for `pct` on behalf of a phone, and tell the rest."""
        with self.lock:
            self.sent_pct.add(device_pct_for(pct), time.monotonic())
        if not request_device_pct(pct):
            log("biscuit-audio is not listening; phone volume %d%% not applied" % pct)
            return
        self.push_to_phones(pct, skip=path)

    def phone_changed(self, path, value, muted=False):
        with self.lock:
            sent = self.sent_bt.get(path)
            # The phone that muted is the one whose unmute restores the level:
            # its report is never taken for an echo, whatever it was given lately.
            echo = (not muted and self.muted_by != path and sent is not None
                    and sent.has(value, time.monotonic(), BT_TOLERANCE))
        if echo:
            return       # our own change coming back from bluez-alsa
        if muted:
            with self.lock:
                if self.muted_by is not None:
                    return      # still muted; a repeat of the report
                self.muted_by = path
                self.muted_value = value
                self.premute_pct = read_device_pct()
                if self.premute_pct is None:
                    self.premute_pct = self.device_pct
            self.apply_phone_level(path, 0)
            return
        with self.lock:
            unmuting = self.muted_by == path
            restore = self.premute_pct
            shown = self.muted_value
        # The unmute button reports the same number as before; a slider moved
        # while muted reports another, and that is the level asked for.
        if unmuting and restore is not None and abs(value - shown) <= BT_TOLERANCE:
            pct = restore
        else:
            pct = bt_to_pct(value)
        self.forget_mute()
        self.apply_phone_level(path, pct)

    def pcm_added(self, path):
        """True when the phone's PCM is new, and it has been given the Echo's level."""
        with self.lock:
            new = path not in self.pcms
            self.pcms.add(path)
        if new:
            pct = read_device_pct()
            if pct is not None:
                log("a phone connected; giving it the Echo's %d%%" % pct)
                self.set_phone(path, pct)
        return new

    def pcm_removed(self, path):
        with self.lock:
            self.pcms.discard(path)
            self.sent_bt.pop(path, None)
            if self.muted_by == path:
                self.muted_by = self.premute_pct = self.muted_value = None

    # -- sources ---------------------------------------------------------
    def scan(self):
        result = subprocess.run([self.ctl, "list-pcms"], capture_output=True,
                                text=True, timeout=CALL_TIMEOUT_S)
        for line in result.stdout.split():
            if is_a2dp_sink(line):
                self.pcm_added(line)

    def poll_device(self):
        """One look at the published level; True when it changed."""
        try:
            st = os.stat(AUDIO_VOLUME)
        except OSError:
            return False
        key = (st.st_ino, st.st_mtime_ns)
        if key == self.last_stat:
            return False
        self.last_stat = key
        pct = read_device_pct()
        if pct is None or pct == self.device_pct:
            return False
        self.device_pct = pct
        try:
            self.device_changed(pct)
        except Exception as err:  # noqa: BLE001 - this thread must outlive any one update
            log("could not pass volume %d to the phone: %s" % (pct, err))
        return True

    def watch_device(self):
        while True:
            time.sleep(POLL_S)
            self.poll_device()

    def handle_line(self, line):
        """One line of `bluealsactl monitor`."""
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "PCMAdded" and is_a2dp_sink(parts[1]):
            self.pcm_added(parts[1])
        elif len(parts) >= 2 and parts[0] == "PCMRemoved":
            self.pcm_removed(parts[1])
        elif (len(parts) >= 4 and parts[0] == "PropertyChanged"
              and parts[2] == "Volume" and is_a2dp_sink(parts[1])):
            value, muted = parse_volume(parts[3:])
            if value is None:
                return
            if self.pcm_added(parts[1]):
                # A phone seen for the first time was given the Echo's level;
                # what it just reported is where it started, not a request.
                return
            self.phone_changed(parts[1], value, muted)
        elif parts[:1] == ["ServiceStopped"]:
            with self.lock:
                self.pcms.clear()
                self.muted_by = self.premute_pct = self.muted_value = None

    def watch_bluealsa(self):
        """Follow bluealsactl monitor until it exits; the caller restarts it."""
        proc = subprocess.Popen([self.ctl, "monitor", "--properties=Volume"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True)
        try:
            # Anything connected before the monitor started is only found by
            # asking, and again after every restart of bluealsa.
            with self.lock:
                self.pcms.clear()
            self.scan()
            for line in proc.stdout:
                self.handle_line(line)
        finally:
            proc.kill()
            proc.wait()


def on_term(signum, frame):
    # SystemExit, so the `finally` of watch_bluealsa runs and the monitor child
    # does not outlive this service.
    raise SystemExit(0)


def main():
    signal.signal(signal.SIGTERM, on_term)
    ctl = None
    said = False
    while ctl is None:
        ctl = bluealsactl()
        if ctl is None:
            if not said:
                # Once: the log says why the service is idle, not every look.
                log("bluealsactl not found; waiting for it")
                said = True
            time.sleep(RESTART_S)
    bridge = Bridge(ctl)
    watcher = threading.Thread(target=bridge.watch_device)
    watcher.daemon = True
    watcher.start()
    log("bridging Bluetooth volume with %s via %s" % (AUDIO_VOLUME, ctl))
    while True:
        try:
            bridge.watch_bluealsa()
        except Exception as err:  # noqa: BLE001 - keep bridging
            log("monitor failed: %s" % err)
        time.sleep(RESTART_S)


if __name__ == "__main__":
    sys.exit(main())
