/*
 * The HD probe card module (plans/card-loader.md, milestone M6). GPL-3.0-only.
 *
 * Read only: it calls only Pilot's cp_mem->read and file writes to its own card directory; never memory_patch, never
 * cp_mem write or patch, never Sony's code. It settles M6's deciding unknown on the camera: which sensor readout each
 * XAVC S HD frame rate runs on (route A, the 4K drive modes 0x8c0/0x880, or route B, the 3x-binned modes;
 * methods/20-open-gate-hd-module).
 *
 *   - init checks Pilot's CP read and file APIs, then that the coprocessor code in hd_probe_module.h's guards holds
 *     stock 6.02's bytes. On a mismatch it reads no working state and logs result=refused.
 *   - It then starts one detached thread that, every HD_PROBE_POLL_MS for HD_PROBE_WINDOW_MS, reads the working
 *     state the kit's read-only levels 8 and 15 report (hd_probe_module.h's reads) and, when any byte changed since
 *     the last poll, logs it decoded ("state <n>: drive_mode=..., readout=WxH, ...") and writes the raw bytes to
 *     state<n>.bin. So setting 24p, 25p, 30p, 50p, 60p in turn on the movie screen leaves one block per change.
 *   - The last line is always "result=...".
 *
 * Host seam: tests/native/hd_probe_emu.c defines HD_PROBE_EMU and includes this file.
 */
#define _GNU_SOURCE
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#include "pilot.h"

#pragma GCC visibility push(hidden)

#include "hd_probe_module.h"

#ifndef HD_PROBE_POLL_MS
#define HD_PROBE_POLL_MS 1000u
#endif
#ifndef HD_PROBE_WINDOW_MS
#define HD_PROBE_WINDOW_MS 900000u   /* 15 minutes: time to step through every HD frame rate */
#endif
#define HD_PROBE_MAX_STATES 64u

#define READ_COUNT (sizeof hd_probe_reads / sizeof hd_probe_reads[0])
#define GUARD_COUNT (sizeof hd_probe_guards / sizeof hd_probe_guards[0])

#define STATE_BYTES HD_PROBE_STATE_BYTES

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
        if (g->length > sizeof got || hd_api->cp_mem->read(g->va, got, g->length) != PILOT_STATUS_OK) {
            snprintf(hd_why, sizeof hd_why, "cp_mem read failed at CP %#x", (unsigned)g->va);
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
        if (hd_api->cp_mem->read(hd_probe_reads[i].va, s + at, hd_probe_reads[i].length) != PILOT_STATUS_OK) {
            snprintf(hd_why, sizeof hd_why, "cp_mem read failed at CP %#x", (unsigned)hd_probe_reads[i].va);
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

static void *watch(void *arg)
{
    (void)arg;
    static uint8_t last[STATE_BYTES], now[STATE_BYTES];
    unsigned states = 0, polls = 0;
    uint64_t start = now_ms();
    for (;;) {
        polls++;
        const char *why = read_state(now);
        if (why) {
            say("result=failed after %u states: %s", states, why);
            return 0;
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
                return 0;
            }
        }
        if (now_ms() - start >= HD_PROBE_WINDOW_MS) {
            say("result=ok: read only; %u states over %u polls in %u ms; send pilot/modules/hd_probe/", states, polls,
                HD_PROBE_WINDOW_MS);
            return 0;
        }
        struct timespec pause = {HD_PROBE_POLL_MS / 1000u, (long)(HD_PROBE_POLL_MS % 1000u) * 1000000l};
        while (nanosleep(&pause, &pause)) {
        }
    }
}

#pragma GCC visibility pop

PilotStatus pilot_module_init(const PilotApi *api)
{
    if (!api || !api->mlog || !api->mlog->print) return PILOT_STATUS_INVALID_ARGUMENT;
    hd_api = api;
    if (!api->cp_mem || !api->cp_mem->read || !api->file) {
        say("result=refused: the loader has no CP read or file API; nothing read");
        return PILOT_STATUS_OK;
    }
    const char *why = guards_stock();
    if (why) {
        say("result=refused: %s; no working state read", why);
        return PILOT_STATUS_OK;
    }
    say("guards ok: the coprocessor code holds stock 6.02's bytes");
    pthread_attr_t attr;
    pthread_t thread;
    int started = pthread_attr_init(&attr) == 0 && pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED) == 0 &&
                  pthread_create(&thread, &attr, watch, 0) == 0;
    (void)pthread_attr_destroy(&attr);
    if (!started) {
        say("result=failed: no watch thread");
        return PILOT_STATUS_OK;
    }
    say("watching every %u ms for %u ms: set each HD frame rate on the movie screen in turn", HD_PROBE_POLL_MS,
        HD_PROBE_WINDOW_MS);
    return PILOT_STATUS_OK;
}
