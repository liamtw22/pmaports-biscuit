"""Write the DSP harness test clip as raw 48 kHz stereo S16_LE.

0.6 s of a 90 Hz sine plus low-passed noise at about -12 dBFS (peak), a 30 ms
fade out at the end of that, then 5 s of digital zeros. The noise comes from a
fixed seed, so the clip is the same on every run.

usage: make_clip.py OUTPUT
"""
import array
import math
import random
import sys

RATE = 48000
BURST_S = 0.6
FADE_S = 0.030
TAIL_S = 5.0
PEAK_DBFS = -12.0
LP_HZ = 300.0


def burst():
    n = int(BURST_S * RATE)
    rng = random.Random(350)
    a = math.exp(-2.0 * math.pi * LP_HZ / RATE)
    lp = 0.0
    raw = []
    for i in range(n):
        lp = (1.0 - a) * rng.uniform(-1.0, 1.0) + a * lp
        raw.append(math.sin(2.0 * math.pi * 90.0 * i / RATE) + 4.0 * lp)
    peak = max(abs(v) for v in raw)
    scale = (10.0 ** (PEAK_DBFS / 20.0)) / peak
    fade = int(FADE_S * RATE)
    out = []
    for i, v in enumerate(raw):
        g = 1.0
        if i >= n - fade:
            g = 0.5 * (1.0 + math.cos(math.pi * (i - (n - fade)) / fade))
        out.append(v * scale * g)
    return out


def main(argv):
    if len(argv) != 2:
        sys.stderr.write(__doc__)
        return 2
    samples = array.array("h")
    for v in burst():
        s = int(round(v * 32767.0))
        samples.append(s)
        samples.append(s)
    samples.extend([0] * (int(TAIL_S * RATE) * 2))
    if sys.byteorder != "little":
        samples.byteswap()
    with open(argv[1], "wb") as f:
        f.write(samples.tobytes())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
