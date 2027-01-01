/* Reads values out of the engine that biscuit-dsp.c builds in its main(),
 * without changing that file: the file is included with main renamed, and the
 * engine (the first calloc, which the file mode frees at its end) is kept, then
 * printed after the file mode has finished.
 *
 *   probe -f < /dev/null      prints "name=value" lines
 *
 * Built by "sh build.sh OUTDIR probe". A field is printed only when its
 * PROBE_<NAME> is defined in EXTRA (PROBE_VOL_SLEW prints vol_slew); a tree
 * without that field then fails to compile, which is how a test of a later
 * change fails on an earlier tree.
 */
#include <stdlib.h>
#include <stdio.h>

static void *probe_engine;

static void *probe_calloc(size_t n, size_t size)
{
	void *p = calloc(n, size);
	if (!probe_engine)
		probe_engine = p;
	return p;
}

static void probe_free(void *p)
{
	if (p != probe_engine)
		free(p);
}

#define calloc probe_calloc
#define free probe_free
#define main dsp_main
#include "biscuit-dsp.c"
#undef main
#undef free
#undef calloc

int main(int argc, char **argv)
{
	int rc = dsp_main(argc, argv);
	engine *e = probe_engine;
	if (e) {
		printf("push_slew=%.9g\n", (double)e->push_slew);
#ifdef PROBE_VOL_SLEW
		printf("vol_slew=%.9g\n", (double)e->vol_slew);
#endif
	}
	return rc;
}
