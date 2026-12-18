/*
 * Derived from Himpq/Pilot (https://github.com/Himpq/Pilot) patch/pilot_memory.c at
 * 6324db2 (appfw_range_callback, locate_appfw_range). Pilot is GPLv3; this file is
 * GPL-3.0-only. A7 IV port changes are listed in native/card-loader/NOTICE.md.
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * Camera only (needs <link.h>): finds a patch target among the loaded objects and
 * changes page protection for pilot_memory.c. The host simulation supplies its own.
 */
#define _GNU_SOURCE
#include "pilot_internal.h"

#include <link.h>
#include <string.h>
#include <sys/mman.h>

struct target_query {
    const char *basename;
    uint64_t elf_va;
    size_t length;
    int loaded;
    uintptr_t address;
    struct pilot_segment segment;
    int found;
};

static const char *target_basename(PilotTarget target)
{
    switch (target) {
    case PILOT_TARGET_APPFW: return "appFw.so";
    case PILOT_TARGET_LIBMPR: return "libmpr.so";
    }
    return 0;
}

static int target_callback(struct dl_phdr_info *info, size_t info_size, void *opaque)
{
    (void)info_size;
    struct target_query *query = opaque;
    const char *name = info->dlpi_name;
    if (!name) return 0;
    const char *slash = strrchr(name, '/');
    if (strcmp(slash ? slash + 1 : name, query->basename) != 0) return 0;
    query->loaded = 1;

    for (ElfW(Half) i = 0; i < info->dlpi_phnum; ++i) {
        const ElfW(Phdr) *phdr = &info->dlpi_phdr[i];
        if (phdr->p_type != PT_LOAD || !(phdr->p_flags & PF_R)) continue;
        if (query->elf_va < phdr->p_vaddr ||
            query->elf_va - phdr->p_vaddr > phdr->p_memsz ||
            query->length > phdr->p_memsz - (query->elf_va - phdr->p_vaddr))
            continue;
        uintptr_t start = (uintptr_t)info->dlpi_addr + (uintptr_t)phdr->p_vaddr;
        query->segment.start = start;
        query->segment.end = start + (uintptr_t)phdr->p_memsz;
        query->segment.protection = PROT_READ;
        if (phdr->p_flags & PF_W) query->segment.protection |= PROT_WRITE;
        if (phdr->p_flags & PF_X) query->segment.protection |= PROT_EXEC;
        query->address = (uintptr_t)info->dlpi_addr + (uintptr_t)query->elf_va;
        query->found = 1;
        return 1;
    }
    return 1;   /* the target is loaded but no readable segment holds the range */
}

PilotStatus pilot_target_locate(PilotTarget target,
                                uint64_t elf_va,
                                size_t length,
                                uintptr_t *address_out,
                                struct pilot_segment *segment_out)
{
    struct target_query query;
    memset(&query, 0, sizeof(query));
    query.basename = target_basename(target);
    if (!query.basename || !length) return PILOT_STATUS_INVALID_ARGUMENT;
    query.elf_va = elf_va;
    query.length = length;
    (void)dl_iterate_phdr(target_callback, &query);
    if (!query.loaded) return PILOT_STATUS_NOT_FOUND;   /* libmpr.so loads at run time */
    if (!query.found) return PILOT_STATUS_RANGE;
    *address_out = query.address;
    *segment_out = query.segment;
    return PILOT_STATUS_OK;
}

int pilot_target_protect(uintptr_t page_start, size_t length, int protection)
{
    return mprotect((void *)page_start, length, protection);
}
