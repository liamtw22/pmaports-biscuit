#!/usr/bin/env python3
"""Loopback test of the BUILT Sendspin bundle, for the aarch64 chroot.

NOT RUN on the PC that wrote it: it needs the bundle's own Python with
aiosendspin 10.2.2, PyAV (built against the system FFmpeg), numpy and
cryptography, which only the built bundle has. The VM engineer runs it after
build-sendspin-venv.sh (or, for the finished package, on the device):

    /usr/lib/sendspin/bin/python3 -I loopback_chroot.py

In the build chroot, before packaging, the venv is where build-sendspin-venv.sh
made it, and the patches are not applied there yet: apply them to a copy, or run
this on the installed package. SENDSPIN_SITE=<site-packages folder> says where
the patched files and biscuit_sendspin_viz.py are.

What it does, and nothing else: no sound device, no network beyond 127.0.0.1.

  1. Starts an aiosendspin server (strict: allow_noncompliant_clients=False)
     on the loopback interface, and approves the client as a trusted guest,
     which is what Music Assistant does for the Echo (its unpaired access is on).
  2. Connects a client that declares its roles, visualizer support and
     visualizer state EXACTLY as the patched daemon does: those three
     expressions are read out of the installed sendspin/daemon/daemon.py
     (_create_client) and evaluated, so a change in the daemon is a change
     here. The player support is FLAC and PCM at 48 kHz, 16 bit, stereo.
  3. Streams about four seconds of a generated 440 Hz tone and checks what
     the client receives: the stream/start (player FLAC, visualizer types and
     12 spectrum bins), the audio (decoded with the bundle's own PyAV; the
     tone must come out at 440 Hz), and the visualizer frames (loudness and
     12-bin spectrum, in range, a tone sits in a low bin).
  4. biscuit_sendspin_viz (the light ring's module) is attached to that
     client as the daemon attaches it; afterwards its state must show the
     fields it saw and the 36-byte ring frame must have been written (to a
     temp folder, not /run).

Exit status 0: every check passed. Any failure prints one line starting
"FAIL:" to stderr and exits 1.
"""

import ast
import asyncio
import base64
import importlib.metadata
import math
import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

SITE = Path(os.environ.get("SENDSPIN_SITE", "/usr/lib/sendspin/lib/python3.15/site-packages"))
TONE_HZ = 440
SECONDS = 4
RATE = 48000
EXPECTED_AIOSENDSPIN = "10.2.2"
# PyAV built from source against Alpine's FFmpeg 9 (libavcodec major 63), see
# build-sendspin-venv.sh; 19.0.2 from 22 November to 18 December 2026, and
# 18.1.0 on FFmpeg 8 (major 62) before.
EXPECTED_AV = "19.1.0"
EXPECTED_LIBAVCODEC_MAJOR = 63


def fail(message):
    print("FAIL: %s" % message, file=sys.stderr)
    sys.exit(1)


def ok(message):
    print("ok: %s" % message, flush=True)


def check(condition, message):
    if not condition:
        fail(message)


def daemon_declarations(daemon_py):
    """The source text of the roles, visualizer_support and visualizer_state the
    patched daemon passes to SendspinClient, read from its _create_client."""
    tree = ast.parse(Path(daemon_py).read_text(encoding="utf-8"))
    func = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_create_client":
            func = node
    check(func is not None, "no _create_client in %s" % daemon_py)
    roles = call = None
    for node in ast.walk(func):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "client_roles" for t in node.targets):
            roles = node.value
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "SendspinClient":
            call = node
    check(roles is not None and call is not None, "the daemon's client roles or SendspinClient call not found")
    keywords = {kw.arg: kw.value for kw in call.keywords}
    for name in ("visualizer_support", "visualizer_state"):
        check(name in keywords, "the patched daemon does not pass %s: the visualizer patch is not applied" % name)
    return (ast.unparse(roles), ast.unparse(keywords["visualizer_support"]),
            ast.unparse(keywords["visualizer_state"]))


def tone(seconds):
    """Interleaved little-endian 16-bit stereo sine, as bytes."""
    import numpy as np
    n = int(RATE * seconds)
    samples = (12000 * np.sin(2 * math.pi * TONE_HZ * np.arange(n) / RATE)).astype("<i2")
    return np.repeat(samples, 2).tobytes()


async def main():
    check(SITE.is_dir(), "no site-packages at %s (set SENDSPIN_SITE)" % SITE)
    sys.path.insert(0, str(SITE))

    version = importlib.metadata.version("aiosendspin")
    check(version == EXPECTED_AIOSENDSPIN, "aiosendspin is %s, not %s" % (version, EXPECTED_AIOSENDSPIN))
    ok("aiosendspin %s; sendspin %s" % (version, importlib.metadata.version("sendspin")))

    import av
    import numpy as np
    from aiohttp import web
    from aiosendspin.audio.codecs import create_decoder
    from aiosendspin.client import SendspinClient
    from aiosendspin.models.player import ClientHelloPlayerSupport, SupportedAudioFormat
    from aiosendspin.models.types import AudioCodec, PlayerCommand, Roles
    from aiosendspin.models.visualizer import (
        ClientHelloVisualizerSpectrum,
        ClientHelloVisualizerSupport,
        VisualizerStatePayload,
    )
    from aiosendspin.noise.keys import Identity
    from aiosendspin.noise.trust_store import InMemoryClientPairingStore, InMemoryServerPairingStore
    from aiosendspin.server.audio import AudioFormat
    from aiosendspin.server.server import SendspinServer

    check(importlib.metadata.version("av") == EXPECTED_AV,
          "av is %s, not %s" % (importlib.metadata.version("av"), EXPECTED_AV))
    avcodec = av.library_versions["libavcodec"]
    check(avcodec[0] == EXPECTED_LIBAVCODEC_MAJOR,
          "av runs on libavcodec %s, not major %d" % (avcodec, EXPECTED_LIBAVCODEC_MAJOR))
    ok("av %s on libavcodec %s (FFmpeg %s)" % (EXPECTED_AV, ".".join(map(str, avcodec)), av.ffmpeg_version_info))

    # Both directions of both codecs the player uses, the way aiosendspin asks av.
    for name, mode in (("flac", "r"), ("flac", "w"), ("libopus", "r"), ("libopus", "w")):
        try:
            av.codec.Codec(name, mode)
        except Exception as err:  # noqa: BLE001
            fail("av has no %s codec for %r: %s" % (name, mode, err))
    ok("av has flac and libopus, both directions")

    # What the daemon declares, read from the installed, patched file.
    roles_src, support_src, state_src = daemon_declarations(SITE / "sendspin/daemon/daemon.py")
    names = {"Roles": Roles, "ClientHelloVisualizerSupport": ClientHelloVisualizerSupport,
             "VisualizerStatePayload": VisualizerStatePayload,
             "ClientHelloVisualizerSpectrum": ClientHelloVisualizerSpectrum}
    roles = eval(roles_src, {"__builtins__": {}}, names)  # noqa: S307 - our own installed file
    support = eval(support_src, {"__builtins__": {}}, names)  # noqa: S307
    state = eval(state_src, {"__builtins__": {}}, names)  # noqa: S307
    wanted = {Roles.PLAYER, Roles.COLOR, Roles.VISUALIZER, Roles.METADATA, Roles.CONTROLLER}
    check(set(roles) == wanted, "the daemon declares roles %s" % [r.value for r in roles])
    ok("daemon roles: %s" % ", ".join(r.value for r in roles))
    ok("daemon visualizer state: types=%s rate_max=%s spectrum=%s"
       % (state.types, state.rate_max, state.spectrum))

    loop = asyncio.get_running_loop()
    server = SendspinServer(loop=loop, identity=Identity.generate(), server_name="loopback",
                            pairing_store=InMemoryServerPairingStore(),
                            allow_noncompliant_clients=False)
    app = web.Application()
    app.router.add_get(SendspinServer.API_PATH, server.on_client_connect)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # noqa: SLF001
    url = "ws://127.0.0.1:%d%s" % (port, SendspinServer.API_PATH)
    ok("server on %s" % url)

    identity = Identity.generate()
    await server.trust_unpaired(identity.peer_id)
    store = InMemoryClientPairingStore()
    store_config = await store.get_pairing_config()
    await store.store_pairing_config(replace(store_config, unpaired_access_enabled=True))

    client = SendspinClient(
        identity=identity,
        client_name="loopback-echo",
        roles=roles,
        pairing_store=store,
        visualizer_support=support,
        visualizer_state=state,
        player_support=ClientHelloPlayerSupport(
            supported_formats=[
                SupportedAudioFormat(codec=AudioCodec.FLAC, channels=2, sample_rate=RATE, bit_depth=16),
                SupportedAudioFormat(codec=AudioCodec.PCM, channels=2, sample_rate=RATE, bit_depth=16),
            ],
            buffer_capacity=32_000_000,
        ),
        state_supported_commands=[PlayerCommand.VOLUME, PlayerCommand.MUTE, PlayerCommand.SET_OUTPUT_DELAY],
        initial_volume=50,
        initial_muted=False,
    )

    starts, chunks, frames = [], [], []
    client.add_stream_start_listener(starts.append)
    client.add_audio_chunk_listener(lambda ts, data, fmt, ahead: chunks.append((ts, bytes(data), fmt)))
    client.add_visualizer_listener(frames.extend)

    # The light ring's module, attached as the daemon attaches it, writing to a temp folder.
    import biscuit_sendspin_viz as viz
    ring_dir = tempfile.mkdtemp(prefix="loopback-ring-")
    viz.RUN_DIR = ring_dir
    viz.LIVE = os.path.join(ring_dir, "live")
    viz._CONF_FILES = ()  # noqa: SLF001 - the owner's option files are not this test's business
    viz.attach(client)

    try:
        await client.connect(url)
        check(client.connected, "the client did not connect")
        ok("connected")

        server_client = None
        for _ in range(500):
            server_client = server.get_client(identity.peer_id)
            if server_client is not None and server_client.is_connected and \
                    any("player" in str(r) for r in server_client.active_roles):
                break
            await asyncio.sleep(0.01)
        check(server_client is not None and server_client.is_connected, "the server never saw the client")
        granted = sorted(str(getattr(r, "value", r)) for r in server_client.active_roles)
        ok("roles the server activated: %s" % granted)
        check(any("player" in r for r in granted), "the player role was not activated for the guest")
        check(any("visualizer" in r for r in granted), "the visualizer role was not activated")

        pcm = tone(SECONDS)
        step = RATE // 10 * 4        # 100 ms of 16-bit stereo
        stream = server_client.group.start_stream()
        fmt = AudioFormat(sample_rate=RATE, bit_depth=16, channels=2)
        for offset in range(0, len(pcm), step):
            stream.prepare_audio(pcm[offset:offset + step], fmt)
            await stream.commit_audio()
            await stream.sleep_to_limit_buffer(1_500_000)
        await asyncio.sleep(2.0)
        stream.stop()
        await asyncio.sleep(0.3)
    finally:
        await client.disconnect()
        await runner.cleanup()
        await server.close()

    # --- what arrived ---
    player_starts = [m.payload.player for m in starts if m.payload.player is not None]
    check(player_starts, "no stream/start with a player object")
    check(player_starts[0].codec == AudioCodec.FLAC, "the stream is %s, not FLAC" % player_starts[0].codec)
    check(player_starts[0].sample_rate == RATE and player_starts[0].channels == 2,
          "stream format %s Hz, %s channels" % (player_starts[0].sample_rate, player_starts[0].channels))
    vis_starts = [m.payload.visualizer for m in starts if m.payload.visualizer is not None]
    check(vis_starts, "no stream/start with a visualizer object: the stream configuration "
                      "in client/state was not applied")
    config = vis_starts[-1]
    check("loudness" in config.types and "spectrum" in config.types, "negotiated types %s" % (config.types,))
    check(config.spectrum is not None and config.spectrum.n_disp_bins == 12,
          "negotiated spectrum %s" % (config.spectrum,))
    check(config.rate_max == 30, "negotiated rate_max %s" % config.rate_max)
    ok("stream/start: FLAC %d Hz stereo; visualizer types=%s rate_max=%s bins=%s"
       % (RATE, config.types, config.rate_max, config.spectrum.n_disp_bins))

    check(len(chunks) >= 20, "only %d audio chunks arrived" % len(chunks))
    header = chunks[0][2].codec_header
    if not header and player_starts[0].codec_header:
        header = base64.b64decode(player_starts[0].codec_header)
    decoder = create_decoder("flac", sample_rate=RATE, bit_depth=16, channels=2, codec_header=header)
    decoded = b"".join(decoder.decode(data) for _, data, _ in chunks)
    check(len(decoded) >= RATE * 4, "decoded only %d bytes of PCM (at least one second expected)" % len(decoded))
    left = np.frombuffer(decoded, dtype="<i2")[0::2].astype("float64")[:RATE * 2]
    spectrum = np.abs(np.fft.rfft(left * np.hanning(len(left))))
    peak_hz = int(np.argmax(spectrum)) * RATE / len(left)
    check(abs(peak_hz - TONE_HZ) <= 5, "the decoded tone is at %.1f Hz, not %d" % (peak_hz, TONE_HZ))
    ok("%d chunks decoded to %d bytes of PCM; tone at %.1f Hz" % (len(chunks), len(decoded), peak_hz))

    loud = [f.loudness for f in frames if f.loudness is not None]
    bins = [f.spectrum for f in frames if f.spectrum is not None]
    check(len(loud) >= 10, "only %d loudness frames" % len(loud))
    check(len(bins) >= 10, "only %d spectrum frames" % len(bins))
    check(all(0 <= v <= 65535 for v in loud), "a loudness value is out of range")
    check(all(len(b) == 12 and all(0 <= v <= 65535 for v in b) for b in bins),
          "a spectrum frame is not 12 values in 0..65535")
    check(max(loud) > 0, "every loudness value is zero for a tone")
    mean = np.mean(np.array(bins, dtype="float64"), axis=0)
    check(mean.max() > 0 and int(np.argmax(mean)) <= 5,
          "a %d Hz tone should sit in a low band; mean spectrum %s" % (TONE_HZ, [int(v) for v in mean]))
    ok("visualizer frames: %d loudness, %d spectrum, %d f_peak, %d peak, %d beat; mean spectrum %s"
       % (len(loud), len(bins), sum(f.f_peak_freq is not None for f in frames),
          sum(f.peak_strength is not None for f in frames),
          sum(f.is_downbeat is not None for f in frames), [int(v) for v in mean]))

    # The ring module saw the same frames.
    for field in ("loudness", "spectrum"):
        check(field in viz._S.seen, "biscuit_sendspin_viz never saw a %s frame" % field)  # noqa: SLF001
    live = Path(viz.LIVE)
    check(live.exists() and live.stat().st_size == 36, "the ring frame was not written (12 x RGB = 36 bytes)")
    check(any(live.read_bytes()), "the ring frame is all black")
    ok("biscuit_sendspin_viz: saw %s; ring frame %s" % (sorted(viz._S.seen), live.read_bytes().hex()))  # noqa: SLF001
    print("PASS: loopback test")


if __name__ == "__main__":
    try:
        asyncio.run(asyncio.wait_for(main(), timeout=90))
    except SystemExit:
        raise
    except asyncio.TimeoutError:
        fail("timed out after 90 s")
    except Exception as err:  # noqa: BLE001 - any failure is reported as one line, with the traceback after it
        import traceback
        traceback.print_exc()
        fail("%s: %s" % (type(err).__name__, err))
