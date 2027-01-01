Third-party licences: TensorFlow Lite runtime (/usr/lib/biscuit-tflite)
=======================================================================

These libraries are the TensorFlow Lite 2.22.0 C API, built by this project
for aarch64 musl because the wake-word packages only ship an x86-64/aarch64
glibc build. None of the code in these libraries was written by this project,
and none of it comes from Amazon. Every component below is unmodified upstream
source at the version or commit that TensorFlow 2.22.0's CMake build pins. The
one exception is a build fix in flatbuffers, described under "How it was built".

Component      Version (commit or tag)                    Licence          Compiled into                          Licence text
-------------  -----------------------------------------  ---------------  -------------------------------------  -------------------------------
TensorFlow     v2.22.0 (b3c3b32d1f3d78ea64e375cf9cd344119e5a4120)
                                                          Apache-2.0       libtensorflowlite_c.so,                tensorflow/LICENSE
                                                                           libtensorflow-lite.so
Abseil         tag 20260526.0                             Apache-2.0       libabsl_*.so                           abseil-cpp/LICENSE
Eigen          ea13a98decd497a8c5588fb5de71b57bcf10d864   MPL-2.0          libtensorflow-lite.so (header-only)    eigen/COPYING.MPL2, COPYING.README
ruy            3286a34cc8de6149ac6844107dfdffac91531e72   Apache-2.0       libtensorflow-lite.so                  ruy/LICENSE
gemmlowp       16e8662c34917be0065110bfcd9cc27d30f52fdf   Apache-2.0       libtensorflow-lite.so                  gemmlowp/LICENSE
flatbuffers    tag v25.9.23                               Apache-2.0       libtensorflow-lite.so                  flatbuffers/LICENSE
ml_dtypes      00d98cd92ade342fef589c0470379abb27baebe9   Apache-2.0       libtensorflow-lite.so (header-only)    ml_dtypes/LICENSE
farmhash       0d859a811870d10f53a594927d0d0b97573ad06d   MIT              libfarmhash.so                         farmhash/COPYING
fft2d (Ooura)  OouraFFT v1.0, TensorFlow's mirror         Ooura's licence  libfft2d_fftsg.so,                     fft2d/readme.txt, readme2d.txt
                                                                           libfft2d_fftsg2d.so
cpuinfo        8ce83db858065145192c97af90cb668ad72a12e9   BSD-2-Clause     libcpuinfo.so                          cpuinfo/LICENSE

The commit that each tag resolved to in this build is recorded in
BUILD-COMMITS.txt, which the project keeps with the build record.

Not included, although TensorFlow Lite can use them:
- XNNPACK, pthreadpool, FXdiv and FP16: the build sets
  TFLITE_ENABLE_XNNPACK=OFF; the libraries carry no xnn_* code and no
  libpthreadpool.so is built.
- NEON_2_SSE, OpenCL/Vulkan/GL headers: only used by x86, the GPU delegate or
  NNAPI, none of which this build enables.
- protobuf: the configure step downloads it, but nothing built links it.

Eigen is under the MPL-2.0. Its source, unmodified, is at
  https://gitlab.com/libeigen/eigen/-/tree/ea13a98decd497a8c5588fb5de71b57bcf10d864
TensorFlow Lite defines EIGEN_MPL2_ONLY, so none of Eigen's LGPL-licensed code
is compiled in.

The libraries link dynamically against the system's musl, libstdc++ and
libgcc. Those come from the distribution's own packages and are not shipped
here. The libraries find each other through RUNPATH $ORIGIN.

How it was built
----------------
All steps ran in a postmarketOS/Alpine aarch64 build chroot (pmbootstrap, under
qemu), with the chroot's GCC, on 2026-12-18:

  apk add cmake g++ make git python3 linux-headers tar binutils ca-certificates wget
  (fetch https://github.com/tensorflow/tensorflow/archive/refs/tags/v2.22.0.tar.gz,
   checked against the tag's commit with git get-tar-commit-id)
  cmake tensorflow-2.22.0/tensorflow/lite/c -DTENSORFLOW_SOURCE_DIR=tensorflow-2.22.0 \
        -DCMAKE_BUILD_TYPE=Release -DTFLITE_ENABLE_XNNPACK=OFF \
        -DTFLITE_ENABLE_RUY=ON -DTFLITE_ENABLE_GPU=OFF -DBUILD_SHARED_LIBS=ON \
        -DCMAKE_INSTALL_RPATH='$ORIGIN' -DCMAKE_BUILD_WITH_INSTALL_RPATH=ON
  make tensorflowlite_c

musl has no strtoll_l or strtoull_l, and flatbuffers uses those
locale-independent calls whenever _XOPEN_VERSION >= 700, which musl sets. After
configure, one line in flatbuffers/include/flatbuffers/base.h was changed in
the build tree (every copy of the header):

  #define FLATBUFFERS_LOCALE_INDEPENDENT 1   ->   #define FLATBUFFERS_LOCALE_INDEPENDENT 0

TENSORFLOW_SOURCE_DIR must be given: without it v2.22.0's CMake fetches
TensorFlow v2.21.0-rc0 from git.

The OouraFFT v1.0 archive that TensorFlow fetches is
  https://storage.googleapis.com/mirror.tensorflow.org/github.com/petewarden/OouraFFT/archive/v1.0.tar.gz
  sha256 5f4dabc2ae21e1f537425d58a49cdca1c49ea11db0d6271e2a4b27e9697548eb

The tarball holds the .so files from that build tree, plus this directory.
The licence texts were taken from each component's source folder in the build
tree.
