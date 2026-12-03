/*
 * Host simulation of the HD probe card module (plans/card-loader.md, M6). GPL-3.0-only.
 *
 * Models the real loader: Pilot's cp_mem is present but every call returns PILOT_STATUS_UNSUPPORTED, as
 * native/card-loader/pilot_cp_mem.c ships it. CP RAM is 32 MB (0x5a where not set) served the way
 * tests/native/open_gate_emu.c serves it to og_mem.c: libsencore's dmm_alloc, dmm_free and sen_dma_transfer, and
 * /dev/mem's DMA-buffer mapping, all faked. hd_probe.c is included with HD_PROBE_EMU and a short poll. og_read,
 * og_write and og_pwrite are deliberately not defined, so the probe can't build here if it calls them.
 *
 * Commands on stdin, in order:
 *
 *   cp <va> <hex>             CP memory at <va> holds these bytes from the start
 *   at <poll> <va> <hex>      from poll <poll> on (1 = the first), CP memory at <va> holds these bytes
 *   fail <va>                 a DMA whose lines hold <va> fails
 *   nosencore                 libsencore's functions are not loaded
 *   sencore <try>             libsencore's functions are loaded from the probe's try <try> on (1 = the first)
 *   init                      pilot_module_init, then wait for the "result=" line
 *
 * Report: "log <line>", "w <name> <length> <fnv1a64>" per write_bytes, "W <what> <addr>" per write to the camera
 * (a DMA to the CP, a cp_mem write or patch, a memory_patch: the probe must make none), "r cp_mem <va>" per cp_mem
 * read, "dma <cp-line> <bytes>" per DMA from the CP, then after the run "d <va> <byte>" per CP byte that differs from
 * before init (setup changes from "at" excluded), "free <freed> opens <opened>" (DMA buffers freed, /dev/mem opens)
 * and "end".
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

/* og_sys.h, faked: the probe's /dev/mem calls land here. */
#define OG_SYS_H
#define OG_O_RDWR 2
#define OG_O_SYNC 0x1000
#define OG_O_CLOEXEC 0
enum { FD_SYNC = 10 };
static long sync_opens;
static long og_openat(const char *path, long flags, long mode)
{
    (void)mode;
    if (!strcmp(path, "/dev/mem") && (flags & OG_O_SYNC) && (flags & OG_O_RDWR)) {
        sync_opens++;
        return FD_SYNC;
    }
    printf("FAIL openat %s %#lx\n", path, flags);
    return -1;
}
static long og_close(long fd) { (void)fd; return 0; }
static void *og_mmap(unsigned long len, long fd, uint64_t offset);
static void og_munmap(void *at, unsigned long len) { (void)at; (void)len; }

#include "../../native/card-loader/modules/open_gate/og_config.h"   /* libsencore's names, the DMA window */

#define HD_PROBE_EMU
#define HD_PROBE_POLL_MS 2u
#define HD_PROBE_WINDOW_MS 200u
#define HD_PROBE_READY_MS 20u
#include "hd_probe.c"

#define CP_BYTES 0x2000000u
#define PHYS (OG_DMM_PHYS_MIN + 0x10000ull)
static uint8_t *cpram, *dmabuf;
static struct change { unsigned poll; uint32_t va, n; uint8_t bytes[512]; } changes[16];
static unsigned change_count, polls, frees;
static uint64_t last_line = ~0ull;
static uint32_t fail_va = 0xffffffffu;
static unsigned sencore_from = 1, sencore_tries;
static volatile int finished;

static void *og_mmap(unsigned long len, long fd, uint64_t offset)
{
    if (fd == FD_SYNC && offset == PHYS && len == 0x1000) return dmabuf;
    printf("FAIL mmap fd %ld offset %#llx len %#lx\n", fd, (unsigned long long)offset, len);
    return 0;
}

static uint64_t fake_alloc(uint32_t n, uint32_t *handle) { (void)n; *handle = 7; return PHYS; }
static void fake_free(uint32_t handle) { if (handle == 7) frees++; }

/* A poll starts with the DMA of reads[0]'s line, after a DMA of any other line. */
static int fake_dma(int direction, uint64_t src, uint64_t dst, uint32_t n)
{
    uint64_t cp_at = direction == 0 ? src : dst, phys = direction == 0 ? dst : src;
    if (direction != 0) {
        printf("W dma_to_cp %#llx\n", (unsigned long long)cp_at);
        return -1;
    }
    if (cp_at + n > CP_BYTES || phys < PHYS || phys + n > PHYS + 0x1000 || (cp_at | n) & 63u) {
        printf("FAIL dma out of range or not whole lines: cp %#llx n %u\n", (unsigned long long)cp_at, n);
        exit(1);
    }
    uint64_t first = hd_probe_reads[0].va & ~63u;
    if (cp_at == first && last_line != first) {
        polls++;
        for (unsigned i = 0; i < change_count; i++)
            if (changes[i].poll == polls) memcpy(cpram + changes[i].va, changes[i].bytes, changes[i].n);
    }
    last_line = cp_at;
    printf("dma %#llx %u\n", (unsigned long long)cp_at, n);
    if (fail_va >= cp_at && fail_va < cp_at + n) return -1;
    memcpy(dmabuf + (phys - PHYS), cpram + cp_at, n);
    return 0;
}

void *hd_probe_sencore(const char *name)
{
    if (!strcmp(name, OG_SYM_DMM_ALLOC)) sencore_tries++;   /* cp_open looks dmm_alloc up first */
    if (!sencore_from || sencore_tries < sencore_from) return 0;
    if (!strcmp(name, OG_SYM_DMM_ALLOC)) return (void *)fake_alloc;
    if (!strcmp(name, OG_SYM_DMM_FREE)) return (void *)fake_free;
    if (!strcmp(name, OG_SYM_DMA)) return (void *)fake_dma;
    return 0;
}

/* Pilot's cp_mem as the loader ships it (pilot_cp_mem.c): every call UNSUPPORTED. */
static PilotStatus stub_read(uint64_t address, void *output, size_t length)
{
    (void)output, (void)length;
    printf("r cp_mem %#llx\n", (unsigned long long)address);
    return PILOT_STATUS_UNSUPPORTED;
}

static PilotStatus stub_write(uint64_t address, const void *input, size_t length)
{
    (void)input, (void)length;
    printf("W cp_mem_write %#llx\n", (unsigned long long)address);
    return PILOT_STATUS_UNSUPPORTED;
}

static PilotStatus stub_patch(uint64_t address, const void *expected, const void *replacement, size_t length)
{
    (void)expected, (void)replacement, (void)length;
    printf("W cp_mem_patch %#llx\n", (unsigned long long)address);
    return PILOT_STATUS_UNSUPPORTED;
}

static PilotStatus memory_patch(uintptr_t address, const void *expected, const void *replacement, size_t length)
{
    (void)expected, (void)replacement, (void)length;
    printf("W memory_patch %#lx\n", (unsigned long)address);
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
    static PilotCpMemApi cp_mem = {sizeof cp_mem, 0, stub_read, stub_write, stub_patch, 0, 0};
    static PilotFileApi file = {sizeof file, 0, 0, 0, 0, 0, file_write_bytes, 0};
    static PilotModuleLogApi mlog = {0, log_print};
    static PilotApi api = {PILOT_ABI_VERSION, sizeof api, 0, 0, 0, 0, memory_patch, 0, &file, 0, &mlog, &cp_mem, 0};
    char line[4096], hex[2048];
    static uint8_t bytes[1024];
    setvbuf(stdout, 0, _IOLBF, 0);
    cpram = malloc(CP_BYTES);
    memset(cpram, 0x5a, CP_BYTES);
    /* Exactly the 4 KB DMA buffer, from the heap, so AddressSanitizer catches any access past it. (A PROT_NONE guard
     * page does nothing on 16 KB-page Macs: mprotect of 4 KB inside a 16 KB page fails with EINVAL.) */
    dmabuf = aligned_alloc(0x1000, 0x1000);
    uint8_t *before = malloc(CP_BYTES);
    while (fgets(line, sizeof line, stdin)) {
        unsigned va, poll;
        if (sscanf(line, "cp %x %2047s", &va, hex) == 2) {
            size_t n = unhex(hex, bytes, sizeof bytes);
            if (va + n > CP_BYTES) return 2;
            memcpy(cpram + va, bytes, n);
        } else if (sscanf(line, "at %u %x %2047s", &poll, &va, hex) == 3) {
            if (change_count == 16) return 2;
            struct change *c = &changes[change_count++];
            c->poll = poll;
            c->va = va;
            c->n = (uint32_t)unhex(hex, c->bytes, sizeof c->bytes);
            if (va + c->n > CP_BYTES) return 2;
        } else if (sscanf(line, "fail %x", &va) == 1) {
            fail_va = va;
        } else if (!strncmp(line, "nosencore", 9)) {
            sencore_from = 0;
        } else if (sscanf(line, "sencore %u", &poll) == 1) {
            sencore_from = poll;
        } else if (!strncmp(line, "init", 4)) {
            memcpy(before, cpram, CP_BYTES);
            for (unsigned i = 0; i < change_count; i++)   /* "at" changes are the camera's, not the probe's */
                memcpy(before + changes[i].va, changes[i].bytes, changes[i].n);
            PilotStatus s = pilot_module_init(&api);
            printf("init %d\n", (int)s);
            for (unsigned waited = 0; !finished && waited < 5000; waited++) usleep(1000);
            usleep(20000);   /* the thread frees the DMA buffer after its "result=" line */
            for (uint32_t i = 0; i < CP_BYTES; i++)
                if (before[i] != cpram[i]) printf("d %#x %02x\n", i, cpram[i]);
            printf("free %u opens %ld\n", frees, sync_opens);
        }
    }
    printf("end\n");
    return 0;
}
