/*
 * Open gate as a card module (plans/card-loader.md, milestone M2). GPL-3.0-only.
 *
 * Beta's open gate (4K 3:2 and 5.7K 3:2, NTSC and PAL) on stock 6.02, run from the card:
 *
 *   - pilot_module_init reads mode.txt from the module's card directory (X:/pilot/modules/open_gate/): "off", "4k"
 *     or "5.7k". Absent, empty or anything else is off, and off writes nothing.
 *   - With a mode set, init starts one detached thread and returns. The thread retries every second while the
 *     coprocessor is not ready, the dial is on movie or a site still holds foreign bytes (which writes nothing), stops
 *     on success, and gives up after two minutes; bytes still foreign then are a refusal. Every outcome goes to the
 *     module log; the last line always starts with "result=". The module's own fuse brackets every write (see
 *     fuse_set).
 *   - The dial comes from appFw's native_mode() at its stock 6.02 address. It is called only after memory_read shows
 *     its five instructions are stock 6.02's; otherwise nothing is applied.
 *   - Memory access and the order of work are beta's, unchanged: native/open-gate/og_mem.c and og_reconcile.c,
 *     included below. Every site's bytes are read before any write; one foreign byte means no write at all.
 *   - The site image (og_module.h, generated) is beta's four presets with step 1 (dmmwb4688_v1) first, as CP RAM
 *     writes.
 *   - Opt-in: ddx_fix, beside mode.txt, holding "on" adds ArcaneLantern's dead/hot-pixel fix right after open gate's
 *     sites are in place, inside the same fuse (ddx_apply). Anything else, or no file, leaves it out.
 *
 * Host seam: tests/native/open_gate_emu.c defines OGM_EMU, og_sys.h's calls and the three ogm_* functions below,
 * then includes this file, so the same code runs against fake camera memory.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#ifndef OGM_EMU
#include <link.h>
#endif
#include <pthread.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#include "pilot.h"

#pragma GCC visibility push(hidden)

/* og_mem.c declares and calls dlsym(0, name) for libsencore's functions; route it to ogm_dlsym. */
#define dlsym ogm_dlsym
#include "../../../open-gate/og_mem.c"
#undef dlsym
#include "../../../open-gate/og_reconcile.c"
#include "og_module.h"
#include "../open_gate_mode.h"

#ifndef OGM_RETRY_MS
#define OGM_RETRY_MS 1000u
#endif
#ifndef OGM_WINDOW_MS
#define OGM_WINDOW_MS 120000u
#endif

typedef const volatile uint32_t *(*native_mode_fn)(void);

#ifdef OGM_EMU
uintptr_t ogm_appfw_base(void);
const volatile uint32_t *ogm_call_native_mode(uintptr_t at);
#else
/* RTLD_DEFAULT first, as beta's dlsym(0, ...); then libsencore itself if it is loaded but not global. */
void *ogm_dlsym(void *library, const char *name)
{
    (void)library;
    void *symbol = dlsym(RTLD_DEFAULT, name);
    if (!symbol) {
        void *sencore = dlopen(OGM_SENCORE, RTLD_NOW | RTLD_NOLOAD);
        if (sencore) {
            symbol = dlsym(sencore, name);
            (void)dlclose(sencore);
        }
    }
    return symbol;
}

static int appfw_callback(struct dl_phdr_info *info, size_t size, void *base)
{
    (void)size;
    if (!info->dlpi_name || !strstr(info->dlpi_name, "appFw.so")) return 0;
    *(uintptr_t *)base = (uintptr_t)info->dlpi_addr;
    return 1;
}

static uintptr_t ogm_appfw_base(void)
{
    uintptr_t base = 0;
    (void)dl_iterate_phdr(appfw_callback, &base);
    return base;
}

static const volatile uint32_t *ogm_call_native_mode(uintptr_t at) { return ((native_mode_fn)at)(); }
#endif

static const PilotApi *ogm_api;

static void say(const char *format, ...)
{
    char line[256];
    va_list args;
    va_start(args, format);
    int n = vsnprintf(line, sizeof line, format, args);
    va_end(args);
    if (n > 0 && ogm_api && ogm_api->mlog && ogm_api->mlog->print) (void)ogm_api->mlog->print(ogm_api->mlog, line);
}

static const char *mode_name(og_mode mode) { return mode == OG_4K_32 ? "4k" : mode == OG_57K_32 ? "5.7k" : "off"; }

/* The module's own fuse, beside mode.txt. The loader's fuse covers only pilot_module_init, which returns before any
 * camera memory is written, so the apply thread arms this one around each og_reconcile (the only code that writes)
 * and clears it when og_reconcile returns. Still armed at the next start means a write crashed the camera: init then
 * applies nothing until the file is deleted. */
static int fuse_set(const char *state)
{
    const PilotFileApi *file = ogm_api->file;
    return file && file->write && file->write(file, "fuse", state) == PILOT_STATUS_OK;
}

static int fuse_armed(void)
{
    const PilotFileApi *file = ogm_api->file;
    char text[16] = {0};
    return file && file->read && file->read(file, "fuse", text, sizeof text) == PILOT_STATUS_OK &&
           !strncmp(text, "armed", 5);
}

/* mode.txt: "4k" or "5.7k", blanks trimmed; anything else is off (modules/open_gate_mode.h, shared with menu/dci). */
static og_mode parse_mode(const char *text)
{
    switch (open_gate_mode_parse(text)) {
    case OPEN_GATE_MODE_4K: return OG_4K_32;
    case OPEN_GATE_MODE_57K: return OG_57K_32;
    default: return OG_OFF;
    }
}

/* native_mode's address once its instructions read back as stock 6.02's; 0 and why, otherwise. */
static uintptr_t native_mode_at(const char **why)
{
    uint8_t words[sizeof ogm_native_mode_words];
    uintptr_t base = ogm_appfw_base();
    if (!base) {
        *why = "appFw.so is not loaded";
        return 0;
    }
    uintptr_t at = base + OGM_NATIVE_MODE_VA;
    if (!ogm_api->memory_read || ogm_api->memory_read(at, words, sizeof words) != PILOT_STATUS_OK) {
        *why = "memory_read of native_mode failed";
        return 0;
    }
    if (memcmp(words, ogm_native_mode_words, sizeof words)) {
        *why = "native_mode is not stock 6.02's (appFw.so " OGM_APPFW_SHA256 ")";
        return 0;
    }
    return at;
}

/* ddx_fix: ArcaneLantern's open-gate dead/hot-pixel fix (ddxbase_a7iv_v1, Issue #18; og_module.h), opt-in. It runs
 * only when ddx_fix said "on" at start, right after open gate's own sites are in place, inside the same fuse. Every
 * guard and site is read before any write: the guards must hold stock 6.02's bytes, each site its stock or its fixed
 * bytes, and the commit word may hold its fixed bytes only when the whole cave does; otherwise nothing is written. Then
 * the cave words, then the commit word (the cave is unreachable until it branches there), each read back. A failed
 * write puts every touched site back to its starting bytes, the commit word first, then the cave (the kit's order). */
enum { DDX_SITES = sizeof ogm_ddx_sites / sizeof ogm_ddx_sites[0], DDX_COMMIT = DDX_SITES - 1, DDX_FIXED = 1 };
_Static_assert(offsetof(ogm_ddx_site, old) == sizeof(og_run) && offsetof(ogm_ddx_site, new) == sizeof(og_run) + 4,
               "og_old and og_new must read a ddx site's bytes");

static int ddx_wanted;

/* ddx_fix's content: exactly "on", blanks trimmed. */
static int ddx_on(const char *text)
{
    while (open_gate_mode_blank(*text)) text++;
    size_t n = strlen(text);
    while (n && open_gate_mode_blank(text[n - 1])) n--;
    return n == 2 && !memcmp(text, "on", 2);
}

/* 0 when every guard is stock and every site known (held[i]: 0 stock, DDX_FIXED fixed), else why not and where. */
static const char *ddx_check(og_mem *m, uint8_t *held, uint32_t *at, og_status *s)
{
    uint8_t cur[sizeof ogm_ddx_guards[0].bytes];
    unsigned fixed = 0;
    for (unsigned g = 0; g < sizeof ogm_ddx_guards / sizeof ogm_ddx_guards[0]; g++) {
        *at = ogm_ddx_guards[g].addr;
        if ((*s = og_mem_read(m, OG_CP, *at, cur, sizeof cur)) != OG_OK) return "a read failed";
        if (!og_same(cur, ogm_ddx_guards[g].bytes, sizeof cur)) return "a guard is not stock 6.02's";
    }
    for (unsigned i = 0; i < DDX_SITES; i++) {
        const og_run *r = &ogm_ddx_sites[i].run;
        *at = r->addr;
        if ((*s = og_mem_read(m, OG_CP, *at, cur, r->len)) != OG_OK) return "a read failed";
        if (og_same(cur, og_old(r), r->len)) {
            held[i] = 0;
        } else if (og_same(cur, og_new(r), r->len)) {
            held[i] = DDX_FIXED;
            fixed++;
        } else {
            return "a site holds neither its stock nor its fixed bytes";
        }
    }
    return held[DDX_COMMIT] == DDX_FIXED && fixed < DDX_SITES ? "the commit word is set but the cave is not" : 0;
}

/* The sites in order. On a failed write every touched site goes back to its starting bytes, the commit word first,
 * then the cave from its last word: OG_IO, or OG_UNDO_FAILED when that failed too; *at is the site that failed. If the
 * commit word can't go back it may still branch to the cave, so the cave is left as it is (the kit's order too). */
static og_status ddx_write(og_mem *m, uint8_t *held, uint32_t *at)
{
    unsigned i = 0;
    while (i < DDX_SITES && put(m, &ogm_ddx_sites[i].run, og_new(&ogm_ddx_sites[i].run), &held[i]) == OG_OK) i++;
    if (i == DDX_SITES) return OG_OK;
    *at = ogm_ddx_sites[i].run.addr;
    og_status s = OG_IO;
    for (unsigned k = DDX_SITES; k-- > 0;) {
        const og_run *r = &ogm_ddx_sites[k].run;
        if ((held[k] & TOUCHED) && put(m, r, held[k] & DDX_FIXED ? og_new(r) : og_old(r), &held[k]) != OG_OK) {
            if (k == DDX_COMMIT) return OG_UNDO_FAILED;   /* it may still branch to the cave: keep the cave */
            s = OG_UNDO_FAILED;
        }
    }
    return s;
}

static void ddx_apply(void)
{
    og_mem *m;
    og_family family;
    og_status s = og_mem_begin(&m, &family);
    if (s != OG_OK) {
        say("ddx_fix=failed status=%d: coprocessor memory not reachable; nothing written", (int)s);
        return;
    }
    uint8_t held[DDX_SITES];
    uint32_t at = 0;
    const char *why = ddx_check(m, held, &at, &s);
    if (why)
        say("ddx_fix=%s at %#x: %s; nothing written", s == OG_OK ? "refused" : "failed", (unsigned)at, why);
    else if (!memchr(held, 0, sizeof held))
        say("ddx_fix=already_applied: the cave and the commit word hold the fix; nothing written");
    else if ((s = ddx_write(m, held, &at)) == OG_OK)
        say("ddx_fix=applied: %u cave words at %#x, then the commit word at %#x", (unsigned)DDX_COMMIT,
            (unsigned)ogm_ddx_sites[0].run.addr, (unsigned)ogm_ddx_sites[DDX_COMMIT].run.addr);
    else if (s == OG_IO)
        say("ddx_fix=failed at %#x: a write or its read-back failed; the commit word, then the cave put back",
            (unsigned)at);
    else
        say("ddx_fix=failed at %#x: a write failed and putting back failed too; cold boot needed", (unsigned)at);
    og_mem_end(m);
}

static uint64_t now_ms(void)
{
    struct timespec t = {0, 0};
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000u + (uint64_t)t.tv_nsec / 1000000u;
}

static void *apply(void *arg)
{
    og_mode mode = (og_mode)(uintptr_t)arg;
    const char *why = "";
    uintptr_t at = native_mode_at(&why);
    if (!at) {
        say("result=refused mode=%s: %s; nothing applied", mode_name(mode), why);
        return 0;
    }
    uint64_t start = now_ms();
    const char *last = 0;
    for (unsigned tries = 1;; tries++) {
        const volatile uint32_t *dial = ogm_call_native_mode(at);
        const char *wait;
        int foreign = 0;
        if (dial && *dial == OG_DIAL_MOVIE) {
            wait = "dial on movie";
        } else {
            if (!fuse_set("armed\n")) {
                say("result=failed mode=%s: can't arm the module's fuse on the card; nothing applied", mode_name(mode));
                return 0;
            }
            og_status s = og_reconcile(mode);
            if (s == OG_OK && ddx_wanted) ddx_apply();
            (void)fuse_set("clear\n");
            if (s == OG_OK) {
                say("result=ok mode=%s tries=%u", mode_name(mode), tries);
                return 0;
            }
            /* Foreign bytes write nothing, so they are retried like "not ready": at start-up the stored record may
             * not be filled in yet. Bytes still foreign when the window ends are a refusal. */
            if (s == OG_IO || s == OG_UNDO_FAILED) {
                say("result=failed mode=%s status=%d: %s", mode_name(mode), (int)s,
                    s == OG_IO ? "a read or write failed; touched sites put back" : "undo failed; cold boot needed");
                return 0;
            }
            foreign = s == OG_FOREIGN;
            wait = foreign ? "foreign bytes at a site, or no single family's stored record matches"
                           : "coprocessor not ready";
        }
        if (wait != last) say("waiting mode=%s: %s (try %u)", mode_name(mode), wait, tries);
        last = wait;
        if (now_ms() - start >= OGM_WINDOW_MS) {
            say("result=%s mode=%s after %u tries over %u ms: %s",
                foreign ? "refused" : "gave_up", mode_name(mode), tries, OGM_WINDOW_MS, wait);
            return 0;
        }
        struct timespec pause = {OGM_RETRY_MS / 1000u, (long)(OGM_RETRY_MS % 1000u) * 1000000l};
        while (nanosleep(&pause, &pause)) {
        }
    }
}

#pragma GCC visibility pop

PilotStatus pilot_module_init(const PilotApi *api)
{
    if (!api || !api->mlog || !api->mlog->print) return PILOT_STATUS_INVALID_ARGUMENT;
    ogm_api = api;
    char text[OPEN_GATE_MODE_MAX_BYTES + 1] = {0};   /* Pilot's read refuses a longer file: off */
    PilotStatus read = api->file && api->file->read ? api->file->read(api->file, "mode.txt", text, sizeof text)
                                                    : PILOT_STATUS_UNSUPPORTED;
    og_mode mode = read == PILOT_STATUS_OK ? parse_mode(text) : OG_OFF;
    if (mode == OG_OFF) {
        say("result=off: mode.txt %s; nothing applied", read != PILOT_STATUS_OK ? "absent or unreadable" : "is not 4k or 5.7k");
        return PILOT_STATUS_OK;
    }
    if (fuse_armed()) {
        say("result=refused mode=%s: the last apply didn't finish (fuse armed); delete pilot/modules/open_gate/fuse to "
            "retry", mode_name(mode));
        return PILOT_STATUS_OK;
    }
    char ddx[OPEN_GATE_MODE_MAX_BYTES + 1] = {0};
    PilotStatus ddx_read = api->file->read(api->file, "ddx_fix", ddx, sizeof ddx);
    ddx_wanted = ddx_read == PILOT_STATUS_OK && ddx_on(ddx);
    if (!ddx_wanted && ddx_read != PILOT_STATUS_NOT_FOUND)
        say("ddx_fix=off: ddx_fix does not hold \"on\"; the fix is not applied");
    pthread_attr_t attr;
    pthread_t thread;
    int started = pthread_attr_init(&attr) == 0 &&
                  pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED) == 0 &&
                  pthread_create(&thread, &attr, apply, (void *)(uintptr_t)mode) == 0;
    (void)pthread_attr_destroy(&attr);
    if (!started) {
        say("result=failed mode=%s: no apply thread", mode_name(mode));
        return PILOT_STATUS_OK;
    }
    say("mode=%s: applying in the background (every %u ms, up to %u ms)", mode_name(mode), OGM_RETRY_MS,
        OGM_WINDOW_MS);
    return PILOT_STATUS_OK;
}
