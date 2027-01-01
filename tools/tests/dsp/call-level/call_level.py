#!/usr/bin/env python3
"""Level sent to the phone by biscuit-call-dsp, for a talker at a given level.

Makes the 8-channel S24_3LE capture the call branch reads (channel --mic carries
the talker plus a room-noise floor; channel 7, the speaker-reference pilot, is
silent, so the DSP uses the hardware reference and there is no far end), runs the
binary with BISCUIT_CALL_GAIN_TRACE set, and reports what was sent: the active
speech level (dBFS RMS), the peak, the samples at the limiter ceiling, and the
gain trace (frame,prob,agc_gain_db,res_gain_db).

    python3 call_level.py --binary BIN [--speech WAV] --talker-dbfs -45 -54.5
    python3 call_level.py --binary BIN --raw8 CAPTURE.raw [--gain-db 0]

Talker level means the mean power, in dBFS, of the talker's active frames at the
capsule after the 80 Hz high-pass: the frames whose power is 10 dB or more above
the noise floor. That is the definition the recorded levels in MEASURE.md use, so
a recorded talker and a synthetic one can be set to the same number.

The stdlib only: no numpy, no scipy, so the test runs wherever python3 and gcc
do. See build-call-dsp.sh for the binary.
"""
import argparse
import importlib.util
import array
import math
import os
import random
import subprocess
import sys
import tempfile
import wave

RATE = 16000
FRAME = 128
CHANNELS = 8
CEILING = 29204          # LIM_CEILING in biscuit-call-dsp.c: -1 dBFS
AGC_FLOOR_DBFS = -54.95  # AGC_FLOOR in biscuit-call-dsp.c: 3.2e-6 of full scale power
ACTIVE_ABOVE_NOISE_DB = 10.0


def db10(p):
    return 10.0 * math.log10(p) if p > 1e-30 else -300.0


# ---------------------------------------------------------------- speech source

def read_wav_16k(path):
    """Mono samples in [-1, 1] at 16 kHz from a 16-bit WAV at 16 or 48 kHz."""
    with wave.open(path, "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError("16-bit WAV needed")
        rate, ch = w.getframerate(), w.getnchannels()
        raw = array.array("h")
        raw.frombytes(w.readframes(w.getnframes()))
    if sys.byteorder != "little":
        raw.byteswap()
    x = [raw[i] / 32768.0 for i in range(0, len(raw) - ch + 1, ch)]
    if rate == RATE:
        return x
    if rate % RATE or rate // RATE > 6:
        raise ValueError("WAV rate must be 16 kHz or a small multiple of it")
    k = rate // RATE
    # Boxcar average over k samples twice: a crude but adequate anti-alias filter
    # for a level test (the DSP is band-limited at 8 kHz anyway).
    n = len(x)
    ps = [0.0]
    for v in x:
        ps.append(ps[-1] + v)
    box = [(ps[min(i + k, n)] - ps[i]) / k for i in range(n)]
    ps = [0.0]
    for v in box:
        ps.append(ps[-1] + v)
    box = [(ps[min(i + k, n)] - ps[i]) / k for i in range(n)]
    return box[::k]


_VOWELS = ((730, 1090, 2440), (270, 2290, 3010), (300, 870, 2240),
           (530, 1840, 2480), (570, 840, 2410), (660, 1720, 2410))


def synth_speech(seconds, seed=350):
    """Speech-like signal at 16 kHz, deterministic: phrases of two to four
    syllables (a voiced source through three formants, a syllable envelope, and
    a noisy burst before some of them), 0.8 s apart. Not speech, but the
    preprocessor's speech probability treats it as such; a real recording can be
    given with --speech and should be preferred for a number to quote."""
    rng = random.Random(seed)
    out = [0.0] * int(seconds * RATE)
    t = int(0.6 * RATE)
    while t < len(out) - RATE:
        for _ in range(rng.randint(2, 4)):
            dur = int(rng.uniform(0.16, 0.26) * RATE)
            f0a, f0b = rng.uniform(95, 140), rng.uniform(95, 140)
            fs = _VOWELS[rng.randrange(len(_VOWELS))]
            burst = rng.random() < 0.5
            coef = []
            for f, bw in zip(fs, (60.0, 90.0, 130.0)):
                r = math.exp(-math.pi * bw / RATE)
                coef.append((2 * r * math.cos(2 * math.pi * f / RATE), -r * r))
            st = [[0.0, 0.0] for _ in coef]
            phase, lp = 0.0, 0.0
            for i in range(dur):
                if t + i >= len(out):
                    break
                f0 = f0a + (f0b - f0a) * i / dur
                phase += f0 / RATE
                src = 0.0
                if phase >= 1.0:
                    phase -= 1.0
                    src = 1.0
                lp = 0.92 * lp + src                # spectral tilt
                v = 0.0
                for (a1, a2), s, g in zip(coef, st, (1.0, 0.7, 0.4)):
                    y = lp + a1 * s[0] + a2 * s[1]
                    s[1], s[0] = s[0], y
                    v += g * y
                env = math.sin(math.pi * i / dur) ** 0.7
                out[t + i] += v * env
            if burst:
                bl = int(0.05 * RATE)
                prev = 0.0
                for i in range(bl):
                    if t - bl + i < 0:
                        continue
                    n = rng.uniform(-1, 1)
                    hp = n - prev
                    prev = n
                    out[t - bl + i] += 6.0 * hp * math.sin(math.pi * i / bl)
            t += dur + int(0.04 * RATE)
        t += int(0.8 * RATE)
    return out


# ------------------------------------------------------------------ level maths

def highpass80(x):
    """The call DSP's own first stage: y = x - x1 + 0.969 y1 (80 Hz at 16 kHz)."""
    a, px, py, y = 0.9690724263, 0.0, 0.0, []
    for v in x:
        py = v - px + a * py
        px = v
        y.append(py)
    return y


def frame_powers(x):
    n = len(x) // FRAME
    return [sum(v * v for v in x[i * FRAME:(i + 1) * FRAME]) / FRAME for i in range(n)]


def active_frames(powers, noise_db):
    """Indices of frames at least ACTIVE_ABOVE_NOISE_DB over the noise floor.
    noise_db None: the median of the quietest 30% of frames, for a recording."""
    if noise_db is None:
        low = sorted(powers)[:max(1, int(len(powers) * 0.3))]
        noise_db = db10(low[len(low) // 2])
    thr = 10 ** ((noise_db + ACTIVE_ABOVE_NOISE_DB) / 10.0)
    return [i for i, p in enumerate(powers) if p >= thr], noise_db


def set_talker_level(speech, talker_dbfs, noise_dbfs):
    """Scale speech so its active-frame level after the 80 Hz high-pass is
    talker_dbfs. Returns the scaled copy."""
    hp = highpass80(speech)
    pw = frame_powers(hp)
    act, _ = active_frames(pw, noise_dbfs)
    if not act:
        raise ValueError("no active speech frames at that noise floor")
    level = db10(sum(pw[i] for i in act) / len(act))
    g = 10 ** ((talker_dbfs - level) / 20.0)
    # Choosing the frames after scaling can move the set; one refinement.
    sc = [v * g for v in speech]
    pw = frame_powers(highpass80(sc))
    act, _ = active_frames(pw, noise_dbfs)
    level = db10(sum(pw[i] for i in act) / len(act))
    g2 = 10 ** ((talker_dbfs - level) / 20.0)
    return [v * g2 for v in sc]


def room_noise(n, noise_dbfs, seed):
    """Low-passed (about 1 kHz) Gaussian noise at noise_dbfs RMS."""
    rng = random.Random(seed)
    a, lp, x = math.exp(-2 * math.pi * 1000.0 / RATE), 0.0, []
    for _ in range(n):
        lp = (1 - a) * rng.gauss(0, 1) + a * lp
        x.append(lp)
    p = sum(v * v for v in x) / n
    g = 10 ** (noise_dbfs / 20.0) / math.sqrt(p)
    return [v * g for v in x]


# ----------------------------------------------------------------- capture file

def _planes(x):
    """Three byte-planes (low, mid, high) of signed 24-bit samples."""
    lo, mid, hi = bytearray(len(x)), bytearray(len(x)), bytearray(len(x))
    for i, v in enumerate(x):
        s = int(round(v * 8388608.0))
        s = max(-8388608, min(8388607, s))
        u = s & 0xFFFFFF
        lo[i], mid[i], hi[i] = u & 255, (u >> 8) & 255, u >> 16
    return lo, mid, hi


def build_capture(talker, noise, mic, seconds, lead_s=0.5):
    """8-channel S24_3LE capture: the talker (starting lead_s in) plus noise on
    every capsule channel, silence on channel 7. Returns bytes."""
    n = int(seconds * RATE) // FRAME * FRAME
    sig = [0.0] * n
    start = int(lead_s * RATE)
    for i, v in enumerate(talker[:max(0, n - start)]):
        sig[start + i] = v
    data = bytearray(n * CHANNELS * 3)
    for ch in range(7):
        if ch == mic:
            x = [s + z for s, z in zip(sig, noise[:n])]
        else:
            x = [0.8 * s + z for s, z in zip(sig, noise[:n])]
        lo, mid, hi = _planes(x)
        data[ch * 3 + 0::CHANNELS * 3] = lo
        data[ch * 3 + 1::CHANNELS * 3] = mid
        data[ch * 3 + 2::CHANNELS * 3] = hi
    return bytes(data)


def read_capture_channel(raw, ch):
    """Samples in [-1, 1] of one channel of an 8-channel S24_3LE capture."""
    frames = len(raw) // (CHANNELS * 3)
    off = ch * 3
    out = []
    for i in range(frames):
        b = i * CHANNELS * 3 + off
        v = raw[b] | raw[b + 1] << 8 | raw[b + 2] << 16
        if v >= 0x800000:
            v -= 0x1000000
        out.append(v / 8388608.0)
    return out


def scale_capture(raw, gain_db, channels=range(CHANNELS - 1)):
    """A capture with the capsule channels scaled by gain_db (channel 7 as is)."""
    g = 10 ** (gain_db / 20.0)
    data = bytearray(raw)
    frames = len(raw) // (CHANNELS * 3)
    for ch in channels:
        x = read_capture_channel(raw, ch)
        lo, mid, hi = _planes([v * g for v in x])
        data[ch * 3 + 0::CHANNELS * 3] = lo[:frames]
        data[ch * 3 + 1::CHANNELS * 3] = mid[:frames]
        data[ch * 3 + 2::CHANNELS * 3] = hi[:frames]
    return bytes(data)


# -------------------------------------------------------------------- run + report

def run_dsp(binary, capture, mic, extra_args=(), timeout=300):
    """Run the binary on a capture. Returns (samples, trace rows, stderr text)."""
    with tempfile.TemporaryDirectory(prefix="call-level-", dir=os.environ.get("BISCUIT_TEST_TMP")) as d:
        tp = os.path.join(d, "gain.csv")
        env = dict(os.environ, BISCUIT_CALL_GAIN_TRACE=tp)
        env.pop("BISCUIT_CALL_TRACE", None)
        r = subprocess.run([binary, "--mic", str(mic), "--hardware-reference", *extra_args],
                           input=capture, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           env=env, timeout=timeout)
        if r.returncode != 0:
            raise RuntimeError("biscuit-call-dsp exited %d: %s" % (r.returncode, r.stderr.decode("utf-8", "replace")[-300:]))
        out = array.array("h")
        out.frombytes(r.stdout[:len(r.stdout) // 2 * 2])
        if sys.byteorder != "little":
            out.byteswap()
        rows = []
        with open(tp) as f:
            for line in f:
                p = line.strip().split(",")
                if len(p) == 4:
                    rows.append((int(p[0]), int(p[1]), float(p[2]), float(p[3])))
    return list(out), rows, r.stderr.decode("utf-8", "replace")


def analyse(mic_samples, out, rows, noise_dbfs=None):
    """What was sent, measured over the frames that were active at the capsule."""
    pw_in = frame_powers(highpass80(mic_samples))
    act, noise_db = active_frames(pw_in, noise_dbfs)
    nfr = len(out) // FRAME
    act = [i for i in act if i < nfr]
    pw_out = frame_powers([v / 32768.0 for v in out])
    gains = [r[2] for r in rows]
    final = sorted(gains[-max(1, len(gains) // 5):])[len(gains[-max(1, len(gains) // 5):]) // 2] if gains else 0.0
    settle = next((r[0] for r in rows if r[2] >= final - 1.0), 0)

    def level(sel):
        sel = list(sel)
        return db10(sum(pw_out[i] for i in sel) / len(sel)) if sel else float("nan")

    def level_in(sel):
        sel = list(sel)
        return db10(sum(pw_in[i] for i in sel) / len(sel)) if sel else float("nan")

    third = max(1, len(act) // 3)
    res = {
        "noise_dbfs": noise_db,
        "active_frames": len(act),
        "input_level_dbfs": level_in(act),
        "sent_level_dbfs": level(act),
        "sent_level_settled_dbfs": level(i for i in act if i >= settle),
        "sent_first_third_dbfs": level(act[:third]),
        "sent_last_third_dbfs": level(act[-third:]),
        "peak_dbfs": 20 * math.log10(max(1, max((abs(v) for v in out), default=0)) / 32768.0),
        "peak_abs": max((abs(v) for v in out), default=0),
        "over_ceiling": sum(1 for v in out if abs(v) > CEILING),
        "at_ceiling": sum(1 for v in out if abs(v) >= CEILING),
        "full_scale": sum(1 for v in out if abs(v) >= 32767),
        "agc_start_db": gains[0] if gains else float("nan"),
        "agc_final_db": final,
        "agc_max_db": max(gains) if gains else float("nan"),
        "settle_frame": settle,
        "settle_s": settle * FRAME / RATE,
        "speech_frames_prob50": sum(1 for r in rows if r[1] >= 50),
        "frames_in_agc_range": sum(1 for i in act if pw_in[i] >= 10 ** (AGC_FLOOR_DBFS / 10.0)),
        "rows": len(rows),
        "frames": nfr,
    }
    # Level in two-second bins of wall time, over the active frames in each bin.
    bins, per = [], 2 * RATE // FRAME
    for b in range(0, nfr, per):
        sel = [i for i in act if b <= i < b + per]
        bins.append(level(sel) if len(sel) >= 10 else float("nan"))
    res["sent_by_2s_bin"] = bins
    return res


def profile_args(profile_py):
    """The arguments biscuit-mic-hub.py gives biscuit-call-dsp for the 'open' call
    profile (hub lines 437-441): read from biscuit_call_profile.py, so a change of
    the profile's numbers is what the level test measures."""
    spec = importlib.util.spec_from_file_location("biscuit_call_profile", profile_py)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    args = []
    for key in ("tail", "target_db", "max_gain_db", "rise_db", "fall_db"):
        args += ["--" + key.replace("_", "-"), str(mod.OPEN[key])]
    return args


def measure_talker(binary, talker_dbfs, speech, noise_dbfs=-70.0, mic=6, seconds=12.0,
                   extra_args=(), seed=1):
    """Capture for one talker level, run, analyse."""
    n = int(seconds * RATE)
    noise = room_noise(n, noise_dbfs, seed)
    tk = set_talker_level(speech, talker_dbfs, noise_dbfs)
    cap = build_capture(tk, noise, mic, seconds)
    out, rows, err = run_dsp(binary, cap, mic, extra_args)
    mic_samples = read_capture_channel(cap, mic)
    res = analyse(mic_samples, out, rows, noise_dbfs)
    res["talker_dbfs"] = talker_dbfs
    res["stderr"] = err
    return res


def format_result(r):
    bins = " ".join("%6.1f" % b if b == b else "     -" for b in r["sent_by_2s_bin"])
    return ("talker %6.1f dBFS (in %6.1f)  sent %6.1f  settled %6.1f  first/last third %6.1f/%6.1f  "
            "peak %6.1f dBFS  over-ceiling %d  agc %+5.1f -> %+5.1f dB (settle %.1f s)\n"
            "    sent level per 2 s (active frames): %s"
            % (r.get("talker_dbfs", float("nan")), r["input_level_dbfs"], r["sent_level_dbfs"],
               r["sent_level_settled_dbfs"], r["sent_first_third_dbfs"], r["sent_last_third_dbfs"],
               r["peak_dbfs"], r["over_ceiling"], r["agc_start_db"], r["agc_final_db"], r["settle_s"], bins))


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", required=True, help="built biscuit-call-dsp (see build-call-dsp.sh)")
    ap.add_argument("--speech", help="16-bit mono WAV at 16 or 48 kHz; default is a synthetic signal")
    ap.add_argument("--talker-dbfs", type=float, nargs="*", default=[-45.0, -54.5],
                    help="talker level(s) at the capsule, dBFS; MEASURE.md maps 0.5 m and 2 m to numbers")
    ap.add_argument("--noise-dbfs", type=float, default=-70.0, help="room noise at the capsule")
    ap.add_argument("--seconds", type=float, default=12.0)
    ap.add_argument("--mic", type=int, default=6)
    ap.add_argument("--raw8", help="measure a recorded 8-channel S24_3LE capture instead")
    ap.add_argument("--gain-db", type=float, default=0.0, help="with --raw8: scale the capsules by this")
    ap.add_argument("--profile", help="biscuit_call_profile.py: run with its 'open' profile arguments, as the hub does")
    ap.add_argument("--dsp-args", default="", help="extra biscuit-call-dsp arguments, e.g. '--target-db -18'")
    a = ap.parse_args(argv)
    extra = (profile_args(a.profile) if a.profile else []) + a.dsp_args.split()
    if a.raw8:
        raw = open(a.raw8, "rb").read()
        if a.gain_db:
            raw = scale_capture(raw, a.gain_db)
        out, rows, _ = run_dsp(a.binary, raw, a.mic, extra)
        r = analyse(read_capture_channel(raw, a.mic), out, rows, None)
        r["talker_dbfs"] = r["input_level_dbfs"]
        print(format_result(r))
        return 0
    speech = read_wav_16k(a.speech) if a.speech else synth_speech(a.seconds)
    for t in a.talker_dbfs:
        print(format_result(measure_talker(a.binary, t, speech, a.noise_dbfs, a.mic, a.seconds, extra)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
