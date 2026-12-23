/*
 * Per-module crash guard records (docs/card-layout.md, Crash guard).
 * Derived from the whole-set fuse in Himpq/Pilot (https://github.com/Himpq/Pilot)
 * patch/pilot_fsys.c at 6324db2 (pilot_fuse_read_state/pilot_fuse_append_state). Pilot is
 * GPLv3; this file is GPL-3.0-only. Changes are listed in native/card-loader/NOTICE.md.
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * The loader is the only writer of pilot/state/<id>/fuse.log; the picker only writes
 * pilot/state/<id>/retry. A record is one line:
 *   PILOT_FUSE state=ARMED|COMPLETE|TRIPPED|RETRY retry=<token or -> so=<fnv64, 16 hex>
 */
#define _GNU_SOURCE
#include "pilot_internal.h"

#include <stdio.h>
#include <string.h>

#define PILOT_FSYS_OPEN_READ 1
#define PILOT_FSYS_SEEK_SET 0
#define PILOT_FSYS_SEEK_END 2
#define PILOT_FUSE_TAIL 256u

static const char *const state_names[] = {
    [PILOT_FUSE_STATE_ARMED] = "ARMED",
    [PILOT_FUSE_STATE_COMPLETE] = "COMPLETE",
    [PILOT_FUSE_STATE_TRIPPED] = "TRIPPED",
    [PILOT_FUSE_STATE_RETRY] = "RETRY",
};

static int state_path(char *path, size_t capacity, const char *id,
                      const char *leaf)
{
    int length = leaf
        ? snprintf(path, capacity, "%c:/pilot/state/%s/%s", g_pilot.drive_letter,
                   id, leaf)
        : snprintf(path, capacity, "%c:/pilot/state/%s", g_pilot.drive_letter, id);
    return length > 0 && (size_t)length < capacity;
}

static int valid_token(const char *text, size_t length)
{
    if (length != PILOT_TOKEN_CHARS) return 0;
    for (size_t i = 0; i < length; ++i) {
        char ch = text[i];
        if (!((ch >= '0' && ch <= '9') || (ch >= 'a' && ch <= 'f') ||
              (ch >= 'A' && ch <= 'F')))
            return 0;
    }
    return 1;
}

/* Reads up to the last PILOT_FUSE_TAIL bytes of `path`; *not_found_out is set when
 * the file is absent. */
static PilotStatus read_tail(const char *path, char *tail, size_t *used_out,
                             int *not_found_out)
{
    struct pilot_fsys_api *api = &g_pilot.fsys;
    *used_out = 0;
    *not_found_out = 0;
    void *handle = 0;
    int status = api->open_file(path, &handle, PILOT_FSYS_OPEN_READ);
    if (status != 0 || !handle) {
        *not_found_out = pilot_fsys_is_not_found(api, status);
        return *not_found_out ? PILOT_STATUS_OK : PILOT_STATUS_IO;
    }
    int64_t end = 0;
    int64_t position = 0;
    PilotStatus result = PILOT_STATUS_OK;
    if (api->seek_file(handle, 0, PILOT_FSYS_SEEK_END, &end) != 0 || end < 0)
        result = PILOT_STATUS_IO;
    int64_t start = end > (int64_t)PILOT_FUSE_TAIL ? end - (int64_t)PILOT_FUSE_TAIL : 0;
    if (result == PILOT_STATUS_OK &&
        api->seek_file(handle, start, PILOT_FSYS_SEEK_SET, &position) != 0)
        result = PILOT_STATUS_IO;
    size_t used = 0;
    while (result == PILOT_STATUS_OK && used < PILOT_FUSE_TAIL) {
        int count = api->read_file(handle, tail + used, PILOT_FUSE_TAIL - used);
        if (count < 0 || (size_t)count > PILOT_FUSE_TAIL - used) {
            result = PILOT_STATUS_IO;
            break;
        }
        if (count == 0) break;
        used += (size_t)count;
    }
    if (api->close_file(handle) != 0 && result == PILOT_STATUS_OK)
        result = PILOT_STATUS_IO;
    if (result == PILOT_STATUS_OK) *used_out = used;
    return result;
}

static enum pilot_fuse_state parse_record(const char *line, size_t length,
                                          char token[PILOT_TOKEN_CHARS + 1])
{
    char text[128];
    if (!length || length >= sizeof(text)) return PILOT_FUSE_STATE_INVALID;
    memcpy(text, line, length);
    text[length] = '\0';

    char state[16] = {0};
    char retry[PILOT_TOKEN_CHARS + 2] = {0};
    char so[PILOT_TOKEN_CHARS + 1] = {0};
    int consumed = 0;
    if (sscanf(text, "PILOT_FUSE state=%15s retry=%17s so=%16[0-9a-fA-F]%n", state,
               retry, so, &consumed) != 3 ||
        consumed != (int)length || strlen(so) != PILOT_TOKEN_CHARS)
        return PILOT_FUSE_STATE_INVALID;
    if (strcmp(retry, "-") == 0) {
        token[0] = '\0';
    } else if (valid_token(retry, strlen(retry))) {
        memcpy(token, retry, PILOT_TOKEN_CHARS + 1);
    } else {
        return PILOT_FUSE_STATE_INVALID;
    }
    for (int s = PILOT_FUSE_STATE_ARMED; s <= PILOT_FUSE_STATE_RETRY; ++s) {
        if (strcmp(state, state_names[s]) == 0) return (enum pilot_fuse_state)s;
    }
    return PILOT_FUSE_STATE_INVALID;
}

PilotStatus pilot_fuse_open(struct pilot_fuse *fuse,
                            const char *id,
                            uint64_t so_hash,
                            enum pilot_fuse_state *latest_out)
{
    *latest_out = PILOT_FUSE_STATE_INVALID;
    memset(fuse, 0, sizeof(*fuse));
    size_t id_length = id ? strlen(id) : 0;
    if (!id_length || id_length >= sizeof(fuse->id)) return PILOT_STATUS_INVALID_ARGUMENT;
    memcpy(fuse->id, id, id_length + 1);
    fuse->so_hash = so_hash;

    char path[96];
    if (!state_path(path, sizeof(path), id, "fuse.log")) return PILOT_STATUS_RANGE;
    char tail[PILOT_FUSE_TAIL];
    size_t used = 0;
    int not_found = 0;
    PilotStatus status = read_tail(path, tail, &used, &not_found);
    if (status != PILOT_STATUS_OK) return status;
    if (not_found || !used) {
        *latest_out = PILOT_FUSE_STATE_NONE;
        return PILOT_STATUS_OK;
    }
    /* A torn append (no line end) leaves the latest state INVALID, and the next record starts
     * a new line. The token always comes from the newest readable record, so a token already
     * spent stays spent after a torn or unreadable last line. */
    fuse->needs_newline = tail[used - 1] != '\n';
    size_t line_end = fuse->needs_newline ? used : used - 1;
    for (int newest = 1;; newest = 0) {
        size_t line_start = line_end;
        while (line_start > 0 && tail[line_start - 1] != '\n') --line_start;
        size_t length = line_end - line_start;
        if (length && tail[line_end - 1] == '\r') --length;
        char token[PILOT_TOKEN_CHARS + 1];
        enum pilot_fuse_state state = newest && fuse->needs_newline
            ? PILOT_FUSE_STATE_INVALID : parse_record(tail + line_start, length, token);
        if (newest) *latest_out = state;
        if (state != PILOT_FUSE_STATE_INVALID) {
            memcpy(fuse->token, token, sizeof(fuse->token));
            return PILOT_STATUS_OK;
        }
        if (!line_start) return PILOT_STATUS_OK;
        line_end = line_start - 1;
    }
}

PilotStatus pilot_fuse_read_retry(const char *id, char token[PILOT_TOKEN_CHARS + 1])
{
    token[0] = '\0';
    char path[96];
    if (!state_path(path, sizeof(path), id, "retry")) return PILOT_STATUS_RANGE;
    char text[64];
    size_t length = 0;
    int not_found = 0;
    PilotStatus status = pilot_fsys_read_all(&g_pilot.fsys, path, text,
                                             sizeof(text), &length, &not_found);
    if (not_found) return PILOT_STATUS_OK;
    if (status != PILOT_STATUS_OK) return status;
    while (length && (text[length - 1] == '\n' || text[length - 1] == '\r' ||
                      text[length - 1] == ' '))
        --length;
    if (!valid_token(text, length)) return PILOT_STATUS_INVALID_ARGUMENT;
    memcpy(token, text, PILOT_TOKEN_CHARS);
    token[PILOT_TOKEN_CHARS] = '\0';
    return PILOT_STATUS_OK;
}

PilotStatus pilot_fuse_append(struct pilot_fuse *fuse, enum pilot_fuse_state state)
{
    if (!fuse || !fuse->id[0] || state < PILOT_FUSE_STATE_ARMED ||
        state > PILOT_FUSE_STATE_RETRY || !g_pilot.drive_letter)
        return PILOT_STATUS_INVALID_ARGUMENT;

    char state_dir[32];
    char module_dir[80];
    char path[96];
    int state_dir_length = snprintf(state_dir, sizeof(state_dir), "%c:/pilot/state",
                                    g_pilot.drive_letter);
    if (state_dir_length <= 0 || (size_t)state_dir_length >= sizeof(state_dir) ||
        !state_path(module_dir, sizeof(module_dir), fuse->id, 0) ||
        !state_path(path, sizeof(path), fuse->id, "fuse.log"))
        return PILOT_STATUS_RANGE;
    if (pilot_ensure_directory(state_dir) <= 0 || pilot_ensure_directory(module_dir) <= 0)
        return PILOT_STATUS_IO;

    char record[128];
    int length = snprintf(record, sizeof(record),
                          "%sPILOT_FUSE state=%s retry=%s so=%016llx\n",
                          fuse->needs_newline ? "\n" : "", state_names[state],
                          fuse->token[0] ? fuse->token : "-",
                          (unsigned long long)fuse->so_hash);
    if (length <= 0 || (size_t)length >= sizeof(record)) return PILOT_STATUS_RANGE;
    PilotStatus status = pilot_fsys_append(path, record, (size_t)length);
    if (status == PILOT_STATUS_OK) fuse->needs_newline = 0;
    return status;
}
