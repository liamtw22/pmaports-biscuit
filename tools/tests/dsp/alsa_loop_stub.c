/* Definitions for the stub <alsa/asoundlib.h> that let biscuit-dsp's DAEMON
 * loop run on a PC (CS8): the capture side reads a file, the playback side
 * appends to a file, and the clock is fake.
 *
 * Replaces alsa_stub.c (build.sh: STUB_C=alsa_loop_stub.c, and EXTRA with
 * -DNOW_HOOK=loop_now so now_monotonic() reads the fake clock).
 *
 * Settings, all from the environment:
 *   LOOP_IN         raw stereo S16 48 kHz file read PERIOD frames at a time;
 *                   at its end SIGTERM is raised, which stops the loop
 *   LOOP_OUT        file the playback side appends every written frame to
 *   LOOP_STATS      file written at exit: attempts to open the playback
 *                   side, opens, closes, frames written, periods read, and
 *                   the fake time (seconds from 0) of every open and close
 *   LOOP_FIFO       biscuit-dsp's control FIFO (for LOOP_CMDS)
 *   LOOP_CMDS       "N:word;N:word": word is written to the FIFO as the
 *                   N-th period (from 0) is read, so the loop sees it before
 *                   period N+1
 *   LOOP_EIO        "A:B": writes made while periods A..B-1 are being read
 *                   fail with -EIO
 *   LOOP_OPEN_FAIL  seconds of fake time (from 0) during which the playback
 *                   open fails with -EBUSY
 * The fake clock starts at 1000 s and moves PERIOD/48000 s with every period
 * read; nothing else moves it.
 */
#include <alsa/asoundlib.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define LOOP_RATE 48000.0
#define MAX_OPENS 4096

struct snd_pcm { int playback; };

static long reads, opens, closes, attempts, frames_out;
static double open_at[MAX_OPENS], close_at[MAX_OPENS];
static FILE *infile, *outfile, *fifo;
static int started, cmd_next;
static long eio_from = -1, eio_to = -1;
static double open_fail_s;

double loop_now(void) { return 1000.0 + reads * 256.0 / LOOP_RATE; }

static void stats(void)
{
	const char *path = getenv("LOOP_STATS");
	FILE *f = path ? fopen(path, "w") : NULL;
	if (!f)
		return;
	fprintf(f, "attempts %ld\nopens %ld\ncloses %ld\nframes %ld\nreads %ld\n",
		attempts, opens, closes, frames_out, reads);
	for (long i = 0; i < opens && i < MAX_OPENS; i++)
		fprintf(f, "open_at %.3f\n", open_at[i] - 1000.0);
	for (long i = 0; i < closes && i < MAX_OPENS; i++)
		fprintf(f, "close_at %.3f\n", close_at[i] - 1000.0);
	fclose(f);
}

static void start(void)
{
	const char *s;
	started = 1;
	atexit(stats);
	if ((s = getenv("LOOP_IN")))
		infile = fopen(s, "rb");
	if ((s = getenv("LOOP_OUT")))
		outfile = fopen(s, "ab");
	if ((s = getenv("LOOP_EIO")))
		sscanf(s, "%ld:%ld", &eio_from, &eio_to);
	if ((s = getenv("LOOP_OPEN_FAIL")))
		open_fail_s = atof(s);
}

/* The N-th command of LOOP_CMDS, if its period has come. */
static void run_commands(void)
{
	const char *s = getenv("LOOP_CMDS"), *fp = getenv("LOOP_FIFO");
	if (!s || !fp)
		return;
	if (!fifo)
		fifo = fopen(fp, "r+");
	if (!fifo)
		return;
	int i = 0;
	for (const char *p = s; *p; ) {
		long at = atol(p);
		const char *c = strchr(p, ':');
		if (!c)
			break;
		c++;
		const char *e = strchr(c, ';');
		size_t n = e ? (size_t)(e - c) : strlen(c);
		if (i >= cmd_next && at == reads) {
			fprintf(fifo, "%.*s\n", (int)n, c);
			fflush(fifo);
			cmd_next = i + 1;
		}
		i++;
		if (!e)
			break;
		p = e + 1;
	}
}

const char *snd_strerror(int errnum) { (void)errnum; return "stub"; }

int snd_pcm_open(snd_pcm_t **pcm, const char *name, snd_pcm_stream_t stream, int mode)
{
	(void)name; (void)mode;
	if (!started)
		start();
	if (stream == SND_PCM_STREAM_PLAYBACK) {
		attempts++;
		if (loop_now() - 1000.0 < open_fail_s)
			return -EBUSY;
		if (opens < MAX_OPENS)
			open_at[opens] = loop_now();
		opens++;
	}
	*pcm = calloc(1, sizeof **pcm);
	(*pcm)->playback = stream == SND_PCM_STREAM_PLAYBACK;
	return 0;
}

int snd_pcm_close(snd_pcm_t *pcm)
{
	if (pcm->playback) {
		if (closes < MAX_OPENS)
			close_at[closes] = loop_now();
		closes++;
	}
	free(pcm);
	return 0;
}

snd_pcm_sframes_t snd_pcm_readi(snd_pcm_t *pcm, void *buffer, snd_pcm_uframes_t size)
{
	(void)pcm;
	run_commands();
	size_t got = infile ? fread(buffer, 4, size, infile) : 0;
	if (got == 0) {
		raise(SIGTERM);
		return 0;
	}
	reads++;
	return (snd_pcm_sframes_t)got;
}

snd_pcm_sframes_t snd_pcm_writei(snd_pcm_t *pcm, const void *buffer, snd_pcm_uframes_t size)
{
	(void)pcm;
	if (eio_from >= 0 && reads >= eio_from && reads < eio_to)
		return -EIO;
	if (outfile)
		fwrite(buffer, 4, size, outfile);
	frames_out += (long)size;
	return (snd_pcm_sframes_t)size;
}

int snd_pcm_recover(snd_pcm_t *pcm, int err, int silent)
{ (void)pcm; (void)err; (void)silent; return 0; }
int snd_pcm_hw_params_any(snd_pcm_t *pcm, snd_pcm_hw_params_t *params)
{ (void)pcm; (void)params; return 0; }
int snd_pcm_hw_params_set_access(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, snd_pcm_access_t access)
{ (void)pcm; (void)params; (void)access; return 0; }
int snd_pcm_hw_params_set_format(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, snd_pcm_format_t format)
{ (void)pcm; (void)params; (void)format; return 0; }
int snd_pcm_hw_params_set_channels(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, unsigned int val)
{ (void)pcm; (void)params; (void)val; return 0; }
int snd_pcm_hw_params_set_rate_near(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, unsigned int *val, int *dir)
{ (void)pcm; (void)params; (void)val; (void)dir; return 0; }
int snd_pcm_hw_params_set_period_size_near(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, snd_pcm_uframes_t *val, int *dir)
{ (void)pcm; (void)params; (void)val; (void)dir; return 0; }
int snd_pcm_hw_params_set_periods_near(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, unsigned int *val, int *dir)
{ (void)pcm; (void)params; (void)val; (void)dir; return 0; }
int snd_pcm_hw_params(snd_pcm_t *pcm, snd_pcm_hw_params_t *params)
{ (void)pcm; (void)params; return 0; }
int snd_pcm_hw_params_get_buffer_size(const snd_pcm_hw_params_t *params, snd_pcm_uframes_t *val)
{ (void)params; *val = 2048; return 0; }
int snd_pcm_hw_params_get_period_size(const snd_pcm_hw_params_t *params, snd_pcm_uframes_t *frames, int *dir)
{ (void)params; (void)dir; *frames = 256; return 0; }
int snd_pcm_sw_params_current(snd_pcm_t *pcm, snd_pcm_sw_params_t *params)
{ (void)pcm; (void)params; return 0; }
int snd_pcm_sw_params_set_start_threshold(snd_pcm_t *pcm, snd_pcm_sw_params_t *params, snd_pcm_uframes_t val)
{ (void)pcm; (void)params; (void)val; return 0; }
int snd_pcm_sw_params_set_avail_min(snd_pcm_t *pcm, snd_pcm_sw_params_t *params, snd_pcm_uframes_t val)
{ (void)pcm; (void)params; (void)val; return 0; }
int snd_pcm_sw_params(snd_pcm_t *pcm, snd_pcm_sw_params_t *params)
{ (void)pcm; (void)params; return 0; }
