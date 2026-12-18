/*
 * Card-loader start-up and warm-boot probe (plans/card-erlla.md, M1). GPL-3.0-only.
 *
 * Logs one line covering everything the first camera run needs to settle:
 *   - drive: the drive letter the loader claimed, read as the first character of this
 *     module's card data directory (pilot/log.txt also records every drive's mount mask);
 *   - boot_count: a counter kept in the module's own directory on the card, so it
 *     survives power cycles and counts how often the loader reached this module;
 *   - start / monotonic / boottime: the wall-clock time, CLOCK_MONOTONIC (time since
 *     boot = uptime when the module ran) and CLOCK_BOOTTIME;
 *   - tmp_marker: whether a marker this probe left on /tmp_wbshd at an earlier start is
 *     still there, i.e. whether that scratch filesystem survived the power cycle.
 *
 * This probe runs only when DT_INIT runs. A power-on that restores the warm-boot RAM
 * snapshot skips DT_INIT, so the loader and this probe don't run and log nothing. Whether
 * power-ons restore the snapshot is therefore read from boot_count: switch the camera on
 * N times; boot_count rising by N means every power-on ran DT_INIT, by less means the
 * others were restores.
 */
#define _GNU_SOURCE
#include "pilot.h"

#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define PROBE_NAME "probe"
#define PROBE_TMP_MARKER "/tmp_wbshd/pilot/probe-marker"

PILOT_MODULE_META(PROBE_NAME, PILOT_FEATURE_LOG | PILOT_FEATURE_TIME_UTC | PILOT_FEATURE_MODULE_DIR |
                                  PILOT_FEATURE_MODULE_FILES | PILOT_FEATURE_MEMORY_LIBMPR,
                  "{\"name\":\"Start-up probe (loader test)\",\"method\":null,\"status\":\"untested\","
                  "\"firmware\":\"6.02\",\"options\":[]}");

static long read_counter(const PilotApi *api)
{
    char buffer[32] = {0};
    if (!api->file || !api->file->read ||
        api->file->read(api->file, "boot_count.txt", buffer, sizeof buffer) != PILOT_STATUS_OK)
        return 0;
    long value = 0;
    for (const char *p = buffer; *p >= '0' && *p <= '9'; ++p)
        value = value * 10 + (*p - '0');
    return value;
}

static void write_counter(const PilotApi *api, long value)
{
    char buffer[32];
    int length = snprintf(buffer, sizeof buffer, "%ld\n", value);
    if (length > 0 && (size_t)length < sizeof buffer && api->file && api->file->write)
        (void)api->file->write(api->file, "boot_count.txt", buffer);
}

PilotStatus pilot_module_init(const PilotApi *api)
{
    if (!api || !api->mlog || !api->mlog->print)
        return PILOT_STATUS_INVALID_ARGUMENT;

    char directory[160] = {0};
    char drive = '?';
    if (api->get_module_dir &&
        api->get_module_dir(PROBE_NAME, directory, sizeof directory) == PILOT_STATUS_OK &&
        directory[0])
        drive = directory[0];

    long count = read_counter(api) + 1;
    write_counter(api, count);

    struct timespec monotonic = {0, 0};
    struct timespec boottime = {0, 0};
    clock_gettime(CLOCK_MONOTONIC, &monotonic);
#ifdef CLOCK_BOOTTIME
    clock_gettime(CLOCK_BOOTTIME, &boottime);
#else
    boottime = monotonic;
#endif

    char utc[32];
    if (!api->time_utc || api->time_utc(utc, sizeof utc) != PILOT_STATUS_OK)
        memcpy(utc, "unavailable", sizeof "unavailable");

    /* Whether libmpr.so is loaded yet when modules init (docs/card-layout.md, open camera
     * checks): its ELF header at VA 0 reads back only once it is. */
    unsigned char elf[4] = {0};
    PilotStatus libmpr = api->memory && api->memory->read
        ? api->memory->read(api->memory, PILOT_TARGET_LIBMPR, 0, elf, sizeof elf)
        : PILOT_STATUS_UNSUPPORTED;

    int marker = access(PROBE_TMP_MARKER, F_OK) == 0;
    if (!marker) {
        int fd = open(PROBE_TMP_MARKER, O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (fd >= 0)
            (void)close(fd);
    }

    char line[320];
    int length = snprintf(line, sizeof line,
                          "probe: drive=%c boot_count=%ld start=%s monotonic=%lld.%03lds "
                          "boottime=%lld.%03lds tmp_marker=%s libmpr=%d",
                          drive, count, utc,
                          (long long)monotonic.tv_sec, monotonic.tv_nsec / 1000000l,
                          (long long)boottime.tv_sec, boottime.tv_nsec / 1000000l,
                          marker ? "present" : "absent", (int)libmpr);
    if (length <= 0 || (size_t)length >= sizeof line)
        return PILOT_STATUS_RANGE;
    return api->mlog->print(api->mlog, line);
}
