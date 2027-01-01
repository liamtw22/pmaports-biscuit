/*
 * Runs the MT6625L driver's own key and hotspot code on a computer, for
 * ../test-wlan-driver.sh. keys.inc and assoc.inc are cut out of the driver
 * source by that script; everything they call is a stand-in below.
 *
 * The chip model follows the measurements in issue 45 of
 * https://github.com/HuskerMinion/techo5-dot: one replay counter for group
 * frames, which a new group key resets only when it goes into an empty table,
 * and not every time even then (sticky). It is a model, not the chip.
 */
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

typedef uint8_t UINT_8, *PUINT_8, u8, BOOLEAN;
typedef uint16_t UINT_16;
typedef uint32_t UINT_32, *PUINT_32, WLAN_STATUS;
typedef int32_t INT_32;
typedef unsigned long ULONG;
typedef void VOID, *PVOID;
#define TRUE 1
#define FALSE 0
#define IN
#define OUT
#define BIT(n) (1UL << (n))
#define EINVAL 22
#define EBUSY 16
#define WLAN_STATUS_SUCCESS 0
#define WLAN_STATUS_FAILURE 0xC0000001u
#define WLAN_STATUS_ADAPTER_NOT_READY 0xC0010011u
#define WLAN_CIPHER_SUITE_WEP40 0x000FAC01
#define WLAN_CIPHER_SUITE_TKIP 0x000FAC02
#define WLAN_CIPHER_SUITE_CCMP 0x000FAC04
#define WLAN_CIPHER_SUITE_AES_CMAC 0x000FAC06
#define ASSERT(x) ((void)0)
#define DBGLOG(m, c, ...) ((void)0)
#define kalMemZero(p, n) memset(p, 0, n)
#define kalMemCopy(d, s, n) memcpy(d, s, n)
#define COPY_MAC_ADDR(d, s) memcpy(d, s, 6)

typedef struct { UINT_32 u4Length, u4KeyIndex, u4KeyLength; UINT_8 arBSSID[6]; uint64_t rKeyRSC; UINT_8 aucKeyMaterial[32]; } PARAM_KEY_T, *P_PARAM_KEY_T, *P_P2P_PARAM_KEY_T;
typedef struct { UINT_32 u4Length, u4KeyIndex; UINT_8 arBSSID[6]; } PARAM_REMOVE_KEY_T;
typedef enum { PARAM_MEDIA_STATE_CONNECTED, PARAM_MEDIA_STATE_DISCONNECTED } MEDIA;
typedef struct { MEDIA eParamMediaStateIndicated; } GLUE_INFO_T, *P_GLUE_INFO_T;

static int fails, checks;
static void ok(int c, const char *fmt, ...)
{
	va_list a;

	checks++;
	if (!c)
		fails++;
	printf(c ? "PASS: " : "FAIL: ");
	va_start(a, fmt);
	vprintf(fmt, a);
	va_end(a);
	printf("\n");
}

/* a semaphore that says so when the driver would wait for itself */
struct semaphore { int held; };
static struct semaphore g_halt_sem;
static int g_u4HaltFlag, deadlock;
static void down(struct semaphore *s) { if (s->held) deadlock = 1; s->held = 1; }
static void up(struct semaphore *s) { s->held = 0; }
typedef struct { int v; } atomic_t;
#define ATOMIC_INIT(x) { x }
#define atomic_inc(a) ((a)->v++)
#define atomic_read(a) ((a)->v)

/* one delayed work and a clock in ms */
struct work_struct { int unused; };
struct delayed_work { struct work_struct work; void (*fn)(struct work_struct *); int pending; long due; };
#define DECLARE_DELAYED_WORK(n, f) struct delayed_work n = { { 0 }, f, 0, 0 }
#define msecs_to_jiffies(x) (x)
static long now;
static struct delayed_work *the_work;
static void schedule_delayed_work(struct delayed_work *w, long d)
{
	the_work = w;
	if (!w->pending) {
		w->pending = 1;
		w->due = now + d;
	}
}
static void cancel_delayed_work_sync(struct delayed_work *w)
{
	if (g_halt_sem.held)	/* the work takes it first thing */
		deadlock = 1;
	w->pending = 0;
}
static int pending(void) { return the_work && the_work->pending; }
static void run_until(long t)
{
	while (pending() && the_work->due <= t) {
		now = the_work->due;
		the_work->pending = 0;
		the_work->fn(&the_work->work);
	}
	now = t;
}

/* the chip */
static struct { int on; UINT_8 k; } slot[8];
static unsigned counter;
static int sticky, frames_lost;
static char ops[256];
static UINT_8 last_material[32];
static int fail_at, nioctl;	/* fail_at: this call (1 is the next one) fails */
static void (*in_ioctl)(void);
static WLAN_STATUS wlanoidSetAddKey(void) { return 0; }
static WLAN_STATUS wlanoidSetRemoveKey(void) { return 0; }

static WLAN_STATUS kalIoctl(P_GLUE_INFO_T g, WLAN_STATUS (*h)(void), PVOID buf, UINT_32 len,
			    BOOLEAN a, BOOLEAN b, BOOLEAN c, BOOLEAN d, PUINT_32 out)
{
	char s[16];

	if (g_halt_sem.held)
		deadlock = 1;
	if (g_u4HaltFlag)
		return WLAN_STATUS_ADAPTER_NOT_READY;
	nioctl++;
	if (in_ioctl)
		in_ioctl();
	if (fail_at && --fail_at == 0) {
		strcat(ops, "! ");
		return WLAN_STATUS_FAILURE;
	}
	if (h == wlanoidSetRemoveKey) {
		PARAM_REMOVE_KEY_T *r = buf;

		sprintf(s, "-%u ", r->u4KeyIndex & 0xff);
		slot[r->u4KeyIndex & 7].on = 0;
	} else {
		PARAM_KEY_T *k = buf;
		int i, others = 0, id = k->u4KeyIndex & 0xff;

		memcpy(last_material, k->aucKeyMaterial, 32);
		if (k->u4KeyIndex & BIT(31)) {
			sprintf(s, "+P ");
			memset(slot, 0, sizeof(slot));
			counter = 0;
		} else {
			sprintf(s, "+%d ", id);
			for (i = 0; i < 4; i++)
				others += slot[i].on;
			if (id < 4 && !others) {
				if (sticky)
					sticky--;
				else
					counter = 0;
			}
			slot[id & 7].on = 1;
			slot[id & 7].k = k->aucKeyMaterial[0];
		}
	}
	strcat(ops, s);
	return WLAN_STATUS_SUCCESS;
}
/* the router sends group frames pn .. pn+n-1 with the key k; how many arrive */
static int air(UINT_8 k, unsigned pn, int n)
{
	int i, got = 0;

	for (; n--; pn++)
		for (i = 0; i < 4; i++)
			if (slot[i].on && slot[i].k == k && pn > counter) {
				counter = pn;
				got++;
				break;
			}
	return got;
}

struct net_device;
struct net_device_ops { void (*ndo_set_rx_mode)(struct net_device *); };
struct net_device { const struct net_device_ops *netdev_ops; };
struct wireless_dev { struct net_device *netdev; };
struct wiphy { GLUE_INFO_T *g; };
struct key_params { const u8 *key; int key_len; UINT_32 cipher; };
#define wiphy_priv(w) ((w)->g)
static UINT_8 gucKeyIndex = 255;
static int filter_sent;
static void rx_mode(struct net_device *d) { filter_sent++; }

#include "keys.inc"

static GLUE_INFO_T glue;
static struct wiphy wiphy = { &glue };
static const struct net_device_ops nops = { rx_mode };
static struct net_device ndev = { &nops };
static struct wireless_dev wdev = { &ndev };
static const u8 ap[6] = { 2, 0, 0, 0, 0, 1 };

static int add(int idx, int pairwise, UINT_32 cipher, UINT_8 k, int len)
{
	u8 m[32];
	struct key_params p = { m, len, cipher };

	memset(m, 0, sizeof(m));
	m[0] = k;
	m[16] = 0xaa;
	m[24] = 0xbb;
	return mtk_cfg80211_add_key(&wiphy, &wdev, -1, idx, pairwise, pairwise ? ap : NULL, &p);
}
static int ptk(void) { return add(0, 1, WLAN_CIPHER_SUITE_CCMP, 1, 16); }
static int gtk(int idx, UINT_8 k) { return add(idx, 0, WLAN_CIPHER_SUITE_CCMP, k, 16); }
static int is(const char *want) { int r = !strcmp(ops, want); if (!r) printf("      got \"%s\", want \"%s\"\n", ops, want); ops[0] = 0; return r; }

/* a new association, with the first group key 'A' in slot 1 */
static void joined(void)
{
	if (the_work)
		the_work->pending = 0;
	g_u4HaltFlag = deadlock = sticky = fail_at = nioctl = filter_sent = 0;
	in_ioctl = NULL;
	gucKeyIndex = 255;
	glue.eParamMediaStateIndicated = PARAM_MEDIA_STATE_CONNECTED;
	ops[0] = 0;
	ptk();
	gtk(1, 'A');
	air('A', 1, 4500);
}

#ifdef FIXED
static int zeroed(void)
{
	static const PARAM_KEY_T z;

	return !memcmp(&rGtkReinstallKey, &z, sizeof(z));
}
static void drop_link(void) { glue.eParamMediaStateIndicated = PARAM_MEDIA_STATE_DISCONNECTED; mtk_cfg80211_gtk_reinstall_invalidate(); }
static void roam(void) { mtk_cfg80211_gtk_reinstall_invalidate(); }
static void unload(void) { g_u4HaltFlag = 1; }

static void keys(void)
{
	long t;
	int i;

	joined();
	ok(is("+P +1 "), "association: the two keys go in, nothing is removed");
	ok(filter_sent == 1, "association: the multicast filter is sent once");
	ok(!pending(), "association: no second install is queued");

	t = now;
	ok(gtk(2, 'B') == 0 && is("-0 -1 -3 +2 "), "renewal: the other three slots are emptied, then the new key goes in");
	ok(air('B', 1, 100) == 100, "renewal: group frames that start again at 1 arrive at once");
	ok(filter_sent == 1, "renewal: the filter is left alone");
	run_until(t + 9999);
	ok(is(""), "renewal: nothing more in the first 10 s");
	run_until(t + 10000);
	ok(is("-3 -0 -1 -2 +2 ") && !zeroed(), "after 10 s: all slots emptied, its own last, and the same key again");
	run_until(t + 20000);
	ok(is("-3 -0 -1 -2 +2 "), "after 20 s: once more");
	ok(!pending() && zeroed(), "after 20 s: done, and the saved key is wiped");
	run_until(t + 600000);
	ok(gtk(1, 'C') == 0 && is("-0 -2 -3 +1 "), "the next renewal works the same way");
	ok(air('C', 1, 100) == 100, "and its group frames arrive");

	joined();
	sticky = 1;
	t = now;
	gtk(2, 'B');
	ok(air('B', 1, 100) == 0, "chip keeps the old counter: group frames are lost at first");
	run_until(t + 10000);
	ok(air('B', 101, 100) == 100, "and arrive after the second install");
	joined();
	sticky = 2;
	t = now;
	gtk(2, 'B');
	run_until(t + 10000);
	ok(air('B', 101, 100) == 0, "chip keeps it twice: still lost after 10 s");
	run_until(t + 20000);
	ok(air('B', 201, 100) == 100, "and arrive after the third");

	joined();
	is("+P +1 ");
	gtk(2, 'B');
	is("-0 -1 -3 +2 ");
	t = now;
	ok(add(4, 0, WLAN_CIPHER_SUITE_AES_CMAC, 'I', 16) == 0 && is("+4 ") && pending(), "management group key (slot 4): removes nothing, drops nothing");
	run_until(t + 4000);
	gtk(1, 'C');
	ok(is("-0 -2 -3 +1 ") && the_work->due == now + 10000, "a renewal 4 s after another starts the wait again");
	run_until(now + 10000);
	ok(is("-2 -3 -0 -1 +1 ") && last_material[0] == 'C', "and the newest key is the one installed again");

	joined();
	is("+P +1 ");
	add(0, 0, WLAN_CIPHER_SUITE_WEP40, 'W', 5);
	add(1, 0, WLAN_CIPHER_SUITE_WEP40, 'X', 5);
	ok(is("+0 +1 ") && !pending(), "WEP keys: left alone");

	joined();
	gtk(2, 'B');
	ops[0] = 0;
	drop_link();
	run_until(now + 30000);
	ok(is("") && zeroed(), "link lost during the wait: no install, the saved key is wiped");
	joined();
	gtk(2, 'B');
	ops[0] = 0;
	roam();
	run_until(now + 30000);
	ok(is("") && zeroed(), "roamed during the wait: no install, the saved key is wiped");
	joined();
	gtk(2, 'B');
	ops[0] = 0;
	ptk();
	ok(!pending() && zeroed() && is("+P "), "a new pairwise key drops the pending install");
	filter_sent = 0;
	gtk(1, 'C');
	ok(is("+1 ") && !pending() && filter_sent == 1, "and the group key after it counts as the first one, filter sent");
	joined();
	gtk(2, 'B');
	ops[0] = 0;
	mtk_cfg80211_del_key(&wiphy, &wdev, -1, 2, 0, NULL);
	ok(is("-2 ") && !pending() && zeroed(), "a removed key drops the pending install");

	joined();
	ops[0] = 0;
	in_ioctl = roam;
	gtk(2, 'B');
	in_ioctl = NULL;
	ops[0] = 0;
	run_until(now + 30000);
	ok(is(""), "roamed while the new key went in: no install of the old network's key");

	joined();
	ops[0] = 0;
	fail_at = 4;
	ok(gtk(2, 'B') != 0 && !pending() && is("-0 -1 -3 ! "), "the new key is refused: an error, and nothing is queued");
	joined();
	gtk(2, 'B');
	ops[0] = 0;
	t = now;
	fail_at = 5;
	run_until(t + 10000);
	ok(is("-3 -0 -1 -2 ! ") && pending() && the_work->due == t + 11000, "second install refused: tried again after 1 s");
	run_until(t + 11000);
	ok(is("-3 -0 -1 -2 +2 ") && pending(), "which works, and the third still follows");
	run_until(t + 21000);
	ok(is("-3 -0 -1 -2 +2 ") && !pending(), "10 s later");
	joined();
	gtk(2, 'B');
	ops[0] = 0;
	fail_at = 2;
	run_until(now + 30000);
	ok(is("-3 ! ") && slot[2].on && !pending() && zeroed(), "a slot cannot be emptied: stops, the working key stays in");

	joined();
	add(2, 0, WLAN_CIPHER_SUITE_TKIP, 'T', 32);
	i = last_material[16] == 0xbb && last_material[24] == 0xaa;
	memset(last_material, 0, 32);
	run_until(now + 10000);
	ok(i && last_material[0] == 'T' && last_material[16] == 0xbb && last_material[24] == 0xaa, "TKIP: the key installed again is the same, its two halves swapped once");

	joined();
	gtk(2, 'B');
	ops[0] = 0;
	unload();
	mtk_cfg80211_gtk_reinstall_stop();
	ok(!pending() && zeroed(), "driver unloaded during the wait: nothing is left to run");
	ok(gtk(1, 'C') != 0 && !pending(), "a key that comes during the unload queues nothing");
	joined();
	ops[0] = 0;
	{
		PARAM_KEY_T k = { .u4KeyIndex = 2 };

		unload();
		gtkReinstallStart(&glue, &k, atomic_read(&rGtkKeyGeneration));
		ok(!pending() && zeroed(), "nor does one that went in just before it");
	}
	joined();
	gtk(2, 'B');
	ops[0] = 0;
	nioctl = 0;
	in_ioctl = unload;
	run_until(now + 10000);
	in_ioctl = NULL;
	mtk_cfg80211_gtk_reinstall_stop();
	ok(nioctl == 1 && !pending() && zeroed(), "driver unloaded during an install: it stops there");
	ok(!deadlock, "the driver never waits for itself");
	joined();
	wdev.netdev = NULL;
	ptk();
	ok(gtk(1, 'A') == 0, "no network interface: no crash");
	wdev.netdev = &ndev;
}
#else
/* the driver without the change: shows that the model and the checks see the fault */
static void keys(void)
{
	joined();
	ok(filter_sent == 0, "old driver: the filter is not sent after an association");
	gtk(2, 'B');
	ok(air('B', 1, 100) == 0, "old driver: every group frame after a renewal is lost");
	run_until(now + 60000);
	ok(air('B', 101, 100) == 0, "old driver: still so a minute later");
}
#endif

/* ---- a phone joins the hotspot ---- */
typedef struct { UINT_8 ucId, ucLength, aucInfo[1]; } IE_HDR_T, *P_IE_HDR_T;
typedef struct { int x; } ADAPTER_T, *P_ADAPTER_T, SW_RFB_T, *P_SW_RFB_T;
typedef void (*PFN_VERIFY_IE_FUNC)(P_ADAPTER_T, P_SW_RFB_T, P_IE_HDR_T, UINT_16 *);
typedef struct { UINT_8 ucElemID; PFN_VERIFY_IE_FUNC pfnVarifyIE; } VERIFY_IE_ENTRY_T;
#define ELEM_ID_RESERVED 255
#define STATUS_CODE_SUCCESSFUL 0
#define IE_ID(p) (((P_IE_HDR_T)(p))->ucId)
#define IE_SIZE(p) (2 + ((P_IE_HDR_T)(p))->ucLength)
#define IE_FOR_EACH(_b, _l, _o) \
	for ((_o) = 0; ((((_o) + 2) <= (_l)) && (((_o) + IE_SIZE(_b)) <= (_l))); (_o) += IE_SIZE(_b), (_b) += IE_SIZE(_b))

static int elements(PUINT_8 pucIE, UINT_16 u2IELength)
{
	P_ADAPTER_T prAdapter = NULL;
	P_SW_RFB_T prSwRfb = NULL;
	UINT_16 u2Offset, u2StatusCode = 0, st, *pu2StatusCode = &st;
	UINT_32 i;
	int seen = 0;

#include "assoc.inc"
	return seen;
}

static void hotspot(void)
{
	/* what a Wi-Fi 6 phone adds: extended capabilities, then HE capabilities (255, extension 35), then a vendor element */
	UINT_8 f[] = { 127, 2, 0, 0, 255, 4, 35, 1, 2, 3, 221, 4, 0, 0x50, 0xf2, 2 };
	UINT_8 g[] = { 127, 2, 0, 0, 221, 4, 0, 0x50, 0xf2, 2 };
	int st = 0;
	pid_t p;

	ok(elements(g, sizeof(g)) == 2, "an older phone's elements are all read");
	fflush(stdout);
	p = fork();
	if (p == 0)
		_exit(elements(f, sizeof(f)) == 3 ? 0 : 1);
	waitpid(p, &st, 0);
#ifdef FIXED
	ok(WIFEXITED(st) && WEXITSTATUS(st) == 0, "a Wi-Fi 6 phone's elements are all read");
#else
	ok(WIFSIGNALED(st) && WTERMSIG(st) == SIGSEGV, "old driver: a Wi-Fi 6 phone's elements crash it");
#endif
}

int main(void)
{
	keys();
	hotspot();
	printf("%d checks, %d failed\n", checks, fails);
	return fails != 0;
}
