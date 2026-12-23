/*
 * Ported from Himpq/Pilot (https://github.com/Himpq/Pilot) patch/pilot_fsys.c at 6324db2.
 * Pilot is GPLv3; this file is GPL-3.0-only. A7 IV port changes are listed in
 * native/card-loader/NOTICE.md; the card rules are in docs/card-layout.md.
 * SPDX-License-Identifier: GPL-3.0-only
 */
#define _GNU_SOURCE
#include "pilot_internal.h"

#include <dlfcn.h>
#include <errno.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

#define PILOT_FSYS_NOT_FOUND_STATUS 0x80000051u
#define PILOT_FSYS_OPEN_READ 1
#define PILOT_FSYS_OPEN_WRITE 2
#define PILOT_FSYS_OPEN_CREATE 0xE
#define PILOT_FSYS_SEEK_END 2

static int resolve_symbol(const char *name,
                          void *destination,
                          size_t size,
                          const char **missing_symbol_out)
{
    void *symbol = dlsym(RTLD_DEFAULT, name);
    if (!symbol || size != sizeof(symbol)) {
        if (missing_symbol_out && !*missing_symbol_out)
            *missing_symbol_out = name;
        return 0;
    }
    memcpy(destination, &symbol, size);
    return 1;
}

int pilot_fsys_resolve(struct pilot_fsys_api *api,
                       const char **missing_symbol_out)
{
    if (missing_symbol_out) *missing_symbol_out = 0;
    if (!api) {
        if (missing_symbol_out) *missing_symbol_out = "<api>";
        return 0;
    }
    memset(api, 0, sizeof(*api));

    int ok = 1;
    ok &= resolve_symbol("Fsys_Stat", &api->stat_path,
                         sizeof(api->stat_path), missing_symbol_out);
    ok &= resolve_symbol("Fsys_Open", &api->open_file,
                         sizeof(api->open_file), missing_symbol_out);
    ok &= resolve_symbol("Fsys_Read", &api->read_file,
                         sizeof(api->read_file), missing_symbol_out);
    ok &= resolve_symbol("Fsys_Write", &api->write_file,
                         sizeof(api->write_file), missing_symbol_out);
    ok &= resolve_symbol("Fsys_Seek", &api->seek_file,
                         sizeof(api->seek_file), missing_symbol_out);
    ok &= resolve_symbol("Fsys_Flush", &api->flush_file,
                         sizeof(api->flush_file), missing_symbol_out);
    ok &= resolve_symbol("Fsys_Close", &api->close_file,
                         sizeof(api->close_file), missing_symbol_out);
    ok &= resolve_symbol("Fsys_Mkdir", &api->mkdir_path,
                         sizeof(api->mkdir_path), missing_symbol_out);
    ok &= resolve_symbol("Fsys_FindFirst", &api->find_first,
                         sizeof(api->find_first), missing_symbol_out);
    ok &= resolve_symbol("Fsys_FindNext", &api->find_next,
                         sizeof(api->find_next), missing_symbol_out);
    ok &= resolve_symbol("pf2_errnum", &api->pf2_errnum,
                         sizeof(api->pf2_errnum), missing_symbol_out);
    ok &= resolve_symbol("pf2_inerrnum", &api->pf2_inerrnum,
                         sizeof(api->pf2_inerrnum), missing_symbol_out);
    /* Optional: without it the loader polls PILOT_PORT_DRIVE_LETTERS. */
    (void)resolve_symbol("Fsys_GetMountDrives", &api->mount_drives,
                         sizeof(api->mount_drives), 0);
    return ok;
}

static void set_check_diagnostic(
    struct pilot_fsys_check_diagnostic *diagnostic,
    const char *stage,
    int status,
    const struct pilot_fsys_api *api)
{
    if (!diagnostic) return;
    diagnostic->stage = stage;
    diagnostic->status = status;
    diagnostic->pf2_errno = api && api->pf2_errnum
        ? api->pf2_errnum() : -1;
    diagnostic->pf2_inner = api && api->pf2_inerrnum
        ? api->pf2_inerrnum() : -1;
}

int pilot_fsys_is_not_found(const struct pilot_fsys_api *api, int status)
{
    if (!api || (uint32_t)status != PILOT_FSYS_NOT_FOUND_STATUS)
        return 0;

    /* Fsys_Open can return NOT_FOUND while the PF2 error pair remains 0/0. */
    if (api->pf2_errnum) (void)api->pf2_errnum();
    if (api->pf2_inerrnum) (void)api->pf2_inerrnum();
    return 1;
}

int pilot_fsys_check_disable(const char *directory,
                             const char *marker,
                             const struct pilot_fsys_api *api,
                             struct pilot_fsys_check_diagnostic *diagnostic)
{
    if (diagnostic) {
        diagnostic->stage = "none";
        diagnostic->status = 0;
        diagnostic->pf2_errno = 0;
        diagnostic->pf2_inner = 0;
    }
    if (!directory || !marker || !api || !api->stat_path ||
        !api->open_file || !api->close_file || !api->pf2_errnum ||
        !api->pf2_inerrnum) {
        set_check_diagnostic(diagnostic, "invalid_args", -1, api);
        return -1;
    }

    struct stat parent_stat;
    memset(&parent_stat, 0, sizeof(parent_stat));
    int stat_status = api->stat_path(directory, &parent_stat);
    if (stat_status != 0) {
        set_check_diagnostic(diagnostic, "stat_directory", stat_status, api);
        return -1;
    }

    void *handle = 0;
    int status = api->open_file(marker, &handle, PILOT_FSYS_OPEN_READ);
    if (status == 0 && handle) {
        int close_status = api->close_file(handle);
        if (close_status == 0) return 1;
        set_check_diagnostic(diagnostic, "close_marker", close_status, api);
        return -1;
    }

    /* Read the thread-local PF2 error pair before making another Fsys call. */
    int not_found = pilot_fsys_is_not_found(api, status);
    set_check_diagnostic(diagnostic, "open_marker", status, api);
    if (not_found) {
        if (diagnostic) diagnostic->stage = "marker_absent";
        return 0;
    }
    return -1;
}

static PilotStatus read_status_to_pilot(int status)
{
    return status < 0 ? PILOT_STATUS_IO : PILOT_STATUS_OK;
}

PilotStatus pilot_fsys_read_all(const struct pilot_fsys_api *api,
                                const char *path,
                                void *buffer,
                                size_t capacity,
                                size_t *length_out,
                                int *not_found_out)
{
    if (length_out) *length_out = 0;
    if (not_found_out) *not_found_out = 0;
    if (!api || !api->open_file || !api->read_file || !api->close_file ||
        !path || !buffer || !capacity || !length_out)
        return PILOT_STATUS_INVALID_ARGUMENT;

    void *handle = 0;
    int status = api->open_file(path, &handle, PILOT_FSYS_OPEN_READ);
    if (status != 0 || !handle) {
        int not_found = pilot_fsys_is_not_found(api, status);
        if (not_found_out) *not_found_out = not_found;
        return not_found ? PILOT_STATUS_UNSUPPORTED : PILOT_STATUS_IO;
    }

    size_t used = 0;
    PilotStatus result = PILOT_STATUS_OK;
    while (used < capacity) {
        int count = api->read_file(handle, (char *)buffer + used,
                                   capacity - used);
        if (count < 0) {
            result = PILOT_STATUS_IO;
            break;
        }
        if (count == 0) break;
        if ((size_t)count > capacity - used) {
            result = PILOT_STATUS_IO;
            break;
        }
        used += (size_t)count;
    }

    if (result == PILOT_STATUS_OK && used == capacity) {
        unsigned char extra;
        int count = api->read_file(handle, &extra, sizeof(extra));
        if (count < 0) result = PILOT_STATUS_IO;
        else if (count > 0) result = PILOT_STATUS_RANGE;
    }

    int close_status = api->close_file(handle);
    if (result == PILOT_STATUS_OK && close_status != 0)
        result = read_status_to_pilot(close_status);
    if (result == PILOT_STATUS_OK) *length_out = used;
    return result;
}

static PilotStatus write_all(struct pilot_fsys_api *api,
                             void *handle,
                             const char *line,
                             size_t length)
{
    size_t written_total = 0;
    while (written_total < length) {
        int written = api->write_file(handle, line + written_total,
                                      length - written_total);
        if (written <= 0 || (size_t)written > length - written_total)
            return PILOT_STATUS_IO;
        written_total += (size_t)written;
    }
    if (api->flush_file(handle) != 0) return PILOT_STATUS_IO;
    return PILOT_STATUS_OK;
}

PilotStatus pilot_fsys_write_new_file(const char *path,
                                      const void *data,
                                      size_t length)
{
    if (!path || (!data && length)) return PILOT_STATUS_INVALID_ARGUMENT;
    struct pilot_fsys_api *api = &g_pilot.fsys;
    if (!api->open_file || !api->write_file || !api->flush_file ||
        !api->close_file)
        return PILOT_STATUS_IO;

    void *handle = 0;
    int status = api->open_file(path, &handle, PILOT_FSYS_OPEN_CREATE);
    if (status != 0 || !handle) return PILOT_STATUS_IO;

    PilotStatus result = PILOT_STATUS_OK;
    if (length) {
        size_t written_total = 0;
        const char *cursor = (const char *)data;
        while (written_total < length) {
            int written = api->write_file(handle, cursor + written_total,
                                          length - written_total);
            if (written <= 0 || (size_t)written > length - written_total) {
                result = PILOT_STATUS_IO;
                break;
            }
            written_total += (size_t)written;
        }
    }
    if (result == PILOT_STATUS_OK && api->flush_file(handle) != 0)
        result = PILOT_STATUS_IO;
    if (api->close_file(handle) != 0 && result == PILOT_STATUS_OK)
        result = PILOT_STATUS_IO;
    return result;
}

static PilotStatus append_path_locked(const char *path,
                                      const char *line,
                                      size_t length)
{
    struct pilot_fsys_api *api = &g_pilot.fsys;
    if (!path || !line || !length || length > 1024 ||
        !api->open_file || !api->seek_file ||
        !api->write_file || !api->flush_file || !api->close_file ||
        !api->pf2_errnum || !api->pf2_inerrnum)
        return PILOT_STATUS_INVALID_ARGUMENT;

    void *handle = 0;
    int status = api->open_file(path, &handle, PILOT_FSYS_OPEN_WRITE);
    if (status == 0 && handle) {
        int64_t position = 0;
        status = api->seek_file(handle, 0, PILOT_FSYS_SEEK_END, &position);
        PilotStatus result = status == 0
            ? write_all(api, handle, line, length) : PILOT_STATUS_IO;
        if (api->close_file(handle) != 0 && result == PILOT_STATUS_OK)
            result = PILOT_STATUS_IO;
        return result;
    }

    if (!pilot_fsys_is_not_found(api, status)) return PILOT_STATUS_IO;
    if (pilot_fsys_write_new_file(path, line, length) != PILOT_STATUS_OK)
        return PILOT_STATUS_IO;

    /* The mount helper creates a new file; reopen it so Fsys_Flush confirms
       the initial record before the caller enters any module code. */
    handle = 0;
    status = api->open_file(path, &handle, PILOT_FSYS_OPEN_WRITE);
    if (status != 0 || !handle) {
        (void)pilot_fsys_is_not_found(api, status);
        return PILOT_STATUS_IO;
    }
    PilotStatus result = api->flush_file(handle) == 0
        ? PILOT_STATUS_OK : PILOT_STATUS_IO;
    if (api->close_file(handle) != 0 && result == PILOT_STATUS_OK)
        result = PILOT_STATUS_IO;
    return result;
}

PilotStatus pilot_fsys_append(const char *path,
                              const char *line,
                              size_t length)
{
    pthread_mutex_lock(&g_pilot.log_lock);
    PilotStatus result = append_path_locked(path, line, length);
    pthread_mutex_unlock(&g_pilot.log_lock);
    return result;
}

PilotStatus pilot_fsys_list(const struct pilot_fsys_api *api,
                            const char *pattern,
                            pilot_dir_visit_fn visit,
                            void *context)
{
    if (!api || !api->find_first || !api->find_next || !pattern || !visit)
        return PILOT_STATUS_INVALID_ARGUMENT;
    unsigned char *fileinfo = calloc(1, PILOT_PORT_FILEINFO_BYTES);
    if (!fileinfo) return PILOT_STATUS_SYSTEM;

    /* Erlla's sounds scanner (native/custom-sounds/runtime/src/ap_sd_backend.c) reads
     * the same layout: a name pointer into the buffer at +0, the size at +8 and the
     * attribute byte at +0x26. Reject a pointer outside the buffer before reading. */
    const unsigned char *end = fileinfo + PILOT_PORT_FILEINFO_BYTES;
    PilotStatus result = PILOT_STATUS_OK;
    unsigned int visited = 0;
    int status = api->find_first(pattern, PILOT_PORT_FIND_ATTRIBUTES, fileinfo);
    while (status == 0) {
        if (++visited > 4096u) {
            result = PILOT_STATUS_RANGE;
            break;
        }
        const char *name = 0;
        memcpy(&name, fileinfo, sizeof(name));
        if (!name || (const unsigned char *)name < fileinfo ||
            (const unsigned char *)name >= end) {
            result = PILOT_STATUS_IO;
            break;
        }
        size_t length = 0;
        while ((const unsigned char *)name + length < end && name[length] &&
               length < sizeof(((struct pilot_dir_entry *)0)->name))
            ++length;
        int directory = fileinfo[PILOT_PORT_FILEINFO_ATTRIBUTE] &
                        PILOT_PORT_FILEINFO_DIRECTORY;
        if (!directory && length &&
            length < sizeof(((struct pilot_dir_entry *)0)->name) &&
            (const unsigned char *)name + length < end && !name[length]) {
            struct pilot_dir_entry entry;
            memcpy(entry.name, name, length);
            entry.name[length] = '\0';
            memcpy(&entry.size, fileinfo + PILOT_PORT_FILEINFO_SIZE,
                   sizeof(entry.size));
            if (visit(&entry, context)) break;
        }
        status = api->find_next(fileinfo);
    }
    if (result == PILOT_STATUS_OK && status != 0 && status != PILOT_PORT_FIND_END)
        result = PILOT_STATUS_IO;
    free(fileinfo);
    return result;
}

void pilot_log_printf(const char *format, ...)
{
    char line[768];
    size_t used = 0;
    if (pilot_time_utc_impl(line, sizeof(line)) == PILOT_STATUS_OK) {
        used = strlen(line);
        line[used++] = ' ';
    }
    va_list args;
    va_start(args, format);
    int count = vsnprintf(line + used, sizeof(line) - used - 1, format, args);
    va_end(args);
    if (count <= 0) return;
    used += (size_t)count < sizeof(line) - used - 1 ? (size_t)count
                                                    : sizeof(line) - used - 2;
    line[used++] = '\n';
    (void)pilot_log_append(line, used, 0);
}

PilotStatus pilot_log_append(const char *line,
                             size_t length,
                             int optional_api_call)
{
    if (!line || !length || length > 1024) return PILOT_STATUS_INVALID_ARGUMENT;
    if (optional_api_call && !g_pilot.optional_features_enabled)
        return PILOT_STATUS_DISABLED;
    if (!g_pilot.log_path[0])
        return PILOT_STATUS_IO;

    pthread_mutex_lock(&g_pilot.log_lock);
    struct pilot_fsys_api *api = &g_pilot.fsys;
    PilotStatus result = PILOT_STATUS_IO;
    if (api->open_file && api->write_file && api->seek_file &&
        api->flush_file && api->close_file && api->pf2_errnum &&
        api->pf2_inerrnum) {
        void *handle = 0;
        int status = api->open_file(g_pilot.log_path, &handle,
                                    PILOT_FSYS_OPEN_WRITE);
        if (status == 0 && handle) {
            int64_t position = 0;
            status = api->seek_file(handle, 0, PILOT_FSYS_SEEK_END, &position);
            if (status == 0)
                result = write_all(api, handle, line, length);
            if (api->close_file(handle) != 0 && result == PILOT_STATUS_OK)
                result = PILOT_STATUS_IO;
        } else {
            /* Fsys_Open failure state belongs to this worker; consume it now. */
            int not_found = pilot_fsys_is_not_found(api, status);
            if (not_found) {
                void *create_handle = 0;
                int create_status = api->open_file(g_pilot.log_path,
                                                   &create_handle,
                                                   PILOT_FSYS_OPEN_CREATE);
                if (create_status == 0 && create_handle) {
                    result = write_all(api, create_handle, line, length);
                    if (api->close_file(create_handle) != 0 &&
                        result == PILOT_STATUS_OK)
                        result = PILOT_STATUS_IO;
                }
            }
        }
    }
    pthread_mutex_unlock(&g_pilot.log_lock);
    return result;
}
