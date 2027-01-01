#!/usr/bin/env python3
"""Host test of biscuit-als.py, the light sensor service, with both sensor parts.

    python3 -I tools/tests/test_als.py -v

Not packaged. Runs on Linux, WSL and Windows with Python 3.10 or newer; it needs
no device, no sysfs and no I2C bus. The service file is loaded by path with
importlib (a fresh copy for every test) and pointed at a temporary tree:

  * the TSL2584TSV path reads a fake IIO directory (name, the two raw channels,
    the calibration files the service writes);
  * the TSL2540 path talks to a register model of the chip that stands in for
    os.open, os.write, os.read and fcntl.ioctl on the bus path, and records every
    call it gets (the module's own copy of `os` and `fcntl` is replaced, nothing
    else in the process is touched). Where the host has no fcntl module (Windows)
    an empty stand-in is put in sys.modules before the import.

The part chosen, the numbers published to /run/biscuit-als/lux and
/run/biscuit-als/brightness, and the refusals are checked. The TSL2584 path is
also run side by side with the copy of the file at release 6-r340 (commit
aaa2ed7), read with git or from a path in ALS_OLD, over a fixed list of raw
readings: what it publishes must equal what that copy publishes.

ALS_FILE=<path> runs every case against another copy of the service file (for
example the 6-r340 copy, to see which cases fail there). Temporary files go
under BISCUIT_TEST_TMP when it is set. The init script has its own harness,
tools/tests/test-als-initd.sh.

Worked values for the TSL2540 (vendor equation; every number below is done by
hand from the settings ATIME 123, 2816 us per step, gain 64 doubled by AGAINMAX,
d_factor 47540 and the coefficients 1000, 305, 118, 21, not by calling the
code under test):

    cpl  = 123 * 2816 * 64 * 2 / 47540 * 1000
         = 44335104 / 47540 = 932 (whole number, as in C), times 1000 = 932000
    lux1 = 1000 * (1000 * ch0 - 305 * ch1) / 932000
    lux2 = 1000 * ( 118 * ch0 -  21 * ch1) / 932000
    lux  = clamp(max(lux1, lux2), 0, 65535)

    ch0=0,     ch1=0   -> 0
    ch0=932,   ch1=0   -> lux1 = 1000.0, lux2 = 118.0           -> 1000.0
    ch0=1000,  ch1=500 -> lux1 = 847500000/932000 = 909.3348,
                          lux2 = 107500000/932000 = 115.34      -> 909.3348
    ch0=100,   ch1=400 -> lux1 = -23.6 (negative),
                          lux2 = 3400000/932000 = 3.6481        -> 3.6481
    ch0=10,    ch1=14  -> lux1 = 5730000/932000 = 6.1481,
                          lux2 = 886000/932000 = 0.9506         -> 6.1481
    ch0=0,     ch1=100 -> both negative                         -> 0
    saturation: min(65535, 123 << 10) = 65535, times 8 / 10 = 52428; a ch0 of
    52428 or more reads as the maximum 65535, and 52427 reads
    52427000000 / 932000 = 56252.15.

With a calibration coefficient of 400 (400 raw units = 400 lux) the lux the
service publishes is that value, clamped to 400. The brightness follows stock's
curve: lux 107.296 (ch0=100, ch1=0) gives x = 0.26824, response 0.26033, step 26
of the ladder, (0.325, current index 2), 255 * 0.325 / 3 = 27.6, so 28; lux 400
gives the ladder's last step, 255 * 0.875 = 223.

The TSL2584TSV, one reading worked by hand from the equation in the service's
own documentation (gain 111, 650 ms): ch0=100, ch1=10 gives
105 * (1000 * 100 - 1190 * 10) / (111 * 650) = 128.212 raw units; with a
coefficient of 250, lux = 400 * 128.212 / 250 = 205.139, x = 0.51285, response
0.51286, step 51 of the ladder, (0.514, current index 1), 255 * 0.514 / 2 = 65.5,
so 66.
"""
import contextlib
import errno
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

# Loading the service file must not leave a __pycache__ next to it.
sys.dont_write_bytecode = True

try:
    import fcntl  # noqa: F401
except ImportError:
    sys.modules["fcntl"] = types.ModuleType("fcntl")

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
PKG_REL = "device/testing/device-amazon-biscuit"
SRC = os.environ.get("ALS_FILE") or os.path.join(
    ROOT, *PKG_REL.split("/"), "biscuit-als.py")
OLD_REV = "aaa2ed7"          # the 6-r340 tip

BUS_PATH = "/dev/i2c-0"
BUS_ADDR = 0x39
I2C_SLAVE = 0x0703

_loaded = [0]


def load(path):
    """A fresh copy of a service file, loaded by path."""
    _loaded[0] += 1
    name = "biscuit_als_under_test_%d" % _loaded[0]
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    # No module is ever left with the host's own `os` and `fcntl` for the bus:
    # unless a case installs its own bus, there is no bus device, and every
    # call that reaches it is recorded.
    install_bus(mod, FakeBus(present=False))
    return mod


def new_tmp():
    return tempfile.mkdtemp(dir=os.environ.get("BISCUIT_TEST_TMP") or None)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = "wb" if isinstance(text, bytes) else "w"
    with open(path, mode) as f:
        f.write(text)


class FakeBus(object):
    """A register model of the chip behind /dev/i2c-0 at 0x39.

    One write of one byte sets the register pointer; one write of two bytes
    stores a register; a read returns registers from the pointer on. Every
    call is appended to `log`.
    """
    FD = 7001

    def __init__(self, chip_id=0xE4, revid=0x61, present=True):
        self.regs = bytearray(256)
        self.regs[0x92] = chip_id
        self.regs[0x91] = revid
        self.present = present
        self.ptr = 0
        self.log = []
        self.fail_ioctl = False
        self.fail_read = False
        self.fail_write = False       # any write, the register pointer too
        self.fail_store = False       # only the writes that store a register
        self.short_read = False

    def set_channels(self, ch0, ch1):
        self.regs[0x94:0x98] = bytes((ch0 & 255, ch0 >> 8, ch1 & 255, ch1 >> 8))

    def writes(self):
        return [(e[1], e[2]) for e in self.log if e[0] == "write"]

    def opens(self):
        return [e for e in self.log if e[0] == "open"]


class FakeOs(object):
    """The module's `os`, with the bus path routed to a FakeBus."""

    def __init__(self, real, bus):
        self._real = real
        self._bus = bus

    def __getattr__(self, name):
        return getattr(self._real, name)

    def open(self, path, flags, *args, **kw):
        bus = self._bus
        if path != BUS_PATH:
            return self._real.open(path, flags, *args, **kw)
        bus.log.append(("open", path))
        if not bus.present:
            raise FileNotFoundError(errno.ENOENT, "No such file", path)
        return bus.FD

    def write(self, fd, data):
        bus = self._bus
        if fd != bus.FD:
            return self._real.write(fd, data)
        if bus.fail_write:
            raise OSError(errno.EIO, "I/O error")
        if len(data) == 1:
            bus.ptr = data[0]
            bus.log.append(("ptr", data[0]))
        elif len(data) == 2:
            if bus.fail_store:
                raise OSError(errno.EIO, "I/O error")
            bus.regs[data[0]] = data[1]
            bus.log.append(("write", data[0], data[1]))
        else:
            raise OSError(errno.EINVAL, "unexpected write length")
        return len(data)

    def read(self, fd, count):
        bus = self._bus
        if fd != bus.FD:
            return self._real.read(fd, count)
        if bus.fail_read:
            raise OSError(errno.EIO, "I/O error")
        bus.log.append(("read", bus.ptr, count))
        if bus.short_read:
            return b""
        return bytes(bus.regs[bus.ptr:bus.ptr + count])

    def close(self, fd):
        bus = self._bus
        if fd != bus.FD:
            return self._real.close(fd)
        bus.log.append(("close",))


class FakeFcntl(object):
    def __init__(self, bus):
        self._bus = bus

    def ioctl(self, fd, request, arg=0):
        self._bus.log.append(("ioctl", request, arg))
        if self._bus.fail_ioctl:
            raise OSError(errno.EIO, "I/O error")
        return 0


def install_bus(mod, bus):
    mod.os = FakeOs(os, bus)
    mod.fcntl = FakeFcntl(bus)


class World(object):
    """A temporary tree for sysfs, IDME and /run, and a module aimed at it."""

    def __init__(self, tmp, mod):
        self.mod = mod
        self.iio = os.path.join(tmp, "iio")
        self.alscal = os.path.join(tmp, "alscal")
        self.run = os.path.join(tmp, "run")
        self.ring = os.path.join(tmp, "ring-output")
        mod.IIO = self.iio
        mod.ALSCAL_PATH = self.alscal
        mod.RUN_DIR = self.run
        mod.LUX_OUT = os.path.join(self.run, "lux")
        mod.BRIGHTNESS_OUT = os.path.join(self.run, "brightness")
        mod.RING_OUTPUT = self.ring

    def add_iio(self, name="tsl2583"):
        write(os.path.join(self.iio, "name"), name + "\n")
        write(os.path.join(self.iio, "in_illuminance_both_raw"), "0\n")
        write(os.path.join(self.iio, "in_illuminance_ir_raw"), "0\n")
        write(os.path.join(self.iio, "in_illuminance_calibscale"), "1\n")
        write(os.path.join(self.iio, "in_illuminance_integration_time"),
              "0.000100\n")

    def set_alscal(self, coeff):
        write(os.path.join(self.alscal, "value"),
              b" ams_0_0=0,0.000,0 ams_400_0=200,%d.000,30\0" % coeff)

    def iio_text(self, name):
        with open(os.path.join(self.iio, name)) as f:
            return f.read()

    def published(self):
        out = []
        for p in (self.mod.LUX_OUT, self.mod.BRIGHTNESS_OUT):
            try:
                with open(p) as f:
                    out.append(f.read())
            except OSError:
                out.append(None)
        return tuple(out)

    def apply_iio_sample(self, sample):
        ch0, ch1, ring = sample
        write(os.path.join(self.iio, "in_illuminance_both_raw"), "%d\n" % ch0)
        write(os.path.join(self.iio, "in_illuminance_ir_raw"), "%d\n" % ch1)
        write(self.ring, "%d\n" % ring)


def run_main(mod, world, samples, apply_sample, interval=2.0):
    """Run mod.main() over the samples, one per loop pass.

    Returns (exit code, log text, what was published after each pass, the
    sleeps that were not loop passes). The first sample is in place before
    main() starts; each loop sleep records what was published, then puts the
    next sample in place or stops the loop.
    """
    ticks = []
    other_sleeps = []
    state = {"i": 0}

    def fake_sleep(secs):
        if secs != interval:
            other_sleeps.append(secs)
            return
        ticks.append(world.published())
        state["i"] += 1
        if state["i"] < len(samples):
            apply_sample(samples[state["i"]])
        else:
            mod._running = False

    if samples:
        apply_sample(samples[0])
    out = io.StringIO()
    argv = ["biscuit-als.py", "--interval", str(interval)]
    with mock.patch.object(sys, "argv", argv), \
            mock.patch.object(mod.time, "sleep", fake_sleep), \
            mock.patch.object(mod.signal, "signal"), \
            contextlib.redirect_stdout(out):
        rc = mod.main()
    return rc, out.getvalue(), ticks, other_sleeps


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = new_tmp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.mod = load(SRC)
        self.world = World(os.path.join(self.tmp, "new"), self.mod)

    def bus(self, **kw):
        bus = FakeBus(**kw)
        install_bus(self.mod, bus)
        return bus

    def run_2540(self, samples, coeff=400, bus=None):
        """main() on a unit with the TSL2540 and no IIO device."""
        bus = bus or self.bus()
        self.world.set_alscal(coeff)

        def apply(sample):
            ch0, ch1, ring = sample
            bus.set_channels(ch0, ch1)
            write(self.world.ring, "%d\n" % ring)

        return bus, run_main(self.mod, self.world, samples, apply)

    def run_2584(self, samples, coeff=250):
        self.world.add_iio()
        self.world.set_alscal(coeff)
        result = run_main(self.mod, self.world, samples,
                          self.world.apply_iio_sample)
        self.assertEqual(self.mod.os._bus.log, [])    # the bus was not touched
        return result


class Tsl2584Test(Base):
    """The part behind mainline's tsl2583 driver."""

    def test_chosen_when_the_iio_device_is_there(self):
        self.world.add_iio()
        bus = self.bus()
        sensor, why = self.mod.detect_sensor()
        self.assertIsNone(why)
        self.assertEqual(sensor.label, "TSL2584TSV (tsl2583), gain 111, 650 ms")
        self.assertEqual((sensor.self_ch0, sensor.self_ch1), (38.0, 6.0))

    def test_bus_is_not_probed_when_the_iio_device_is_there(self):
        self.world.add_iio()
        bus = self.bus()              # a good TSL2540 is there as well
        sensor, why = self.mod.detect_sensor()
        self.assertIsNone(why)
        self.assertEqual(sensor.configure(), None)
        self.assertEqual(sensor.read_channels(), (0, 0))
        self.assertEqual(bus.log, [])

    def test_configure_writes_gain_and_integration_time(self):
        self.world.add_iio()
        sensor, why = self.mod.detect_sensor()
        self.assertIsNone(sensor.configure())
        self.assertEqual(self.world.iio_text("in_illuminance_calibscale"),
                         "111")
        self.assertEqual(self.world.iio_text("in_illuminance_integration_time"),
                         "0.000650")

    def test_channels_come_from_the_raw_files(self):
        self.world.add_iio()
        self.world.apply_iio_sample((123, 45, 0))
        sensor, why = self.mod.detect_sensor()
        self.assertEqual(sensor.read_channels(), (123, 45))

    def test_other_name_is_refused_and_the_bus_is_tried(self):
        self.world.add_iio("tsl2591")
        self.bus(present=False)
        sensor, why = self.mod.detect_sensor()
        self.assertIsNone(sensor)
        self.assertIn("is 'tsl2591', expected 'tsl2583'", why)
        self.assertIn("no TSL2540 at /dev/i2c-0 0x39", why)

    def test_published_values_worked_by_hand(self):
        rc, log, ticks, other = self.run_2584([(100, 10, 0)], coeff=250)
        self.assertEqual(rc, 0)
        self.assertEqual(ticks, [("205.139", "66")])
        self.assertEqual(other, [])

    def test_log_names_the_part(self):
        rc, log, ticks, other = self.run_2584([(100, 10, 0)], coeff=250)
        self.assertIn("biscuit-als: TSL2584TSV (tsl2583), gain 111, 650 ms "
                      "(stock settings)\n", log)

    def test_noise_floor_and_ring_light(self):
        # ch0 + ch1 of 6 or less is zero; the ring at full output adds 38 and
        # 6 counts that are taken off before the equation.
        rc, log, ticks, other = self.run_2584(
            [(4, 2, 0), (38, 6, 9180)], coeff=250)
        self.assertEqual(ticks[0][0], "0.000")
        self.assertEqual(ticks[1][0], "0.000")


class Tsl2540Test(Base):
    """The second-source part at 0x39, on the I2C bus."""

    def test_id_e4_is_accepted(self):
        bus = self.bus()
        t = self.mod.Tsl2540()
        self.assertIsNone(t.check())
        self.assertEqual(t.revid, 0x61)
        self.assertEqual(bus.log, [
            ("open", "/dev/i2c-0"),
            ("ioctl", I2C_SLAVE, BUS_ADDR),
            ("ptr", 0x92), ("read", 0x92, 1),
            ("ptr", 0x91), ("read", 0x91, 1),
        ])

    def test_wrong_ids_are_refused(self):
        for chip_id in (0x00, 0xE5, 0xFF):
            with self.subTest(chip_id=chip_id):
                self.bus(chip_id=chip_id)
                why = self.mod.Tsl2540().check()
                self.assertEqual(
                    why, "0x39 reports ID 0x%02x, not a TSL2540 (0xe4)" % chip_id)

    def test_no_bus_device_is_refused(self):
        self.bus(present=False)
        why = self.mod.Tsl2540().check()
        self.assertTrue(why.startswith("no TSL2540 at /dev/i2c-0 0x39"), why)

    def test_bus_errors_are_refused(self):
        for what in ("fail_read", "fail_write", "short_read"):
            with self.subTest(what=what):
                bus = self.bus()
                setattr(bus, what, True)
                why = self.mod.Tsl2540().check()
                self.assertTrue(why.startswith("no TSL2540 at /dev/i2c-0 0x39"),
                                why)

    def test_failed_address_ioctl_is_refused_and_closes_the_bus(self):
        bus = self.bus()
        bus.fail_ioctl = True
        why = self.mod.Tsl2540().check()
        self.assertTrue(why.startswith("no TSL2540 at /dev/i2c-0 0x39"), why)
        self.assertEqual(bus.log[-1], ("close",))

    def test_detect_names_both_parts_when_neither_answers(self):
        self.bus(present=False)
        sensor, why = self.mod.detect_sensor()
        self.assertIsNone(sensor)
        self.assertTrue(why.startswith("no ALS at "), why)
        self.assertIn("; no TSL2540 at /dev/i2c-0 0x39", why)

    def test_detect_with_a_good_chip(self):
        self.bus()
        sensor, why = self.mod.detect_sensor()
        self.assertIsNone(why)
        self.assertEqual(
            sensor.label, "TSL2540 rev 0x61 at 0x39, gain 128, 346 ms")
        self.assertEqual((sensor.self_ch0, sensor.self_ch1), (0.0, 0.0))

    def test_configuration_writes(self):
        bus = self.bus()
        sleeps = []
        sensor, why = self.mod.detect_sensor()
        with mock.patch.object(self.mod.time, "sleep", sleeps.append):
            self.assertIsNone(sensor.configure())
        self.assertEqual(bus.writes(), [
            (0x80, 0x00),     # ENABLE off
            (0x8C, 18),       # persistence
            (0x81, 123),      # ATIME
            (0x90, 0x03),     # CFG1: gain 64x
            (0xD6, 126),      # auto-zero iterations
            (0x9F, 0x14),     # CFG2: AGAINL and AGAINMAX
            (0x80, 0x03),     # ENABLE: PON and AEN
        ])
        # the first integration (123 * 2816 us) is waited out
        self.assertEqual(len(sleeps), 1)
        self.assertAlmostEqual(sleeps[0], 0.446368, places=5)

    def test_configuration_error_is_reported(self):
        bus = self.bus()
        sensor, why = self.mod.detect_sensor()
        bus.fail_store = True
        self.assertTrue(sensor.configure().startswith(
            "failed to configure the TSL2540: "))

    def test_channels_are_read_as_four_bytes_from_0x94(self):
        bus = self.bus()
        bus.set_channels(0x1234, 0x00FF)
        sensor, why = self.mod.detect_sensor()
        bus.log[:] = []
        self.assertEqual(sensor.read_channels(), (0x1234, 255))
        self.assertEqual(bus.log, [("ptr", 0x94), ("read", 0x94, 4)])

    def test_failed_channel_reads_give_none(self):
        bus = self.bus()
        sensor, why = self.mod.detect_sensor()
        bus.fail_read = True
        self.assertEqual(sensor.read_channels(), (None, None))
        bus.fail_read = False
        bus.short_read = True
        self.assertEqual(sensor.read_channels(), (None, None))

    def test_lux_equation_worked_by_hand(self):
        cases = [
            ((0, 0), 0.0),
            ((932, 0), 1000.0),
            ((1000, 500), 909.3347639),
            ((100, 400), 3.6480687),
            ((10, 14), 6.1480687),
            ((0, 100), 0.0),
            ((52427, 0), 56252.1459227),
        ]
        for (ch0, ch1), want in cases:
            with self.subTest(ch0=ch0, ch1=ch1):
                self.assertAlmostEqual(self.mod.tsl2540_raw(ch0, ch1), want,
                                       places=4)

    def test_saturated_reading_gives_the_maximum(self):
        for ch0, ch1 in ((52428, 0), (60000, 100), (65535, 65535)):
            with self.subTest(ch0=ch0):
                self.assertEqual(self.mod.tsl2540_raw(ch0, ch1), 65535.0)

    def test_only_ch0_saturates(self):
        # A large ch1 on its own is not saturation. ch0=100, ch1=60000: lux1 =
        # 1000 * (100000 - 18300000) / 932000 and lux2 likewise are negative,
        # so the reading is 0. ch0=0, ch1=65535 is negative too.
        self.assertEqual(self.mod.tsl2540_raw(100, 60000), 0.0)
        self.assertEqual(self.mod.tsl2540_raw(0, 65535), 0.0)

    def test_run_publishes_lux_and_brightness(self):
        bus, (rc, log, ticks, other) = self.run_2540(
            [(932, 0, 0), (100, 0, 0), (0, 0, 0)])
        self.assertEqual(rc, 0)
        self.assertIn("biscuit-als: TSL2540 rev 0x61 at 0x39, gain 128, "
                      "346 ms (stock settings)\n", log)
        self.assertIn("biscuit-als: alscal coefficient 400 (raw 400 = "
                      "400 lux)\n", log)
        # First pass: lux 1000 clamps to 400 and the ladder's last step.
        self.assertEqual(ticks[0], ("400.000", "223"))
        # The later passes are smoothed with the earlier ones; they are checked
        # against the other part's file in SideBySideTest, not here.
        self.assertEqual(len(ticks), 3)
        self.assertEqual(len(other), 1)

    def test_single_reading_brightness_worked_by_hand(self):
        bus, (rc, log, ticks, other) = self.run_2540([(100, 0, 0)])
        self.assertEqual(rc, 0)
        self.assertEqual(ticks, [("107.296", "28")])

    def test_dark_room(self):
        bus, (rc, log, ticks, other) = self.run_2540([(0, 0, 0)])
        self.assertEqual(rc, 0)
        self.assertEqual(ticks, [("0.000", "8")])

    def test_ring_light_does_not_change_the_reading(self):
        _, (rc0, log0, ticks0, _o0) = self.run_2540([(10, 14, 0)])
        self.assertEqual(ticks0, [("6.148", "8")])
        # a second module, so the first run's state is not reused
        mod2 = load(SRC)
        world2 = World(os.path.join(self.tmp, "second"), mod2)
        bus2 = FakeBus()
        install_bus(mod2, bus2)
        world2.set_alscal(400)

        def apply(sample):
            bus2.set_channels(sample[0], sample[1])
            write(world2.ring, "%d\n" % sample[2])

        rc, log, ticks, _o = run_main(mod2, world2, [(10, 14, 9180)], apply)
        self.assertEqual(rc, 0)
        self.assertEqual(ticks, ticks0)

    def test_saturated_reading_publishes_the_top_of_the_scale(self):
        bus, (rc, log, ticks, other) = self.run_2540([(60000, 0, 0)])
        self.assertEqual(ticks, [("400.000", "223")])

    def test_refused_on_a_wrong_id(self):
        bus = self.bus(chip_id=0x00)
        self.world.set_alscal(400)
        rc, log, ticks, other = run_main(self.mod, self.world, [], None)
        self.assertEqual(rc, 1)
        self.assertIn("0x39 reports ID 0x00, not a TSL2540 (0xe4)", log)
        self.assertEqual(self.world.published(), (None, None))
        self.assertEqual(bus.writes(), [])

    def test_refused_with_neither_part(self):
        self.bus(present=False)
        self.world.set_alscal(400)
        rc, log, ticks, other = run_main(self.mod, self.world, [], None)
        self.assertEqual(rc, 1)
        self.assertIn("no ALS at ", log)
        self.assertIn("no TSL2540 at /dev/i2c-0 0x39", log)
        self.assertEqual(self.world.published(), (None, None))

    def test_refused_when_configuring_fails(self):
        bus = self.bus()
        self.world.set_alscal(400)
        bus.fail_store = True
        rc, log, ticks, other = run_main(self.mod, self.world, [], None)
        self.assertEqual(rc, 1)
        self.assertIn("biscuit-als: failed to configure the TSL2540: ", log)

    def test_no_calibration_is_still_refused(self):
        bus = self.bus()
        rc, log, ticks, other = run_main(self.mod, self.world, [], None)
        self.assertEqual(rc, 1)
        self.assertIn("no usable ams_400_0 coefficient", log)


# Raw readings, with the ring's total output, for the side-by-side run.
SAMPLES_2584 = [
    (0, 0, 0), (3, 2, 0), (4, 3, 0), (7, 0, 0), (50, 10, 0), (50, 10, 4590),
    (50, 10, 9180), (0, 0, 9180), (300, 40, 0), (300, 40, 0), (300, 40, 0),
    (1200, 100, 2000), (1200, 100, 2000), (5000, 300, 9180), (5000, 300, 0),
    (222201, 10, 0), (222202, 0, 0), (222202, 0, 0), (20, 5, 0), (20, 5, 0),
    (20, 5, 0), (20, 5, 0), (20, 5, 0), (20, 5, 0), (0, 0, 0), (0, 0, 0),
]


def old_copy(tmp):
    """The 6-r340 service file: ALS_OLD, else read out of git."""
    path = os.environ.get("ALS_OLD")
    if path:
        return path if os.path.isfile(path) else None
    try:
        data = subprocess.run(
            ["git", "-C", ROOT, "show", "%s:%s/biscuit-als.py" % (OLD_REV,
                                                                  PKG_REL)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    path = os.path.join(tmp, "biscuit-als-r340.py")
    write(path, data)
    return path


class SideBySideTest(unittest.TestCase):
    """The TSL2584 path against the 6-r340 copy of the file."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = new_tmp()
        cls.old_path = old_copy(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def setUp(self):
        if not self.old_path:
            self.skipTest("no copy of the 6-r340 file (git show %s failed and "
                          "ALS_OLD is not set)" % OLD_REV)
        self.new = load(SRC)
        self.old = load(self.old_path)

    def run_one(self, path, samples, coeff):
        # a fresh copy each time: the loop flag is module state
        mod = load(path)
        tmp = new_tmp()
        self.addCleanup(shutil.rmtree, tmp, True)
        world = World(tmp, mod)
        world.add_iio()
        world.set_alscal(coeff)
        result = run_main(mod, world, samples, world.apply_iio_sample)
        self.assertEqual(mod.os._bus.log, [])         # the bus was not touched
        return result

    def test_published_values_are_the_same(self):
        for coeff in (246, 391):
            with self.subTest(coeff=coeff):
                n = self.run_one(SRC, SAMPLES_2584, coeff)
                o = self.run_one(self.old_path, SAMPLES_2584, coeff)
                self.assertEqual(n[0], 0)
                self.assertEqual(o[0], 0)
                self.assertEqual(len(n[2]), len(SAMPLES_2584))
                self.assertEqual(n[2], o[2])
                self.assertEqual(n[3], o[3])

    def test_a_pass_of_every_stage_is_the_same(self):
        for ch0 in (0, 1, 3, 4, 7, 50, 300, 5000, 222201, 222202, 300000):
            for ch1 in (0, 2, 10, 300, 222202):
                with self.subTest(ch0=ch0, ch1=ch1):
                    self.assertEqual(self.new.stock_raw(ch0, ch1),
                                     self.old.stock_raw(ch0, ch1))
        for raw in (0.0, 1.5, 100.0, 245.9, 246.0, 65535.0):
            self.assertEqual(self.new.calibrated_lux(raw, 246),
                             self.old.calibrated_lux(raw, 246))
        for i in range(0, 4001):
            lux = i / 10.0
            self.assertEqual(self.new.lux_to_brightness(lux),
                             self.old.lux_to_brightness(lux))
        for total in (0, 1, 4590, 9180):
            self.assertEqual(self.new.ring_self_illumination(total),
                             self.old.ring_self_illumination(total))
        self.assertEqual(self.new.RING_LADDER_PWM, self.old.RING_LADDER_PWM)

    def test_the_old_file_gives_up_without_the_iio_device(self):
        # what a unit with the TSL2540 gets from the 6-r340 file
        tmp = new_tmp()
        self.addCleanup(shutil.rmtree, tmp, True)
        world = World(tmp, self.old)
        world.set_alscal(400)
        rc, log, ticks, other = run_main(self.old, world, [], None)
        self.assertEqual(rc, 1)
        self.assertIn("no ALS at ", log)


if __name__ == "__main__":
    unittest.main()
