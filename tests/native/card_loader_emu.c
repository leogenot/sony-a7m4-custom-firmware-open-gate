/*
 * Host simulation harness for the card loader (plans/card-loader.md, Check 4). GPL-3.0-only.
 *
 * Links the ported loader (built with -DPILOT_PORT_SYNC so pilot_port_run() drives the
 * poll loop inline) against Fsys and pf2 shims that stand in for the camera's card over
 * a temp directory given as argv[1]. Camera paths look like "B:/pilot/...": the drive
 * letter is ignored and the rest is resolved under that directory. pilot_memory.c is not
 * compiled on the host (it needs <link.h>), so its two entry points are supplied here.
 *
 * The staging root, poll rounds and delays come from -D overrides the test sets; the
 * loader logs to files on the "card" (log.txt, fuse.log, per-module logs), which the
 * Python test then reads.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "pilot.h"

#define EMU_FSYS_NOT_FOUND 0x80000051

void pilot_port_run(void);   /* pilot_entry.c, under -DPILOT_PORT_SYNC */

PilotStatus pilot_memory_read_impl(uintptr_t address, void *output, size_t length)
{
    (void)address; (void)output; (void)length;
    return PILOT_STATUS_UNSUPPORTED;
}

PilotStatus pilot_memory_patch_impl(uintptr_t address, const void *expected,
                                    const void *replacement, size_t length)
{
    (void)address; (void)expected; (void)replacement; (void)length;
    return PILOT_STATUS_UNSUPPORTED;
}

struct emu_handle { int fd; };

static char g_card_root[1024];

static int emu_map(const char *path, char *out, size_t capacity)
{
    const char *rest = path;
    if (path[0] && path[1] == ':') {           /* "X:/rest" -> <card>/rest */
        rest = path + 2;
        if (*rest == '/') ++rest;
    }
    int n = snprintf(out, capacity, "%s/%s", g_card_root, rest);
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
    (void)fsync(((struct emu_handle *)handle)->fd);     /* best effort; ARMED must reach disk before a crash */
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

int pf2_errnum(void) { return 0; }
int pf2_inerrnum(void) { return 0; }

int main(int argc, char **argv)
{
    if (argc < 2) {
        fprintf(stderr, "usage: %s <card-directory>\n", argv[0]);
        return 2;
    }
    snprintf(g_card_root, sizeof g_card_root, "%s", argv[1]);
    pilot_port_run();
    return 0;
}
