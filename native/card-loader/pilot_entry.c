/*
 * Ported from Himpq/Pilot (https://github.com/Himpq/Pilot) patch/pilot_entry.c at 6324db2.
 * Pilot is GPLv3; this file is GPL-3.0-only. A7 IV port changes are listed in
 * native/card-loader/NOTICE.md. SPDX-License-Identifier: GPL-3.0-only
 */
#define _GNU_SOURCE
#include "pilot_internal.h"

#include <dlfcn.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define PILOT_MOUNT_RETRY_COUNT 5u
#define PILOT_MOUNT_RETRY_NS PILOT_PORT_MOUNT_RETRY_NS

static atomic_flag pilot_started = ATOMIC_FLAG_INIT;
static unsigned int card_worker_state[52];
static pthread_mutex_t card_state_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t runtime_lock = PTHREAD_MUTEX_INITIALIZER;
static int runtime_active;

struct pilot_runtime g_pilot = {
    .optional_features_enabled = 0,
    .time_feature_enabled = 0,
    .log_lock = PTHREAD_MUTEX_INITIALIZER,
};

static void pilot_runtime_log(const char *message)
{
    (void)mkdir(PILOT_PORT_STAGE_ROOT, 0700);
    int fd = open(PILOT_PORT_RUNTIME_LOG,
                  O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd < 0) return;

    const char *cursor = message;
    size_t remaining = strlen(message);
    while (remaining) {
        ssize_t written = write(fd, cursor, remaining);
        if (written <= 0) break;
        cursor += written;
        remaining -= (size_t)written;
    }
    close(fd);
}

static unsigned int drive_index(char letter)
{
    if (letter >= 'A' && letter <= 'Z')
        return (unsigned int)(letter - 'A');
    return 26u + (unsigned int)(letter - 'a');
}

static void pilot_set_feature_state(int enabled)
{
    __atomic_store_n(&g_pilot.optional_features_enabled, enabled,
                     __ATOMIC_RELEASE);
    __atomic_store_n(&g_pilot.time_feature_enabled, enabled,
                     __ATOMIC_RELEASE);
}

void pilot_runtime_mount_worker(struct pilot_mount_args mount_args,
                                pilot_mkdir_fn mkdir_path,
                                pilot_write_file_fn write_file,
                                char drive_letter)
{
    pthread_mutex_lock(&runtime_lock);
    if (runtime_active && g_pilot.drive_letter != drive_letter) {
        pthread_mutex_unlock(&runtime_lock);
        return;
    }

    g_pilot.drive_letter = drive_letter;
    g_pilot.mount_flags = mount_args.mount_flags;
    g_pilot.mkdir_path = mkdir_path;
    g_pilot.write_file = write_file;

    char directory[32];
    char marker[40];
    int directory_size = snprintf(directory, sizeof(directory), "%c:/pilot",
                                  drive_letter);
    int marker_size = snprintf(marker, sizeof(marker), "%c:/pilot/disable",
                               drive_letter);
    int log_size = snprintf(g_pilot.log_path, sizeof(g_pilot.log_path),
                            "%c:/pilot/log.txt", drive_letter);
    if (directory_size <= 0 || (size_t)directory_size >= sizeof(directory) ||
        marker_size <= 0 || (size_t)marker_size >= sizeof(marker) ||
        log_size <= 0 || (size_t)log_size >= sizeof(g_pilot.log_path)) {
        pilot_set_feature_state(0);
        pilot_runtime_log("PILOT_GATE=closed reason=path_format\n");
        pthread_mutex_unlock(&runtime_lock);
        return;
    }

    char gate_detail[176];
    const char *missing_symbol = 0;
    struct pilot_fsys_check_diagnostic diagnostic;
    memset(&diagnostic, 0, sizeof(diagnostic));
    if (!pilot_fsys_resolve(&g_pilot.fsys, &missing_symbol)) {
        pilot_set_feature_state(0);
        snprintf(gate_detail, sizeof(gate_detail),
                 "gate=fsys_resolve_failed missing=%s",
                 missing_symbol ? missing_symbol : "unknown");
        char receipt[224];
        snprintf(receipt, sizeof(receipt), "PILOT_GATE=closed %s drive=%c\n",
                 gate_detail, drive_letter);
        pilot_runtime_log(receipt);
    } else {
        int marker_state = -1;
        const struct timespec retry_delay = {0, PILOT_MOUNT_RETRY_NS};
        for (unsigned int attempt = 0; attempt < PILOT_MOUNT_RETRY_COUNT;
             ++attempt) {
            if (mkdir_path) (void)mkdir_path(directory);
            marker_state = pilot_fsys_check_disable(directory, marker,
                                                    &g_pilot.fsys,
                                                    &diagnostic);
            if (marker_state >= 0) break;
            if (attempt + 1u < PILOT_MOUNT_RETRY_COUNT)
                (void)nanosleep(&retry_delay, 0);
        }
        pilot_set_feature_state(marker_state == 0);
        if (marker_state == 1) {
            snprintf(gate_detail, sizeof(gate_detail), "gate=disable_marker");
            pilot_runtime_log("PILOT_GATE=closed reason=pilot/disable\n");
        } else if (marker_state < 0) {
            snprintf(gate_detail, sizeof(gate_detail),
                     "gate=disable_check_error stage=%s status=0x%08X pf2=%d inner=%d",
                     diagnostic.stage ? diagnostic.stage : "unknown",
                     (unsigned int)diagnostic.status,
                     diagnostic.pf2_errno, diagnostic.pf2_inner);
            char receipt[224];
            snprintf(receipt, sizeof(receipt), "PILOT_GATE=closed %s\n",
                     gate_detail);
            pilot_runtime_log(receipt);
        } else {
            snprintf(gate_detail, sizeof(gate_detail), "gate=open");
            pilot_runtime_log("PILOT_GATE=open reason=disable_marker_absent\n");
        }
    }

    char line[384];
    char timestamp[32];
    int enabled = __atomic_load_n(&g_pilot.optional_features_enabled,
                                  __ATOMIC_ACQUIRE);
    if (enabled && pilot_time_utc_impl(timestamp, sizeof(timestamp)) ==
                       PILOT_STATUS_OK) {
        snprintf(line, sizeof(line),
                 "\n%s Pilot startup: Fsys mount succeeded on drive %c (mount_flags=%u, optional_features=enabled, %s)\n",
                 timestamp, drive_letter, (unsigned int)mount_args.mount_flags,
                 gate_detail);
    } else if (enabled) {
        snprintf(line, sizeof(line),
                 "\nPilot startup: Fsys mount succeeded on drive %c (mount_flags=%u, optional_features=enabled, time=unavailable, %s)\n",
                 drive_letter, (unsigned int)mount_args.mount_flags,
                 gate_detail);
    } else {
        snprintf(line, sizeof(line),
                 "\nPilot startup: Fsys mount succeeded on drive %c (mount_flags=%u, optional_features=disabled, %s)\n",
                 drive_letter, (unsigned int)mount_args.mount_flags,
                 gate_detail);
    }

    PilotStatus log_status = PILOT_STATUS_IO;
    const struct timespec retry_delay = {0, PILOT_MOUNT_RETRY_NS};
    for (unsigned int attempt = 0; attempt < PILOT_MOUNT_RETRY_COUNT;
         ++attempt) {
        log_status = pilot_log_append(line, strlen(line), 0);
        if (log_status == PILOT_STATUS_OK) break;
        if (attempt + 1u < PILOT_MOUNT_RETRY_COUNT)
            (void)nanosleep(&retry_delay, 0);
    }
    pilot_runtime_log(log_status == PILOT_STATUS_OK
                          ? "PILOT_SD_LOG=written\n"
                          : "PILOT_SD_LOG=failed\n");

    if (enabled) {
        __atomic_store_n(&runtime_active, 1, __ATOMIC_RELEASE);
        pilot_load_modules();
    }
    pthread_mutex_unlock(&runtime_lock);
}

/* Pilot's A6700 registered an Fsys mount callback (pilot_a6700_v1_on_mount) and a
 * marker symbol. The A7 IV port drops both: the appFw.so start-up island loads the
 * loader, whose own worker thread polls for the card (plans/card-loader.md). */

static int drive_has_card(const struct pilot_fsys_api *fsys, char drive_letter)
{
    char path[32];
    struct stat info;
    snprintf(path, sizeof(path), "%c:/pilot", drive_letter);
    memset(&info, 0, sizeof(info));
    int status = fsys->stat_path(path, &info);
    if (status == 0) return 1;
    if (!pilot_fsys_is_not_found(fsys, status)) return 0;

    snprintf(path, sizeof(path), "%c:/DCIM", drive_letter);
    memset(&info, 0, sizeof(info));
    return fsys->stat_path(path, &info) == 0;
}

static void *pilot_worker(void *unused)
{
    (void)unused;
    pilot_runtime_log("pilot_worker started\n");

    const struct timespec initial_delay = {0, PILOT_PORT_INITIAL_DELAY_NS};
    const struct timespec poll_delay = {0, PILOT_PORT_POLL_INTERVAL_NS};
    static const char candidates[] = PILOT_PORT_DRIVE_LETTERS;

    (void)nanosleep(&initial_delay, 0);
    for (unsigned int round = 0; round < PILOT_PORT_POLL_ROUNDS; ++round) {
        if (__atomic_load_n(&runtime_active, __ATOMIC_ACQUIRE))
            return 0;

        struct pilot_fsys_api fsys;
        if (pilot_fsys_resolve(&fsys, 0)) {
            void *mkdir_symbol = dlsym(RTLD_DEFAULT, "Fsys_Mkdir");
            pilot_mkdir_fn fsys_mkdir = 0;
            if (mkdir_symbol && sizeof(fsys_mkdir) == sizeof(mkdir_symbol))
                memcpy(&fsys_mkdir, &mkdir_symbol, sizeof(fsys_mkdir));

            if (fsys_mkdir) {
                for (size_t i = 0; candidates[i] != '\0'; ++i) {
                    char drive = candidates[i];
                    unsigned int index = drive_index(drive);
                    pthread_mutex_lock(&card_state_lock);
                    unsigned int state = card_worker_state[index];
                    pthread_mutex_unlock(&card_state_lock);
                    if (state != 0) continue;

                    if (!drive_has_card(&fsys, drive)) continue;

                    pthread_mutex_lock(&card_state_lock);
                    if (card_worker_state[index] != 0) {
                        pthread_mutex_unlock(&card_state_lock);
                        continue;
                    }
                    card_worker_state[index] = 2;
                    pthread_mutex_unlock(&card_state_lock);

                    struct pilot_mount_args args = {0, 0};
                    pilot_runtime_mount_worker(args, fsys_mkdir, 0, drive);
                    if (__atomic_load_n(&runtime_active, __ATOMIC_ACQUIRE))
                        return 0;
                }
            }
        }
        (void)nanosleep(&poll_delay, 0);
    }
    return 0;
}

#ifdef PILOT_PORT_SYNC
/* Host simulation only (tests/native/card_loader_emu.c): run the poll loop inline on
 * the caller's thread, so the test sets up the card, calls this, and then inspects the
 * result deterministically. The camera build keeps Pilot's detached worker thread. */
__attribute__((visibility("default"), used))
void pilot_port_run(void)
{
    if (atomic_flag_test_and_set_explicit(&pilot_started, memory_order_acq_rel))
        return;
    (void)pilot_worker(0);
}
#else
__attribute__((constructor))
static void pilot_constructor(void)
{
    if (atomic_flag_test_and_set_explicit(&pilot_started, memory_order_acq_rel))
        return;

    pilot_runtime_log("pilot.so constructor entered\n");

    pthread_t thread;
    int result = pthread_create(&thread, 0, pilot_worker, 0);
    if (result == 0) {
        pthread_detach(thread);
        return;
    }

    pilot_runtime_log("pilot_worker create failed\n");
}
#endif
