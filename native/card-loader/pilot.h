/*
 * Card module ABI 3 for the A7 IV card loader.
 *
 * Derived from Himpq/Pilot (https://github.com/Himpq/Pilot) patch/pilot.h at 6324db2 (ABI 2). Pilot is GPLv3; this
 * file is GPL-3.0-only. Changes from Pilot are listed in native/card-loader/NOTICE.md; the card tree, discovery,
 * fuse, metadata and options rules this header relies on are in docs/card-layout.md.
 * SPDX-License-Identifier: GPL-3.0-only
 */
#ifndef PILOT_H
#define PILOT_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PILOT_ABI_VERSION 3u
/* Raised when the loader gains behaviour a module may need; modules state the lowest they accept in .pilot.meta. */
#define PILOT_LOADER_REVISION 1u
#define PILOT_MODULE_INIT_SYMBOL "pilot_module_init"
#define PILOT_MODULE_FILE_TRANSFER_MAX (1024u * 1024u)
#define PILOT_CP_MEM_TRANSFER_MAX 4096u
#define PILOT_PATCH_MAX_BYTES 64u

typedef int32_t PilotStatus;

enum {
    PILOT_STATUS_OK = 0,
    PILOT_STATUS_DISABLED = -1,          /* loader gate closed, or this module is quarantined by its fuse */
    PILOT_STATUS_INVALID_ARGUMENT = -2,
    PILOT_STATUS_RANGE = -3,             /* address outside the target's readable PT_LOAD segments */
    PILOT_STATUS_CONFLICT = -4,          /* a patch's expected bytes are not in memory; nothing was written */
    PILOT_STATUS_IO = -5,
    PILOT_STATUS_SYSTEM = -6,
    PILOT_STATUS_UNSUPPORTED = -7,       /* e.g. cp_mem on the A7 IV until a CP helper exists */
    PILOT_STATUS_NOT_FOUND = -8,         /* file absent, or the target library is not loaded (yet) */
    PILOT_STATUS_COLD_START_REQUIRED = -9 /* a rollback failed; the loader refuses further writes this boot */
};

/* PilotApi.feature_flags; a module's .pilot.meta `needs` must be a subset. */
enum {
    PILOT_FEATURE_LOG = 1u << 0,
    PILOT_FEATURE_TIME_UTC = 1u << 1,
    PILOT_FEATURE_MEMORY_APPFW = 1u << 2,
    PILOT_FEATURE_MODULE_DIR = 1u << 3,
    PILOT_FEATURE_MODULE_FILES = 1u << 4,
    PILOT_FEATURE_CP_MEMORY = 1u << 5,   /* clear on the A7 IV today */
    PILOT_FEATURE_MEMORY_LIBMPR = 1u << 6,
    PILOT_FEATURE_GUARD = 1u << 7
};

typedef struct PilotFileApi PilotFileApi;
typedef struct PilotLogApi PilotLogApi;
typedef struct PilotModuleLogApi PilotModuleLogApi;
typedef struct PilotCpMemApi PilotCpMemApi;
typedef struct PilotMemoryApi PilotMemoryApi;
typedef struct PilotGuardApi PilotGuardApi;

/* Module-bound: every file_name resolves inside X:/pilot/modules/<id>/ (options live in "config.txt"). */
struct PilotFileApi {
    uint32_t struct_size;
    void *context;
    PilotStatus (*read)(const PilotFileApi *file,
                        const char *file_name,
                        char *buffer,
                        size_t capacity);
    PilotStatus (*write)(const PilotFileApi *file,
                         const char *file_name,
                         const char *text);
    PilotStatus (*append)(const PilotFileApi *file,
                          const char *file_name,
                          const char *text);
    PilotStatus (*read_bytes)(const PilotFileApi *file,
                              const char *file_name,
                              void *buffer,
                              size_t capacity,
                              size_t *length_out);
    PilotStatus (*write_bytes)(const PilotFileApi *file,
                               const char *file_name,
                               const void *data,
                               size_t length);
    PilotStatus (*append_bytes)(const PilotFileApi *file,
                                const char *file_name,
                                const void *data,
                                size_t length);
};

struct PilotLogApi {
    PilotStatus (*print)(const char *message);
};

struct PilotModuleLogApi {
    void *context;
    PilotStatus (*print)(const PilotModuleLogApi *log,
                         const char *message);
};

/* Libraries a module may read and patch. Addresses are the library's own ELF virtual addresses (the VA column of
 * the method READMEs and a7m4/profiles); the loader adds the load bias and checks the readable PT_LOAD range. */
typedef enum {
    PILOT_TARGET_APPFW = 0,  /* appFw.so */
    PILOT_TARGET_LIBMPR = 1  /* libmpr.so: loaded by name at run time, so NOT_FOUND until it is */
} PilotTarget;

typedef struct {
    PilotTarget target;
    uint64_t elf_va;
    const void *expected;     /* stock bytes, length bytes */
    const void *replacement;  /* length bytes */
    size_t length;            /* 1..PILOT_PATCH_MAX_BYTES */
} PilotPatch;

struct PilotMemoryApi {
    uint32_t struct_size;
    void *context;
    PilotStatus (*read)(const PilotMemoryApi *memory,
                        PilotTarget target,
                        uint64_t elf_va,
                        void *output,
                        size_t length);
    /* All or nothing: checks every patch's expected bytes first (CONFLICT, no write), then writes each under the
     * memory lock, and restores the earlier ones if a write fails. A failed restore returns COLD_START_REQUIRED. */
    PilotStatus (*patch_set)(const PilotMemoryApi *memory,
                             const PilotPatch *patches,
                             size_t count);
};

typedef PilotStatus (*PilotGuardedWork)(void *context);

/* Module-bound crash guard. The loader already guards dlopen and pilot_module_init; run() gives work done later
 * (a worker thread, a callback) the same envelope: it records ARMED, calls work(context) on the caller's thread,
 * then records COMPLETE. If the camera dies while ARMED, the next boot skips this module until the picker's retry.
 * Returns DISABLED without calling work when the module is quarantined; otherwise work's status. Calls are
 * serialised per module, and a run() from inside init or another run() just calls work. */
struct PilotGuardApi {
    uint32_t struct_size;
    void *context;
    PilotStatus (*run)(const PilotGuardApi *guard,
                       PilotGuardedWork work,
                       void *context);
};

typedef void (*PilotCpMemCallback)(PilotStatus status, void *user_data);

/* CP RAM access, Pilot's shape unchanged. On the A7 IV every entry returns PILOT_STATUS_UNSUPPORTED (async entries
 * never call back) and PILOT_FEATURE_CP_MEMORY is clear, until a ported CP helper (plan D14) fills the slot. */
struct PilotCpMemApi {
    uint32_t struct_size;
    uint32_t reserved;
    PilotStatus (*read)(uint64_t cp_address, void *output, size_t length);
    PilotStatus (*write)(uint64_t cp_address, const void *input, size_t length);
    PilotStatus (*patch)(uint64_t cp_address,
                         const void *expected,
                         const void *replacement,
                         size_t length);
    PilotStatus (*write_async)(uint64_t cp_address,
                               const void *input,
                               size_t length,
                               PilotCpMemCallback callback,
                               void *user_data);
    PilotStatus (*patch_async)(uint64_t cp_address,
                               const void *expected,
                               const void *replacement,
                               size_t length,
                               PilotCpMemCallback callback,
                               void *user_data);
};

/* One table per module, bound to that module's id (its file stem). */
typedef struct PilotApi {
    uint32_t abi_version;     /* PILOT_ABI_VERSION */
    uint32_t struct_size;
    uint32_t feature_flags;
    uint32_t reserved;

    PilotStatus (*time_utc)(char *buffer, size_t capacity);
    /* Creates X:/pilot/modules/<module_name>/ and returns it with a trailing slash. module_name accepts ASCII
     * letters, digits, underscore, dash and dot; it cannot start with a dot or contain "..". Another module's
     * name is allowed, so a module can read a sibling's config.txt. */
    PilotStatus (*get_module_dir)(const char *module_name,
                                  char *buffer,
                                  size_t capacity);
    const PilotFileApi *file;
    const PilotLogApi *log;
    const PilotModuleLogApi *mlog;
    const PilotMemoryApi *memory;
    const PilotGuardApi *guard;
    const PilotCpMemApi *cp_mem;
    const char *version_string;
} PilotApi;

typedef PilotStatus (*PilotModuleInit)(const PilotApi *api);

/* .pilot.meta: one per module, read from the file's bytes (loader before dlopen, picker with pyelftools), never by
 * running module code. A fixed little-endian header, then json_length bytes of UTF-8 JSON (no NUL counted):
 * {"name", "method", "status", "firmware", "options": [{"key", "type", "choices"|"min"/"max", "default", "title"}]}.
 * The full schema is in docs/card-layout.md. */
#define PILOT_META_SECTION ".pilot.meta"
#define PILOT_META_MAGIC "PILOTMETA"
#define PILOT_META_FORMAT 1u
#define PILOT_META_ID_CAPACITY 32u

typedef struct {
    char magic[10];                         /* PILOT_META_MAGIC, NUL-terminated */
    uint16_t format;                        /* PILOT_META_FORMAT */
    uint32_t abi;                           /* PILOT_ABI_VERSION the module was built against; must equal the loader's */
    uint32_t min_loader;                    /* lowest PILOT_LOADER_REVISION it accepts */
    uint32_t min_api_size;                  /* sizeof(PilotApi) it was built against */
    uint32_t needs;                         /* PILOT_FEATURE_* bits it requires */
    char id[PILOT_META_ID_CAPACITY];        /* [a-z0-9_-]{1,31}, equals the file stem */
    uint32_t json_length;
} PilotMetaHeader;                          /* offsets 0, 10, 12, 16, 20, 24, 28, 60; a7m4/module_meta.py reads these */

#ifndef __cplusplus
_Static_assert(sizeof(PilotMetaHeader) == 64u, "PilotMetaHeader is 64 bytes with no padding");
#endif

/* Camera builds are ELF and carry the section (retain: the linker would garbage-collect an unreferenced one); host
 * simulations (Mach-O) keep the data without it. */
#if defined(__ELF__)
#define PILOT_META_PLACEMENT __attribute__((used, retain, section(PILOT_META_SECTION), aligned(4)))
#else
#define PILOT_META_PLACEMENT __attribute__((used, aligned(4)))
#endif

/* PILOT_MODULE_META("popups", PILOT_FEATURE_MEMORY_APPFW | PILOT_FEATURE_GUARD, "{\"name\":\"Hide popups\",...}"); */
#define PILOT_MODULE_META(ID, NEEDS, JSON)                                                                    \
    PILOT_META_PLACEMENT                                                                                   \
    static const struct {                                                                                  \
        PilotMetaHeader header;                                                                            \
        char json[sizeof(JSON)];                                                                           \
    } pilot_module_meta = {                                                                                \
        {PILOT_META_MAGIC, PILOT_META_FORMAT, PILOT_ABI_VERSION, PILOT_LOADER_REVISION,                     \
         (uint32_t)sizeof(PilotApi), (uint32_t)(NEEDS), ID, (uint32_t)(sizeof(JSON) - 1u)},                \
        JSON}

#ifdef __cplusplus
}
#endif

#endif
