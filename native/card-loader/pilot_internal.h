/*
 * Ported from Himpq/Pilot (https://github.com/Himpq/Pilot) patch/pilot_internal.h at
 * 6324db2. Pilot is GPLv3; this file is GPL-3.0-only. A7 IV port changes are listed in
 * native/card-loader/NOTICE.md; the card rules are in docs/card-layout.md.
 * SPDX-License-Identifier: GPL-3.0-only
 */
#ifndef PILOT_INTERNAL_H
#define PILOT_INTERNAL_H

#include "pilot.h"
#include "pilot_port.h"

#include <pthread.h>
#include <stdint.h>
#include <sys/types.h>

#define PILOT_MODULE_MAX_COUNT 16u
#define PILOT_MODULE_MAX_BYTES (2u * 1024u * 1024u)
#define PILOT_MODULE_MAX_TOTAL_BYTES (8u * 1024u * 1024u)
#define PILOT_LOADER_FEATURES                                                       \
    (PILOT_FEATURE_LOG | PILOT_FEATURE_TIME_UTC | PILOT_FEATURE_MEMORY_APPFW |     \
     PILOT_FEATURE_MODULE_DIR | PILOT_FEATURE_MODULE_FILES |                       \
     PILOT_FEATURE_MEMORY_LIBMPR | PILOT_FEATURE_GUARD)

typedef int (*pilot_mkdir_fn)(const char *path);
typedef int (*pilot_fsys_stat_fn)(const char *path, void *stat_buffer);
typedef int (*pilot_fsys_open_fn)(const char *path,
                                  void **handle_out,
                                  int flags);
typedef int (*pilot_fsys_read_fn)(void *handle,
                                  void *buffer,
                                  size_t length);
typedef int (*pilot_fsys_write_fn)(void *handle,
                                   const void *buffer,
                                   size_t length);
typedef int (*pilot_fsys_seek_fn)(void *handle,
                                  int64_t offset,
                                  int whence,
                                  int64_t *position_out);
typedef int (*pilot_fsys_flush_fn)(void *handle);
typedef int (*pilot_fsys_close_fn)(void *handle);
typedef int (*pilot_pf2_error_fn)(void);
/* libInfraFsys.so 6.02: FindFirst(pattern, attributes, fileinfo) and FindNext(fileinfo)
 * return 0 per entry and PILOT_PORT_FIND_END at the end; GetMountDrives() returns a
 * bitmask over its 26-entry drive table (bit i = drive 'A' + i). */
typedef int (*pilot_fsys_find_first_fn)(const char *pattern,
                                        int attributes,
                                        void *fileinfo);
typedef int (*pilot_fsys_find_next_fn)(void *fileinfo);
typedef uint32_t (*pilot_fsys_mount_drives_fn)(void);

struct pilot_fsys_api {
    pilot_fsys_stat_fn stat_path;
    pilot_fsys_open_fn open_file;
    pilot_fsys_read_fn read_file;
    pilot_fsys_write_fn write_file;
    pilot_fsys_seek_fn seek_file;
    pilot_fsys_flush_fn flush_file;
    pilot_fsys_close_fn close_file;
    pilot_mkdir_fn mkdir_path;
    pilot_fsys_find_first_fn find_first;
    pilot_fsys_find_next_fn find_next;
    pilot_pf2_error_fn pf2_errnum;
    pilot_pf2_error_fn pf2_inerrnum;
    pilot_fsys_mount_drives_fn mount_drives;   /* optional */
};

struct pilot_fsys_check_diagnostic {
    const char *stage;
    int status;
    int pf2_errno;
    int pf2_inner;
};

/* One regular file in a listed directory. `name` points into Fsys's FILEINFO and is valid
 * only during the visit; it is NUL-terminated inside that buffer, at any length. */
struct pilot_dir_entry {
    const char *name;
    uint64_t size;
};

typedef int (*pilot_dir_visit_fn)(const struct pilot_dir_entry *entry,
                                  void *context);

enum pilot_fuse_state {
    PILOT_FUSE_STATE_NONE = 0,
    PILOT_FUSE_STATE_ARMED = 1,
    PILOT_FUSE_STATE_COMPLETE = 2,
    PILOT_FUSE_STATE_TRIPPED = 3,
    PILOT_FUSE_STATE_RETRY = 4,
    PILOT_FUSE_STATE_INVALID = 5
};

#define PILOT_TOKEN_CHARS 16u

/* A module's crash guard (docs/card-layout.md, Crash guard). `token` is the retry token
 * the module's latest record carries ("" for none); every record this boot repeats it. */
struct pilot_fuse {
    char id[PILOT_META_ID_CAPACITY];
    char token[PILOT_TOKEN_CHARS + 1];
    uint64_t so_hash;
    int needs_newline;    /* the file's last record has no line end (a torn append) */
};

struct pilot_runtime {
    char drive_letter;
    int optional_features_enabled;
    int time_feature_enabled;
    char log_path[48];
    struct pilot_fsys_api fsys;
    pthread_mutex_t log_lock;
    void *module_handles[PILOT_MODULE_MAX_COUNT];
    size_t module_count;
};

extern struct pilot_runtime g_pilot;

/* pilot_fsys.c */
int pilot_fsys_resolve(struct pilot_fsys_api *api,
                       const char **missing_symbol_out);
int pilot_fsys_is_not_found(const struct pilot_fsys_api *api, int status);
int pilot_fsys_check_disable(const char *directory,
                             const char *marker,
                             const struct pilot_fsys_api *api,
                             struct pilot_fsys_check_diagnostic *diagnostic);
PilotStatus pilot_fsys_read_all(const struct pilot_fsys_api *api,
                                const char *path,
                                void *buffer,
                                size_t capacity,
                                size_t *length_out,
                                int *not_found_out);
PilotStatus pilot_fsys_write_new_file(const char *path,
                                      const void *data,
                                      size_t length);
PilotStatus pilot_fsys_append(const char *path,
                              const char *line,
                              size_t length);
PilotStatus pilot_fsys_list(const struct pilot_fsys_api *api,
                            const char *pattern,
                            pilot_dir_visit_fn visit,
                            void *context);
PilotStatus pilot_log_append(const char *line,
                             size_t length,
                             int optional_api_call);
void pilot_log_printf(const char *format, ...)
    __attribute__((format(printf, 1, 2)));

/* pilot_fuse.c */
PilotStatus pilot_fuse_open(struct pilot_fuse *fuse,
                            const char *id,
                            uint64_t so_hash,
                            enum pilot_fuse_state *latest_out);
PilotStatus pilot_fuse_read_retry(const char *id,
                                  char token[PILOT_TOKEN_CHARS + 1]);
PilotStatus pilot_fuse_append(struct pilot_fuse *fuse,
                              enum pilot_fuse_state state);

/* pilot_meta.c */
PilotStatus pilot_meta_find(const unsigned char *data,
                            size_t length,
                            PilotMetaHeader *header_out);
const char *pilot_meta_check(const PilotMetaHeader *header, const char *id);

/* pilot_memory.c (portable) over pilot_target.c (camera) or the host simulation. */
struct pilot_segment {
    uintptr_t start;      /* absolute, page aligned or not */
    uintptr_t end;
    int protection;       /* PROT_* of the PT_LOAD segment */
};
PilotStatus pilot_target_locate(PilotTarget target,
                                uint64_t elf_va,
                                size_t length,
                                uintptr_t *address_out,
                                struct pilot_segment *segment_out);
int pilot_target_protect(uintptr_t page_start, size_t length, int protection);
extern const PilotMemoryApi g_pilot_memory_api;

/* pilot_api.c */
PilotStatus pilot_api_for_module(const char *module_id,
                                 const struct pilot_fuse *fuse,
                                 const PilotApi **api_out);
/* Opens a module's guard window (ARMED, serialised per module) and closes it (COMPLETE). */
PilotStatus pilot_guard_begin(const PilotApi *api);
void pilot_guard_end(const PilotApi *api);

PilotStatus pilot_time_utc_impl(char *buffer, size_t capacity);
PilotStatus pilot_cp_mem_read_impl(uint64_t cp_address,
                                   void *output,
                                   size_t length);
PilotStatus pilot_cp_mem_write_impl(uint64_t cp_address,
                                    const void *input,
                                    size_t length);
PilotStatus pilot_cp_mem_patch_impl(uint64_t cp_address,
                                    const void *expected,
                                    const void *replacement,
                                    size_t length);
PilotStatus pilot_cp_mem_write_async_impl(uint64_t cp_address,
                                          const void *input,
                                          size_t length,
                                          PilotCpMemCallback callback,
                                          void *user_data);
PilotStatus pilot_cp_mem_patch_async_impl(uint64_t cp_address,
                                          const void *expected,
                                          const void *replacement,
                                          size_t length,
                                          PilotCpMemCallback callback,
                                          void *user_data);
int pilot_ensure_directory(const char *path);
PilotStatus pilot_get_module_dir_impl(const char *module_name,
                                      char *buffer,
                                      size_t capacity);
PilotStatus pilot_module_file_read_impl(const char *module_name,
                                        const char *file_name,
                                        void *buffer,
                                        size_t capacity,
                                        size_t *length_out);
PilotStatus pilot_module_file_write_impl(const char *module_name,
                                         const char *file_name,
                                         const void *data,
                                         size_t length);
PilotStatus pilot_module_file_append_impl(const char *module_name,
                                          const char *file_name,
                                          const void *data,
                                          size_t length);
PilotStatus pilot_file_read(const PilotFileApi *file,
                            const char *file_name,
                            char *buffer,
                            size_t capacity);
PilotStatus pilot_file_write(const PilotFileApi *file,
                             const char *file_name,
                             const char *text);
PilotStatus pilot_file_append(const PilotFileApi *file,
                              const char *file_name,
                              const char *text);
PilotStatus pilot_file_read_bytes(const PilotFileApi *file,
                                  const char *file_name,
                                  void *buffer,
                                  size_t capacity,
                                  size_t *length_out);
PilotStatus pilot_file_write_bytes(const PilotFileApi *file,
                                   const char *file_name,
                                   const void *data,
                                   size_t length);
PilotStatus pilot_file_append_bytes(const PilotFileApi *file,
                                    const char *file_name,
                                    const void *data,
                                    size_t length);
PilotStatus pilot_module_log_print(const PilotModuleLogApi *log,
                                   const char *message);

/* pilot_modules.c */
void pilot_load_modules(void);

#endif
