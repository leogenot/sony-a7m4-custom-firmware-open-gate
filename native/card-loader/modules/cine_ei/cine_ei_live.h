/*
 * What cine_ei_probe.so and cine_ei.so share (plans/card-loader.md, M5 route B). GPL-3.0-only.
 *
 * Reads exclusion::exclusion_manager's live state in appFw.so's .bss (cine_ei_module.h), and only after the code that
 * defines where that state lives holds its stock 6.02 words. Read only: nothing here writes camera memory.
 *
 * Host seam: a test defines CINE_EI_EMU and cine_ei_appfw_base() before including the module.
 */
#ifndef CINE_EI_LIVE_H
#define CINE_EI_LIVE_H

#ifndef CINE_EI_EMU
#include <link.h>
#endif
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "pilot.h"
#include "cine_ei_module.h"

#define CINE_EI_GUARD_COUNT (sizeof cine_ei_guards / sizeof cine_ei_guards[0])
#define CINE_EI_COUNTER_BYTES (CINE_EI_COUNTER_COUNT * 4u)

#ifdef CINE_EI_EMU
uintptr_t cine_ei_appfw_base(void);
#else
static int cine_ei_appfw_callback(struct dl_phdr_info *info, size_t size, void *base)
{
    (void)size;
    if (!info->dlpi_name || !strstr(info->dlpi_name, "appFw.so")) return 0;
    *(uintptr_t *)base = (uintptr_t)info->dlpi_addr;
    return 1;
}

static uintptr_t cine_ei_appfw_base(void)
{
    uintptr_t base = 0;
    (void)dl_iterate_phdr(cine_ei_appfw_callback, &base);
    return base;
}
#endif

static const PilotApi *cine_ei_api;
static char cine_ei_why[192];

static void cine_ei_say(const char *format, ...)
{
    char line[256];
    va_list args;
    va_start(args, format);
    int n = vsnprintf(line, sizeof line, format, args);
    va_end(args);
    if (n > 0 && cine_ei_api && cine_ei_api->mlog && cine_ei_api->mlog->print)
        (void)cine_ei_api->mlog->print(cine_ei_api->mlog, line);
}

/* Each guard's words read back as stock 6.02's; otherwise why (the first mismatch), and nothing in .bss is read. */
static const char *cine_ei_guards_stock(uintptr_t base)
{
    for (size_t i = 0; i < CINE_EI_GUARD_COUNT; i++) {
        const cine_ei_guard *g = &cine_ei_guards[i];
        for (uint32_t k = 0; k < g->count; k++) {
            uint32_t word = 0;
            uint32_t va = g->va + 4u * k;
            if (cine_ei_api->memory_read(base + va, &word, sizeof word) != PILOT_STATUS_OK) {
                snprintf(cine_ei_why, sizeof cine_ei_why, "memory_read failed at appFw.so %#x", (unsigned)va);
                return cine_ei_why;
            }
            if (word != cine_ei_guard_words[g->first + k]) {
                snprintf(cine_ei_why, sizeof cine_ei_why,
                         "appFw.so %#x holds %08x, not stock 6.02's %08x (appFw.so %.12s...)", (unsigned)va,
                         (unsigned)word, (unsigned)cine_ei_guard_words[g->first + k], CINE_EI_APPFW_SHA256);
                return cine_ei_why;
            }
        }
    }
    return 0;
}

/* A snapshot of the counter array, and its fingerprint: FNV-1a 64 over its bytes, as 16 hex digits. */
static uint32_t cine_ei_counters[CINE_EI_COUNTER_COUNT];

static const char *cine_ei_counters_read(uintptr_t base, char fingerprint[17])
{
    if (cine_ei_api->memory_read(base + CINE_EI_COUNTERS, cine_ei_counters, CINE_EI_COUNTER_BYTES) != PILOT_STATUS_OK) {
        snprintf(cine_ei_why, sizeof cine_ei_why, "memory_read failed for the counter array at appFw.so %#x",
                 (unsigned)CINE_EI_COUNTERS);
        return cine_ei_why;
    }
    uint64_t hash = 0xcbf29ce484222325ull;
    const uint8_t *bytes = (const uint8_t *)cine_ei_counters;
    for (size_t i = 0; i < CINE_EI_COUNTER_BYTES; i++) hash = (hash ^ bytes[i]) * 0x100000001b3ull;
    snprintf(fingerprint, 17, "%016llx", (unsigned long long)hash);
    return 0;
}

#endif
