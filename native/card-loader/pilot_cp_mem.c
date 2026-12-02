/*
 * A7 IV card-loader port of Himpq/Pilot (https://github.com/Himpq/Pilot).
 * Pilot is GPLv3; this file is GPL-3.0-only. SPDX-License-Identifier: GPL-3.0-only
 *
 * Pilot's CP-memory implementation (patch/pilot_cp_mem.c at 6324db2) is NOT ported.
 * No M1 module writes the sensor processor's memory, and Pilot's implementation needs
 * the A6700's CP UIPC/DACR routes and /dev/pcidma (plans/card-loader.md: Not in scope).
 *
 * These stubs keep g_cp_mem_api non-null but inert: every call returns
 * PILOT_STATUS_UNSUPPORTED, and pilot_api.c leaves PILOT_FEATURE_CP_MEMORY clear. The
 * async entry points report UNSUPPORTED synchronously and never invoke the callback,
 * so a caller that checks the return value never waits for one.
 */
#include "pilot_internal.h"

PilotStatus pilot_cp_mem_read_impl(uint64_t cp_address,
                                   void *output,
                                   size_t length)
{
    (void)cp_address;
    (void)output;
    (void)length;
    return PILOT_STATUS_UNSUPPORTED;
}

PilotStatus pilot_cp_mem_write_impl(uint64_t cp_address,
                                    const void *input,
                                    size_t length)
{
    (void)cp_address;
    (void)input;
    (void)length;
    return PILOT_STATUS_UNSUPPORTED;
}

PilotStatus pilot_cp_mem_patch_impl(uint64_t cp_address,
                                    const void *expected,
                                    const void *replacement,
                                    size_t length)
{
    (void)cp_address;
    (void)expected;
    (void)replacement;
    (void)length;
    return PILOT_STATUS_UNSUPPORTED;
}

PilotStatus pilot_cp_mem_write_async_impl(uint64_t cp_address,
                                          const void *input,
                                          size_t length,
                                          PilotCpMemCallback callback,
                                          void *user_data)
{
    (void)cp_address;
    (void)input;
    (void)length;
    (void)callback;
    (void)user_data;
    return PILOT_STATUS_UNSUPPORTED;
}

PilotStatus pilot_cp_mem_patch_async_impl(uint64_t cp_address,
                                          const void *expected,
                                          const void *replacement,
                                          size_t length,
                                          PilotCpMemCallback callback,
                                          void *user_data)
{
    (void)cp_address;
    (void)expected;
    (void)replacement;
    (void)length;
    (void)callback;
    (void)user_data;
    return PILOT_STATUS_UNSUPPORTED;
}
