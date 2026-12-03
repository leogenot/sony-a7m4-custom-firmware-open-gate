/*
 * The Cine EI probe card module (plans/card-loader.md, milestone M5 route B). GPL-3.0-only.
 *
 * Read only: it never calls memory_patch and never calls into Sony's code. It records what cine_ei.so would act on,
 * so the first camera run can confirm it before anything changes:
 *
 *   - appFw.so's load base, and whether the guards (set_inh_status, notify_inh_status, the manager instance's adrp
 *     and ldr, and init: cine_ei_module.h) hold stock 6.02's words. On a mismatch it reads nothing from .bss and logs
 *     result=refused.
 *   - The exclusion manager's live inhibit counters (one u32 per param_and_value_id): how many are non-zero, the
 *     largest, and the fingerprint cine_ei.so's confirmed file must hold; the whole array goes to counters.bin.
 *   - The value-array entries of Log Shooting, Base ISO, Switch EI and EI Auto/Low/High; the whole array goes to
 *     values.bin.
 *
 * Its files land in pilot/modules/cine_ei_probe/ (its own module directory): log, counters.bin, values.bin. Which
 * param_and_value_ids Log Shooting's values 0..3 own is not derivable from the file on the Mac; the dump is what
 * settles it (methods/19-cine-ei-module, "Route B").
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

#define VALUE_BYTES (CINE_EI_PARAM_COUNT * CINE_EI_VALUE_STRIDE)

static uint8_t values[VALUE_BYTES];

static void log_counters(const char *fingerprint)
{
    uint32_t nonzero = 0, max = 0, max_at = 0;
    for (uint32_t i = 0; i < CINE_EI_COUNTER_COUNT; i++) {
        if (cine_ei_counters[i]) nonzero++;
        if (cine_ei_counters[i] > max) max = cine_ei_counters[i], max_at = i;
    }
    cine_ei_say("counters appFw.so %#x count=%u nonzero=%u max=%u at id %u fingerprint=%s", (unsigned)CINE_EI_COUNTERS,
                (unsigned)CINE_EI_COUNTER_COUNT, (unsigned)nonzero, (unsigned)max, (unsigned)max_at, fingerprint);
}

static void log_params(void)
{
    for (size_t i = 0; i < sizeof cine_ei_params / sizeof cine_ei_params[0]; i++) {
        const uint8_t *entry = values + cine_ei_params[i].id * CINE_EI_VALUE_STRIDE;
        char hex[2 * CINE_EI_VALUE_STRIDE + 1];
        for (uint32_t k = 0; k < CINE_EI_VALUE_STRIDE; k++) snprintf(hex + 2 * k, 3, "%02x", entry[k]);
        cine_ei_say("value %#x %s: %s", (unsigned)cine_ei_params[i].id, cine_ei_params[i].name, hex);
    }
}

static const char *dump(const char *name, const void *data, size_t length)
{
    const PilotFileApi *file = cine_ei_api->file;
    if (!file->write_bytes || file->write_bytes(file, name, data, length) != PILOT_STATUS_OK) {
        snprintf(cine_ei_why, sizeof cine_ei_why, "can't write %s to the card", name);
        return cine_ei_why;
    }
    return 0;
}

#pragma GCC visibility pop

PilotStatus pilot_module_init(const PilotApi *api)
{
    if (!api || !api->mlog || !api->mlog->print) return PILOT_STATUS_INVALID_ARGUMENT;
    cine_ei_api = api;
    if (!api->memory_read || !api->file) {
        cine_ei_say("result=refused: the loader has no memory or file API; nothing read");
        return PILOT_STATUS_OK;
    }
    uintptr_t base = cine_ei_appfw_base();
    if (!base) {
        cine_ei_say("result=refused: appFw.so is not loaded; nothing read");
        return PILOT_STATUS_OK;
    }
    cine_ei_say("appFw.so base=%#llx", (unsigned long long)base);
    const char *why = cine_ei_guards_stock(base);
    if (why) {
        cine_ei_say("result=refused: %s; nothing read from .bss", why);
        return PILOT_STATUS_OK;
    }
    cine_ei_say("guards ok: set_inh_status, notify_inh_status, the manager load and init hold stock 6.02's words");
    char fingerprint[17];
    why = cine_ei_counters_read(base, fingerprint);
    if (!why && api->memory_read(base + CINE_EI_VALUES, values, sizeof values) != PILOT_STATUS_OK)
        why = "memory_read failed for the value array";
    if (why) {
        cine_ei_say("result=failed: %s", why);
        return PILOT_STATUS_OK;
    }
    log_counters(fingerprint);
    log_params();
    why = dump("counters.bin", cine_ei_counters, CINE_EI_COUNTER_BYTES);
    if (!why) why = dump("values.bin", values, sizeof values);
    if (why) {
        cine_ei_say("result=failed: %s", why);
        return PILOT_STATUS_OK;
    }
    cine_ei_say("result=ok: read only; send pilot/modules/cine_ei_probe/ (log, counters.bin, values.bin)");
    return PILOT_STATUS_OK;
}
