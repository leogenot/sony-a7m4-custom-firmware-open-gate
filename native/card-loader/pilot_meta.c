/*
 * Reads a module's .pilot.meta from its file bytes, before dlopen (docs/card-layout.md,
 * .pilot.meta). Original work for the A7 IV port; GPL-3.0-only.
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * Camera modules are AArch64 ELF and carry the section. Host simulations build Mach-O
 * modules, where PILOT_MODULE_META places the same bytes without a section; the host
 * build (-DPILOT_PORT_META_SCAN) finds them by their magic instead. No module code runs.
 */
#include "pilot_internal.h"

#include <string.h>

#define ELF_SHT_NOBITS 8u

static uint16_t le16(const unsigned char *p) { return (uint16_t)(p[0] | p[1] << 8); }

static uint32_t le32(const unsigned char *p)
{
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 |
           (uint32_t)p[3] << 24;
}

static uint64_t le64(const unsigned char *p)
{
    return (uint64_t)le32(p) | (uint64_t)le32(p + 4) << 32;
}

static int in_bounds(uint64_t offset, uint64_t size, size_t length)
{
    return offset <= length && size <= length - offset;
}

/* Copies the header at `section` (holding `size` bytes) and checks json_length fits. */
static PilotStatus take_header(const unsigned char *section, uint64_t size,
                               PilotMetaHeader *header_out)
{
    if (size < sizeof(PilotMetaHeader)) return PILOT_STATUS_INVALID_ARGUMENT;
    memcpy(header_out, section, sizeof(*header_out));
    if (header_out->json_length > size - sizeof(PilotMetaHeader))
        return PILOT_STATUS_INVALID_ARGUMENT;
    return PILOT_STATUS_OK;
}

static PilotStatus find_elf_section(const unsigned char *data, size_t length,
                                    PilotMetaHeader *header_out)
{
    if (length < 0x40 || data[4] != 2 /* ELFCLASS64 */ || data[5] != 1 /* LSB */)
        return PILOT_STATUS_INVALID_ARGUMENT;
    uint64_t shoff = le64(data + 0x28);
    uint16_t shentsize = le16(data + 0x3a);
    uint16_t shnum = le16(data + 0x3c);
    uint16_t shstrndx = le16(data + 0x3e);
    if (shentsize < 0x40 || shstrndx >= shnum ||
        !in_bounds(shoff, (uint64_t)shentsize * shnum, length))
        return PILOT_STATUS_INVALID_ARGUMENT;

    const unsigned char *strings = data + shoff + (uint64_t)shentsize * shstrndx;
    uint64_t strings_offset = le64(strings + 0x18);
    uint64_t strings_size = le64(strings + 0x20);
    if (!in_bounds(strings_offset, strings_size, length))
        return PILOT_STATUS_INVALID_ARGUMENT;

    static const char name[] = PILOT_META_SECTION;
    for (uint16_t i = 0; i < shnum; ++i) {
        const unsigned char *section = data + shoff + (uint64_t)shentsize * i;
        uint32_t name_offset = le32(section);
        if (name_offset >= strings_size || strings_size - name_offset < sizeof(name) ||
            memcmp(data + strings_offset + name_offset, name, sizeof(name)) != 0)
            continue;
        uint64_t offset = le64(section + 0x18);
        uint64_t size = le64(section + 0x20);
        if (le32(section + 4) == ELF_SHT_NOBITS || !in_bounds(offset, size, length))
            return PILOT_STATUS_INVALID_ARGUMENT;
        return take_header(data + offset, size, header_out);
    }
    return PILOT_STATUS_NOT_FOUND;
}

PilotStatus pilot_meta_find(const unsigned char *data,
                            size_t length,
                            PilotMetaHeader *header_out)
{
    if (!data || !header_out) return PILOT_STATUS_INVALID_ARGUMENT;
    if (length >= 4 && memcmp(data, "\x7f" "ELF", 4) == 0)
        return find_elf_section(data, length, header_out);
#ifdef PILOT_PORT_META_SCAN
    static const char magic[] = PILOT_META_MAGIC;   /* 10 bytes with its NUL */
    for (size_t offset = 0; length >= sizeof(PilotMetaHeader) &&
                            offset <= length - sizeof(PilotMetaHeader);
         offset += 4) {
        if (memcmp(data + offset, magic, sizeof(magic)) == 0)
            return take_header(data + offset, length - offset, header_out);
    }
#endif
    return PILOT_STATUS_NOT_FOUND;
}

/* NULL when the module may load with this loader, otherwise the log reason. */
const char *pilot_meta_check(const PilotMetaHeader *header, const char *id)
{
    if (memcmp(header->magic, PILOT_META_MAGIC, sizeof(header->magic)) != 0 ||
        header->format != PILOT_META_FORMAT)
        return "meta_invalid";
    if (header->abi != PILOT_ABI_VERSION) return "abi_mismatch";
    if (header->min_loader > PILOT_LOADER_REVISION) return "loader_too_old";
    if (header->min_api_size > sizeof(PilotApi)) return "api_too_small";
    if (header->needs & ~(uint32_t)PILOT_LOADER_FEATURES) return "needs_unsupported";
    if (!memchr(header->id, '\0', sizeof(header->id)) || strcmp(header->id, id) != 0)
        return "id_mismatch";
    return 0;
}
