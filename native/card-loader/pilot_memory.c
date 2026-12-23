/*
 * Derived from Himpq/Pilot (https://github.com/Himpq/Pilot) patch/pilot_memory.c at
 * 6324db2. Pilot is GPLv3; this file is GPL-3.0-only. A7 IV port changes are listed in
 * native/card-loader/NOTICE.md. SPDX-License-Identifier: GPL-3.0-only
 *
 * PilotApi.memory (ABI 3): reads and all-or-nothing patch sets on appFw.so and
 * libmpr.so by ELF virtual address. Finding a target and changing page protection are
 * pilot_target_locate/pilot_target_protect (pilot_target.c on the camera, the host
 * simulation in tests/native/card_loader_emu.c), so this file runs on both.
 */
#include "pilot_internal.h"

#include <pthread.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#define PILOT_MEMORY_READ_MAX 4096u
#define PILOT_PATCH_SET_MAX 64u

/* A resolved patch site: its absolute address and the pages around it. */
struct site {
    uintptr_t address;
    uintptr_t page_start;
    size_t page_length;
    int protection;
};

enum write_outcome {
    WRITE_OK = 0,
    WRITE_NOT_STARTED = 1,   /* the pages never became writable; memory unchanged */
    WRITE_LEFT_WRITABLE = 2  /* the bytes were written but the protection restore failed */
};

static pthread_mutex_t memory_lock = PTHREAD_MUTEX_INITIALIZER;
/* Set when a rollback failed: memory no longer matches what any module expects. */
static int cold_start_required;

static int gate_open(void)
{
    return __atomic_load_n(&g_pilot.optional_features_enabled, __ATOMIC_ACQUIRE);
}

static PilotStatus resolve(PilotTarget target, uint64_t elf_va, size_t length,
                           struct site *site)
{
    struct pilot_segment segment;
    PilotStatus status = pilot_target_locate(target, elf_va, length, &site->address,
                                             &segment);
    if (status != PILOT_STATUS_OK) return status;

    long page_size_value = sysconf(_SC_PAGESIZE);
    if (page_size_value <= 0) return PILOT_STATUS_SYSTEM;
    uintptr_t page = (uintptr_t)page_size_value;
    uintptr_t end = site->address + length;
    if (end > UINTPTR_MAX - (page - 1u)) return PILOT_STATUS_RANGE;
    /* The kernel maps whole pages, so the segment's own pages bound the change. */
    site->page_start = site->address & ~(page - 1u);
    uintptr_t page_end = (end + page - 1u) & ~(page - 1u);
    if (site->page_start < (segment.start & ~(page - 1u)) ||
        page_end > ((segment.end + page - 1u) & ~(page - 1u)))
        return PILOT_STATUS_RANGE;
    site->page_length = (size_t)(page_end - site->page_start);
    site->protection = segment.protection;
    return PILOT_STATUS_OK;
}

/* Make freshly written instructions visible to instruction fetch on every core. On the
 * camera this is the ARM ARM sequence written out: Zig 0.15.2's __clear_cache issues no
 * dsb ish between ic ivau and isb, so the isb could retire before the invalidate. */
static void sync_code(uintptr_t start, uintptr_t end)
{
#if defined(__aarch64__) && defined(__linux__)
    uint64_t ctr;
    __asm__ volatile("mrs %0, ctr_el0" : "=r"(ctr));
    uintptr_t data_line = (uintptr_t)4 << ((ctr >> 16) & 0xf);
    uintptr_t code_line = (uintptr_t)4 << (ctr & 0xf);
    for (uintptr_t line = start & ~(data_line - 1u); line < end; line += data_line)
        __asm__ volatile("dc cvau, %0" : : "r"(line) : "memory");
    __asm__ volatile("dsb ish" : : : "memory");
    for (uintptr_t line = start & ~(code_line - 1u); line < end; line += code_line)
        __asm__ volatile("ic ivau, %0" : : "r"(line) : "memory");
    __asm__ volatile("dsb ish\n\tisb" : : : "memory");
#else
    __builtin___clear_cache((char *)start, (char *)end);
#endif
}

static enum write_outcome write_site(const struct site *site, const void *bytes,
                                     size_t length)
{
    if (pilot_target_protect(site->page_start, site->page_length,
                             site->protection | PROT_WRITE) != 0)
        return WRITE_NOT_STARTED;
    memcpy((void *)site->address, bytes, length);
    sync_code(site->address, site->address + length);
    if (pilot_target_protect(site->page_start, site->page_length, site->protection) != 0)
        return WRITE_LEFT_WRITABLE;
    return WRITE_OK;
}

static PilotStatus memory_read(const PilotMemoryApi *memory, PilotTarget target,
                               uint64_t elf_va, void *output, size_t length)
{
    if (!memory || !output || !length || length > PILOT_MEMORY_READ_MAX)
        return PILOT_STATUS_INVALID_ARGUMENT;
    if (!gate_open()) return PILOT_STATUS_DISABLED;
    struct site site;
    PilotStatus status = resolve(target, elf_va, length, &site);
    if (status != PILOT_STATUS_OK) return status;
    memcpy(output, (const void *)site.address, length);
    return PILOT_STATUS_OK;
}

static int valid_patch(const PilotPatch *patch)
{
    return (patch->target == PILOT_TARGET_APPFW || patch->target == PILOT_TARGET_LIBMPR) &&
           patch->expected && patch->replacement && patch->length &&
           patch->length <= PILOT_PATCH_MAX_BYTES &&
           patch->elf_va <= UINT64_MAX - patch->length;
}

static int overlaps(const PilotPatch *a, const PilotPatch *b)
{
    return a->target == b->target && a->elf_va < b->elf_va + b->length &&
           b->elf_va < a->elf_va + a->length;
}

/* Puts back sites [0, count) in reverse order; returns 0 when every one is restored. */
static int roll_back(const PilotPatch *patches, const struct site *sites, size_t count)
{
    int failed = 0;
    while (count--) {
        if (write_site(&sites[count], patches[count].expected,
                       patches[count].length) != WRITE_OK)
            failed = 1;
    }
    return failed ? -1 : 0;
}

static PilotStatus memory_patch_set(const PilotMemoryApi *memory,
                                    const PilotPatch *patches, size_t count)
{
    if (!memory || !patches || !count || count > PILOT_PATCH_SET_MAX)
        return PILOT_STATUS_INVALID_ARGUMENT;
    for (size_t i = 0; i < count; ++i) {
        if (!valid_patch(&patches[i])) return PILOT_STATUS_INVALID_ARGUMENT;
        for (size_t j = 0; j < i; ++j) {
            if (overlaps(&patches[i], &patches[j])) return PILOT_STATUS_INVALID_ARGUMENT;
        }
    }
    if (!gate_open()) return PILOT_STATUS_DISABLED;

    struct site sites[PILOT_PATCH_SET_MAX];
    pthread_mutex_lock(&memory_lock);
    PilotStatus result = PILOT_STATUS_OK;
    if (cold_start_required) result = PILOT_STATUS_COLD_START_REQUIRED;
    for (size_t i = 0; result == PILOT_STATUS_OK && i < count; ++i)
        result = resolve(patches[i].target, patches[i].elf_va, patches[i].length, &sites[i]);
    for (size_t i = 0; result == PILOT_STATUS_OK && i < count; ++i) {
        if (memcmp((const void *)sites[i].address, patches[i].expected,
                   patches[i].length) != 0)
            result = PILOT_STATUS_CONFLICT;   /* nothing written yet */
    }
    for (size_t i = 0; result == PILOT_STATUS_OK && i < count; ++i) {
        enum write_outcome outcome = write_site(&sites[i], patches[i].replacement,
                                                patches[i].length);
        if (outcome == WRITE_OK) continue;
        /* Undo this site too when its bytes already changed. */
        size_t written = outcome == WRITE_LEFT_WRITABLE ? i + 1 : i;
        if (roll_back(patches, sites, written) == 0) {
            result = PILOT_STATUS_SYSTEM;
        } else {
            __atomic_store_n(&cold_start_required, 1, __ATOMIC_RELEASE);
            result = PILOT_STATUS_COLD_START_REQUIRED;
        }
    }
    pthread_mutex_unlock(&memory_lock);
    return result;
}

const PilotMemoryApi g_pilot_memory_api = {
    .struct_size = sizeof(PilotMemoryApi),
    .context = 0,
    .read = memory_read,
    .patch_set = memory_patch_set,
};
