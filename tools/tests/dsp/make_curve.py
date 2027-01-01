"""Write a synthetic speaker correction curve for the DSP harness.

1024 taps, Hann-windowed, zero phase (a symmetric kernel, tap 0 at its centre
and the negative half wrapped to the end of the file), with a Gaussian boost in
log2(f): +24.3 dB at 170 Hz, 0 dB at 1 kHz, sigma 0.6 octave. One "%e," per
line, the format of the owner's imported EQ_50.cfg, so the file goes to
biscuit-dsp.c through -DEQ_FACTORY_CURVE=<file>.

The window smooths a narrow boost, so the design boost is raised by a few steps
until the kernel itself (response() below) reads +24.3 dB at 170 Hz.

It is a stand-in with the same kind of shape, not the owner's curve, which is
never in this repository.

usage: make_curve.py OUTPUT
"""
import math
import sys

RATE = 48000
TAPS = 1024
F0 = 170.0
SIGMA_OCT = 0.6
BOOST_DB = 24.3
REF_HZ = 1000.0


def gauss(f):
    d = math.log2(max(f, 1.0) / F0)
    return math.exp(-(d * d) / (2.0 * SIGMA_OCT * SIGMA_OCT))


def gain_db(f, boost):
    g1k = gauss(REF_HZ)
    return boost * (gauss(f) - g1k) / (1.0 - g1k)


def kernel(boost):
    """The symmetric kernel h(m), m = 0 .. TAPS/2, Hann-windowed."""
    half = TAPS // 2
    mag = [10.0 ** (gain_db(k * RATE / TAPS, boost) / 20.0) for k in range(half + 1)]
    h = []
    for m in range(half + 1):
        acc = mag[0] + mag[half] * math.cos(math.pi * m)
        for k in range(1, half):
            acc += 2.0 * mag[k] * math.cos(2.0 * math.pi * k * m / TAPS)
        w = 0.5 * (1.0 + math.cos(math.pi * m / half))
        h.append(acc / TAPS * w)
    return h


def response(h, f):
    """Zero-phase response of the symmetric kernel, in dB."""
    acc = h[0] + 2.0 * sum(h[m] * math.cos(2.0 * math.pi * f * m / RATE)
                           for m in range(1, len(h)))
    return 20.0 * math.log10(abs(acc))


def curve():
    boost = BOOST_DB
    for _ in range(4):
        h = kernel(boost)
        boost += BOOST_DB - response(h, F0)
    h = kernel(boost)
    half = TAPS // 2
    return [h[n] if n <= half else h[TAPS - n] for n in range(TAPS)]


def main(argv):
    if len(argv) != 2:
        sys.stderr.write(__doc__)
        return 2
    with open(argv[1], "w", newline="\n") as f:
        for v in curve():
            f.write("%e,\n" % v)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
