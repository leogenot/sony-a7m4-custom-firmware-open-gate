/*
 * Card-loader test module (plans/card-loader.md, milestone M1). GPL-3.0-only.
 *
 * The smallest useful module: it logs one line through the module-scoped log and
 * returns OK, so a successful run shows the loader staged it, resolved its init symbol,
 * bound its API, and called it.
 */
#include "pilot.h"

PilotStatus pilot_module_init(const PilotApi *api)
{
    if (!api || !api->mlog || !api->mlog->print)
        return PILOT_STATUS_INVALID_ARGUMENT;
    return api->mlog->print(api->mlog, "hello module: card loader is running");
}
