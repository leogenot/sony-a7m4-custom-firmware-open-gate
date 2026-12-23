/*
 * Ported from Himpq/Pilot (https://github.com/Himpq/Pilot) patch/pilot_entry.c at 6324db2.
 * Pilot is GPLv3; this file is GPL-3.0-only. A7 IV port changes are listed in
 * native/card-loader/NOTICE.md; the card rules are in docs/card-layout.md (Card
 * selection, loader.txt).
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * The appFw.so start-up island dlopens this library; its constructor starts a worker
 * that polls the mounted drives, claims the one card holding /pilot, and loads its
 * modules. The loader never creates /pilot and never writes to a card without it.
 */
#define _GNU_SOURCE
#include "pilot_internal.h"

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define PILOT_MOUNT_RETRY_COUNT 5u
#define PILOT_DRIVE_COUNT 26u

static atomic_flag pilot_started = ATOMIC_FLAG_INIT;

struct pilot_runtime g_pilot = {
    .optional_features_enabled = 0,
    .time_feature_enabled = 0,
    .log_lock = PTHREAD_MUTEX_INITIALIZER,
};

static void pilot_runtime_log(const char *message)
{
    (void)mkdir(PILOT_PORT_STAGE_ROOT, 0700);
    int fd = open(PILOT_PORT_RUNTIME_LOG, O_WRONLY | O_CREAT | O_APPEND, 0644);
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

static void pilot_set_feature_state(int enabled)
{
    __atomic_store_n(&g_pilot.optional_features_enabled, enabled, __ATOMIC_RELEASE);
    __atomic_store_n(&g_pilot.time_feature_enabled, enabled, __ATOMIC_RELEASE);
}

/* Drives to look at this round, in letter order: the mounted ones when
 * Fsys_GetMountDrives resolves, otherwise PILOT_PORT_DRIVE_LETTERS sorted. */
static size_t drive_letters(const struct pilot_fsys_api *fsys, char letters[PILOT_DRIVE_COUNT + 1],
                            uint32_t *mask_out)
{
    uint32_t mask = 0;
    if (fsys->mount_drives) {
        mask = fsys->mount_drives();
    } else {
        for (const char *p = PILOT_PORT_DRIVE_LETTERS; *p; ++p) {
            if (*p >= 'A' && *p <= 'Z') mask |= 1u << (*p - 'A');
        }
    }
    *mask_out = mask;
    size_t count = 0;
    for (unsigned int i = 0; i < PILOT_DRIVE_COUNT; ++i) {
        if (mask & (1u << i)) letters[count++] = (char)('A' + i);
    }
    letters[count] = '\0';
    return count;
}

static int drive_has_pilot(const struct pilot_fsys_api *fsys, char letter)
{
    char path[16];
    struct stat info;
    snprintf(path, sizeof(path), "%c:/pilot", letter);
    memset(&info, 0, sizeof(info));
    int status = fsys->stat_path(path, &info);
    if (status != 0) (void)pilot_fsys_is_not_found(fsys, status);   /* consume pf2 state */
    return status == 0;
}

static void write_loader_txt(void)
{
    char path[32];
    char text[256];
    snprintf(path, sizeof(path), "%c:/pilot/loader.txt", g_pilot.drive_letter);
    int length = snprintf(text, sizeof(text),
                          "model=" PILOT_PORT_MODEL "\nfirmware=" PILOT_PORT_FIRMWARE
                          "\nabi=%u\nloader_revision=%u\napi_size=%u\nfeatures=0x%08x\n"
                          "version=" PILOT_PORT_VERSION_STRING "\ndrive=%c\n",
                          PILOT_ABI_VERSION, PILOT_LOADER_REVISION,
                          (unsigned int)sizeof(PilotApi), (unsigned int)PILOT_LOADER_FEATURES,
                          g_pilot.drive_letter);
    if (length <= 0 || (size_t)length >= sizeof(text)) return;
    pthread_mutex_lock(&g_pilot.log_lock);
    PilotStatus status = pilot_fsys_write_new_file(path, text, (size_t)length);
    pthread_mutex_unlock(&g_pilot.log_lock);
    if (status != PILOT_STATUS_OK) pilot_log_printf("loader_txt=write_failed");
}

/* Claims `letter` (it holds /pilot), checks pilot/disable, logs the card choice,
 * rewrites loader.txt and loads the modules. */
static void claim_card(const struct pilot_fsys_api *fsys, char letter, const char *cards,
                       uint32_t mask)
{
    g_pilot.fsys = *fsys;
    g_pilot.drive_letter = letter;
    snprintf(g_pilot.log_path, sizeof(g_pilot.log_path), "%c:/pilot/log.txt", letter);

    char directory[16];
    char marker[24];
    snprintf(directory, sizeof(directory), "%c:/pilot", letter);
    snprintf(marker, sizeof(marker), "%c:/pilot/disable", letter);
    struct pilot_fsys_check_diagnostic diagnostic;
    memset(&diagnostic, 0, sizeof(diagnostic));
    int marker_state = -1;
    const struct timespec retry_delay = {0, PILOT_PORT_MOUNT_RETRY_NS};
    for (unsigned int attempt = 0; attempt < PILOT_MOUNT_RETRY_COUNT; ++attempt) {
        marker_state = pilot_fsys_check_disable(directory, marker, fsys, &diagnostic);
        if (marker_state >= 0) break;
        if (attempt + 1u < PILOT_MOUNT_RETRY_COUNT) (void)nanosleep(&retry_delay, 0);
    }
    pilot_set_feature_state(marker_state == 0);

    char gate[160];
    if (marker_state == 0) {
        snprintf(gate, sizeof(gate), "open");
    } else if (marker_state == 1) {
        snprintf(gate, sizeof(gate), "disable");
    } else {
        snprintf(gate, sizeof(gate), "error stage=%s status=0x%08x pf2=%d inner=%d",
                 diagnostic.stage ? diagnostic.stage : "unknown",
                 (unsigned int)diagnostic.status, diagnostic.pf2_errno, diagnostic.pf2_inner);
    }
    char receipt[224];
    snprintf(receipt, sizeof(receipt), "PILOT_CARD drive=%c cards=%s gate=%s\n", letter,
             cards, gate);
    pilot_runtime_log(receipt);

    pilot_log_printf("PILOT boot drive=%c cards=%s mounted=0x%08x gate=%s version=%s",
                     letter, cards, (unsigned int)mask, gate, PILOT_PORT_VERSION_STRING);
    write_loader_txt();
    if (marker_state == 0) pilot_load_modules();
}

static void *pilot_worker(void *unused)
{
    (void)unused;
    pilot_runtime_log("pilot_worker started\n");

    const struct timespec initial_delay = {0, PILOT_PORT_INITIAL_DELAY_NS};
    const struct timespec poll_delay = {0, PILOT_PORT_POLL_INTERVAL_NS};
    int reported_missing = 0;
    (void)nanosleep(&initial_delay, 0);
    for (unsigned int round = 0; round < PILOT_PORT_POLL_ROUNDS; ++round) {
        struct pilot_fsys_api fsys;
        const char *missing = 0;
        if (!pilot_fsys_resolve(&fsys, &missing)) {
            if (!reported_missing) {
                char line[96];
                snprintf(line, sizeof(line), "PILOT_FSYS missing=%s\n",
                         missing ? missing : "unknown");
                pilot_runtime_log(line);
                reported_missing = 1;
            }
            (void)nanosleep(&poll_delay, 0);
            continue;
        }

        char letters[PILOT_DRIVE_COUNT + 1];
        uint32_t mask = 0;
        size_t count = drive_letters(&fsys, letters, &mask);
        /* Only a card holding /pilot is claimed, so a plain card (DCIM only) in one slot
         * can't hide the module card in the other. The slot of each drive isn't known yet
         * on the A7 IV, so two module cards resolve to the lowest letter; both are logged. */
        char cards[PILOT_DRIVE_COUNT * 2 + 1];
        size_t found = 0;
        char chosen = 0;
        for (size_t i = 0; i < count; ++i) {
            if (!drive_has_pilot(&fsys, letters[i])) continue;
            if (!chosen) chosen = letters[i];
            if (found) cards[found++] = ',';
            cards[found++] = letters[i];
        }
        cards[found] = '\0';
        if (chosen) {
            claim_card(&fsys, chosen, cards, mask);
            return 0;
        }
        (void)nanosleep(&poll_delay, 0);
    }
    pilot_runtime_log("PILOT_CARD none\n");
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
/* Runs inside appFw.so's DT_INIT (hook.S): it leaves errno as DT_INIT's caller had it. */
__attribute__((constructor))
static void pilot_constructor(void)
{
    if (atomic_flag_test_and_set_explicit(&pilot_started, memory_order_acq_rel))
        return;
    int saved_errno = errno;

    pilot_runtime_log("pilot.so constructor entered\n");

    pthread_t thread;
    if (pthread_create(&thread, 0, pilot_worker, 0) == 0)
        pthread_detach(thread);
    else
        pilot_runtime_log("pilot_worker create failed\n");
    errno = saved_errno;
}
#endif
