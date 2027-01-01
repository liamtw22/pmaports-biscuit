/* Definitions for the stub <alsa/asoundlib.h>: every call fails with -1.
 * Only the file mode of biscuit-dsp (-f) is exercised with this one. */
#include <alsa/asoundlib.h>

const char *snd_strerror(int errnum) { (void)errnum; return "stub"; }
int snd_pcm_open(snd_pcm_t **pcm, const char *name, snd_pcm_stream_t stream, int mode)
{ (void)pcm; (void)name; (void)stream; (void)mode; return -1; }
int snd_pcm_close(snd_pcm_t *pcm) { (void)pcm; return -1; }
snd_pcm_sframes_t snd_pcm_readi(snd_pcm_t *pcm, void *buffer, snd_pcm_uframes_t size)
{ (void)pcm; (void)buffer; (void)size; return -1; }
snd_pcm_sframes_t snd_pcm_writei(snd_pcm_t *pcm, const void *buffer, snd_pcm_uframes_t size)
{ (void)pcm; (void)buffer; (void)size; return -1; }
int snd_pcm_recover(snd_pcm_t *pcm, int err, int silent)
{ (void)pcm; (void)err; (void)silent; return -1; }
int snd_pcm_hw_params_any(snd_pcm_t *pcm, snd_pcm_hw_params_t *params)
{ (void)pcm; (void)params; return -1; }
int snd_pcm_hw_params_set_access(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, snd_pcm_access_t access)
{ (void)pcm; (void)params; (void)access; return -1; }
int snd_pcm_hw_params_set_format(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, snd_pcm_format_t format)
{ (void)pcm; (void)params; (void)format; return -1; }
int snd_pcm_hw_params_set_channels(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, unsigned int val)
{ (void)pcm; (void)params; (void)val; return -1; }
int snd_pcm_hw_params_set_rate_near(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, unsigned int *val, int *dir)
{ (void)pcm; (void)params; (void)val; (void)dir; return -1; }
int snd_pcm_hw_params_set_period_size_near(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, snd_pcm_uframes_t *val, int *dir)
{ (void)pcm; (void)params; (void)val; (void)dir; return -1; }
int snd_pcm_hw_params_set_periods_near(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, unsigned int *val, int *dir)
{ (void)pcm; (void)params; (void)val; (void)dir; return -1; }
int snd_pcm_hw_params(snd_pcm_t *pcm, snd_pcm_hw_params_t *params)
{ (void)pcm; (void)params; return -1; }
int snd_pcm_hw_params_get_buffer_size(const snd_pcm_hw_params_t *params, snd_pcm_uframes_t *val)
{ (void)params; (void)val; return -1; }
int snd_pcm_hw_params_get_period_size(const snd_pcm_hw_params_t *params, snd_pcm_uframes_t *frames, int *dir)
{ (void)params; (void)frames; (void)dir; return -1; }
int snd_pcm_sw_params_current(snd_pcm_t *pcm, snd_pcm_sw_params_t *params)
{ (void)pcm; (void)params; return -1; }
int snd_pcm_sw_params_set_start_threshold(snd_pcm_t *pcm, snd_pcm_sw_params_t *params, snd_pcm_uframes_t val)
{ (void)pcm; (void)params; (void)val; return -1; }
int snd_pcm_sw_params_set_avail_min(snd_pcm_t *pcm, snd_pcm_sw_params_t *params, snd_pcm_uframes_t val)
{ (void)pcm; (void)params; (void)val; return -1; }
int snd_pcm_sw_params(snd_pcm_t *pcm, snd_pcm_sw_params_t *params)
{ (void)pcm; (void)params; return -1; }
