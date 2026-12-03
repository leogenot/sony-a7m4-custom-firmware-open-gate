/*
 * The HD probe card module (plans/card-loader.md, milestone M6). GPL-3.0-only.
 *
 * Read only: it reads coprocessor (CP) RAM the way beta's open gate does (native/open-gate/og_mem.c: a libsencore
 * DMA buffer mapped from /dev/mem, sen_dma_transfer from the CP in whole 64-byte lines), always in the from-CP
 * direction, and writes only files in its own card directory: never memory_patch, never Pilot's cp_mem (the loader
 * ships it as UNSUPPORTED stubs, native/card-loader/pilot_cp_mem.c), never a DMA to the CP, never Sony's code. It
 * settles M6's deciding unknown on the camera: which sensor readout each XAVC S HD frame rate runs on (route A, the
 * 4K drive modes 0x8c0/0x880, or route B, the 3x-binned modes; methods/20-open-gate-hd-module).
 *
 *   - init starts one detached thread and returns. The thread opens the DMA reader (libsencore loaded, a DMA buffer
 *     inside its physical window, /dev/mem mapped) and checks that the coprocessor code in hd_probe_module.h's guards
 *     holds stock 6.02's bytes, retrying every HD_PROBE_POLL_MS for up to HD_PROBE_READY_MS, as open_gate.c retries
 *     while the coprocessor is not ready at start-up. Still failing then: result=refused, no working state read.
 *   - Then, every HD_PROBE_POLL_MS for HD_PROBE_WINDOW_MS, it reads the working
 *     state the kit's read-only levels 8 and 15 report (hd_probe_module.h's reads) and, when any byte changed since
 *     the last poll, logs it decoded ("state <n>: drive_mode=..., readout=WxH, ...") and writes the raw bytes to
 *     state<n>.bin. So setting 24p, 25p, 30p, 50p, 60p in turn on the movie screen leaves one block per change. The
 *     thread frees the DMA buffer when it stops.
 *   - The last line is always "result=...".
 *
 * Host seam: tests/native/hd_probe_emu.c defines HD_PROBE_EMU, og_sys.h's calls and hd_probe_sencore below, then
 * includes this file, so the same code reads fake CP RAM through a fake DMA backend.
 */
#define _GNU_SOURCE
#ifndef HD_PROBE_EMU
#include <dlfcn.h>
#endif
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#include "pilot.h"

#pragma GCC visibility push(hidden)

#include "hd_probe_module.h"
#include "../../../open-gate/og_sys.h"
#include "../open_gate/og_config.h"

#ifndef HD_PROBE_POLL_MS
#define HD_PROBE_POLL_MS 1000u
#endif
#ifndef HD_PROBE_WINDOW_MS
#define HD_PROBE_WINDOW_MS 900000u   /* 15 minutes: time to step through every HD frame rate */
#endif
#ifndef HD_PROBE_READY_MS
#define HD_PROBE_READY_MS 120000u    /* 2 minutes for libsencore and the coprocessor, open_gate.c's OGM_WINDOW_MS */
#endif
#define HD_PROBE_MAX_STATES 64u

#define READ_COUNT (sizeof hd_probe_reads / sizeof hd_probe_reads[0])
#define GUARD_COUNT (sizeof hd_probe_guards / sizeof hd_probe_guards[0])

#define STATE_BYTES HD_PROBE_STATE_BYTES

/* --- CP RAM, read only, through libsencore as og_mem.c (cp_hold, open_all) reaches it ------------------------------- */

typedef uint64_t (*dmm_alloc_fn)(uint32_t bytes, uint32_t *handle);
typedef void (*dmm_free_fn)(uint32_t handle);
typedef int (*dma_fn)(int direction, uint64_t src, uint64_t dst, uint32_t bytes);

/* og_mem.c's DMA_FROM_CP. The only direction this file passes to sen_dma_transfer; the to-CP direction (1) has no
 * name here (tests/test_hd_probe_module.py checks every call). */
#define HD_DMA_FROM_CP 0
#define LINE 64u
#define PAGE 0x1000u
#define POISON 0xee

static struct {
    dmm_alloc_fn alloc;
    dmm_free_fn free;
    dma_fn dma;
    int has_buffer;
    uint32_t handle;
    uint64_t phys;                     /* the DMA buffer */
    uint8_t *map;
    unsigned long map_bytes;
    volatile uint8_t *buf;
    long fd;
} cp = {.fd = -1};

#ifdef HD_PROBE_EMU
void *hd_probe_sencore(const char *name);
#else
/* As open_gate.c's ogm_dlsym: RTLD_DEFAULT first, then libsencore itself if it is loaded but not global. */
static void *hd_probe_sencore(const char *name)
{
    void *symbol = dlsym(RTLD_DEFAULT, name);
    if (!symbol) {
        void *sencore = dlopen("libsencore.so", RTLD_NOW | RTLD_NOLOAD);
        if (sencore) {
            symbol = dlsym(sencore, name);
            (void)dlclose(sencore);
        }
    }
    return symbol;
}
#endif

/* og_mem.c's open_all, CP part only: 0, or why. */
static const char *cp_open(void)
{
    cp.alloc = (dmm_alloc_fn)hd_probe_sencore(OG_SYM_DMM_ALLOC);
    cp.free = (dmm_free_fn)hd_probe_sencore(OG_SYM_DMM_FREE);
    cp.dma = (dma_fn)hd_probe_sencore(OG_SYM_DMA);
    if (!cp.alloc || !cp.free || !cp.dma) return "libsencore's dmm_alloc, dmm_free or sen_dma_transfer is not loaded";
    cp.phys = cp.alloc(OG_DMM_BYTES, &cp.handle);
    if (!cp.phys) return "dmm_alloc gave no DMA buffer";
    cp.has_buffer = 1;
    if (cp.phys < OG_DMM_PHYS_MIN || cp.phys > OG_DMM_PHYS_END - OG_DMM_BYTES || (cp.phys & (LINE - 1u)))
        return "dmm_alloc's buffer is outside its physical window";
    if ((cp.fd = og_openat("/dev/mem", OG_O_RDWR | OG_O_SYNC | OG_O_CLOEXEC, 0)) < 0) return "can't open /dev/mem";
    cp.map_bytes = (unsigned long)(((cp.phys & (PAGE - 1u)) + OG_DMM_BYTES + PAGE - 1u) & ~(uint64_t)(PAGE - 1u));
    if (!(cp.map = og_mmap(cp.map_bytes, cp.fd, cp.phys & ~(uint64_t)(PAGE - 1u)))) return "can't map the DMA buffer";
    cp.buf = cp.map + (cp.phys & (PAGE - 1u));
    return 0;
}

/* og_mem.c's og_mem_end, CP part only. */
static void cp_close(void)
{
    if (cp.map) og_munmap(cp.map, cp.map_bytes);
    if (cp.fd >= 0) og_close(cp.fd);
    if (cp.has_buffer) cp.free(cp.handle);
    cp.map = 0;
    cp.buf = 0;
    cp.fd = -1;
    cp.has_buffer = 0;
}

/* CP bytes [va, va + len) into dst: the whole 64-byte lines that hold them, one DMA from the CP into the poisoned
 * buffer (og_mem.c's cp_hold and cp_write move whole lines the same way). 0 on success. */
static int cp_read(uint32_t va, void *dst, uint32_t len)
{
    if (!cp.buf || va < OG_CP_VA_MIN || va >= OG_CP_VA_END || len > OG_CP_VA_END - va) return -1;
    uint32_t lo = va & ~(LINE - 1u), hi = (va + len + LINE - 1u) & ~(LINE - 1u);
    if (hi - lo > OG_DMM_BYTES) return -1;
    for (uint32_t i = 0; i < hi - lo; i++) cp.buf[i] = POISON;
    if (cp.dma(HD_DMA_FROM_CP, lo, cp.phys, hi - lo)) return -1;
    for (uint32_t i = 0; i < len; i++) ((uint8_t *)dst)[i] = cp.buf[va - lo + i];
    return 0;
}

/* --- The probe -------------------------------------------------------------------------------------------------- */

static const PilotApi *hd_api;
static char hd_why[160];

static void say(const char *format, ...)
{
    char line[256];
    va_list args;
    va_start(args, format);
    int n = vsnprintf(line, sizeof line, format, args);
    va_end(args);
    if (n > 0 && hd_api && hd_api->mlog && hd_api->mlog->print) (void)hd_api->mlog->print(hd_api->mlog, line);
}

/* Each guard reads back as stock 6.02's bytes; otherwise why (the first mismatch). */
static const char *guards_stock(void)
{
    for (size_t i = 0; i < GUARD_COUNT; i++) {
        const hd_probe_guard *g = &hd_probe_guards[i];
        uint8_t got[64];
        if (g->length > sizeof got || cp_read(g->va, got, g->length)) {
            snprintf(hd_why, sizeof hd_why, "DMA read failed at CP %#x", (unsigned)g->va);
            return hd_why;
        }
        for (uint32_t k = 0; k < g->length; k++)
            if (got[k] != hd_probe_guard_bytes[g->first + k]) {
                snprintf(hd_why, sizeof hd_why, "CP %#x holds %02x, not stock 6.02's %02x (cpapp-b.bin %.12s...)",
                         (unsigned)(g->va + k), got[k], hd_probe_guard_bytes[g->first + k], HD_PROBE_CPAPP_SHA256);
                return hd_why;
            }
    }
    return 0;
}

static uint16_t u16(const uint8_t *p) { return (uint16_t)(p[0] | p[1] << 8); }
static uint32_t u32(const uint8_t *p) { return u16(p) | (uint32_t)u16(p + 2) << 16; }

static void log_state(unsigned n, const uint8_t *s)
{
    const uint8_t *w = s, *m = s + 16, *r = s + 28, *t = s + 48;
    say("state %u: drive_mode=%#x source=%ux%u readout=%ux%u crop_start=%u,%u crop=%ux%u front_end=%ux%u", n,
        (unsigned)u32(m + 4), u16(m), u16(m + 2), u16(w), u16(w + 2), u16(w + 4), u16(w + 6), u16(w + 8),
        u16(w + 10), u16(w + 12), u16(w + 14));
    say("state %u: scaler in=%ux%u start=%u,%u size=%ux%u fractions=%03x,%03x,%03x,%03x", n, u16(r), u16(r + 2),
        u16(r + 4), u16(r + 6), u16(r + 8), u16(r + 10), u16(r + 12), u16(r + 14), u16(r + 16), u16(r + 18));
    const uint8_t *c3 = t + (HD_PROBE_SIZE_CLASS3_OUTPUT - hd_probe_reads[3].va);
    say("state %u: size table class 3 output=%ux%u (4K stock 3840x2160); whole table in state%u.bin", n, u16(c3),
        u16(c3 + 2), n);
}

/* One poll: all reads into `s`; 0 on success, else why. */
static const char *read_state(uint8_t *s)
{
    size_t at = 0;
    for (size_t i = 0; i < READ_COUNT; i++) {
        if (cp_read(hd_probe_reads[i].va, s + at, hd_probe_reads[i].length)) {
            snprintf(hd_why, sizeof hd_why, "DMA read failed at CP %#x", (unsigned)hd_probe_reads[i].va);
            return hd_why;
        }
        at += hd_probe_reads[i].length;
    }
    return 0;
}

static uint64_t now_ms(void)
{
    struct timespec t = {0, 0};
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000u + (uint64_t)t.tv_nsec / 1000000u;
}

static void pause_ms(unsigned ms)
{
    struct timespec pause = {ms / 1000u, (long)(ms % 1000u) * 1000000l};
    while (nanosleep(&pause, &pause)) {
    }
}

/* The DMA reader open and every guard stock, retried until HD_PROBE_READY_MS: 1 when both hold, else 0 after the
 * result= line. Each try that fails frees what it opened. */
static int ready(void)
{
    char last[sizeof hd_why] = "";
    uint64_t start = now_ms();
    for (unsigned tries = 1;; tries++) {
        const char *why = cp_open();
        int opened = !why;
        if (opened) why = guards_stock();
        if (!why) {
            say("guards ok: the coprocessor code holds stock 6.02's bytes (try %u)", tries);
            return 1;
        }
        cp_close();
        if (strcmp(why, last)) {
            say("waiting: %s (try %u)", why, tries);
            snprintf(last, sizeof last, "%s", why);
        }
        if (now_ms() - start >= HD_PROBE_READY_MS) {
            say("result=refused after %u tries over %u ms: %s; %s", tries, HD_PROBE_READY_MS, why,
                opened ? "no working state read" : "nothing read");
            return 0;
        }
        pause_ms(HD_PROBE_POLL_MS);
    }
}

static void poll_states(void)
{
    static uint8_t last[STATE_BYTES], now[STATE_BYTES];
    unsigned states = 0, polls = 0;
    uint64_t start = now_ms();
    for (;;) {
        polls++;
        const char *why = read_state(now);
        if (why) {
            say("result=failed after %u states: %s", states, why);
            return;
        }
        if (!states || memcmp(now, last, sizeof now)) {
            char name[24];
            snprintf(name, sizeof name, "state%u.bin", states);
            log_state(states, now);
            if (!hd_api->file->write_bytes || hd_api->file->write_bytes(hd_api->file, name, now, sizeof now) != PILOT_STATUS_OK)
                say("state %u: can't write %s to the card", states, name);
            memcpy(last, now, sizeof now);
            if (++states == HD_PROBE_MAX_STATES) {
                say("result=ok: read only; %u states (the most it keeps) over %u polls", states, polls);
                return;
            }
        }
        if (now_ms() - start >= HD_PROBE_WINDOW_MS) {
            say("result=ok: read only; %u states over %u polls in %u ms; send pilot/modules/hd_probe/", states, polls,
                HD_PROBE_WINDOW_MS);
            return;
        }
        pause_ms(HD_PROBE_POLL_MS);
    }
}

static void *watch(void *arg)
{
    (void)arg;
    if (!ready()) return 0;
    poll_states();
    cp_close();
    return 0;
}

#pragma GCC visibility pop

PilotStatus pilot_module_init(const PilotApi *api)
{
    if (!api || !api->mlog || !api->mlog->print) return PILOT_STATUS_INVALID_ARGUMENT;
    hd_api = api;
    if (!api->file) {
        say("result=refused: the loader has no file API; nothing read");
        return PILOT_STATUS_OK;
    }
    say("watching every %u ms for %u ms once libsencore and stock coprocessor code are ready (up to %u ms): set each "
        "HD frame rate on the movie screen in turn", HD_PROBE_POLL_MS, HD_PROBE_WINDOW_MS, HD_PROBE_READY_MS);
    pthread_attr_t attr;
    pthread_t thread;
    int started = pthread_attr_init(&attr) == 0 && pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED) == 0 &&
                  pthread_create(&thread, &attr, watch, 0) == 0;
    (void)pthread_attr_destroy(&attr);
    if (!started) say("result=failed: no watch thread; nothing read");
    return PILOT_STATUS_OK;
}
