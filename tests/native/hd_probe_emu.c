/*
 * Host simulation of the HD probe card module (plans/card-loader.md, M6). GPL-3.0-only.
 *
 * Includes hd_probe.c with HD_PROBE_EMU and a short poll, so the module runs unchanged against fake coprocessor
 * memory. Commands on stdin, in order:
 *
 *   cp <va> <hex>             CP memory at <va> holds these bytes from the start
 *   at <poll> <va> <hex>      from poll <poll> on (1 = the first), CP memory at <va> holds these bytes
 *   fail <va>                 a cp_mem read that starts at <va> fails
 *   nocp                      the loader has no cp_mem API
 *   init                      pilot_module_init, then wait for the "result=" line
 *
 * Report: "log <line>", "w <name> <length> <fnv1a64>" per write_bytes, "W <va>" per cp_mem write, patch or
 * memory_patch call (the probe must make none), "end".
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define HD_PROBE_EMU
#define HD_PROBE_POLL_MS 2u
#define HD_PROBE_WINDOW_MS 200u
#include "hd_probe.c"

static struct window { uint32_t va, n; uint8_t *bytes; } windows[32];
static unsigned window_count;
static struct change { unsigned poll; uint32_t va, n; uint8_t bytes[512]; } changes[16];
static unsigned change_count, polls;
static uint32_t fail_va = 0xffffffffu;
static volatile int finished;

static void put(uint32_t va, const uint8_t *bytes, uint32_t n)
{
    for (unsigned i = 0; i < window_count; i++) {
        struct window *w = &windows[i];
        if (va >= w->va && va + n <= w->va + w->n) {
            memcpy(w->bytes + (va - w->va), bytes, n);
            return;
        }
    }
    if (window_count == 32) exit(2);
    struct window *w = &windows[window_count++];
    w->va = va;
    w->n = n;
    w->bytes = malloc(n);
    memcpy(w->bytes, bytes, n);
}

static PilotStatus cp_read(uint64_t address, void *output, size_t length)
{
    if (address == fail_va) return PILOT_STATUS_IO;
    if (address == hd_probe_reads[0].va) {
        polls++;
        for (unsigned i = 0; i < change_count; i++)
            if (changes[i].poll == polls) put(changes[i].va, changes[i].bytes, changes[i].n);
    }
    for (unsigned i = 0; i < window_count; i++) {
        struct window *w = &windows[i];
        if (address >= w->va && address + length <= (uint64_t)w->va + w->n) {
            memcpy(output, w->bytes + (address - w->va), length);
            return PILOT_STATUS_OK;
        }
    }
    return PILOT_STATUS_RANGE;
}

static PilotStatus cp_write(uint64_t address, const void *input, size_t length)
{
    (void)input, (void)length;
    printf("W %#llx\n", (unsigned long long)address);
    return PILOT_STATUS_SYSTEM;
}

static PilotStatus cp_patch(uint64_t address, const void *expected, const void *replacement, size_t length)
{
    (void)expected, (void)replacement, (void)length;
    printf("W %#llx\n", (unsigned long long)address);
    return PILOT_STATUS_SYSTEM;
}

static PilotStatus memory_patch(uintptr_t address, const void *expected, const void *replacement, size_t length)
{
    (void)expected, (void)replacement, (void)length;
    printf("W appfw %#lx\n", (unsigned long)address);
    return PILOT_STATUS_SYSTEM;
}

static PilotStatus file_write_bytes(const PilotFileApi *file, const char *name, const void *data, size_t length)
{
    (void)file;
    uint64_t hash = 0xcbf29ce484222325ull;
    for (size_t i = 0; i < length; i++) hash = (hash ^ ((const uint8_t *)data)[i]) * 0x100000001b3ull;
    printf("w %s %zu %016llx\n", name, length, (unsigned long long)hash);
    return PILOT_STATUS_OK;
}

static PilotStatus log_print(const PilotModuleLogApi *log, const char *message)
{
    (void)log;
    printf("log %s\n", message);
    fflush(stdout);
    if (!strncmp(message, "result=", 7)) finished = 1;
    return PILOT_STATUS_OK;
}

static size_t unhex(const char *text, uint8_t *out, size_t cap)
{
    size_t n = 0;
    unsigned byte;
    while (n < cap && sscanf(text + 2 * n, "%2x", &byte) == 1) out[n++] = (uint8_t)byte;
    return n;
}

int main(void)
{
    static PilotCpMemApi cp = {sizeof cp, 0, cp_read, cp_write, cp_patch, 0, 0};
    static PilotFileApi file = {sizeof file, 0, 0, 0, 0, 0, file_write_bytes, 0};
    static PilotModuleLogApi mlog = {0, log_print};
    static PilotApi api = {PILOT_ABI_VERSION, sizeof api, 0, 0, 0, 0, memory_patch, 0, &file, 0, &mlog, &cp, 0};
    char line[4096], hex[2048];
    static uint8_t bytes[1024];
    while (fgets(line, sizeof line, stdin)) {
        unsigned va, poll;
        if (sscanf(line, "cp %x %2047s", &va, hex) == 2) {
            put(va, bytes, (uint32_t)unhex(hex, bytes, sizeof bytes));
        } else if (sscanf(line, "at %u %x %2047s", &poll, &va, hex) == 3) {
            struct change *c = &changes[change_count++];
            c->poll = poll;
            c->va = va;
            c->n = (uint32_t)unhex(hex, c->bytes, sizeof c->bytes);
        } else if (sscanf(line, "fail %x", &va) == 1) {
            fail_va = va;
        } else if (!strncmp(line, "nocp", 4)) {
            api.cp_mem = 0;
        } else if (!strncmp(line, "init", 4)) {
            PilotStatus s = pilot_module_init(&api);
            printf("init %d\n", (int)s);
            for (unsigned waited = 0; !finished && waited < 5000; waited++) usleep(1000);
            /* init returns at once on a refusal; then "result=" is already logged */
        }
    }
    printf("end\n");
    return 0;
}
