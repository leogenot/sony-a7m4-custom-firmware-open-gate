/*
 * The Cine EI card module (plans/card-loader.md, milestone M5 route B). GPL-3.0-only.
 *
 * Opt-in and, in this build, gated shut: it writes nothing. Lifting the A7 IV's Log Shooting gate means lowering the
 * exclusion manager's live inhibit counters for Log Shooting's Cine EI values, and which param_and_value_ids those
 * are is not derivable from stock 6.02's file on the Mac (methods/19-cine-ei-module, "Route B"). So, in order:
 *
 *   1. pilot/modules/cine_ei/enable must hold exactly "on" (blanks around are trimmed); otherwise result=off and
 *      nothing is read.
 *   2. The module's own fuse (pilot/modules/cine_ei/fuse) must not be armed.
 *   3. set_inh_status's and init's words must be stock 6.02's (cine_ei_live.h), or nothing in .bss is read.
 *   4. pilot/modules/cine_ei/confirmed must hold the counter fingerprint cine_ei_probe.so printed for this camera
 *      state, so it can only be enabled after the probe's log was checked.
 *   5. Then it refuses: no target param_and_value_id is pinned yet. The write step (counters lowered through Sony's
 *      own set_inh_status, each read in range first, never below 0, fuse armed) comes with the ids the probe's dump
 *      settles.
 *
 * Every refusal logs result=refused with why; nothing is written in any case.
 *
 * Host seam: tests/native/cine_ei_emu.c defines CINE_EI_EMU and includes this file.
 */
#define _GNU_SOURCE
#ifndef CINE_EI_EMU
#include <link.h>
#endif
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "pilot.h"

#pragma GCC visibility push(hidden)

#include "cine_ei_live.h"

/* A card file in this module's directory, blanks around trimmed; 0 when absent, unreadable or too long. */
static const char *card_text(const char *name, char *text, size_t capacity)
{
    const PilotFileApi *file = cine_ei_api->file;
    memset(text, 0, capacity);
    if (!file->read || file->read(file, name, text, capacity) != PILOT_STATUS_OK || text[capacity - 1]) return 0;
    char *start = text;
    while (*start == ' ' || *start == '\t' || *start == '\r' || *start == '\n') start++;
    size_t n = strlen(start);
    while (n && (start[n - 1] == ' ' || start[n - 1] == '\t' || start[n - 1] == '\r' || start[n - 1] == '\n')) n--;
    start[n] = 0;
    return start;
}

static int enabled(void)
{
    char text[16];
    const char *value = card_text("enable", text, sizeof text);
    return value && !strcmp(value, "on");
}

static int fuse_armed(void)
{
    char text[16];
    const char *value = card_text("fuse", text, sizeof text);
    return value && !strncmp(value, "armed", 5);
}

#pragma GCC visibility pop

PilotStatus pilot_module_init(const PilotApi *api)
{
    if (!api || !api->mlog || !api->mlog->print) return PILOT_STATUS_INVALID_ARGUMENT;
    cine_ei_api = api;
    if (!api->memory_read || !api->file) {
        cine_ei_say("result=refused: the loader has no memory or file API; nothing written");
        return PILOT_STATUS_OK;
    }
    if (!enabled()) {
        cine_ei_say("result=off: pilot/modules/cine_ei/enable does not hold \"on\"; nothing read or written");
        return PILOT_STATUS_OK;
    }
    if (fuse_armed()) {
        cine_ei_say("result=refused: the last change didn't finish (fuse armed); delete pilot/modules/cine_ei/fuse to "
                    "retry");
        return PILOT_STATUS_OK;
    }
    uintptr_t base = cine_ei_appfw_base();
    if (!base) {
        cine_ei_say("result=refused: appFw.so is not loaded; nothing written");
        return PILOT_STATUS_OK;
    }
    const char *why = cine_ei_guards_stock(base);
    char fingerprint[17];
    if (!why) why = cine_ei_counters_read(base, fingerprint);
    if (why) {
        cine_ei_say("result=refused: %s; nothing written", why);
        return PILOT_STATUS_OK;
    }
    char text[32];
    const char *confirmed = card_text("confirmed", text, sizeof text);
    if (!confirmed || strcmp(confirmed, fingerprint)) {
        cine_ei_say("result=refused: pilot/modules/cine_ei/confirmed does not hold the live counters' fingerprint %s "
                    "(run cine_ei_probe.so and check its log first); nothing written", fingerprint);
        return PILOT_STATUS_OK;
    }
    cine_ei_say("result=refused: fingerprint %s confirmed, but no param_and_value_id for Log Shooting's Cine EI values "
                "is pinned yet (the probe's dump settles them); nothing written", fingerprint);
    return PILOT_STATUS_OK;
}
