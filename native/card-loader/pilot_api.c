/*
 * Ported from Himpq/Pilot (https://github.com/Himpq/Pilot) patch/pilot_api.c at 6324db2.
 * Pilot is GPLv3; this file is GPL-3.0-only. A7 IV port changes are listed in
 * native/card-loader/NOTICE.md; the card rules are in docs/card-layout.md.
 * SPDX-License-Identifier: GPL-3.0-only
 */
#include "pilot_internal.h"

#include <stddef.h>
#include <stdio.h>
#include <string.h>

/* One per loaded module, bound to its id. The guard window (init, or a guard->run) is
 * serialised by guard_lock; window_thread lets a run() from inside the open window just
 * call its work. */
struct pilot_module_context {
    int active;
    char id[PILOT_META_ID_CAPACITY];
    struct pilot_fuse fuse;
    PilotFileApi file;
    PilotModuleLogApi mlog;
    PilotGuardApi guard;
    PilotApi api;
    pthread_mutex_t guard_lock;
    pthread_t window_thread;
    int in_window;
    int quarantined;
};

static pthread_mutex_t module_api_lock = PTHREAD_MUTEX_INITIALIZER;
static struct pilot_module_context module_contexts[PILOT_MODULE_MAX_COUNT];

static int gate_open(void)
{
    return __atomic_load_n(&g_pilot.optional_features_enabled, __ATOMIC_ACQUIRE);
}

static PilotStatus api_log_write(const char *message, size_t length)
{
    if (!message || !length || length > 768)
        return PILOT_STATUS_INVALID_ARGUMENT;
    if (!gate_open()) return PILOT_STATUS_DISABLED;

    char line[896];
    char timestamp[32];
    size_t used = 0;
    if (pilot_time_utc_impl(timestamp, sizeof(timestamp)) == PILOT_STATUS_OK) {
        int count = snprintf(line, sizeof(line), "%s ", timestamp);
        if (count <= 0 || (size_t)count >= sizeof(line))
            return PILOT_STATUS_RANGE;
        used = (size_t)count;
    }

    if (length > sizeof(line) - used - 2) return PILOT_STATUS_RANGE;
    memcpy(line + used, message, length);
    used += length;
    if (line[used - 1] != '\n') line[used++] = '\n';
    return pilot_log_append(line, used, 1);
}

static PilotStatus api_log_print(const char *message)
{
    if (!message) return PILOT_STATUS_INVALID_ARGUMENT;
    return api_log_write(message, strlen(message));
}

static const PilotLogApi g_log_api = {
    .print = api_log_print,
};

/* PILOT_FEATURE_CP_MEMORY stays clear: cp_mem points at the UNSUPPORTED stubs in
 * pilot_cp_mem.c until a CP helper exists (plan D14). */
static const PilotCpMemApi g_cp_mem_api = {
    .struct_size = sizeof(PilotCpMemApi),
    .reserved = 0,
    .read = pilot_cp_mem_read_impl,
    .write = pilot_cp_mem_write_impl,
    .patch = pilot_cp_mem_patch_impl,
    .write_async = pilot_cp_mem_write_async_impl,
    .patch_async = pilot_cp_mem_patch_async_impl,
};

static struct pilot_module_context *context_of(const PilotApi *api)
{
    return (struct pilot_module_context *)((char *)api -
                                           offsetof(struct pilot_module_context, api));
}

PilotStatus pilot_guard_begin(const PilotApi *api)
{
    struct pilot_module_context *module = context_of(api);
    pthread_mutex_lock(&module->guard_lock);
    if (__atomic_load_n(&module->quarantined, __ATOMIC_ACQUIRE)) {
        pthread_mutex_unlock(&module->guard_lock);
        return PILOT_STATUS_DISABLED;
    }
    PilotStatus status = pilot_fuse_append(&module->fuse, PILOT_FUSE_STATE_ARMED);
    if (status != PILOT_STATUS_OK) {
        /* Without a durable ARMED record a crash couldn't be attributed: refuse. */
        __atomic_store_n(&module->quarantined, 1, __ATOMIC_RELEASE);
        pthread_mutex_unlock(&module->guard_lock);
        return status;
    }
    module->window_thread = pthread_self();
    __atomic_store_n(&module->in_window, 1, __ATOMIC_RELEASE);
    return PILOT_STATUS_OK;
}

void pilot_guard_end(const PilotApi *api)
{
    struct pilot_module_context *module = context_of(api);
    __atomic_store_n(&module->in_window, 0, __ATOMIC_RELEASE);
    if (pilot_fuse_append(&module->fuse, PILOT_FUSE_STATE_COMPLETE) != PILOT_STATUS_OK)
        pilot_log_printf("module=%s fuse=complete_write_failed", module->id);
    pthread_mutex_unlock(&module->guard_lock);
}

static PilotStatus guard_run(const PilotGuardApi *guard, PilotGuardedWork work,
                             void *context)
{
    if (!guard || !guard->context || !work) return PILOT_STATUS_INVALID_ARGUMENT;
    if (!gate_open()) return PILOT_STATUS_DISABLED;
    struct pilot_module_context *module = guard->context;
    if (__atomic_load_n(&module->in_window, __ATOMIC_ACQUIRE) &&
        pthread_equal(module->window_thread, pthread_self()))
        return work(context);   /* inside init or another run(): already guarded */
    if (__atomic_load_n(&module->quarantined, __ATOMIC_ACQUIRE))
        return PILOT_STATUS_DISABLED;
    if (pilot_guard_begin(&module->api) != PILOT_STATUS_OK)
        return PILOT_STATUS_DISABLED;
    PilotStatus status = work(context);
    pilot_guard_end(&module->api);
    return status;
}

PilotStatus pilot_api_for_module(const char *module_id,
                                 const struct pilot_fuse *fuse,
                                 const PilotApi **api_out)
{
    if (api_out) *api_out = 0;
    size_t length = module_id ? strlen(module_id) : 0;
    if (!api_out || !fuse || !length || length >= PILOT_META_ID_CAPACITY)
        return PILOT_STATUS_INVALID_ARGUMENT;
    if (!gate_open()) return PILOT_STATUS_DISABLED;

    pthread_mutex_lock(&module_api_lock);
    struct pilot_module_context *free_context = 0;
    for (size_t i = 0; i < PILOT_MODULE_MAX_COUNT; ++i) {
        struct pilot_module_context *context = &module_contexts[i];
        if (context->active && strcmp(context->id, module_id) == 0) {
            pthread_mutex_unlock(&module_api_lock);
            return PILOT_STATUS_CONFLICT;   /* one table per id per boot */
        }
        if (!context->active && !free_context) free_context = context;
    }
    if (!free_context) {
        pthread_mutex_unlock(&module_api_lock);
        return PILOT_STATUS_RANGE;
    }

    struct pilot_module_context *module = free_context;
    memset(module, 0, sizeof(*module));
    memcpy(module->id, module_id, length + 1);
    module->fuse = *fuse;
    pthread_mutex_init(&module->guard_lock, 0);

    module->file.struct_size = sizeof(module->file);
    module->file.context = module->id;
    module->file.read = pilot_file_read;
    module->file.write = pilot_file_write;
    module->file.append = pilot_file_append;
    module->file.read_bytes = pilot_file_read_bytes;
    module->file.write_bytes = pilot_file_write_bytes;
    module->file.append_bytes = pilot_file_append_bytes;

    module->mlog.context = module->id;
    module->mlog.print = pilot_module_log_print;

    module->guard.struct_size = sizeof(module->guard);
    module->guard.context = module;
    module->guard.run = guard_run;

    module->api = (PilotApi){
        .abi_version = PILOT_ABI_VERSION,
        .struct_size = sizeof(PilotApi),
        .feature_flags = PILOT_LOADER_FEATURES,
        .reserved = 0,
        .time_utc = pilot_time_utc_impl,
        .get_module_dir = pilot_get_module_dir_impl,
        .file = &module->file,
        .log = &g_log_api,
        .mlog = &module->mlog,
        .memory = &g_pilot_memory_api,
        .guard = &module->guard,
        .cp_mem = &g_cp_mem_api,
        .version_string = PILOT_PORT_VERSION_STRING,
    };
    module->active = 1;
    *api_out = &module->api;
    pthread_mutex_unlock(&module_api_lock);
    return PILOT_STATUS_OK;
}
