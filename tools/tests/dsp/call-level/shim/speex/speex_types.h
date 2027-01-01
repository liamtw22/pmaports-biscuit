/* Stand-in for speex_types.h, which Debian and Ubuntu ship in libspeex-dev, not
 * in libspeexdsp-dev (1.2~rc1.2). The same four typedefs the header gives on
 * Linux, from <stdint.h>. Used only as an extra -I for this test build; the
 * unpacked library is not changed. */
#ifndef SPEEX_TYPES_H
#define SPEEX_TYPES_H
#include <stdint.h>
typedef int16_t spx_int16_t;
typedef uint16_t spx_uint16_t;
typedef int32_t spx_int32_t;
typedef uint32_t spx_uint32_t;
#endif
