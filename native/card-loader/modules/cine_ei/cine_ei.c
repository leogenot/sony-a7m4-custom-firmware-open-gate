/*
 * The Cine EI card module (plans/card-loader.md, milestone M5 route B). GPL-3.0-only.
 *
 * Opt-in. Lifting the A7 IV's Log Shooting gate means lowering the exclusion manager's live inhibit counters for Log
 * Shooting's values 1..3 (Flexible ISO, Cine EI Quick, Cine EI), which class LS omits. Their value-node ids and the
 * manager instance are decoded from stock 6.02 in cine_ei_module.h. In order:
 *
 *   1. pilot/modules/cine_ei/enable must hold exactly "on" (blanks around are trimmed); otherwise result=off and
 *      nothing is read.
 *   2. The module's own fuse (pilot/modules/cine_ei/fuse) must not be armed.
 *   3. set_inh_status's, notify_inh_status's, init's and the manager-load words must be stock 6.02's
 *      (cine_ei_live.h), or nothing in .bss is read and nothing is written.
 *   4. pilot/modules/cine_ei/confirmed must hold the counter fingerprint cine_ei_probe.so printed for this camera
 *      state, so it can only be enabled after the probe's log was checked.
 *   5. The live exclusion_manager instance must be set (CINE_EI_MANAGER), and each target counter in range
 *      (1..CINE_EI_MAX_INHIBIT). Then it arms the fuse and lowers each counter by exactly one through Sony's own
 *      set_inh_status(clear) (src = target, so the 1->0 edge notifies as Sony does), re-reading the live counter to
 *      require its confirmed value right before the call and before-1 right after; any mismatch stops with
 *      result=failed and the fuse left armed. On success it clears the fuse.
 *
 * Every refusal logs result=refused with why and writes nothing; the write step writes only through set_inh_status.
 *
 * This build ships with the write step off (CINE_EI_WRITE_STEP 0): after step 5's read-only checks it logs
 * result=refused "write step disabled until the camera run settles the exclusion lock" and writes nothing.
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

/* Write the module's own fuse file; its text is not read back, only its "armed" prefix (fuse_armed). */
static int fuse_write(const char *text)
{
    const PilotFileApi *file = cine_ei_api->file;
    return file->write && file->write(file, "fuse", text) == PILOT_STATUS_OK;
}

/* One live inhibit counter (u32 at CINE_EI_COUNTERS + 4*pv_id); why on a read failure, else 0. */
static const char *counter_read(uintptr_t base, uint32_t pv_id, uint32_t *out)
{
    if (cine_ei_api->memory_read(base + CINE_EI_COUNTERS + 4u * pv_id, out, sizeof *out) != PILOT_STATUS_OK) {
        snprintf(cine_ei_why, sizeof cine_ei_why, "memory_read failed for the counter at id %u", (unsigned)pv_id);
        return cine_ei_why;
    }
    return 0;
}

/* Target i's live counter must read expected, stage saying when ("before" or "after" the clear); otherwise it logs
 * result=failed and returns 0, and the caller stops with the fuse left armed. */
static int counter_holds(uintptr_t base, size_t i, uint32_t expected, const char *stage)
{
    uint32_t pv = cine_ei_targets[i].pv_id, now = 0;
    const char *why = counter_read(base, pv, &now);
    if (!why && now == expected) return 1;
    if (why)
        cine_ei_say("result=failed: %s %s the clear; stopped, fuse left armed (no further calls)", why, stage);
    else
        cine_ei_say("result=failed: %s counter (id %u) is %u %s the clear, expected %u; stopped, fuse left armed (no "
                    "further calls)", cine_ei_targets[i].name, (unsigned)pv, (unsigned)now, stage, (unsigned)expected);
    return 0;
}

/* Lower (inhibit=0) or raise one counter through Sony's own exclusion_manager::set_inh_status, so its 1->0 edge
 * notifies the listeners exactly as Sony does. The host simulation defines this instead (tests/native/cine_ei_emu.c). */
#ifdef CINE_EI_EMU
void cine_ei_set_inh_status(uintptr_t base, uintptr_t mgr, uint32_t src, uint32_t target, uint32_t inhibit);
#else
static void cine_ei_set_inh_status(uintptr_t base, uintptr_t mgr, uint32_t src, uint32_t target, uint32_t inhibit)
{
    typedef void (*set_inh_status_fn)(uintptr_t mgr, uint32_t src, uint32_t target, uint32_t inhibit);
    ((set_inh_status_fn)(base + CINE_EI_SET_INH_STATUS))(mgr, src, target, inhibit);
}
#endif

#define CINE_EI_TARGET_COUNT (sizeof cine_ei_targets / sizeof cine_ei_targets[0])

/* Off in this build: Sony's own path into the exclusion code holds an app-wide lock around its set_inh_status calls,
 * and how to take that lock from here is not settled yet, so the write step refuses before it arms the fuse (the
 * read-only checks above it still run and log). The host simulation builds it with 1 to keep the path tested. */
#ifndef CINE_EI_WRITE_STEP
#define CINE_EI_WRITE_STEP 0
#endif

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

    /* The live exclusion_manager instance set_inh_status needs for its listener notify (its guard words are stock). */
    uintptr_t mgr = 0;
    if (cine_ei_api->memory_read(base + CINE_EI_MANAGER, &mgr, sizeof mgr) != PILOT_STATUS_OK || !mgr) {
        cine_ei_say("result=refused: the exclusion_manager instance is not live at appFw.so %#x; nothing written",
                    (unsigned)CINE_EI_MANAGER);
        return PILOT_STATUS_OK;
    }

    /* Range-check every target counter before touching anything: 1 (so a lower can't underflow) up to the number of
     * rules that can raise it. The before value is the one the confirmed fingerprint covers (cine_ei_counters). */
    uint32_t before[CINE_EI_TARGET_COUNT];
    for (size_t i = 0; i < CINE_EI_TARGET_COUNT; i++) {
        before[i] = cine_ei_counters[cine_ei_targets[i].pv_id];
        if (before[i] < 1 || before[i] > CINE_EI_MAX_INHIBIT) {
            cine_ei_say("result=refused: %s counter (id %u) is %u, not 1..%u; nothing written",
                        cine_ei_targets[i].name, (unsigned)cine_ei_targets[i].pv_id, (unsigned)before[i],
                        (unsigned)CINE_EI_MAX_INHIBIT);
            return PILOT_STATUS_OK;
        }
    }

    if (!CINE_EI_WRITE_STEP) {
        cine_ei_say("result=refused: write step disabled until the camera run settles the exclusion lock; nothing "
                    "written");
        return PILOT_STATUS_OK;
    }

    /* Arm the fuse: a change is starting. If anything below fails it stays armed, so the next boot refuses to retry. */
    if (!fuse_write("armed\n")) {
        cine_ei_say("result=failed: can't arm pilot/modules/cine_ei/fuse; nothing written");
        return PILOT_STATUS_OK;
    }

    /* Lower each counter by exactly one through set_inh_status(clear). Right before each call the live counter must
     * still read its confirmed value (>= 1, so the clear can't underflow even if an earlier clear moved it), and
     * right after it must read exactly one less. */
    for (size_t i = 0; i < CINE_EI_TARGET_COUNT; i++) {
        uint32_t pv = cine_ei_targets[i].pv_id;
        if (!counter_holds(base, i, before[i], "before")) return PILOT_STATUS_OK;
        cine_ei_set_inh_status(base, mgr, pv, pv, 0);   /* src = target; inhibit = 0 clears (counter -= 1) */
        if (!counter_holds(base, i, before[i] - 1u, "after")) return PILOT_STATUS_OK;
        cine_ei_say("lowered %s: id %u counter %u -> %u", cine_ei_targets[i].name, (unsigned)pv, (unsigned)before[i],
                    (unsigned)(before[i] - 1u));
    }

    (void)fuse_write("cleared\n");
    cine_ei_say("result=ok: lowered %u Log Shooting inhibit counters by 1, live now: check Log Shooting Setting in "
                "this session (a restart drops it); set it back to Off before removing the card or enable (fuse "
                "cleared)", (unsigned)CINE_EI_TARGET_COUNT);
    return PILOT_STATUS_OK;
}
