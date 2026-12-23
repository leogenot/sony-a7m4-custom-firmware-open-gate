/*
 * Host simulation harness for the card loader (docs/card-layout.md). GPL-3.0-only.
 *
 * Links the loader (built with -DPILOT_PORT_SYNC so pilot_port_run() drives the poll loop
 * inline, and -DPILOT_PORT_META_SCAN so Mach-O test modules' metadata is found) against
 * Fsys and pf2 shims that stand in for the camera's cards:
 *
 *   card_loader_emu [B=<dir> C=<dir> ...]     one directory per mounted drive letter (none: no card)
 *   card_loader_emu --meta <file> <id>        run the .pilot.meta reader on a file
 *
 * Camera paths look like "B:/pilot/..."; the rest resolves under that drive's directory,
 * and an unmounted letter is NOT_FOUND. pilot_target.c is not compiled on the host (it
 * needs <link.h>): pilot_target_locate/pilot_target_protect here expose two buffers as
 * appFw.so and libmpr.so, with ELF VA 0 at each buffer's start. Environment:
 *   EMU_LIBMPR=absent      libmpr.so is not loaded (NOT_FOUND)
 *   EMU_PROTECT_FAIL=3,4   these calls to pilot_target_protect fail (1-based)
 *   EMU_LINGER_MS=<ms>     sleep after the loader returns (lets module threads run)
 *   EMU_LIBMPR_AFTER=<n>   libmpr.so is NOT_FOUND for the first <n> lookups, then loaded
 * Target memory starts as byte(va) = (va * 7 + 3) & 0xff.
 *
 * Card faults (tests/test_card_loader_hardening.py). Every Fsys entry point is a "call";
 * Fsys_Open with create, Fsys_Mkdir and Fsys_Write are also "events" (they change a card):
 *   EMU_CUT_CALL=<n>       power cut just before the <n>th call: _exit(86)
 *   EMU_CUT_EVENT=<n>      power cut at the <n>th event; EMU_CUT_MODE says how much of it lands:
 *                          before (none), torn (half of a write; creates/mkdirs land), after (all)
 *   EMU_PULL_CALL=<n>      every card is pulled just before the <n>th call
 *   EMU_SWAP_CALL=<n>      just before the <n>th call, drive B becomes EMU_SWAP_DIR (another card)
 *   EMU_MOUNT_ROUND=<n>    cards appear on the <n>th Fsys_GetMountDrives call (0 = never)
 *   EMU_CARD_BYTES=<n>     the cards hold <n> more bytes; then writes fail (a full card)
 *   EMU_READONLY=1         the cards are write-protected: write opens, creates and mkdirs fail
 *   EMU_STAT_BYTES=<n>     Fsys_Stat fills <n> bytes of its buffer (the camera's layout is not
 *                          glibc's struct stat)
 *   EMU_JOURNAL=<file>     one line per event: "create|mkdir|write <camera path>"
 *   EMU_LIST_SIZE=<n>      FindFirst/FindNext report every file's size as <n>
 * On a clean exit stderr ends with "emu calls=<n> events=<n> mount_calls=<n> read_bytes=<n>".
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

/* ---- card faults ---------------------------------------------------------------------- */

#define EMU_CUT_EXIT 86
#define EMU_FSYS_ERROR (-1)

static unsigned int g_calls, g_events, g_mount_calls;
static unsigned long g_read_bytes;
static long g_card_bytes = -1;   /* -1: unlimited */

static unsigned long env_number(const char *name, unsigned long fallback)
{
    const char *value = getenv(name);
    return value && *value ? strtoul(value, 0, 10) : fallback;
}

static int env_is(const char *name, const char *expected)
{
    const char *value = getenv(name);
    return value && strcmp(value, expected) == 0;
}

static int cards_visible(void)
{
    unsigned long round = env_number("EMU_MOUNT_ROUND", 1);
    return round && g_mount_calls >= round;
}

/* Runs at the top of every Fsys entry point. */
static void emu_call(void)
{
    unsigned int call = ++g_calls;
    if (call == env_number("EMU_CUT_CALL", 0)) _exit(EMU_CUT_EXIT);
    if (call == env_number("EMU_PULL_CALL", 0)) memset(g_drives, 0, sizeof g_drives);
    if (call == env_number("EMU_SWAP_CALL", 0) && getenv("EMU_SWAP_DIR"))
        snprintf(g_drives[1], sizeof g_drives[1], "%s", getenv("EMU_SWAP_DIR"));
}

static void journal(const char *kind, const char *path)
{
    const char *file = getenv("EMU_JOURNAL");
    if (!file) return;
    FILE *out = fopen(file, "a");
    if (!out) return;
    fprintf(out, "%s %s\n", kind, path);
    fclose(out);
}

/* Counts an event; returns how many of `length` bytes land, or exits for a cut. */
static size_t emu_event(const char *kind, const char *path, size_t length)
{
    journal(kind, path);
    if (++g_events != env_number("EMU_CUT_EVENT", 0)) return length;
    if (env_is("EMU_CUT_MODE", "before")) _exit(EMU_CUT_EXIT);
    if (env_is("EMU_CUT_MODE", "after")) return length;
    return length / 2;   /* torn: the caller lands this much, then calls emu_cut_now() */
}

static int emu_cut_pending(void)
{
    return g_events == env_number("EMU_CUT_EVENT", 0) && !env_is("EMU_CUT_MODE", "before");
}

static void emu_stats(void)
{
    fprintf(stderr, "emu calls=%u events=%u mount_calls=%u read_bytes=%lu\n", g_calls, g_events, g_mount_calls,
            g_read_bytes);
}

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
    static unsigned long libmpr_lookups;
    if (target == PILOT_TARGET_LIBMPR && ++libmpr_lookups <= env_number("EMU_LIBMPR_AFTER", 0))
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
    if (!root[0] || !cards_visible()) return 0;
    const char *rest = path + 2;
    if (*rest == '/') ++rest;
    int n = snprintf(out, capacity, "%s/%s", root, rest);
    return n > 0 && (size_t)n < capacity;
}

int Fsys_Stat(const char *path, void *stat_buffer)
{
    emu_call();
    char real[2048];
    struct stat info;
    if (!emu_map(path, real, sizeof real) || stat(real, &info) != 0)
        return EMU_FSYS_NOT_FOUND;
    if (stat_buffer)    /* the loader treats it opaquely */
        memset(stat_buffer, 0xa5, env_number("EMU_STAT_BYTES", sizeof(struct stat)));
    return 0;
}

/* `drive` is the card the handle was opened on: a pulled or swapped card fails it. */
struct emu_handle {
    int fd;
    char path[256];
    char root[1024];
    int drive;
};

static int handle_alive(const struct emu_handle *handle)
{
    return strcmp(g_drives[handle->drive], handle->root) == 0;
}

int Fsys_Open(const char *path, void **handle_out, int flags)
{
    emu_call();
    char real[2048];
    if (handle_out)
        *handle_out = 0;
    if (!emu_map(path, real, sizeof real))
        return EMU_FSYS_NOT_FOUND;
    if (flags != 1 && env_is("EMU_READONLY", "1"))
        return EMU_FSYS_ERROR;
    int open_flags = flags == 1 ? O_RDONLY
                   : flags == 2 ? O_RDWR
                   : O_WRONLY | O_CREAT | O_TRUNC;      /* 0xE = create */
    if (flags == 0xE) (void)emu_event("create", path, 0);
    int fd = open(real, open_flags, 0644);
    if (flags == 0xE && emu_cut_pending()) _exit(EMU_CUT_EXIT);
    if (fd < 0)
        return flags == 0xE ? EMU_FSYS_ERROR : EMU_FSYS_NOT_FOUND;
    struct emu_handle *handle = calloc(1, sizeof *handle);
    if (!handle) {
        close(fd);
        return EMU_FSYS_ERROR;
    }
    handle->fd = fd;
    handle->drive = path[0] - 'A';
    snprintf(handle->path, sizeof handle->path, "%s", path);
    snprintf(handle->root, sizeof handle->root, "%s", g_drives[handle->drive]);
    *handle_out = handle;
    return 0;
}

int Fsys_Read(void *handle, void *buffer, size_t length)
{
    emu_call();
    struct emu_handle *h = handle;
    if (!handle_alive(h)) return EMU_FSYS_ERROR;
    ssize_t count = read(h->fd, buffer, length);
    if (count > 0) g_read_bytes += (unsigned long)count;
    return (int)count;
}

int Fsys_Write(void *handle, const void *buffer, size_t length)
{
    emu_call();
    struct emu_handle *h = handle;
    if (!handle_alive(h)) return EMU_FSYS_ERROR;
    size_t lands = emu_event("write", h->path, length);
    if (g_card_bytes >= 0 && (long)lands > g_card_bytes) lands = (size_t)g_card_bytes;
    ssize_t written = lands ? write(h->fd, buffer, lands) : 0;
    if (emu_cut_pending()) _exit(EMU_CUT_EXIT);
    if (written < 0) return EMU_FSYS_ERROR;
    if (g_card_bytes >= 0) {
        g_card_bytes -= written;
        if (!written && length) return EMU_FSYS_ERROR;   /* full */
    }
    return (int)written;
}

int Fsys_Seek(void *handle, int64_t offset, int whence, int64_t *position_out)
{
    emu_call();
    struct emu_handle *h = handle;
    if (!handle_alive(h)) return EMU_FSYS_ERROR;
    int how = whence == 2 ? SEEK_END : whence == 0 ? SEEK_SET : SEEK_CUR;
    off_t position = lseek(h->fd, offset, how);
    if (position < 0)
        return EMU_FSYS_ERROR;
    if (position_out)
        *position_out = position;
    return 0;
}

int Fsys_Flush(void *handle)
{
    emu_call();
    struct emu_handle *h = handle;
    if (!handle_alive(h)) return EMU_FSYS_ERROR;
    (void)fsync(h->fd);     /* ARMED must reach disk before a crash */
    return 0;
}

int Fsys_Close(void *handle)
{
    emu_call();
    struct emu_handle *h = handle;
    int alive = handle_alive(h);
    int fd = h->fd;
    free(h);
    return close(fd) == 0 && alive ? 0 : EMU_FSYS_ERROR;
}

int Fsys_Mkdir(const char *path)
{
    emu_call();
    char real[2048];
    if (!emu_map(path, real, sizeof real) || env_is("EMU_READONLY", "1"))
        return EMU_FSYS_ERROR;
    struct stat info;
    if (stat(real, &info) == 0)
        return S_ISDIR(info.st_mode) ? 0 : EMU_FSYS_ERROR;
    (void)emu_event("mkdir", path, 0);
    int made = mkdir(real, 0755) == 0;
    if (emu_cut_pending()) _exit(EMU_CUT_EXIT);
    return made ? 0 : EMU_FSYS_ERROR;
}

uint32_t Fsys_GetMountDrives(void)
{
    ++g_mount_calls;
    uint32_t mask = 0;
    for (int i = 0; i < 26 && cards_visible(); ++i) {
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
        if (getenv("EMU_LIST_SIZE")) size = env_number("EMU_LIST_SIZE", 0);   /* what FILEINFO claims */
        memcpy(info + 8, &size, sizeof size);
        info[0x26] = S_ISDIR(st.st_mode) ? 0x10 : 0x20;
        return 0;
    }
}

int Fsys_FindFirst(const char *pattern, int attributes, void *fileinfo)
{
    emu_call();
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
    emu_call();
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
    for (int i = 1; i < argc; ++i) {
        const char *spec = argv[i];
        if (spec[0] < 'A' || spec[0] > 'Z' || spec[1] != '=') {
            fprintf(stderr, "bad drive spec %s\n", spec);
            return 2;
        }
        snprintf(g_drives[spec[0] - 'A'], sizeof g_drives[0], "%s", spec + 2);
    }
    emu_targets_init();
    if (getenv("EMU_CARD_BYTES")) g_card_bytes = (long)env_number("EMU_CARD_BYTES", 0);
    pilot_port_run();
    const char *linger = getenv("EMU_LINGER_MS");
    if (linger) {
        long ms = strtol(linger, 0, 10);
        struct timespec delay = {ms / 1000, (ms % 1000) * 1000000l};
        nanosleep(&delay, 0);
    }
    emu_stats();
    return 0;
}
