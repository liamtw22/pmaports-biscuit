/* Stub of <alsa/asoundlib.h> for the DSP test harness (tools/tests/dsp).
 *
 * It declares only the types, constants and functions that biscuit-dsp.c
 * uses, so that file can be compiled and run on a PC with no ALSA headers.
 * The functions are defined in alsa_stub.c and all fail, so the daemon loop
 * never runs here; the harness uses the file mode (-f), which needs no ALSA.
 * The CS8 loop harness replaces alsa_stub.c with alsa_loop_stub.c.
 */
#ifndef BISCUIT_TEST_ALSA_STUB_H
#define BISCUIT_TEST_ALSA_STUB_H

#include <alloca.h>
#include <stddef.h>

typedef struct snd_pcm snd_pcm_t;
typedef struct snd_pcm_hw_params { int unused; } snd_pcm_hw_params_t;
typedef struct snd_pcm_sw_params { int unused; } snd_pcm_sw_params_t;
typedef unsigned long snd_pcm_uframes_t;
typedef long snd_pcm_sframes_t;

typedef enum {
	SND_PCM_STREAM_PLAYBACK = 0,
	SND_PCM_STREAM_CAPTURE = 1
} snd_pcm_stream_t;
typedef enum { SND_PCM_ACCESS_RW_INTERLEAVED = 3 } snd_pcm_access_t;
typedef enum { SND_PCM_FORMAT_S16_LE = 2 } snd_pcm_format_t;

#define snd_pcm_hw_params_alloca(ptr) \
	do { *(ptr) = (snd_pcm_hw_params_t *)alloca(sizeof(snd_pcm_hw_params_t)); } while (0)
#define snd_pcm_sw_params_alloca(ptr) \
	do { *(ptr) = (snd_pcm_sw_params_t *)alloca(sizeof(snd_pcm_sw_params_t)); } while (0)

const char *snd_strerror(int errnum);
int snd_pcm_open(snd_pcm_t **pcm, const char *name, snd_pcm_stream_t stream, int mode);
int snd_pcm_close(snd_pcm_t *pcm);
snd_pcm_sframes_t snd_pcm_readi(snd_pcm_t *pcm, void *buffer, snd_pcm_uframes_t size);
snd_pcm_sframes_t snd_pcm_writei(snd_pcm_t *pcm, const void *buffer, snd_pcm_uframes_t size);
int snd_pcm_recover(snd_pcm_t *pcm, int err, int silent);
int snd_pcm_hw_params_any(snd_pcm_t *pcm, snd_pcm_hw_params_t *params);
int snd_pcm_hw_params_set_access(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, snd_pcm_access_t access);
int snd_pcm_hw_params_set_format(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, snd_pcm_format_t format);
int snd_pcm_hw_params_set_channels(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, unsigned int val);
int snd_pcm_hw_params_set_rate_near(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, unsigned int *val, int *dir);
int snd_pcm_hw_params_set_period_size_near(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, snd_pcm_uframes_t *val, int *dir);
int snd_pcm_hw_params_set_periods_near(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, unsigned int *val, int *dir);
int snd_pcm_hw_params(snd_pcm_t *pcm, snd_pcm_hw_params_t *params);
int snd_pcm_hw_params_get_buffer_size(const snd_pcm_hw_params_t *params, snd_pcm_uframes_t *val);
int snd_pcm_hw_params_get_period_size(const snd_pcm_hw_params_t *params, snd_pcm_uframes_t *frames, int *dir);
int snd_pcm_sw_params_current(snd_pcm_t *pcm, snd_pcm_sw_params_t *params);
int snd_pcm_sw_params_set_start_threshold(snd_pcm_t *pcm, snd_pcm_sw_params_t *params, snd_pcm_uframes_t val);
int snd_pcm_sw_params_set_avail_min(snd_pcm_t *pcm, snd_pcm_sw_params_t *params, snd_pcm_uframes_t val);
int snd_pcm_sw_params(snd_pcm_t *pcm, snd_pcm_sw_params_t *params);

#endif
