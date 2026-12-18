/*
 * Host simulation harness for the card loader (docs/card-layout.md). GPL-3.0-only.
 *
 * Links the loader (built with -DPILOT_PORT_SYNC so pilot_port_run() drives the poll loop
 * inline, and -DPILOT_PORT_META_SCAN so Mach-O test modules' metadata is found) against
 * Fsys and pf2 shims that stand in for the camera's cards:
 *
 *   card_loader_emu B=<dir> [C=<dir> ...]     one directory per mounted drive letter
 *   card_loader_emu --meta <file> <id>        run the .pilot.meta reader on a file
 *
 * Camera paths look like "B:/pilot/..."; the rest resolves under that drive's directory,
 * and an unmounted letter is NOT_FOUND. pilot_target.c is not compiled on the host (it
 * needs <link.h>): pilot_target_locate/pilot_target_protect here expose two buffers as
 * appFw.so and libmpr.so, with ELF VA 0 at each buffer's start. Environment:
 *   EMU_LIBMPR=absent      libmpr.so is not loaded (NOT_FOUND)
 *   EMU_PROTECT_FAIL=3,4   these calls to pilot_target_protect fail (1-based)
 *   EMU_LINGER_MS=<ms>     sleep after the loader returns (lets module threads run)
 * Target memory starts as byte(va) = (va * 7 + 3) & 0xff.
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "pilot_internal.h"

#define EMU_FSYS_NOT_FOUND 0x80000051
#define EMU_TARGET_BYTES 8192u

void pilot_port_run(void);   /* pilot_entry.c, under -DPILOT_PORT_SYNC */

static char g_drives[26][1024];

/* ---- patch targets ------------------------------------------------------------------ */

static unsigned char *g_targets[2];
static unsigned int g_protect_calls;

static void emu_targets_init(void)
{
    for (int t = 0; t < 2; ++t) {
        g_targets[t] = mmap(0, EMU_TARGET_BYTES, PROT_READ | PROT_WRITE,
                            MAP_PRIVATE | MAP_ANON, -1, 0);
        if (g_targets[t] == MAP_FAILED) _exit(70);
        for (unsigned int va = 0; va < EMU_TARGET_BYTES; ++va)
            g_targets[t][va] = (unsigned char)((va * 7u + 3u) & 0xffu);
    }
}

PilotStatus pilot_target_locate(PilotTarget target, uint64_t elf_va, size_t length,
                                uintptr_t *address_out, struct pilot_segment *segment_out)
{
    if ((target != PILOT_TARGET_APPFW && target != PILOT_TARGET_LIBMPR) || !length)
        return PILOT_STATUS_INVALID_ARGUMENT;
    const char *libmpr = getenv("EMU_LIBMPR");
    if (target == PILOT_TARGET_LIBMPR && libmpr && strcmp(libmpr, "absent") == 0)
        return PILOT_STATUS_NOT_FOUND;
    if (elf_va > EMU_TARGET_BYTES || length > EMU_TARGET_BYTES - elf_va)
        return PILOT_STATUS_RANGE;
    unsigned char *base = g_targets[target];
    *address_out = (uintptr_t)base + (uintptr_t)elf_va;
    segment_out->start = (uintptr_t)base;
    segment_out->end = (uintptr_t)base + EMU_TARGET_BYTES;
    segment_out->protection = PROT_READ | PROT_EXEC;
    return PILOT_STATUS_OK;
}

int pilot_target_protect(uintptr_t page_start, size_t length, int protection)
{
    (void)page_start; (void)length; (void)protection;
    unsigned int call = ++g_protect_calls;
    const char *fail = getenv("EMU_PROTECT_FAIL");
    for (const char *p = fail; p && *p;) {
        char *end = 0;
        unsigned long n = strtoul(p, &end, 10);
        if (end == p) break;
        if (n == call) return -1;
        p = *end == ',' ? end + 1 : end;
    }
    return 0;
}

/* ---- Fsys ----------------------------------------------------------------------------- */

static int emu_map(const char *path, char *out, size_t capacity)
{
    if (!path || !path[0] || path[1] != ':' || path[0] < 'A' || path[0] > 'Z')
        return 0;
    const char *root = g_drives[path[0] - 'A'];
    if (!root[0]) return 0;
    const char *rest = path + 2;
    if (*rest == '/') ++rest;
    int n = snprintf(out, capacity, "%s/%s", root, rest);
    return n > 0 && (size_t)n < capacity;
}

int Fsys_Stat(const char *path, void *stat_buffer)
{
    char real[2048];
    struct stat info;
    if (!emu_map(path, real, sizeof real) || stat(real, &info) != 0)
        return EMU_FSYS_NOT_FOUND;
    if (stat_buffer)
        memset(stat_buffer, 0, sizeof(struct stat));   /* the loader treats it opaquely */
    return 0;
}

struct emu_handle { int fd; };

int Fsys_Open(const char *path, void **handle_out, int flags)
{
    char real[2048];
    if (handle_out)
        *handle_out = 0;
    if (!emu_map(path, real, sizeof real))
        return EMU_FSYS_NOT_FOUND;
    int open_flags = flags == 1 ? O_RDONLY
                   : flags == 2 ? O_RDWR
                   : O_WRONLY | O_CREAT | O_TRUNC;      /* 0xE = create */
    int fd = open(real, open_flags, 0644);
    if (fd < 0)
        return flags == 0xE ? -1 : EMU_FSYS_NOT_FOUND;
    struct emu_handle *handle = malloc(sizeof *handle);
    if (!handle) {
        close(fd);
        return -1;
    }
    handle->fd = fd;
    *handle_out = handle;
    return 0;
}

int Fsys_Read(void *handle, void *buffer, size_t length)
{
    return (int)read(((struct emu_handle *)handle)->fd, buffer, length);
}

int Fsys_Write(void *handle, const void *buffer, size_t length)
{
    return (int)write(((struct emu_handle *)handle)->fd, buffer, length);
}

int Fsys_Seek(void *handle, int64_t offset, int whence, int64_t *position_out)
{
    int how = whence == 2 ? SEEK_END : whence == 0 ? SEEK_SET : SEEK_CUR;
    off_t position = lseek(((struct emu_handle *)handle)->fd, offset, how);
    if (position < 0)
        return -1;
    if (position_out)
        *position_out = position;
    return 0;
}

int Fsys_Flush(void *handle)
{
    (void)fsync(((struct emu_handle *)handle)->fd);     /* ARMED must reach disk before a crash */
    return 0;
}

int Fsys_Close(void *handle)
{
    struct emu_handle *h = handle;
    int fd = h->fd;
    free(h);
    return close(fd) == 0 ? 0 : -1;
}

int Fsys_Mkdir(const char *path)
{
    char real[2048];
    if (!emu_map(path, real, sizeof real))
        return -1;
    if (mkdir(real, 0755) == 0)
        return 0;
    return errno == EEXIST ? 0 : -1;
}

uint32_t Fsys_GetMountDrives(void)
{
    uint32_t mask = 0;
    for (int i = 0; i < 26; ++i) {
        if (g_drives[i][0]) mask |= 1u << i;
    }
    return mask;
}

/* FILEINFO as the loader reads it: name pointer at +0 (pointing into the buffer, here
 * at +0x200), size at +8, attribute at +0x26 (0x10 = directory). The open DIR* and the
 * directory's real path ride along at +0x40 and +0x400. */
static int emu_fill(unsigned char *info)
{
    DIR *dir = 0;
    memcpy(&dir, info + 0x40, sizeof dir);
    const char *directory = (const char *)info + 0x400;
    for (;;) {
        struct dirent *entry = readdir(dir);
        if (!entry) {
            closedir(dir);
            memset(info + 0x40, 0, sizeof dir);
            return PILOT_PORT_FIND_END;
        }
        if (strcmp(entry->d_name, ".") == 0 || strcmp(entry->d_name, "..") == 0)
            continue;
        char full[2048];
        struct stat st;
        snprintf(full, sizeof full, "%s/%s", directory, entry->d_name);
        if (stat(full, &st) != 0)
            continue;
        char *name = (char *)info + 0x200;
        snprintf(name, 256, "%s", entry->d_name);
        memcpy(info, &name, sizeof name);
        uint64_t size = (uint64_t)st.st_size;
        memcpy(info + 8, &size, sizeof size);
        info[0x26] = S_ISDIR(st.st_mode) ? 0x10 : 0x20;
        return 0;
    }
}

int Fsys_FindFirst(const char *pattern, int attributes, void *fileinfo)
{
    (void)attributes;
    char real[2048];
    if (!emu_map(pattern, real, sizeof real))
        return EMU_FSYS_NOT_FOUND;
    size_t length = strlen(real);
    if (length < 2 || strcmp(real + length - 2, "/*") != 0)
        return -1;
    real[length - 2] = '\0';
    DIR *dir = opendir(real);
    if (!dir)
        return EMU_FSYS_NOT_FOUND;
    unsigned char *info = fileinfo;
    memcpy(info + 0x40, &dir, sizeof dir);
    snprintf((char *)info + 0x400, 2048, "%s", real);
    return emu_fill(info);
}

int Fsys_FindNext(void *fileinfo)
{
    DIR *dir = 0;
    memcpy(&dir, (unsigned char *)fileinfo + 0x40, sizeof dir);
    return dir ? emu_fill(fileinfo) : PILOT_PORT_FIND_END;
}

int pf2_errnum(void) { return 0; }
int pf2_inerrnum(void) { return 0; }

/* ---- main ------------------------------------------------------------------------------ */

static int meta_mode(const char *path, const char *id)
{
    FILE *file = fopen(path, "rb");
    if (!file) return 2;
    static unsigned char data[PILOT_MODULE_MAX_BYTES];
    size_t length = fread(data, 1, sizeof data, file);
    fclose(file);
    PilotMetaHeader header;
    PilotStatus status = pilot_meta_find(data, length, &header);
    if (status != PILOT_STATUS_OK) {
        printf("meta status=%d\n", (int)status);
        return 0;
    }
    const char *reason = pilot_meta_check(&header, id);
    printf("meta id=%s abi=%u min_loader=%u min_api_size=%u needs=0x%x json_length=%u result=%s\n",
           header.id, header.abi, header.min_loader, header.min_api_size, header.needs,
           header.json_length, reason ? reason : "ok");
    return 0;
}

int main(int argc, char **argv)
{
    if (argc == 4 && strcmp(argv[1], "--meta") == 0)
        return meta_mode(argv[2], argv[3]);
    if (argc < 2) {
        fprintf(stderr, "usage: %s X=<card-directory>... | --meta <file> <id>\n", argv[0]);
        return 2;
    }
    for (int i = 1; i < argc; ++i) {
        const char *spec = argv[i];
        if (spec[0] < 'A' || spec[0] > 'Z' || spec[1] != '=') {
            fprintf(stderr, "bad drive spec %s\n", spec);
            return 2;
        }
        snprintf(g_drives[spec[0] - 'A'], sizeof g_drives[0], "%s", spec + 2);
    }
    emu_targets_init();
    pilot_port_run();
    const char *linger = getenv("EMU_LINGER_MS");
    if (linger) {
        long ms = strtol(linger, 0, 10);
        struct timespec delay = {ms / 1000, (ms % 1000) * 1000000l};
        nanosleep(&delay, 0);
    }
    return 0;
}
