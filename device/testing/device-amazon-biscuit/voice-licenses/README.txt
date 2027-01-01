Third-party licences: voice assistant bundle (/usr/lib/linux-voice-assistant)
============================================================================

This virtualenv holds Linux Voice Assistant and the Python packages it needs.
Most packages ship their own licence inside their *.dist-info directory under
lib/python3.15/site-packages, and those files are the authority for them.
This directory adds the licence texts that the bundle was missing.

1. webrtc_noise_gain 1.3.0 (site-packages/webrtc_noise_gain)
------------------------------------------------------------
Source:  the source distribution webrtc_noise_gain-1.3.0.tar.gz from PyPI
         (sha256 67c96337db3b074a7a5dce0936c98a93886f22a0724e4387198ae86f31914643);
         upstream is https://github.com/OHF-Voice/webrtc-noise-gain, release
         v1.3.0.
Built:   by build-voice-venv.sh for aarch64 musl. Its wheel tag is
         linux_aarch64, which PyPI does not carry (PyPI has only the source).
Licence: Apache-2.0, as the package metadata declares. Upstream ships no
         licence file, so the text is supplied here as Apache-2.0.txt.

webrtc_noise_gain_cpp.abi3.so also compiles in the components below. Their
texts are those of the same release (the files in the source distribution).

  webrtc-audio-processing (PulseAudio's packaging  BSD-3-Clause, plus    webrtc-audio-processing/COPYING,
  of the WebRTC audio processing module)           a patent grant        webrtc/LICENSE, webrtc/PATENTS, AUTHORS
  Ooura FFT (common_audio/third_party/ooura)       Ooura's licence       webrtc-audio-processing/ooura/LICENSE
  spl_sqrt_floor (Wilco Dijkstra)                  permissive, see file  webrtc-audio-processing/spl_sqrt_floor/LICENSE
  fft (Mark Olesen; modules/third_party/fft)       permissive, see file  webrtc-audio-processing/fft/LICENSE
  pffft (Julien Pommier, from FFTPACK)             FFTPACKv5 (BSD-like)  webrtc-audio-processing/pffft/LICENSE
  rnnoise                                          BSD-3-Clause          webrtc-audio-processing/rnnoise/COPYING
  Abseil 20230125.1                                Apache-2.0            abseil-cpp/LICENSE

Upstream stores the pffft and rnnoise licences base64-encoded. They are
decoded here; the text is otherwise unchanged.

2. libgcc_s, the GCC runtime library (two copies)
-------------------------------------------------
  site-packages/cryptography.libs/libgcc_s-2d945d6c.so.1
      From the cryptography 50.0.2 musllinux_1_2_aarch64 wheel on PyPI, which
      bundles it. Built by "GCC: (Alpine 14.2.0) 14.2.0".
  site-packages/netifaces.libs/libgcc_s-60abea67.so.1
      From the netifaces2 0.0.22 musllinux_1_1_aarch64 wheel on PyPI, which
      bundles it. Built by "GCC: (GNU) 9.2.0".

Both are shipped exactly as they appear in those wheels. libgcc is licensed
under the GNU General Public License version 3 or later, with the GCC Runtime
Library Exception 3.1 (GPL-3.0-or-later WITH GCC-exception-3.1). The texts
are libgcc_s/COPYING3 and libgcc_s/COPYING.RUNTIME.

Corresponding source:
  GCC 14.2.0:  https://ftp.gnu.org/gnu/gcc/gcc-14.2.0/gcc-14.2.0.tar.xz
               plus Alpine's build recipe and patches for gcc 14.2.0, in the
               aports repository, main/gcc, on the 3.21-stable branch:
               https://gitlab.alpinelinux.org/alpine/aports/-/tree/3.21-stable/main/gcc
  GCC 9.2.0:   https://ftp.gnu.org/gnu/gcc/gcc-9.2.0/gcc-9.2.0.tar.xz
The wheels these copies were taken from are:
  https://pypi.org/project/cryptography/50.0.2/
  https://pypi.org/project/netifaces2/0.0.22/
If you cannot get the source from those places, open an issue on the project
repository and it will be provided.

3. TensorFlow Lite copy in site-packages/pymicro_wakeword/lib
-------------------------------------------------------------
pymicro_wakeword/lib holds a second copy of the TensorFlow Lite 2.22.0
aarch64 musl build that is installed in /usr/lib/biscuit-tflite. The files
are byte-identical. The package build replaces pymicro_wakeword's and
pyopen_wakeword's libtensorflowlite_c.so with a link to the
/usr/lib/biscuit-tflite copy. The licences and build notes are in
tensorflow-lite/, which is the same THIRD_PARTY_LICENSES directory that
tflite-aarch64-musl.tar.gz installs in /usr/lib/biscuit-tflite.

4. Removed from this bundle
---------------------------
- The openWakeWord pretrained wake-word models: alexa, hey_jarvis,
  hey_mycroft, hey_rhasspy and ok_nabu, v0.1. Linux Voice Assistant v2.0.0
  ships them in wakewords/internal/openwakeword/ (as <name>_v0.1.json and
  .tflite), which this bundle leaves out, and pyopen_wakeword ships them in
  site-packages/pyopen_wakeword/models/, from which they are deleted.
  openWakeWord licenses its pretrained models under CC BY-NC-SA 4.0
  (non-commercial). Nothing on this device used them: the assistant runs
  microWakeWord models. The microWakeWord models in
  site-packages/wakewords/internal/microwakeword/ and
  site-packages/pymicro_wakeword/models/ remain.
  The five no longer appear in Home Assistant's wake word list. A saved
  preference that names one of them is skipped, and the assistant falls back
  to its default wake word.
- The x86-64 glibc builds of libtensorflowlite_c.so that pymicro_wakeword
  (lib/libtensorflowlite_c.so.glibc) and pyopen_wakeword
  (lib/libtensorflowlite_c.so) ship. They cannot load on this device.

pyopen_wakeword itself (Apache-2.0) is still installed, because Linux Voice
Assistant imports it. So are its two feature-extraction models,
pyopen_wakeword/models/melspectrogram.tflite and embedding_model.tflite. These
are not wake-word models:
- melspectrogram.tflite is a fixed-parameter implementation of torchaudio's
  MelSpectrogram.
- embedding_model.tflite is openWakeWord's re-implementation of Google's
  speech_embedding model, which Google published under Apache-2.0.
Neither is loaded unless an openWakeWord wake word is active, and no
openWakeWord wake word ships in this bundle.

The RECORD files of pyopen_wakeword and pymicro_wakeword still list the
removed files. That only matters to "pip uninstall", which this bundle never
runs.
