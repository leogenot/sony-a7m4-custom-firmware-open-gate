/*
 * Ported from Himpq/Pilot (https://github.com/Himpq/Pilot) patch/pilot_modules.c at 6324db2.
 * Pilot is GPLv3; this file is GPL-3.0-only. A7 IV port changes are listed in
 * native/card-loader/NOTICE.md; the card rules are in docs/card-layout.md (Discovery,
 * Crash guard, .pilot.meta).
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * Lists X:/pilot/<id>.so, then loads each module on its own: one module's failure skips
 * only that module. Per module: stage a copy -> crash guard (TRIPPED / retry) ->
 * .pilot.meta -> ARMED -> dlopen(RTLD_NOW | RTLD_LOCAL) -> pilot_module_init -> COMPLETE.
 */
#define _GNU_SOURCE
#include "pilot_internal.h"

#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define PILOT_LIST_MAX 64u
#define PILOT_FNV64_OFFSET 14695981039346656037ull
#define PILOT_FNV64_PRIME 1099511628211ull
#define PILOT_FSYS_OPEN_READ 1

struct candidate {
    char id[PILOT_META_ID_CAPACITY];   /* "" when the name is not <id>.so */
    char name[64];                     /* as listed (FAT may report upper case); a longer
                                          name keeps its first 63 bytes, for the log */
    uint64_t size;
};

struct listing {
    struct candidate items[PILOT_LIST_MAX];
    size_t count;
    size_t dropped;
};

/* "<id>.so" with id [a-z0-9_-]{1,31} after lowercasing. */
static int module_id(const char *name, char id[PILOT_META_ID_CAPACITY])
{
    size_t length = strlen(name);
    if (length < 4 || length - 3 >= PILOT_META_ID_CAPACITY || name[length - 3] != '.' ||
        (name[length - 2] | 0x20) != 's' || (name[length - 1] | 0x20) != 'o')
        return 0;
    for (size_t i = 0; i < length - 3; ++i) {
        char ch = name[i];
        if (ch >= 'A' && ch <= 'Z') ch = (char)(ch | 0x20);
        if (!((ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9') || ch == '_' ||
              ch == '-'))
            return 0;
        id[i] = ch;
    }
    id[length - 3] = '\0';
    return 1;
}

static int has_so_suffix(const char *name)
{
    size_t length = strlen(name);
    return length >= 3 && name[length - 3] == '.' && (name[length - 2] | 0x20) == 's' &&
           (name[length - 1] | 0x20) == 'o';
}

/* Collects only; logging waits until the listing ends, so no other Fsys call runs while
 * FindFirst/FindNext are walking the directory. */
static int collect(const struct pilot_dir_entry *entry, void *opaque)
{
    struct listing *listing = opaque;
    if (entry->name[0] == '.' || !has_so_suffix(entry->name)) return 0;
    if (listing->count == PILOT_LIST_MAX) {
        ++listing->dropped;
        return 0;
    }
    struct candidate *item = &listing->items[listing->count++];
    snprintf(item->name, sizeof(item->name), "%s", entry->name);
    item->size = entry->size;
    if (!module_id(entry->name, item->id)) item->id[0] = '\0';
    return 0;
}

static void sort_by_id(struct listing *listing)
{
    for (size_t i = 1; i < listing->count; ++i) {
        struct candidate item = listing->items[i];
        size_t j = i;
        while (j && strcmp(listing->items[j - 1].id, item.id) > 0) {
            listing->items[j] = listing->items[j - 1];
            --j;
        }
        listing->items[j] = item;
    }
}

static int ensure_local_directory(const char *path)
{
    if (mkdir(path, 0700) == 0) return 1;
    struct stat info;
    return errno == EEXIST && stat(path, &info) == 0 && S_ISDIR(info.st_mode);
}

static uint64_t fnv64(const unsigned char *data, size_t length)
{
    uint64_t hash = PILOT_FNV64_OFFSET;
    for (size_t i = 0; i < length; ++i) {
        hash ^= data[i];
        hash *= PILOT_FNV64_PRIME;
    }
    return hash;
}

/* Reads X:/pilot/<name> into a new buffer (at most PILOT_MODULE_MAX_BYTES). */
static const char *read_module(const struct candidate *item, unsigned char **data_out,
                               size_t *length_out)
{
    char source[96];
    int size = snprintf(source, sizeof(source), "%c:/pilot/%s", g_pilot.drive_letter,
                        item->name);
    if (size <= 0 || (size_t)size >= sizeof(source)) return "path";
    unsigned char *data = malloc(PILOT_MODULE_MAX_BYTES);
    if (!data) return "memory";
    size_t length = 0;
    int not_found = 0;
    PilotStatus status = pilot_fsys_read_all(&g_pilot.fsys, source, data,
                                             PILOT_MODULE_MAX_BYTES, &length, &not_found);
    if (status != PILOT_STATUS_OK) {
        free(data);
        return status == PILOT_STATUS_RANGE ? "too_big" : "read_failed";
    }
    *data_out = data;
    *length_out = length;
    return 0;
}

/* Writes the staged copy the loader dlopens; the card file is never mapped. */
static const char *stage_module(const char *id, const unsigned char *data, size_t length,
                                char path[160])
{
    int size = snprintf(path, 160, PILOT_PORT_STAGE_MODULES_DIR "/%s.so", id);
    if (size <= 0 || size >= 160) return "path";
    if (!ensure_local_directory(PILOT_PORT_STAGE_ROOT) ||
        !ensure_local_directory(PILOT_PORT_STAGE_MODULES_DIR))
        return "stage_dir";
    int output = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0755);
    if (output < 0) return "stage_open";
    size_t written = 0;
    while (written < length) {
        ssize_t count = write(output, data + written, length - written);
        if (count <= 0) break;
        written += (size_t)count;
    }
    int synced = written == length && fsync(output) == 0;
    if (close(output) != 0 || !synced) {
        (void)unlink(path);
        return "stage_write";
    }
    return 0;
}

/* What the guard did this boot ("" for nothing), added to the module's one log line. */
static char fuse_note[48];

/* Applies the guard rules at boot; NULL when the module may load, else the reason. */
static const char *check_guard(struct pilot_fuse *fuse, const char *id, uint64_t so_hash)
{
    enum pilot_fuse_state latest = PILOT_FUSE_STATE_INVALID;
    if (pilot_fuse_open(fuse, id, so_hash, &latest) != PILOT_STATUS_OK)
        return "fuse_unreadable";
    if (latest == PILOT_FUSE_STATE_ARMED) {
        /* The camera died inside this module's guarded window. */
        if (pilot_fuse_append(fuse, PILOT_FUSE_STATE_TRIPPED) != PILOT_STATUS_OK)
            return "fuse_write_failed";
        latest = PILOT_FUSE_STATE_TRIPPED;
        snprintf(fuse_note, sizeof(fuse_note), " fuse=tripped");
    }
    char token[PILOT_TOKEN_CHARS + 1];
    PilotStatus retry = pilot_fuse_read_retry(id, token);
    if (latest != PILOT_FUSE_STATE_TRIPPED && latest != PILOT_FUSE_STATE_INVALID) {
        /* Not quarantined: a token written now is carried into this boot's records (the
         * ARMED before dlopen), so it can't clear the next crash. */
        if (token[0]) memcpy(fuse->token, token, sizeof(fuse->token));
        return 0;
    }
    if (retry != PILOT_STATUS_OK)
        snprintf(fuse_note, sizeof(fuse_note), " retry=invalid");
    if (!token[0] || strcmp(token, fuse->token) == 0) return "quarantined";
    /* A fresh token: record it, so the same token can't clear a later crash. */
    memcpy(fuse->token, token, sizeof(fuse->token));
    if (pilot_fuse_append(fuse, PILOT_FUSE_STATE_RETRY) != PILOT_STATUS_OK)
        return "fuse_write_failed";
    snprintf(fuse_note, sizeof(fuse_note), " fuse=retry");
    return 0;
}

/* The module's one line in pilot/log.txt. */
static void report(const char *id, const char *result, const char *detail)
{
    pilot_log_printf("module=%s result=%s %s%s", id, result, detail, fuse_note);
}

static void skip(const char *id, const char *reason)
{
    char detail[48];
    snprintf(detail, sizeof(detail), "reason=%s", reason);
    report(id, "skipped", detail);
}

static void load_module(const struct candidate *item, size_t *total_bytes)
{
    const char *id = item->id;
    fuse_note[0] = '\0';
    if (item->size > PILOT_MODULE_MAX_BYTES ||
        item->size > PILOT_MODULE_MAX_TOTAL_BYTES - *total_bytes) {
        skip(id, "too_big");
        return;
    }
    unsigned char *data = 0;
    size_t length = 0;
    const char *reason = read_module(item, &data, &length);
    if (reason) {
        skip(id, reason);
        return;
    }
    if (length > PILOT_MODULE_MAX_TOTAL_BYTES - *total_bytes) {
        free(data);
        skip(id, "too_big");
        return;
    }
    *total_bytes += length;

    char staged[160];
    uint64_t so_hash = fnv64(data, length);
    PilotMetaHeader header;
    PilotStatus meta_status = pilot_meta_find(data, length, &header);
    reason = stage_module(id, data, length, staged);
    free(data);
    if (reason) {
        skip(id, reason);
        return;
    }

    struct pilot_fuse fuse;
    reason = check_guard(&fuse, id, so_hash);
    if (!reason && meta_status != PILOT_STATUS_OK)
        reason = meta_status == PILOT_STATUS_NOT_FOUND ? "meta_missing" : "meta_invalid";
    if (!reason) reason = pilot_meta_check(&header, id);
    if (reason) {
        skip(id, reason);
        return;
    }

    const PilotApi *api = 0;
    PilotStatus status = pilot_api_for_module(id, &fuse, &api);
    if (status != PILOT_STATUS_OK) {
        char detail[48];
        snprintf(detail, sizeof(detail), "reason=api status=%d", (int)status);
        report(id, "skipped", detail);
        return;
    }
    status = pilot_guard_begin(api);
    if (status != PILOT_STATUS_OK) {
        skip(id, "fuse_write_failed");
        return;
    }
    void *handle = dlopen(staged, RTLD_NOW | RTLD_LOCAL);
    if (!handle) {
        pilot_guard_end(api);
        const char *error = dlerror();
        char detail[256];
        snprintf(detail, sizeof(detail), "reason=dlopen error=%s", error ? error : "unknown");
        report(id, "failed", detail);
        return;
    }
    /* Handles stay open until power-off, including after a failed init. */
    g_pilot.module_handles[g_pilot.module_count++] = handle;

    void *symbol = dlsym(handle, PILOT_MODULE_INIT_SYMBOL);
    PilotModuleInit init = 0;
    if (symbol) memcpy(&init, &symbol, sizeof(init));
    if (!init) {
        pilot_guard_end(api);
        report(id, "failed", "reason=init_missing");
        return;
    }

    /* The module's data folder exists before init; a failure shows in the module's line
     * through pilot_module_dir.c's own diagnostic. */
    char module_dir[128];
    (void)pilot_get_module_dir_impl(id, module_dir, sizeof(module_dir));

    status = init(api);
    pilot_guard_end(api);
    char detail[48];
    if (status != PILOT_STATUS_OK) {
        snprintf(detail, sizeof(detail), "reason=init status=%d", (int)status);
        report(id, "failed", detail);
        return;
    }
    snprintf(detail, sizeof(detail), "so=%016llx", (unsigned long long)so_hash);
    report(id, "loaded", detail);
}

void pilot_load_modules(void)
{
    if (!__atomic_load_n(&g_pilot.optional_features_enabled, __ATOMIC_ACQUIRE))
        return;

    char pattern[16];
    int size = snprintf(pattern, sizeof(pattern), "%c:/pilot/*", g_pilot.drive_letter);
    if (size <= 0 || (size_t)size >= sizeof(pattern)) return;
    static struct listing listing;
    memset(&listing, 0, sizeof(listing));
    PilotStatus status = pilot_fsys_list(&g_pilot.fsys, pattern, collect, &listing);
    if (status != PILOT_STATUS_OK) {
        pilot_log_printf("modules=unreadable status=%d", (int)status);
        return;
    }
    sort_by_id(&listing);
    if (listing.dropped)
        pilot_log_printf("modules=list_full dropped=%zu", listing.dropped);

    size_t considered = 0;
    size_t total_bytes = 0;
    for (size_t i = 0; i < listing.count; ++i) {
        const struct candidate *item = &listing.items[i];
        if (!item->id[0]) {
            pilot_log_printf("file=%s result=skipped reason=bad_name", item->name);
            continue;
        }
        if (i && strcmp(item->id, listing.items[i - 1].id) == 0) {
            skip(item->id, "duplicate");
            continue;
        }
        if (++considered > PILOT_MODULE_MAX_COUNT) {
            skip(item->id, "too_many");
            continue;
        }
        load_module(item, &total_bytes);
    }
}
